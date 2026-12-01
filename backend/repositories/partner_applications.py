"""Partner applications repository (Phase 3a; D2: partners = accounts rows + this table).

Returns ``models.py:PartnerApplication``. ``routes/partners.py`` looks applicants up
by lower-cased email; the column stores what the writer gave it, unchanged.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import delete, func, select, update

from db.models.crm import PartnerApplicationRow
from models import PartnerApplication
from repositories._rows import fields_for, to_model
from repositories.base import BaseRepository


class PartnerApplicationsRepository(BaseRepository):

    async def get_application(self, application_id: str) -> Optional[PartnerApplication]:
        return to_model(PartnerApplication, await self.session.get(PartnerApplicationRow, application_id))

    async def get_application_by_email(self, email: str) -> Optional[PartnerApplication]:
        row = (await self.session.execute(select(PartnerApplicationRow).where(
            PartnerApplicationRow.email == email).limit(1))).scalar_one_or_none()
        return to_model(PartnerApplication, row)

    async def list_applications(self, *, limit: int = 200) -> list[PartnerApplication]:
        rows = (await self.session.execute(select(PartnerApplicationRow)
                .order_by(PartnerApplicationRow.applied_at.desc()).limit(limit))).scalars().all()
        return [to_model(PartnerApplication, r) for r in rows]

    async def count_by_status(self, status: str) -> int:
        return (await self.session.execute(select(func.count()).select_from(PartnerApplicationRow).where(
            PartnerApplicationRow.status == status))).scalar_one()

    async def create_application(self, doc: dict) -> PartnerApplication:
        row = PartnerApplicationRow(**fields_for(PartnerApplicationRow, doc))
        self.session.add(row)
        await self.session.flush()
        await self.session.refresh(row)
        return to_model(PartnerApplication, row)

    async def review(self, application_id: str, *, status: str, reviewed_by: str, at: datetime,
                     notes: Optional[str] = None, set_notes: bool = False) -> bool:
        """Approve/reject (admin.py). ``set_notes`` mirrors the call sites that write notes."""
        values = {"status": status, "reviewed_by": reviewed_by, "reviewed_at": at}
        if set_notes:
            values["notes"] = notes
        res = await self.session.execute(update(PartnerApplicationRow).where(
            PartnerApplicationRow.application_id == application_id).values(**values))
        return res.rowcount > 0

    async def delete_application(self, application_id: str) -> bool:
        """``seeds/seed_all.py`` cleanup of its fixed application (the table has no
        ``is_test_data`` column, so seed rows are removed by id, D50)."""
        res = await self.session.execute(delete(PartnerApplicationRow).where(
            PartnerApplicationRow.application_id == application_id))
        return res.rowcount > 0
