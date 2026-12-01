"""Commissions repository (Phase 3a): ``commissions`` and ``commission_templates``.

``commissions`` holds plans, deal payout lines and referral-MRR lines (D25). Every
insert sets ``kind`` with ``derive_commission_kind``; ``kind`` never reaches the
returned ``models.py:Commission`` (it is not a model field). Reads are
undiscriminated, as every Mongo reader was, unless a method says otherwise.
OWN on commissions is ``user_id`` = the user (``auth_helper.get_commission_filter``).

Status transitions (D3, §A6.2): ``financials.py:317,343,379,417`` become ONE
statement each:

    UPDATE commissions SET … WHERE commission_id = :id AND status IN (:expected)
        [AND <scope>] RETURNING *

A losing concurrent writer gets ``None``, exactly as ``find_one_and_update`` returned
no document. ``pay`` copies ``amount_paid = amount_owed`` server-side, as the Mongo
pipeline update (``"$amount_owed"``) did. No read-then-write.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional, Sequence

from pydantic import BaseModel
from sqlalchemy import delete, func, select, update

from db.models.commissions import CommissionRow, CommissionTemplateRow, derive_commission_kind
from models import Commission
from repositories._rows import apply_patch, fields_for, to_model
from repositories.ai_query import AiQuery, ai_aggregate, ai_count, ai_search, ai_where
from repositories.base import BaseRepository
from repositories.scopes import RowScope, scope_clause


class CommissionTemplate(BaseModel):
    """Local DTO: ``commission_templates`` had no stored Mongo-era model (CLAUDE.md §3)."""
    template_id: str
    name: str
    tier1_percentage: float
    tier2_percentage: float
    tier3_percentage: float
    cost_type: str
    cost_default: float
    is_active: bool = True
    tier1_default_user: Optional[str] = None
    tier2_default_user: Optional[str] = None
    tier3_default_user: Optional[str] = None
    created_by: Optional[str] = None
    created_at: datetime
    updated_at: datetime


def _row(doc: dict) -> CommissionRow:
    fields = fields_for(CommissionRow, doc, ignore=("_id", "kind"))
    fields.pop("kind", None)  # derived below, never taken from the document (D25)
    return CommissionRow(kind=derive_commission_kind(doc), **fields)


class CommissionsRepository(BaseRepository):

    def _scope(self, scope: Optional[RowScope]):
        return scope_clause(scope, owner_columns=(CommissionRow.user_id,), account_column=None)

    # ── reads ───────────────────────────────────────────────────────────────
    async def get_commission(self, commission_id: str, *, scope: Optional[RowScope] = None) -> Optional[Commission]:
        row = (await self.session.execute(select(CommissionRow).where(
            CommissionRow.commission_id == commission_id, self._scope(scope)))).scalar_one_or_none()
        return to_model(Commission, row)

    async def get_plan_for_deal(self, deal_id: str) -> Optional[Commission]:
        """``{deal_id, tiers: {$exists: true}}`` (finance_referral_mrr.py:676)."""
        row = (await self.session.execute(select(CommissionRow).where(
            CommissionRow.deal_id == deal_id, CommissionRow.kind == "plan").limit(1))).scalar_one_or_none()
        return to_model(Commission, row)

    async def get_first_for_deal(self, deal_id: str) -> Optional[Commission]:
        row = (await self.session.execute(select(CommissionRow).where(
            CommissionRow.deal_id == deal_id).limit(1))).scalar_one_or_none()
        return to_model(Commission, row)

    async def find_referral_line(self, *, source: str, deal_id: str, account_number: Optional[str],
                                 user_id: Optional[str], period: Optional[str]) -> Optional[Commission]:
        """Idempotency probe for referral-MRR imports (finance_referral_mrr.py)."""
        row = (await self.session.execute(select(CommissionRow).where(
            CommissionRow.source == source, CommissionRow.deal_id == deal_id,
            CommissionRow.account_number.is_not_distinct_from(account_number),
            CommissionRow.user_id.is_not_distinct_from(user_id),
            CommissionRow.period.is_not_distinct_from(period)).limit(1))).scalar_one_or_none()
        return to_model(Commission, row)

    async def list_commissions(self, scope: Optional[RowScope] = None, *, skip: int = 0,
                               limit: Optional[int] = None, newest_first: bool = True) -> list[Commission]:
        q = select(CommissionRow).where(self._scope(scope))
        if newest_first:
            q = q.order_by(CommissionRow.created_at.desc())
        q = q.offset(skip)
        if limit is not None:
            q = q.limit(limit)
        return [to_model(Commission, r) for r in (await self.session.execute(q)).scalars().all()]

    async def list_payment_records(
        self, *, status: Optional[str] = None, user_id: Optional[str] = None,
        commission_type: Optional[str] = None, paid_from: Optional[str] = None,
        paid_to: Optional[str] = None, sort_by: str = "created_at", descending: bool = True,
        skip: int = 0, limit: int = 200,
    ) -> tuple[list[Commission], int]:
        """``GET /finance/commissions`` (finance_commissions.py): every row except plans.

        Mongo filtered ``tiers $exists false``; by D25 a document with ``tiers`` is
        exactly ``kind = 'plan'``. ``paid_date`` is TEXT, compared as strings (as Mongo
        did). ``sort_by`` must name a scalar column; an unknown name sorts nothing, as a
        Mongo sort on an absent field left natural order. Nulls sort as Mongo's did:
        lowest (last when descending, first when ascending).
        """
        where = [CommissionRow.kind != "plan"]
        if status:
            where.append(CommissionRow.status == status)
        if user_id:
            where.append(CommissionRow.user_id == user_id)
        if commission_type:
            where.append(CommissionRow.commission_type == commission_type)
        if paid_from:
            where.append(CommissionRow.paid_date >= paid_from)
        if paid_to:
            where.append(CommissionRow.paid_date <= paid_to)
        q = select(CommissionRow).where(*where)
        col = CommissionRow.__table__.c.get(sort_by)
        if col is not None and sort_by not in ("tiers", "totals"):
            q = q.order_by(col.desc().nulls_last() if descending else col.asc().nulls_first())
        rows = (await self.session.execute(q.offset(skip).limit(limit))).scalars().all()
        total = (await self.session.execute(
            select(func.count()).select_from(CommissionRow).where(*where))).scalar_one()
        return [to_model(Commission, r) for r in rows], total

    async def list_commissions_for_deal(self, deal_id: str) -> list[Commission]:
        rows = (await self.session.execute(select(CommissionRow).where(
            CommissionRow.deal_id == deal_id))).scalars().all()
        return [to_model(Commission, r) for r in rows]

    async def count_commissions(self, scope: Optional[RowScope] = None) -> int:
        return (await self.session.execute(
            select(func.count()).select_from(CommissionRow).where(self._scope(scope)))).scalar_one()

    # ── AI query port (D28, D33(4); repositories/ai_query.py) ───────────────
    def _ai_where(self, scope: Optional[RowScope], query: AiQuery) -> list:
        # The Mongo-era AI query read the collection undiscriminated (plans, payouts and
        # referral MRR lines alike, D25); so does this: no ``kind`` filter.
        return [self._scope(scope), *ai_where(CommissionRow, query)]

    async def search_for_ai(self, scope: Optional[RowScope], query: AiQuery, *, sort_field: Optional[str],
                            descending: bool, limit: int) -> list[Commission]:
        rows = await ai_search(self.session, CommissionRow, self._ai_where(scope, query),
                               sort_field=sort_field, descending=descending, limit=limit)
        return [to_model(Commission, r) for r in rows]

    async def count_for_ai(self, scope: Optional[RowScope], query: AiQuery) -> int:
        return await ai_count(self.session, CommissionRow, self._ai_where(scope, query))

    async def aggregate_for_ai(self, scope: Optional[RowScope], query: AiQuery, specs) -> list[dict]:
        """Was ``data_fetcher.run_aggregations`` on Mongo (census D-6). ``specs`` are
        normalized ``(op, field, group_by)``; names are checked against this table's columns."""
        return await ai_aggregate(self.session, CommissionRow, self._ai_where(scope, query), specs)

    # ── writes ──────────────────────────────────────────────────────────────
    async def create_commission(self, doc: dict) -> Commission:
        row = _row(doc)
        self.session.add(row)
        await self.session.flush()
        await self.session.refresh(row)
        return to_model(Commission, row)

    async def create_commissions(self, docs: Sequence[dict]) -> int:
        self.session.add_all([_row(d) for d in docs])
        await self.session.flush()
        return len(docs)

    async def update_commission(self, commission_id: str, updates: dict, *,
                                scope: Optional[RowScope] = None) -> Optional[Commission]:
        """``PUT /commissions/{id}`` (financials.py:317): one statement, scope-gated."""
        clean = fields_for(CommissionRow, updates, ignore=("_id", "commission_id", "kind"))
        # `ignore` only exempts these keys from the unknown-key check; they are columns,
        # so drop them here: the id and the D25 discriminator are never rewritten.
        for key in ("commission_id", "kind"):
            clean.pop(key, None)
        q = update(CommissionRow).where(CommissionRow.commission_id == commission_id, self._scope(scope))
        if clean:
            q = q.values(**clean)
        else:
            return await self.get_commission(commission_id, scope=scope)
        row = (await self.session.execute(q.returning(CommissionRow))).scalar_one_or_none()
        return to_model(Commission, row)

    async def patch_commission(self, commission_id: str, updates: dict) -> Optional[Commission]:
        row = await self.session.get(CommissionRow, commission_id)
        if row is None:
            return None
        apply_patch(row, updates, immutable=("commission_id", "kind"))
        await self.session.flush()
        return to_model(Commission, row)

    async def _transition(self, commission_id: str, expected: Sequence[str], values: dict) -> Optional[Commission]:
        q = (update(CommissionRow)
             .where(CommissionRow.commission_id == commission_id, CommissionRow.status.in_(list(expected)))
             .values(**values).returning(CommissionRow))
        return to_model(Commission, (await self.session.execute(q)).scalar_one_or_none())

    async def approve(self, commission_id: str, *, by: str, at: datetime) -> Optional[Commission]:
        return await self._transition(commission_id, ("pending",),
                                      {"status": "approved", "approved_by": by, "approved_at": at})

    async def reject(self, commission_id: str, *, by: str, at: datetime, reason: Optional[str]) -> Optional[Commission]:
        return await self._transition(commission_id, ("pending", "approved"),
                                      {"status": "rejected", "rejected_by": by, "rejected_at": at,
                                       "rejection_reason": reason})

    async def pay(self, commission_id: str, *, by: str, paid_date: str) -> Optional[Commission]:
        return await self._transition(commission_id, ("approved",),
                                      {"status": "paid", "amount_paid": CommissionRow.amount_owed,
                                       "paid_date": paid_date, "paid_by": by})

    async def delete_commission(self, commission_id: str) -> bool:
        res = await self.session.execute(delete(CommissionRow).where(CommissionRow.commission_id == commission_id))
        return res.rowcount > 0

    async def delete_commissions(self, commission_ids: Sequence[str]) -> int:
        if not commission_ids:
            return 0
        res = await self.session.execute(delete(CommissionRow).where(
            CommissionRow.commission_id.in_(list(commission_ids))))
        return res.rowcount

    async def delete_for_deals(self, deal_ids: Sequence[str]) -> int:
        if not deal_ids:
            return 0
        res = await self.session.execute(delete(CommissionRow).where(CommissionRow.deal_id.in_(list(deal_ids))))
        return res.rowcount

    async def delete_commissions_with_id_prefix(self, prefix: str) -> int:
        """``cleanup_seed.py`` legacy demo rows (Mongo: ``commission_id $regex ^<prefix>``)."""
        res = await self.session.execute(delete(CommissionRow).where(
            CommissionRow.commission_id.startswith(prefix, autoescape=True)))
        return res.rowcount

    async def delete_test_commissions(self) -> int:
        res = await self.session.execute(delete(CommissionRow).where(CommissionRow.is_test_data.is_(True)))
        return res.rowcount


