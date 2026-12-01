from fastapi import APIRouter, HTTPException, Depends
from typing import Optional
from datetime import datetime, timezone
import uuid
import logging

logger = logging.getLogger(__name__)

from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from db.session import get_session
from repositories.accounts import AccountsRepository
from repositories.commissions import CommissionsRepository
from repositories.deals import DealsRepository
from repositories.users import UserRepository
from models import AccountCreate, AccountUpdate, DealCreate, DealUpdate, PARTNERSHIP_STATUSES
from auth_helper import get_current_user, get_account_scope, get_deal_scope, has_perm, verify_ownership
from services.api_time import api_doc
from services.audit_service import log_action
from services.crm_legacy_shims import (
    contracts_legacy_write_delete_for_account,
    field_jobs_legacy_write_delete_for_account,
    invoices_legacy_write_delete_for_account,
    invoices_legacy_write_delete_for_deal,
)
from services.event_bus import emit_event
from services.field_registry import register_fields, register_module_events, register_module_config
from services.response_filter import filter_response_fields

router = APIRouter()

register_module_config("accounts", "accounts", "account_id", "CRM & Sales")
register_module_config("deals", "deals", "deal_id", "CRM & Sales")
register_module_events("accounts", "account", ["created", "updated", "deleted"])
register_module_events("deals", "deal", ["created", "updated", "deleted"])

register_fields("accounts", "account", [
    {"name": "name", "type": "string", "label": "Account Name", "description": "Company or organization name"},
    {"name": "account_type", "type": "string", "label": "Account Type", "description": "Type of account (company, partner, prospect)"},
    {"name": "industry", "type": "string", "label": "Industry", "description": "Industry classification"},
    {"name": "email", "type": "string", "label": "Email", "description": "Primary account email address"},
    {"name": "phone", "type": "string", "label": "Phone", "description": "Primary contact phone number"},
    {"name": "website", "type": "string", "label": "Website", "description": "Company website URL"},
    {"name": "address", "type": "string", "label": "Address", "description": "Physical address"},
    {"name": "assigned_sales_rep_name", "type": "string", "label": "Sales Rep", "description": "Assigned sales representative"},
    {"name": "assigned_agent_name", "type": "string", "label": "Agent", "description": "Assigned partner or agent"},
    {"name": "is_partner", "type": "boolean", "label": "Is Partner", "description": "Whether this account is a referral partner"},
    {"name": "partner_tier", "type": "string", "label": "Partner Tier", "description": "Partner tier level (gold, silver, bronze)"},
    {"name": "partner_status", "type": "string", "label": "Partner Status", "description": "Partner relationship status (active, inactive, suspended)"},
    {"name": "partner_commission_rate", "type": "number", "label": "Partner Commission Rate", "description": "Commission percentage for partner referrals"},
    {"name": "source", "type": "string", "label": "Source", "description": "Data source (local, zoho)"},
    {"name": "is_test_data", "type": "boolean", "label": "Is Test Data", "description": "Flag indicating test/demo data"},
])

def _validate_partnership_fields(status, rate):
    """Shared validation for the director-tracked partnership fields.

    Called from both create_account and update_account — keep the rules in
    one place so POST and PUT can never drift. Does not check presence;
    either field may legitimately be None/absent.
    """
    if status is not None and status not in PARTNERSHIP_STATUSES:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid partnership_status. Must be one of: {', '.join(PARTNERSHIP_STATUSES)}",
        )
    if rate is not None and not (0 <= rate <= 100):
        raise HTTPException(
            status_code=400,
            detail="commission_rate must be between 0 and 100 (percentage).",
        )


register_fields("deals", "deal", [
    {"name": "name", "type": "string", "label": "Deal Name", "description": "Name of the closed deal"},
    {"name": "account_name", "type": "string", "label": "Account Name", "description": "Company the deal is with"},
    {"name": "stage", "type": "string", "label": "Stage", "description": "Deal stage (Prospecting, Proposal, Negotiation, Closed Won, Closed Lost)"},
    {"name": "amount", "type": "number", "label": "Amount", "description": "Deal revenue value"},
    {"name": "close_date", "type": "date", "label": "Close Date", "description": "Expected or actual deal close date"},
    {"name": "deal_owner_name", "type": "string", "label": "Deal Owner", "description": "User who owns this deal"},
    {"name": "assigned_sales_rep_name", "type": "string", "label": "Sales Rep", "description": "Sales representative assigned to the deal"},
    {"name": "probability", "type": "number", "label": "Probability", "description": "Win probability percentage (0-100)"},
    {"name": "description", "type": "string", "label": "Description", "description": "Deal description and notes"},
    {"name": "source", "type": "string", "label": "Source", "description": "Data source (local, zoho)"},
    {"name": "is_test_data", "type": "boolean", "label": "Is Test Data", "description": "Flag indicating test/demo data"},
])

