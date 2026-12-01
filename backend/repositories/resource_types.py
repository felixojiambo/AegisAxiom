"""Default resource types repository (Phase 3a; D2: the plan's "resources/resource-types").

``default_resource_types`` had no Mongo-era model, so ``DefaultResourceType`` is a
local DTO (CLAUDE.md §3). Keyed on ``name``: every lookup, update and delete uses
it, and the field_registry id_field is ``name``.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional, Sequence

from pydantic import BaseModel
from sqlalchemy import delete, func, select

from db.models.catalog import DefaultResourceTypeRow
from repositories._rows import apply_patch, fields_for, to_model
from repositories.base import BaseRepository


class DefaultResourceType(BaseModel):
    name: str
    sell_rate: float
    description: Optional[str] = None
    is_active: bool = True
    created_at: datetime
    updated_at: datetime


class ResourceTypesRepository(BaseRepository):

    async def get_resource_type(self, name: str, *, active_only: bool = False) -> Optional[DefaultResourceType]:
        where = [DefaultResourceTypeRow.name == name]
        if active_only:
            where.append(DefaultResourceTypeRow.is_active.is_(True))
        row = (await self.session.execute(select(DefaultResourceTypeRow).where(*where))).scalar_one_or_none()
        return to_model(DefaultResourceType, row)

    async def list_resource_types(self, *, limit: int = 100) -> list[DefaultResourceType]:
        """Sorted by ``sell_rate`` descending, capped at 100 (``default_resource_types.py:29``)."""
        rows = (await self.session.execute(select(DefaultResourceTypeRow)
                .order_by(DefaultResourceTypeRow.sell_rate.desc()).limit(limit))).scalars().all()
        return [to_model(DefaultResourceType, r) for r in rows]

    async def count_resource_types(self) -> int:
        return (await self.session.execute(
            select(func.count()).select_from(DefaultResourceTypeRow))).scalar_one()

    async def create_resource_type(self, doc: dict) -> DefaultResourceType:
        row = DefaultResourceTypeRow(**fields_for(DefaultResourceTypeRow, doc))
        self.session.add(row)
        await self.session.flush()
        await self.session.refresh(row)
        return to_model(DefaultResourceType, row)

    async def create_resource_types(self, docs: Sequence[dict]) -> int:
        self.session.add_all([DefaultResourceTypeRow(**fields_for(DefaultResourceTypeRow, d)) for d in docs])
        await self.session.flush()
        return len(docs)

    async def update_resource_type(self, name: str, updates: dict) -> Optional[DefaultResourceType]:
        row = await self.session.get(DefaultResourceTypeRow, name)
        if row is None:
            return None
        apply_patch(row, updates, immutable=("name",))
        await self.session.flush()
        return to_model(DefaultResourceType, row)

    async def delete_resource_type(self, name: str) -> bool:
        res = await self.session.execute(delete(DefaultResourceTypeRow).where(DefaultResourceTypeRow.name == name))
        return res.rowcount > 0