class CommissionTemplatesRepository(BaseRepository):

    async def get_template(self, template_id: str) -> Optional[CommissionTemplate]:
        return to_model(CommissionTemplate, await self.session.get(CommissionTemplateRow, template_id))

    async def list_active_templates(self) -> list[CommissionTemplate]:
        rows = (await self.session.execute(select(CommissionTemplateRow).where(
            CommissionTemplateRow.is_active.is_(True)).order_by(CommissionTemplateRow.name))).scalars().all()
        return [to_model(CommissionTemplate, r) for r in rows]

    async def create_template(self, doc: dict) -> CommissionTemplate:
        row = CommissionTemplateRow(**fields_for(CommissionTemplateRow, doc))
        self.session.add(row)
        await self.session.flush()
        await self.session.refresh(row)
        return to_model(CommissionTemplate, row)

    async def update_template(self, template_id: str, updates: dict) -> Optional[CommissionTemplate]:
        row = await self.session.get(CommissionTemplateRow, template_id)
        if row is None:
            return None
        apply_patch(row, updates, immutable=("template_id",))
        await self.session.flush()
        return to_model(CommissionTemplate, row)

    async def set_active(self, template_id: str, is_active: bool, *, at: datetime) -> bool:
        res = await self.session.execute(update(CommissionTemplateRow).where(
            CommissionTemplateRow.template_id == template_id).values(is_active=is_active, updated_at=at))
        return res.rowcount > 0