# ---- ACCOUNTS (Phase 3a: Postgres via AccountsRepository) ----

@router.get("/accounts")
async def get_accounts(
    skip: int = 0,
    limit: int = 5000,
    source: str = None,  # Filter by source: "local" or "zoho"
    test_only: Optional[bool] = None,
    current_user=Depends(get_current_user),
    pg: AsyncSession = Depends(get_session)
):
    scope = await get_account_scope(current_user)
    capped = min(limit, 5000)
    # Test data filter: None=all, True=test only, False=real only
    accounts, total = await AccountsRepository(pg).list_accounts(
        scope, source=source or None, test_only=test_only, skip=skip, limit=capped)
    docs = [api_doc(a) for a in accounts]

    # Enrich accounts with sales rep / agent names if missing
    rep_ids = set()
    for doc in docs:
        if doc.get("assigned_sales_rep_id") and not doc.get("assigned_sales_rep_name"):
            rep_ids.add(doc["assigned_sales_rep_id"])
        if doc.get("assigned_agent_id") and not doc.get("assigned_agent_name"):
            rep_ids.add(doc["assigned_agent_id"])
    if rep_ids:
        users = await UserRepository(pg).get_users_by_ids(list(rep_ids))
        name_map = {u.user_id: u.name for u in users}
        for doc in docs:
            if doc.get("assigned_sales_rep_id") and not doc.get("assigned_sales_rep_name"):
                doc["assigned_sales_rep_name"] = name_map.get(doc["assigned_sales_rep_id"])
            if doc.get("assigned_agent_id") and not doc.get("assigned_agent_name"):
                doc["assigned_agent_name"] = name_map.get(doc["assigned_agent_id"])

    return {"items": docs, "total": total, "skip": skip, "limit": limit}


@router.post("/accounts")
async def create_account(data: AccountCreate, current_user=Depends(get_current_user),
    pg: AsyncSession = Depends(get_session)):
    if not has_perm(current_user, "accounts.create"):
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    _validate_partnership_fields(data.partnership_status, data.commission_rate)
    account_id = f"acc_{uuid.uuid4().hex[:12]}"
    doc = {
        "account_id": account_id,
        **data.model_dump(),
        "zoho_account_id": None,
        "qbo_customer_id": None,
        "source": "local",  # Mark as locally created (not from Zoho)
        "created_by": current_user.user_id,
        "created_at": datetime.now(timezone.utc),
    }
    # Auto-assign sales rep if creator is a sales_rep and none was set
    if not doc.get("assigned_sales_rep_id") and current_user.role == "sales_rep":
        doc["assigned_sales_rep_id"] = current_user.user_id
        doc["assigned_sales_rep_name"] = current_user.name
    account = await AccountsRepository(pg).create_account(doc)
    await emit_event("accounts", "created", record=account.model_dump(), user_id=current_user.user_id, user_email=current_user.email)
    # D33: the stored-model response now carries every Account key (declared at step 6).
    return api_doc(account)


@router.get("/accounts/{account_id}")
async def get_account(account_id: str, current_user=Depends(get_current_user),
    pg: AsyncSession = Depends(get_session)):
    account = await AccountsRepository(pg).get_account(account_id, scope=await get_account_scope(current_user))
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")
    doc = api_doc(account)

    # Enrich with sales rep / agent name if missing
    if doc.get("assigned_sales_rep_id") and not doc.get("assigned_sales_rep_name"):
        rep = await UserRepository(pg).get_user_by_id(doc["assigned_sales_rep_id"])
        if rep:
            doc["assigned_sales_rep_name"] = rep.name
    if doc.get("assigned_agent_id") and not doc.get("assigned_agent_name"):
        agent = await UserRepository(pg).get_user_by_id(doc["assigned_agent_id"])
        if agent:
            doc["assigned_agent_name"] = agent.name

    return doc


