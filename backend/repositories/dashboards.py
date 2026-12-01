"""Dashboards repository (Phase 3a): the one data-access path for ``dashboards``.

Returns ``models.py:Dashboard``. ``widgets`` is JSONB: ``$push`` / ``$pull`` by
``widget_id`` become one-statement array rebuilds (``_rows``). "One default per
user" (create/update ``update_many`` + write) runs inside the caller's transaction,
so the pair is atomic (§A6.2).
"""
from __future__ import annotations

from typing import Optional

from sqlalchemy import delete, func, select, update

from db.models.dashboards import DashboardRow
from models import Dashboard
from repositories._rows import apply_patch, fields_for, jsonb_append, jsonb_remove_where, to_model
from repositories.base import BaseRepository


def _widgets(ws):
    return [w.model_dump() if hasattr(w, "model_dump") else dict(w) for w in (ws or [])]


class DashboardsRepository(BaseRepository):

    async def get_dashboard(self, dashboard_id: str, *, user_id: Optional[str] = None) -> Optional[Dashboard]:
        where = [DashboardRow.dashboard_id == dashboard_id]
        if user_id is not None:
            where.append(DashboardRow.user_id == user_id)
        row = (await self.session.execute(select(DashboardRow).where(*where))).scalar_one_or_none()
        return to_model(Dashboard, row)

    async def list_dashboards_for_user(self, user_id: str, *, limit: int = 100) -> list[Dashboard]:
        rows = (await self.session.execute(select(DashboardRow).where(DashboardRow.user_id == user_id)
                .order_by(DashboardRow.order).limit(limit))).scalars().all()
        return [to_model(Dashboard, r) for r in rows]

    async def max_order_for_user(self, user_id: str) -> int:
        """-1 when the user has no dashboards (dashboards.py: ``max(..., default=-1)``)."""
        v = (await self.session.execute(select(func.max(DashboardRow.order)).where(
            DashboardRow.user_id == user_id))).scalar_one()
        return -1 if v is None else v

    async def clear_default(self, user_id: str, *, except_dashboard_id: Optional[str] = None) -> int:
        where = [DashboardRow.user_id == user_id]
        if except_dashboard_id:
            where.append(DashboardRow.dashboard_id != except_dashboard_id)
        res = await self.session.execute(update(DashboardRow).where(*where).values(is_default=False))
        return res.rowcount

    async def create_dashboard(self, doc: dict) -> Dashboard:
        d = dict(doc)
        d["widgets"] = _widgets(d.get("widgets"))
        row = DashboardRow(**fields_for(DashboardRow, d))
        self.session.add(row)
        await self.session.flush()
        await self.session.refresh(row)
        return to_model(Dashboard, row)

    async def update_dashboard(self, dashboard_id: str, updates: dict, *,
                               user_id: Optional[str] = None) -> Optional[Dashboard]:
        where = [DashboardRow.dashboard_id == dashboard_id]
        if user_id is not None:
            where.append(DashboardRow.user_id == user_id)
        row = (await self.session.execute(select(DashboardRow).where(*where))).scalar_one_or_none()
        if row is None:
            return None
        u = dict(updates)
        if "widgets" in u:
            u["widgets"] = _widgets(u["widgets"])
        apply_patch(row, u, immutable=("dashboard_id", "user_id"))
        await self.session.flush()
        return to_model(Dashboard, row)

    async def add_widget(self, dashboard_id: str, widget, *, user_id: Optional[str] = None) -> bool:
        extra, params = ("AND user_id = :uid", {"uid": user_id}) if user_id is not None else ("", None)
        return await jsonb_append(self.session, table="dashboards", id_col="dashboard_id",
                                  id_value=dashboard_id, array_col="widgets", item=_widgets([widget])[0],
                                  where_extra=extra, params=params)

    async def remove_widget(self, dashboard_id: str, widget_id: str, *, user_id: Optional[str] = None) -> bool:
        extra, params = ("AND user_id = :uid", {"uid": user_id}) if user_id is not None else ("", None)
        return await jsonb_remove_where(self.session, table="dashboards", id_col="dashboard_id",
                                        id_value=dashboard_id, array_col="widgets", key="widget_id",
                                        key_value=widget_id, where_extra=extra, params=params)

    async def delete_dashboard(self, dashboard_id: str, *, user_id: str) -> bool:
        res = await self.session.execute(delete(DashboardRow).where(
            DashboardRow.dashboard_id == dashboard_id, DashboardRow.user_id == user_id))
        return res.rowcount > 0

    async def delete_test_dashboards(self) -> int:
        res = await self.session.execute(delete(DashboardRow).where(DashboardRow.is_test_data.is_(True)))
        return res.rowcount
