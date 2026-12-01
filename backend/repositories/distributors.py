"""Distributors repository (Phase 3a): the one data-access path for ``distributors``.

Returns ``models.py:Distributor``. The Mongo ``deleted_at`` filters
(``distributors.py``) have no writer: no distributor ever stores ``deleted_at``, so
``{"deleted_at": None}`` matches every row and ports as no filter. Deletion is
the status flip the routes already perform (``set_status``).
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from db.models.catalog import DistributorRow
from models import Distributor
from repositories._rows import apply_patch, fields_for, to_model
from repositories.base import BaseRepository


class DuplicateDistributorName(Exception):
    """``uq_distributors_name`` violated (Mongo: DuplicateKeyError on the unique name index)."""


class DistributorsRepository(BaseRepository):

    async def get_distributor(self, distributor_id: str, *, status: Optional[str] = None) -> Optional[Distributor]:
        where = [DistributorRow.distributor_id == distributor_id]
        if status:
            where.append(DistributorRow.status == status)
        row = (await self.session.execute(select(DistributorRow).where(*where))).scalar_one_or_none()
        return to_model(Distributor, row)

    async def get_distributor_names(self, distributor_ids, *, status: Optional[str] = None) -> dict[str, str]:
        """``{distributor_id: name}`` for the given ids (hardware_material_requests list view)."""
        ids = list(distributor_ids)
        if not ids:
            return {}
        where = [DistributorRow.distributor_id.in_(ids)]
        if status:
            where.append(DistributorRow.status == status)
        rows = (await self.session.execute(
            select(DistributorRow.distributor_id, DistributorRow.name).where(*where))).all()
        return {i: n for i, n in rows}

    async def get_distributor_by_name(self, name: str) -> Optional[Distributor]:
        row = (await self.session.execute(select(DistributorRow).where(DistributorRow.name == name))).scalar_one_or_none()
        return to_model(Distributor, row)

    async def list_distributors(self, *, status: Optional[str] = None, offset: int = 0,
                                limit: int = 100) -> tuple[list[Distributor], int]:
        where = [DistributorRow.status == status] if status else []
        rows = (await self.session.execute(select(DistributorRow).where(*where)
                .order_by(DistributorRow.name).offset(offset).limit(limit))).scalars().all()
        total = (await self.session.execute(
            select(func.count()).select_from(DistributorRow).where(*where))).scalar_one()
        return [to_model(Distributor, r) for r in rows], total

    async def create_distributor(self, doc: dict) -> Distributor:
        d = dict(doc)
        if d.get("website") is not None:
            d["website"] = str(d["website"])
        row = DistributorRow(**fields_for(DistributorRow, d))
        try:
            async with self.session.begin_nested():   # savepoint: the request session survives a 409
                self.session.add(row)
                await self.session.flush()
        except IntegrityError as e:
            raise DuplicateDistributorName(d.get("name")) from e
        await self.session.refresh(row)
        return to_model(Distributor, row)

    async def update_distributor(self, distributor_id: str, updates: dict) -> Optional[Distributor]:
        row = await self.session.get(DistributorRow, distributor_id)
        if row is None:
            return None
        u = dict(updates)
        if u.get("website") is not None:
            u["website"] = str(u["website"])
        try:
            async with self.session.begin_nested():
                apply_patch(row, u, immutable=("distributor_id",))
                await self.session.flush()
        except IntegrityError as e:
            await self.session.refresh(row)
            raise DuplicateDistributorName(u.get("name")) from e
        return to_model(Distributor, row)

    async def set_status(self, distributor_id: str, status: str, *, at: datetime) -> bool:
        res = await self.session.execute(update(DistributorRow).where(
            DistributorRow.distributor_id == distributor_id).values(status=status, updated_at=at))
        return res.rowcount > 0
