"""Deals repository (Phase 3a): the one data-access path for ``deals``.

Returns ``models.py:Deal`` (extended, D24). OWN on deals (``auth_helper.get_deal_filter``,
``services/ai/rbac.deal_filter``) = ``deal_owner_id`` / ``assigned_sales_rep_id`` /
``assigned_agent_id`` = the user, or ``account_id`` = the user's own account.

Ported ``$group`` sites (census §3):
  * ``admin.get_stats`` stage counts -> ``count_deals_by_stage``
  * ``opportunities.get_opportunity_hierarchy`` owner counts -> ``count_deals_by_owner``
    (``_id != null`` -> ``deal_owner_id IS NOT NULL``)

``deals.account_id`` cascades from accounts (FK, D26).
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional, Sequence

from sqlalchemy import delete, func, or_, select, update

from db.models.crm import DealRow
from models import Deal
from repositories._rows import apply_patch, fields_for, test_data_clause, to_model
from repositories.ai_query import AiQuery, ai_aggregate, ai_count, ai_search, ai_where
from repositories.base import BaseRepository
from repositories.scopes import RowScope, scope_clause


class DealsRepository(BaseRepository):

    def _scope(self, scope: Optional[RowScope]):
        return scope_clause(
            scope,
            owner_columns=(DealRow.deal_owner_id, DealRow.assigned_sales_rep_id, DealRow.assigned_agent_id),
            account_column=DealRow.account_id,
        )

    # ── reads ───────────────────────────────────────────────────────────────
    async def get_deal(self, deal_id: str, *, scope: Optional[RowScope] = None) -> Optional[Deal]:
        row = (await self.session.execute(
            select(DealRow).where(DealRow.deal_id == deal_id, self._scope(scope)))).scalar_one_or_none()
        return to_model(Deal, row)

    async def get_deal_by_zoho_id(self, zoho_deal_id: str) -> Optional[Deal]:
        row = (await self.session.execute(
            select(DealRow).where(DealRow.zoho_deal_id == zoho_deal_id).limit(1))).scalar_one_or_none()
        return to_model(Deal, row)

    async def get_deal_by_id_or_zoho_id(self, deal_id: str) -> Optional[Deal]:
        """``contracts.import_deal_to_contract``: matches ``deal_id`` or ``zoho_deal_id``."""
        row = (await self.session.execute(
            select(DealRow).where(or_(DealRow.deal_id == deal_id, DealRow.zoho_deal_id == deal_id))
            .limit(1))).scalar_one_or_none()
        return to_model(Deal, row)

    async def get_deals_by_zoho_ids(self, zoho_deal_ids: Sequence[str], *, limit: int = 100) -> list[Deal]:
        if not zoho_deal_ids:
            return []
        rows = (await self.session.execute(
            select(DealRow).where(DealRow.zoho_deal_id.in_(list(zoho_deal_ids))).limit(limit))).scalars().all()
        return [to_model(Deal, r) for r in rows]

    async def list_deals_in_stage(self, stage: str, *, test_only: Optional[bool] = None,
                                  limit: int = 5000) -> list[Deal]:
        """Newest first. ``test_only``: True = test rows, False = non-test, None = all."""
        rows = (await self.session.execute(
            select(DealRow).where(DealRow.stage == stage, test_data_clause(DealRow.is_test_data, test_only))
            .order_by(DealRow.created_at.desc()).limit(limit))).scalars().all()
        return [to_model(Deal, r) for r in rows]

    async def get_deals_by_ids(self, deal_ids: Sequence[str]) -> list[Deal]:
        if not deal_ids:
            return []
        rows = (await self.session.execute(
            select(DealRow).where(DealRow.deal_id.in_(list(deal_ids))))).scalars().all()
        return [to_model(Deal, r) for r in rows]

    async def list_deals(self, scope: Optional[RowScope], *, stage: Optional[str] = None,
                         skip: int = 0, limit: int = 5000) -> tuple[list[Deal], int]:
        """``GET /deals``: newest first."""
        where = [self._scope(scope)]
        if stage:
            where.append(DealRow.stage == stage)
        rows = (await self.session.execute(select(DealRow).where(*where)
                .order_by(DealRow.created_at.desc()).offset(skip).limit(limit))).scalars().all()
        total = (await self.session.execute(
            select(func.count()).select_from(DealRow).where(*where))).scalar_one()
        return [to_model(Deal, r) for r in rows], total

    async def list_deals_for_account(self, account_id: str) -> list[Deal]:
        rows = (await self.session.execute(
            select(DealRow).where(DealRow.account_id == account_id))).scalars().all()
        return [to_model(Deal, r) for r in rows]

    async def list_deal_ids_for_account(self, account_id: str) -> list[str]:
        return list((await self.session.execute(
            select(DealRow.deal_id).where(DealRow.account_id == account_id))).scalars().all())

    async def list_deals_for_agent(self, user_id: str) -> list[Deal]:
        rows = (await self.session.execute(
            select(DealRow).where(DealRow.assigned_agent_id == user_id))).scalars().all()
        return [to_model(Deal, r) for r in rows]

    async def list_deal_ids_for_owner_or_rep(self, user_id: str, *, limit: int = 500) -> list[str]:
        """``time_entries`` visibility: deals the user owns or is the sales rep on (no agent)."""
        return list((await self.session.execute(
            select(DealRow.deal_id).where(or_(DealRow.deal_owner_id == user_id,
                                              DealRow.assigned_sales_rep_id == user_id))
            .limit(limit))).scalars().all())

    async def list_deal_ids_for_agent(self, user_id: str, *, limit: int = 500) -> list[str]:
        return list((await self.session.execute(
            select(DealRow.deal_id).where(DealRow.assigned_agent_id == user_id).limit(limit))).scalars().all())

    async def list_recent_deals(self, limit: int = 5) -> list[Deal]:
        rows = (await self.session.execute(
            select(DealRow).order_by(DealRow.created_at.desc()).limit(limit))).scalars().all()
        return [to_model(Deal, r) for r in rows]

    async def list_all_deals(self, *, newest_first: bool = True, limit: Optional[int] = None) -> list[Deal]:
        q = select(DealRow).order_by(DealRow.created_at.desc() if newest_first else DealRow.created_at)
        if limit:
            q = q.limit(limit)
        return [to_model(Deal, r) for r in (await self.session.execute(q)).scalars().all()]

    async def count_deals(self, scope: Optional[RowScope] = None) -> int:
        return (await self.session.execute(
            select(func.count()).select_from(DealRow).where(self._scope(scope)))).scalar_one()

    async def count_deals_by_stage(self) -> list[dict]:
        rows = (await self.session.execute(
            select(DealRow.stage, func.count()).group_by(DealRow.stage))).all()
        return [{"_id": s, "count": c} for s, c in rows]

    async def count_deals_by_owner(self, *, limit: int = 100) -> list[dict]:
        rows = (await self.session.execute(
            select(DealRow.deal_owner_id, func.count()).where(DealRow.deal_owner_id.is_not(None))
            .group_by(DealRow.deal_owner_id).limit(limit))).all()
        return [{"_id": o, "count": c} for o, c in rows]

    # ── AI query port (D28, D33(4); repositories/ai_query.py) ───────────────
    def _ai_where(self, scope: Optional[RowScope], query: AiQuery) -> list:
        return [self._scope(scope), *ai_where(DealRow, query)]

    async def search_for_ai(self, scope: Optional[RowScope], query: AiQuery, *, sort_field: Optional[str],
                            descending: bool, limit: int) -> list[Deal]:
        rows = await ai_search(self.session, DealRow, self._ai_where(scope, query),
                               sort_field=sort_field, descending=descending, limit=limit)
        return [to_model(Deal, r) for r in rows]

    async def count_for_ai(self, scope: Optional[RowScope], query: AiQuery) -> int:
        return await ai_count(self.session, DealRow, self._ai_where(scope, query))

    async def aggregate_for_ai(self, scope: Optional[RowScope], query: AiQuery, specs) -> list[dict]:
        """Was ``data_fetcher.run_aggregations`` on Mongo (census D-6). ``specs`` are
        normalized ``(op, field, group_by)``; names are checked against this table's columns."""
        return await ai_aggregate(self.session, DealRow, self._ai_where(scope, query), specs)

    # ── writes ──────────────────────────────────────────────────────────────
    async def create_deal(self, doc: dict) -> Deal:
        row = DealRow(**fields_for(DealRow, doc))
        self.session.add(row)
        await self.session.flush()
        await self.session.refresh(row)
        return to_model(Deal, row)

    async def create_deals(self, docs: Sequence[dict]) -> int:
        self.session.add_all([DealRow(**fields_for(DealRow, d)) for d in docs])
        await self.session.flush()
        return len(docs)

    async def update_deal(self, deal_id: str, updates: dict) -> Optional[Deal]:
        row = await self.session.get(DealRow, deal_id)
        if row is None:
            return None
        apply_patch(row, updates, immutable=("deal_id",))
        await self.session.flush()
        return to_model(Deal, row)

    async def update_deal_by_zoho_id(self, zoho_deal_id: str, updates: dict) -> Optional[Deal]:
        row = (await self.session.execute(
            select(DealRow).where(DealRow.zoho_deal_id == zoho_deal_id).limit(1))).scalar_one_or_none()
        if row is None:
            return None
        apply_patch(row, updates, immutable=("deal_id",))
        await self.session.flush()
        return to_model(Deal, row)

    async def link_commission_plan(self, deal_id: str, commission_id: str) -> bool:
        """``commissions.create_commission_plan``: both keys get the plan id (as today)."""
        res = await self.session.execute(update(DealRow).where(DealRow.deal_id == deal_id)
                                         .values(commission_id=commission_id, commission_plan_id=commission_id))
        return res.rowcount > 0

    async def mark_zoho_synced(self, zoho_deal_id: str, at: datetime) -> bool:
        res = await self.session.execute(update(DealRow).where(DealRow.zoho_deal_id == zoho_deal_id)
                                         .values(zoho_synced_at=at))
        return res.rowcount > 0

    async def delete_deal(self, deal_id: str) -> bool:
        res = await self.session.execute(delete(DealRow).where(DealRow.deal_id == deal_id))
        return res.rowcount > 0

    async def delete_deals_with_id_prefix(self, prefix: str) -> int:
        """``cleanup_seed.py`` legacy demo rows (Mongo: ``deal_id $regex ^<prefix>``)."""
        res = await self.session.execute(delete(DealRow).where(DealRow.deal_id.startswith(prefix, autoescape=True)))
        return res.rowcount

    async def delete_test_deals(self) -> int:
        res = await self.session.execute(delete(DealRow).where(DealRow.is_test_data.is_(True)))
        return res.rowcount
