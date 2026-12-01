"""Phase 3a legacy shims: the only Mongo access left in 3a in-domain code.

CLAUDE.md §2 rule 3: reads of unmigrated data go through ``*_legacy_read``, and
writes into unmigrated collections go through ``*_legacy_write`` (D14). Each shim
is narrow, names the phase that deletes it, and is listed in the CLAUDE.md shim
table. Repositories never touch Mongo (CONVENTIONS), so the shims live here.

Cascade write shims (D14) run AFTER the Postgres parent delete has committed.
A Mongo failure is logged with the parent id and re-raised as nothing: the parent
is already gone, and the caller's response must not claim a rollback that did
not happen. That matches today's behaviour, since Mongo had no transaction either.
"""
from __future__ import annotations

import logging
from typing import Optional

from database import get_db

logger = logging.getLogger(__name__)


async def _cascade(label: str, coll: str, filt: dict) -> Optional[int]:
    try:
        res = await getattr(get_db(), coll).delete_many(filt)
        return res.deleted_count
    except Exception:  # noqa: BLE001 - logged, not swallowed silently (D14)
        logger.exception("legacy cascade failed: %s %s filter=%s", label, coll, filt)
        return None


# ---- writes (D14) ------------------------------------------------------------

async def contracts_legacy_write_delete_for_account(account_id: str) -> Optional[int]:
    # contracts_legacy_write (Mongo; deleted in Phase 4a, when contracts migrate). Phase 3 D14.
    return await _cascade("delete_account", "contracts", {"account_id": account_id})


async def contracts_legacy_write_insert(doc: dict) -> None:
    # contracts_legacy_write (Mongo; deleted in Phase 4a, when contracts migrate). Phase 3 D14.
    # convert_opportunity_to_deal: runs after the deal/opportunity PG writes commit.
    await get_db().contracts.insert_one(doc)
    doc.pop("_id", None)


async def invoices_legacy_write_delete_for_account(account_id: str) -> Optional[int]:
    # invoices_legacy_write (Mongo; deleted in Phase 4b, when invoices migrate). Phase 3 D14.
    return await _cascade("delete_account", "invoices", {"account_id": account_id})


async def invoices_legacy_write_delete_for_deal(deal_id: str) -> Optional[int]:
    # invoices_legacy_write (Mongo; deleted in Phase 4b, when invoices migrate). Phase 3 D14.
    return await _cascade("delete_deal", "invoices", {"deal_id": deal_id})


async def field_jobs_legacy_write_delete_for_account(account_id: str) -> Optional[int]:
    # field_jobs_legacy_write (Mongo; deleted in Phase 5, when field_jobs migrate). Phase 3 D14.
    return await _cascade("delete_account", "field_jobs", {"account_id": account_id})


# ---- reads -------------------------------------------------------------------

async def opportunity_sows_legacy_read(opportunity_id: str) -> list[dict]:
    # opportunity_sows_legacy_read (Mongo; deleted in Phase 3b, when opportunity_sows migrate). Phase 3 D15.
    # routes/opportunities.py convert_opportunity_to_deal: every SOW of the opportunity (cap 100).
    return await get_db().opportunity_sows.find(
        {"opportunity_id": opportunity_id}, {"_id": 0}).to_list(100)


async def opportunity_resource_assignments_legacy_read(opportunity_id: str, assignment_ids: list) -> list[dict]:
    # opportunity_resource_assignments_legacy_read (Mongo; deleted in Phase 6). Phase 3 D6.
    # routes/opportunities.py convert_opportunity_to_deal: the SOW's selected assignments (cap 100).
    return await get_db().opportunity_resource_assignments.find(
        {"opportunity_id": opportunity_id, "assignment_id": {"$in": list(assignment_ids)}},
        {"_id": 0}).to_list(100)


async def hardware_material_requests_legacy_read_count(filt: dict) -> int:
    # hardware_material_requests_legacy_read (Mongo; deleted in Phase 6). Phase 3 D6.
    return await get_db().hardware_material_requests.count_documents(filt)