@router.put("/accounts/{account_id}")
async def update_account(account_id: str, data: AccountUpdate, current_user=Depends(get_current_user),
    pg: AsyncSession = Depends(get_session)):
    # SECURITY FIX C-9: Verify ownership when using edit.own permission
    repo = AccountsRepository(pg)

    # Check if user has edit.all permission (can edit anything)
    has_edit_all = has_perm(current_user, "accounts.edit.all")
    has_edit_own = has_perm(current_user, "accounts.edit.own")

    if not has_edit_all and not has_edit_own:
        raise HTTPException(status_code=403, detail="Insufficient permissions")

    old = await repo.get_account(account_id)
    # If only has edit.own, verify actual ownership
    if has_edit_own and not has_edit_all:
        if not verify_ownership(old.model_dump() if old else None, current_user, "account"):
            raise HTTPException(status_code=403, detail="You can only edit accounts assigned to you")

    # Director-tracked signed-partnership fields — same rules as create_account.
    _validate_partnership_fields(data.partnership_status, data.commission_rate)

    update_data = {k: v for k, v in data.model_dump().items() if v is not None}
    updated = await repo.update_account(account_id, update_data) if update_data else old
    await emit_event("accounts", "updated", record=updated.model_dump() if updated else None,
                     old_record=old.model_dump() if old else None,
                     user_id=current_user.user_id, user_email=current_user.email)
    # Mongo returned find_one() of a missing id as null; kept.
    return api_doc(updated) if updated else None


@router.delete("/accounts/{account_id}")
async def delete_account(account_id: str, current_user=Depends(get_current_user),
    pg: AsyncSession = Depends(get_session)):
    if not has_perm(current_user, "accounts.delete"):
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    # Cascade (D14): Postgres first, as ONE transaction (commissions -> deals via
    # FK -> account), committed; then the Mongo cascades through the named write
    # shims, failures logged.
    deal_ids = await DealsRepository(pg).list_deal_ids_for_account(account_id)
    if deal_ids:
        await CommissionsRepository(pg).delete_for_deals(deal_ids)
    await AccountsRepository(pg).delete_account(account_id)   # deals cascade (FK, D26)
    await pg.commit()
    await invoices_legacy_write_delete_for_account(account_id)
    await contracts_legacy_write_delete_for_account(account_id)
    await field_jobs_legacy_write_delete_for_account(account_id)
    await log_action("account_delete", current_user.user_id, current_user.email, "account", account_id)
    await emit_event("accounts", "deleted", record={"account_id": account_id}, user_id=current_user.user_id, user_email=current_user.email)
    return {"message": "Account and related data deleted"}


# ---- DEALS (Phase 3a: Postgres via DealsRepository) ----

@router.get("/deals")
async def get_deals(skip: int = 0, limit: int = 5000, stage: str = None, current_user=Depends(get_current_user),
    pg: AsyncSession = Depends(get_session)):
    capped = min(limit, 5000)
    deals, total = await DealsRepository(pg).list_deals(
        await get_deal_scope(current_user), stage=stage or None, skip=skip, limit=capped)
    docs = filter_response_fields([api_doc(d) for d in deals], current_user, "deals")
    return {"items": docs, "total": total, "skip": skip, "limit": limit}


@router.post("/deals")
async def create_deal(data: DealCreate, current_user=Depends(get_current_user),
    pg: AsyncSession = Depends(get_session)):
    if not has_perm(current_user, "deals.create"):
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    account = await AccountsRepository(pg).get_account(data.account_id)
    rep_name = None
    if data.assigned_sales_rep_id:
        rep = await UserRepository(pg).get_user_by_id(data.assigned_sales_rep_id)
        rep_name = rep.name if rep else None

    deal_id = f"deal_{uuid.uuid4().hex[:12]}"
    doc = {
        "deal_id": deal_id,
        **data.model_dump(),
        "account_name": account.name if account else None,
        "deal_owner_id": current_user.user_id,
        "deal_owner_name": current_user.name,
        "assigned_sales_rep_name": rep_name,
        "zoho_deal_id": None,
        "source": "local",  # Mark as locally created (not from Zoho)
        "created_at": datetime.now(timezone.utc),
    }
    deal = await DealsRepository(pg).create_deal(doc)
    await emit_event("deals", "created", record=deal.model_dump(), user_id=current_user.user_id, user_email=current_user.email)
    # D33: the stored-model response now carries every Deal key (declared at step 6).
    return api_doc(deal)


