"""Distributor Management — hardware/material suppliers that products can be sourced from.

Permission check uses has_perm() — the canonical pattern in this repo. routes/products.py
uses an inline `"*" in permissions` check instead, but that is the outlier; every other
module (contract_templates, contractor_businesses, sales_ops_procurement, etc.) uses
has_perm(). Don't "fix" this to match products.py.
"""
from fastapi import APIRouter, HTTPException, Depends
from datetime import datetime, timezone
from typing import Optional
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from db.session import get_session
from repositories.distributors import DistributorsRepository, DuplicateDistributorName
from repositories.products import ProductsRepository
from services.api_time import api_doc
from services.crm_legacy_shims import hardware_material_requests_legacy_read_count
from auth_helper import get_current_user, has_perm
from models import Distributor, DistributorCreate, DistributorUpdate
from services.field_registry import register_fields, register_module_events, register_module_config
from services.event_bus import emit_event

router = APIRouter()

register_module_config("distributors", "distributors", "distributor_id", "Products & Services")
register_module_events("distributors", "distributor", ["created", "updated", "deleted"])
register_fields("distributors", "distributor", [
    {"name": "name",          "type": "string",  "label": "Name",          "description": "Distributor company name"},
    {"name": "contact_name",  "type": "string",  "label": "Contact Name",  "description": "Primary contact at the distributor"},
    {"name": "contact_email", "type": "string",  "label": "Contact Email", "description": "Primary contact email"},
    {"name": "contact_phone", "type": "string",  "label": "Contact Phone", "description": "Primary contact phone"},
    {"name": "website",       "type": "string",  "label": "Website",       "description": "Distributor website URL"},
    {"name": "notes",         "type": "string",  "label": "Notes",         "description": "Internal notes about the distributor relationship"},
    {"name": "status",        "type": "string",  "label": "Status",        "description": "Lifecycle status (active, inactive)"},
])


VALID_STATUSES = ("active", "inactive")


@router.get("/distributors")
async def list_distributors(
    status: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
    current_user=Depends(get_current_user),
    pg: AsyncSession = Depends(get_session),
):
    """List distributors. Defaults to active only unless status=all or a specific status is passed."""
    if not has_perm(current_user, "distributors.view"):
        raise HTTPException(status_code=403, detail="Insufficient permissions")

    if limit < 1 or limit > 200:
        raise HTTPException(status_code=400, detail="limit must be between 1 and 200")
    if offset < 0:
        raise HTTPException(status_code=400, detail="offset must be >= 0")

    if status is None:
        filt_status = "active"
    elif status == "all":
        filt_status = None
    elif status in VALID_STATUSES:
        filt_status = status
    else:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid status. Must be 'all' or one of: {', '.join(VALID_STATUSES)}",
        )

    distributors, total = await DistributorsRepository(pg).list_distributors(
        status=filt_status, offset=offset, limit=limit)
    return {"items": [api_doc(d) for d in distributors], "total": total, "limit": limit, "offset": offset}


@router.get("/distributors/{distributor_id}")
async def get_distributor(
    distributor_id: str,
    current_user=Depends(get_current_user),
    pg: AsyncSession = Depends(get_session),
):
    if not has_perm(current_user, "distributors.view"):
        raise HTTPException(status_code=403, detail="Insufficient permissions")

    # Admins need to see inactive distributors (to reactivate them), so don't
    # filter on status here. The Mongo `deleted_at: None` clause matched every
    # row (no writer sets deleted_at) and ports as no filter (D33).
    distributor = await DistributorsRepository(pg).get_distributor(distributor_id)
    if not distributor:
        raise HTTPException(status_code=404, detail="Distributor not found")

    return api_doc(distributor)


@router.get("/distributors/{distributor_id}/stats")
async def get_distributor_stats(
    distributor_id: str,
    current_user=Depends(get_current_user),
    pg: AsyncSession = Depends(get_session),
):
    """Return counts that the Procurement tab cards display.

    open_request_count is zero-filled here and populated by T39 once the
    hardware_material_requests collection exists. See docs/procurement-handoff-plan.md
    section 13 — T38 ships option (a): always-zero, extended in T39.
    """
    if not has_perm(current_user, "distributors.view"):
        raise HTTPException(status_code=403, detail="Insufficient permissions")

    if not await DistributorsRepository(pg).get_distributor(distributor_id):
        raise HTTPException(status_code=404, detail="Distributor not found")

    linked_product_count = await ProductsRepository(pg).count_active_for_distributor(distributor_id)

    # hardware_material_requests_legacy_read (Mongo; deleted in Phase 6)
    open_request_count = await hardware_material_requests_legacy_read_count({
        "distributor_id": distributor_id,
        "status": {"$in": ["open", "sourcing"]},
        "deleted_at": None,
    })

    return {
        "distributor_id": distributor_id,
        "linked_product_count": linked_product_count,
        "open_request_count": open_request_count,
    }


