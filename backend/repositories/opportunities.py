"""Opportunities repository (Phase 3a): the one data-access path for
``opportunities`` and ``opportunity_counters``.

Returns ``models.py:Opportunity``. Every user-facing read applies the soft-delete
rule of ``routes/opportunities.py:apply_soft_delete_filter`` (``deleted_at IS
NULL``) unless ``include_deleted`` is set.

Ported Mongo specifics:
  * search ``$regex`` (i) on name / account_name / description -> ``ILIKE`` on the
    trigram-indexed columns (§A4).
  * ``stage`` single value or comma list -> ``=`` / ``IN``.
  * notes / attachments ``$push`` / ``$pull`` by id -> one-statement JSONB rebuilds
    (``_rows.jsonb_append`` / ``jsonb_remove_where``), gated on ``deleted_at IS NULL``
    as the Mongo filter was.
  * soft delete / restore: CAS on ``deleted_at`` (``… WHERE deleted_at IS NULL`` /
    ``IS NOT NULL RETURNING``). The losing concurrent caller gets ``False`` (§A6).
  * hierarchy ``$group`` (``opportunities.py:316,331``) -> ``count_by_owner`` /
    ``count_by_account`` over live rows, NULL groups excluded.
  * tracking numbers (D4): ``allocate_tracking_number`` runs one statement on
    the per-year counter, ``INSERT … ON CONFLICT (year) DO UPDATE SET seq = seq + 1
    RETURNING seq``. The row lock serialises concurrent allocators, so numbers
    never collide, and a new year starts at 1.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional, Sequence, Union

from sqlalchemy import delete, func, or_, select, text, update

from db.models.crm import OpportunityRow
from models import Opportunity
from repositories._rows import (apply_patch, fields_for, jsonb_append, jsonb_remove_where,
                                test_data_clause, to_model)
from repositories.ai_query import AiQuery, ai_aggregate, ai_count, ai_search, ai_where
from repositories.base import BaseRepository
from repositories.contacts import ilike_term
from repositories.scopes import RowScope, scope_clause

_LIVE = OpportunityRow.deleted_at.is_(None)
_LIVE_SQL = "AND deleted_at IS NULL"

_ALLOCATE_SQL = text(
    "INSERT INTO opportunity_counters (year, seq) VALUES (:year, 1) "
    "ON CONFLICT (year) DO UPDATE SET seq = opportunity_counters.seq + 1 "
    "RETURNING seq"
)


def format_tracking_number(year: int, seq: int) -> str:
    return f"OPP-{year}-{seq:06d}"


class OpportunitiesRepository(BaseRepository):

    def _scope(self, scope: Optional[RowScope]):
        # services/ai/rbac.opportunity_filter: owner / sales ops / agent of record.
        return scope_clause(
            scope,
            owner_columns=(OpportunityRow.opportunity_owner_id, OpportunityRow.assigned_sales_ops_id,
                           OpportunityRow.agent_of_record_id),
            account_column=None,
        )

    # ── numbering (D4) ──────────────────────────────────────────────────────
    async def allocate_tracking_number(self, *, year: Optional[int] = None) -> str:
        y = year if year is not None else datetime.now(timezone.utc).year
        seq = (await self.session.execute(_ALLOCATE_SQL, {"year": y})).scalar_one()
        return format_tracking_number(y, seq)

    # ── reads ───────────────────────────────────────────────────────────────
    async def get_opportunity(self, opportunity_id: str, *, include_deleted: bool = False) -> Optional[Opportunity]:
        where = [OpportunityRow.opportunity_id == opportunity_id]
        if not include_deleted:
            where.append(_LIVE)
        row = (await self.session.execute(select(OpportunityRow).where(*where))).scalar_one_or_none()
        return to_model(Opportunity, row)

    async def get_deleted_opportunity(self, opportunity_id: str) -> Optional[Opportunity]:
        row = (await self.session.execute(select(OpportunityRow).where(
            OpportunityRow.opportunity_id == opportunity_id,
            OpportunityRow.deleted_at.is_not(None)))).scalar_one_or_none()
        return to_model(Opportunity, row)

    async def get_opportunities_by_ids(self, ids: Sequence[str], *, include_deleted: bool = False) -> list[Opportunity]:
        if not ids:
            return []
        where = [OpportunityRow.opportunity_id.in_(list(ids))]
        if not include_deleted:
            where.append(_LIVE)
        rows = (await self.session.execute(select(OpportunityRow).where(*where))).scalars().all()
        return [to_model(Opportunity, r) for r in rows]

    def _list_where(self, *, scope, owner_id, account_id, stage, priority, test_only, search):
        where = [_LIVE, self._scope(scope), test_data_clause(OpportunityRow.is_test_data, test_only)]
        if stage:
            if isinstance(stage, (list, tuple)):
                where.append(OpportunityRow.stage.in_(list(stage)))
            elif "," in stage:
                vals = [s.strip() for s in stage.split(",") if s.strip()]
                if vals:
                    where.append(OpportunityRow.stage.in_(vals))
            else:
                where.append(OpportunityRow.stage == stage)
        if owner_id:
            where.append(OpportunityRow.opportunity_owner_id == owner_id)
        if account_id:
            where.append(OpportunityRow.account_id == account_id)
        if priority:
            where.append(OpportunityRow.priority == priority)
        if search:
            t = ilike_term(search)
            where.append(or_(*(c.ilike(t, escape="\\") for c in (
                OpportunityRow.name, OpportunityRow.account_name, OpportunityRow.description))))
        return where

    async def list_opportunities(
        self, *, scope: Optional[RowScope] = None, owner_id: Optional[str] = None,
        account_id: Optional[str] = None, stage: Union[str, Sequence[str], None] = None,
        priority: Optional[str] = None, test_only: Optional[bool] = False,
        search: Optional[str] = None, skip: int = 0, limit: int = 500,
    ) -> tuple[list[Opportunity], int]:
        """``GET /opportunities``: live rows, newest first. ``owner_id`` carries both
        the view.own restriction and the View-As target (routes decide which)."""
        where = self._list_where(scope=scope, owner_id=owner_id, account_id=account_id, stage=stage,
                                 priority=priority, test_only=test_only, search=search)
        rows = (await self.session.execute(select(OpportunityRow).where(*where)
                .order_by(OpportunityRow.created_at.desc()).offset(skip).limit(limit))).scalars().all()
        total = (await self.session.execute(
            select(func.count()).select_from(OpportunityRow).where(*where))).scalar_one()
        return [to_model(Opportunity, r) for r in rows], total

    async def list_deleted_opportunities(self, *, skip: int = 0, limit: int = 500) -> tuple[list[Opportunity], int]:
        """Trash: soft-deleted rows, most recently deleted first, with the total."""
        where = OpportunityRow.deleted_at.is_not(None)
        rows = (await self.session.execute(select(OpportunityRow).where(where)
                .order_by(OpportunityRow.deleted_at.desc()).offset(skip).limit(limit))).scalars().all()
        total = (await self.session.execute(
            select(func.count()).select_from(OpportunityRow).where(where))).scalar_one()
        return [to_model(Opportunity, r) for r in rows], total

    async def list_stage_amounts(self, *, owner_id: Optional[str] = None,
                                 test_only: Optional[bool] = None, limit: int = 5000) -> list[tuple[str, float]]:
        """``stats/by-stage`` input: (stage, amount) of live rows, cap 5000 (the route sums in Python)."""
        where = [_LIVE, test_data_clause(OpportunityRow.is_test_data, test_only)]
        if owner_id:
            where.append(OpportunityRow.opportunity_owner_id == owner_id)
        return [(s, a) for s, a in (await self.session.execute(
            select(OpportunityRow.stage, OpportunityRow.amount).where(*where).limit(limit))).all()]

    async def list_recent_opportunities(self, *, scope: Optional[RowScope] = None, limit: int = 200,
                                        newest_first: bool = True) -> list[Opportunity]:
        order = OpportunityRow.created_at.desc() if newest_first else OpportunityRow.created_at
        rows = (await self.session.execute(select(OpportunityRow).where(_LIVE, self._scope(scope))
                .order_by(order).limit(limit))).scalars().all()
        return [to_model(Opportunity, r) for r in rows]

    async def count_opportunities(self, *, include_deleted: bool = False,
                                  test_only: Optional[bool] = None) -> int:
        where = [test_data_clause(OpportunityRow.is_test_data, test_only)]
        if not include_deleted:
            where.append(_LIVE)
        return (await self.session.execute(
            select(func.count()).select_from(OpportunityRow).where(*where))).scalar_one()

    async def count_for_contact(self, contact_id: str, *, include_deleted: bool = False) -> int:
        """``contacts.delete_contact`` counts soft-deleted rows too (its Mongo count
        had no soft-delete filter): call it with ``include_deleted=True``."""
        where = [OpportunityRow.contact_id == contact_id]
        if not include_deleted:
            where.append(_LIVE)
        return (await self.session.execute(
            select(func.count()).select_from(OpportunityRow).where(*where))).scalar_one()

    async def count_by_owner(self, *, limit: int = 100) -> list[dict]:
        rows = (await self.session.execute(
            select(OpportunityRow.opportunity_owner_id, func.count())
            .where(_LIVE, OpportunityRow.opportunity_owner_id.is_not(None))
            .group_by(OpportunityRow.opportunity_owner_id).limit(limit))).all()
        return [{"_id": o, "count": c} for o, c in rows]

    async def count_by_account(self, *, limit: int = 100) -> list[dict]:
        rows = (await self.session.execute(
            select(OpportunityRow.account_id, func.count())
            .where(_LIVE, OpportunityRow.account_id.is_not(None))
            .group_by(OpportunityRow.account_id).limit(limit))).all()
        return [{"_id": a, "count": c} for a, c in rows]

    async def count_referencing_project(self, project_id: str, tenant_id: str) -> int:
        """``projects_project._refuse_if_referenced`` (census D-5, D33(4)). Opportunities
        carry neither ``project_id`` nor ``tenant_id``: no writer stores them and the table
        has no such column, so no opportunity can reference a project. The Mongo
        ``count_documents`` on those fields always returned 0, and so does this."""
        return 0

    # ── AI query port (D28, D33(4); repositories/ai_query.py) ───────────────
    def _ai_where(self, scope: Optional[RowScope], query: AiQuery) -> list:
        # The Mongo-era AI filter (services/ai/rbac.opportunity_filter + query_interpreter)
        # did not exclude soft-deleted rows; neither does this.
        return [self._scope(scope), *ai_where(OpportunityRow, query)]

    async def search_for_ai(self, scope: Optional[RowScope], query: AiQuery, *, sort_field: Optional[str],
                            descending: bool, limit: int) -> list[Opportunity]:
        rows = await ai_search(self.session, OpportunityRow, self._ai_where(scope, query),
                               sort_field=sort_field, descending=descending, limit=limit)
        return [to_model(Opportunity, r) for r in rows]

    async def count_for_ai(self, scope: Optional[RowScope], query: AiQuery) -> int:
        return await ai_count(self.session, OpportunityRow, self._ai_where(scope, query))

    async def aggregate_for_ai(self, scope: Optional[RowScope], query: AiQuery, specs) -> list[dict]:
        """Was ``data_fetcher.run_aggregations`` on Mongo (census D-6). ``specs`` are
        normalized ``(op, field, group_by)``; names are checked against this table's columns."""
        return await ai_aggregate(self.session, OpportunityRow, self._ai_where(scope, query), specs)

    # ── writes ──────────────────────────────────────────────────────────────
    async def create_opportunity(self, doc: dict) -> Opportunity:
        row = OpportunityRow(**fields_for(OpportunityRow, doc))
        self.session.add(row)
        await self.session.flush()
        await self.session.refresh(row)
        return to_model(Opportunity, row)

    async def create_opportunities(self, docs: Sequence[dict]) -> int:
        self.session.add_all([OpportunityRow(**fields_for(OpportunityRow, d)) for d in docs])
        await self.session.flush()
        return len(docs)

    async def update_opportunity(self, opportunity_id: str, updates: dict) -> Optional[Opportunity]:
        """Patch a LIVE opportunity (Mongo: ``apply_soft_delete_filter`` on the update)."""
        row = (await self.session.execute(select(OpportunityRow).where(
            OpportunityRow.opportunity_id == opportunity_id, _LIVE))).scalar_one_or_none()
        if row is None:
            return None
        apply_patch(row, updates, immutable=("opportunity_id",))
        await self.session.flush()
        return to_model(Opportunity, row)

    async def set_stage(self, opportunity_id: str, stage: str, *,
                        expected_stage: Optional[str] = None, at: Optional[datetime] = None) -> bool:
        """Set ``stage``; with ``expected_stage`` this is a CAS (losing writer -> False)."""
        where = [OpportunityRow.opportunity_id == opportunity_id, _LIVE]
        if expected_stage is not None:
            where.append(OpportunityRow.stage == expected_stage)
        res = await self.session.execute(update(OpportunityRow).where(*where).values(
            stage=stage, updated_at=at or datetime.now(timezone.utc)))
        return res.rowcount > 0

    async def soft_delete(self, opportunity_id: str, *, deleted_by: str, at: datetime) -> bool:
        res = await self.session.execute(update(OpportunityRow).where(
            OpportunityRow.opportunity_id == opportunity_id, _LIVE).values(deleted_at=at, deleted_by=deleted_by))
        return res.rowcount > 0

    async def restore(self, opportunity_id: str) -> bool:
        res = await self.session.execute(update(OpportunityRow).where(
            OpportunityRow.opportunity_id == opportunity_id, OpportunityRow.deleted_at.is_not(None)
        ).values(deleted_at=None, deleted_by=None))
        return res.rowcount > 0

    async def mark_converted(self, opportunity_id: str, *, deal_id: str, at: datetime) -> bool:
        res = await self.session.execute(update(OpportunityRow).where(
            OpportunityRow.opportunity_id == opportunity_id).values(
            converted_to_deal_id=deal_id, converted_at=at, updated_at=at))
        return res.rowcount > 0

    async def add_note(self, opportunity_id: str, note: dict) -> bool:
        return await jsonb_append(self.session, table="opportunities", id_col="opportunity_id",
                                  id_value=opportunity_id, array_col="notes", item=note, where_extra=_LIVE_SQL)

    async def remove_note(self, opportunity_id: str, note_id: str) -> bool:
        return await jsonb_remove_where(self.session, table="opportunities", id_col="opportunity_id",
                                        id_value=opportunity_id, array_col="notes", key="note_id",
                                        key_value=note_id, where_extra=_LIVE_SQL)

    async def add_attachment(self, opportunity_id: str, attachment: dict) -> bool:
        return await jsonb_append(self.session, table="opportunities", id_col="opportunity_id",
                                  id_value=opportunity_id, array_col="attachments", item=attachment,
                                  where_extra=_LIVE_SQL)

    async def remove_attachment(self, opportunity_id: str, attachment_id: str) -> bool:
        return await jsonb_remove_where(self.session, table="opportunities", id_col="opportunity_id",
                                        id_value=opportunity_id, array_col="attachments",
                                        key="attachment_id", key_value=attachment_id, where_extra=_LIVE_SQL)

    async def delete_test_opportunities(self) -> int:
        res = await self.session.execute(delete(OpportunityRow).where(OpportunityRow.is_test_data.is_(True)))
        return res.rowcount
