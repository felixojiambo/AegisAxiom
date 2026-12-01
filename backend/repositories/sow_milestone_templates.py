"""SOW milestone templates repository (Phase 3a; D19: stays in 3a).

Returns ``models.py:SOWMilestoneTemplate``. ``milestones`` are child rows
(``sow_milestone_template_milestones``, ordered by ``ord``; bullets JSONB, §A3),
loaded eagerly (``selectin``) and validated into the nested model. A write that
carries ``milestones`` replaces the whole list in the same flush, because the
Mongo ``$set`` replaced the array whole.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import delete, select, update

from db.models.catalog import SowMilestoneTemplateMilestoneRow, SowMilestoneTemplateRow
from models import SOWMilestoneTemplate
from repositories._rows import apply_patch, fields_for, to_model
from repositories.base import BaseRepository


def _milestone_rows(milestones) -> list[SowMilestoneTemplateMilestoneRow]:
    out = []
    for i, m in enumerate(milestones or []):
        m = m.model_dump() if hasattr(m, "model_dump") else dict(m)
        bullets = [b.model_dump() if hasattr(b, "model_dump") else dict(b) for b in m.get("bullets", [])]
        out.append(SowMilestoneTemplateMilestoneRow(ord=i, milestone_name=m["milestone_name"], bullets=bullets))
    return out


class SowMilestoneTemplatesRepository(BaseRepository):

    async def get_template(self, template_id: str) -> Optional[SOWMilestoneTemplate]:
        return to_model(SOWMilestoneTemplate, await self.session.get(SowMilestoneTemplateRow, template_id))

    async def get_template_by_name(self, template_name: str, *,
                                   exclude_template_id: Optional[str] = None) -> Optional[SOWMilestoneTemplate]:
        where = [SowMilestoneTemplateRow.template_name == template_name]
        if exclude_template_id:
            where.append(SowMilestoneTemplateRow.template_id != exclude_template_id)
        row = (await self.session.execute(select(SowMilestoneTemplateRow).where(*where).limit(1))).scalar_one_or_none()
        return to_model(SOWMilestoneTemplate, row)

    async def list_templates(self, *, line_of_business: Optional[str] = None,
                             is_active: Optional[bool] = None, limit: int = 500) -> list[SOWMilestoneTemplate]:
        """Sorted by line_of_business, template_name; ``is_active`` None = no filter; cap 500."""
        where = []
        if line_of_business:
            where.append(SowMilestoneTemplateRow.line_of_business == line_of_business)
        if is_active is not None:
            where.append(SowMilestoneTemplateRow.is_active.is_(is_active))
        rows = (await self.session.execute(select(SowMilestoneTemplateRow).where(*where).order_by(
            SowMilestoneTemplateRow.line_of_business, SowMilestoneTemplateRow.template_name)
            .limit(limit))).scalars().all()
        return [to_model(SOWMilestoneTemplate, r) for r in rows]

    async def create_template(self, doc: dict) -> SOWMilestoneTemplate:
        d = dict(doc)
        milestones = d.pop("milestones", [])
        row = SowMilestoneTemplateRow(**fields_for(SowMilestoneTemplateRow, d))
        row.milestones = _milestone_rows(milestones)
        self.session.add(row)
        await self.session.flush()
        await self.session.refresh(row)
        return to_model(SOWMilestoneTemplate, row)

    async def update_template(self, template_id: str, updates: dict) -> Optional[SOWMilestoneTemplate]:
        row = await self.session.get(SowMilestoneTemplateRow, template_id)
        if row is None:
            return None
        u = dict(updates)
        if "milestones" in u:
            # Replace the list whole. The unit of work would INSERT the new children
            # before DELETEing orphans and trip uq_(template_id, ord), so delete
            # explicitly first, reload the (now empty) collection, then attach.
            await self.session.execute(delete(SowMilestoneTemplateMilestoneRow).where(
                SowMilestoneTemplateMilestoneRow.template_id == template_id))
            await self.session.refresh(row, ["milestones"])
            row.milestones = _milestone_rows(u.pop("milestones"))
        apply_patch(row, u, immutable=("template_id",))
        await self.session.flush()
        await self.session.refresh(row)
        return to_model(SOWMilestoneTemplate, row)

    async def set_active(self, template_id: str, is_active: bool, *, at: datetime) -> bool:
        res = await self.session.execute(update(SowMilestoneTemplateRow).where(
            SowMilestoneTemplateRow.template_id == template_id).values(is_active=is_active, updated_at=at))
        return res.rowcount > 0