@router.post("/distributors")
async def create_distributor(
    data: DistributorCreate,
    current_user=Depends(get_current_user),
    pg: AsyncSession = Depends(get_session),
):
    if not has_perm(current_user, "distributors.create"):
        raise HTTPException(status_code=403, detail="Insufficient permissions")

    if data.status not in VALID_STATUSES:
        raise HTTPException(status_code=400, detail=f"Invalid status. Must be one of: {', '.join(VALID_STATUSES)}")

    distributor_id = f"dist_{uuid.uuid4().hex[:12]}"
    now = datetime.now(timezone.utc)

    distributor = {
        "distributor_id": distributor_id,
        "name": data.name,
        "contact_name": data.contact_name,
        # EmailStr is a str subclass; AnyUrl is not — coerce to str for BSON.
        "contact_email": data.contact_email,
        "contact_phone": data.contact_phone,
        "website": str(data.website) if data.website else None,
        "notes": data.notes,
        "status": data.status,
        "created_at": now,
        "updated_at": now,
    }

    try:
        created = await DistributorsRepository(pg).create_distributor(distributor)
    except DuplicateDistributorName:
        raise HTTPException(status_code=409, detail="Distributor with this name already exists")
    distributor = api_doc(created)

    await emit_event(
        "distributors", "created",
        record=created.model_dump(),
        user_id=current_user.user_id,
        user_email=current_user.email,
    )

    return {"message": "Distributor created successfully", "distributor": distributor}


@router.put("/distributors/{distributor_id}")
async def update_distributor(
    distributor_id: str,
    data: DistributorUpdate,
    current_user=Depends(get_current_user),
    pg: AsyncSession = Depends(get_session),
):
    if not has_perm(current_user, "distributors.edit"):
        raise HTTPException(status_code=403, detail="Insufficient permissions")

    repo = DistributorsRepository(pg)

    existing = await repo.get_distributor(distributor_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Distributor not found")
    distributor = existing.model_dump()

    if data.status is not None and data.status not in VALID_STATUSES:
        raise HTTPException(status_code=400, detail=f"Invalid status. Must be one of: {', '.join(VALID_STATUSES)}")

    update_data = {"updated_at": datetime.now(timezone.utc)}
    for field, value in data.model_dump(exclude_unset=True).items():
        # AnyUrl (website) serializes to a Url object under default mode —
        # coerce to str so BSON can encode it.
        if field == "website" and value is not None:
            value = str(value)
        update_data[field] = value

    try:
        updated_m = await repo.update_distributor(distributor_id, update_data)
    except DuplicateDistributorName:
        raise HTTPException(status_code=409, detail="Distributor with this name already exists")

    updated = api_doc(updated_m) if updated_m else None

    await emit_event(
        "distributors", "updated",
        record=updated_m.model_dump() if updated_m else None, old_record=distributor,
        user_id=current_user.user_id,
        user_email=current_user.email,
    )

    return {"message": "Distributor updated successfully", "distributor": updated}


@router.delete("/distributors/{distributor_id}")
async def delete_distributor(
    distributor_id: str,
    current_user=Depends(get_current_user),
    pg: AsyncSession = Depends(get_session),
):
    """Soft delete by flipping status to inactive. Matches the Products module's
    is_active soft-delete pattern rather than the opportunities deleted_at pattern —
    Distributor has no lifecycle beyond active/inactive."""
    if not has_perm(current_user, "distributors.delete"):
        raise HTTPException(status_code=403, detail="Insufficient permissions")

    repo = DistributorsRepository(pg)

    existing = await repo.get_distributor(distributor_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Distributor not found")
    distributor = existing.model_dump()

    await repo.set_status(distributor_id, "inactive", at=datetime.now(timezone.utc))

    updated_m = await repo.get_distributor(distributor_id)
    updated = updated_m.model_dump() if updated_m else None

    await emit_event(
        "distributors", "deleted",
        record=updated, old_record=distributor,
        user_id=current_user.user_id,
        user_email=current_user.email,
    )

    return {"message": "Distributor deleted successfully"}