@router.get("/deals/{deal_id}")
async def get_deal(deal_id: str, current_user=Depends(get_current_user),
    pg: AsyncSession = Depends(get_session)):
    deal = await DealsRepository(pg).get_deal(deal_id, scope=await get_deal_scope(current_user))
    if not deal:
        raise HTTPException(status_code=404, detail="Deal not found")
    return api_doc(deal)


@router.put("/deals/{deal_id}")
async def update_deal(deal_id: str, data: DealUpdate, current_user=Depends(get_current_user),
    pg: AsyncSession = Depends(get_session)):
    # SECURITY FIX C-9: Verify ownership when using edit.own permission
    repo = DealsRepository(pg)

    # Check if user has edit.all permission (can edit anything)
    has_edit_all = has_perm(current_user, "deals.edit.all")
    has_edit_own = has_perm(current_user, "deals.edit.own")

    if not has_edit_all and not has_edit_own:
        raise HTTPException(status_code=403, detail="Insufficient permissions")

    # If only has edit.own, verify actual ownership
    if has_edit_own and not has_edit_all:
        existing = await repo.get_deal(deal_id)
        if not verify_ownership(existing.model_dump() if existing else None, current_user, "deal"):
            raise HTTPException(status_code=403, detail="You can only edit deals assigned to you")

    update_data = {k: v for k, v in data.model_dump().items() if v is not None}

    # Field-level permission checks for deal lifecycle actions
    if "stage" in update_data:
        if not has_perm(current_user, "deals.stage.change") and not has_perm(current_user, "deals.edit.all"):
            raise HTTPException(status_code=403, detail="Insufficient permissions to change deal stage")
        # Check for close specifically
        if update_data.get("stage") in ("Closed Won", "Closed Lost"):
            if not has_perm(current_user, "deals.close") and not has_perm(current_user, "deals.edit.all"):
                raise HTTPException(status_code=403, detail="Insufficient permissions to close deals")
    if "deal_owner_id" in update_data or "assigned_sales_rep_id" in update_data:
        if not has_perm(current_user, "deals.assign") and not has_perm(current_user, "deals.edit.all"):
            raise HTTPException(status_code=403, detail="Insufficient permissions to assign deals")

    deal = await repo.update_deal(deal_id, update_data) if update_data else await repo.get_deal(deal_id)

    # Write-back to Zoho if this deal is linked
    if deal and deal.zoho_deal_id:
        try:
            from services.zoho_service import ZohoService
            zoho = ZohoService()
            zoho_updates = {}
            if "name" in update_data:
                zoho_updates["deal_name"] = update_data["name"]
            for f in ["stage", "amount", "close_date"]:
                if f in update_data:
                    zoho_updates[f] = update_data[f]
            if zoho_updates:
                # ZohoService still takes the Mongo handle for its own (unmigrated) Zoho state.
                await zoho.update_deal_in_zoho(get_db(), deal.zoho_deal_id, zoho_updates)
        except Exception as e:
            logger.warning(f"Zoho write-back failed for deal {deal_id}: {e}")

    await emit_event("deals", "updated", record=deal.model_dump() if deal else None, user_id=current_user.user_id, user_email=current_user.email)
    return api_doc(deal) if deal else None


@router.delete("/deals/{deal_id}")
async def delete_deal(deal_id: str, current_user=Depends(get_current_user),
    pg: AsyncSession = Depends(get_session)):
    if not has_perm(current_user, "deals.delete"):
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    # Cascade (D14): commissions + deal in Postgres, committed; then the invoices
    # Mongo cascade through its write shim.
    await CommissionsRepository(pg).delete_for_deals([deal_id])
    await DealsRepository(pg).delete_deal(deal_id)
    await pg.commit()
    await invoices_legacy_write_delete_for_deal(deal_id)
    await log_action("deal_delete", current_user.user_id, current_user.email, "deal", deal_id)
    await emit_event("deals", "deleted", record={"deal_id": deal_id}, user_id=current_user.user_id, user_email=current_user.email)
    return {"message": "Deal and related data deleted"}
