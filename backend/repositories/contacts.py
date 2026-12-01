"""Contacts repository (Phase 3a): the one data-access path for ``contacts``.

Returns ``models.py:Contact`` (extended, D24).

Ported Mongo specifics:
  * search ``$regex`` (i) on first_name / last_name / name / email / title
    (``contacts.py:108-112``) -> ``ILIKE`` served by the trigram GIN indexes (§A4).
    The term is matched literally (the route escaped it with ``re.escape``);
    ``%``/``_`` are escaped here for the same reason.
  * ``get_contacts_by_account`` ``$group`` -> ``count_contacts_by_account``:
    GROUP BY account_id, any account_name of the group, ORDER BY count DESC, LIMIT 50.
    Mongo's ``$first`` without a ``$sort`` is arbitrary, so ``min()`` is shape-equal.
  * "one primary per account" (create/update ``update_many`` + write): both writes
    run in the caller's transaction (flush), so the pair is atomic (§A6.2). There
    is no uniqueness constraint, and there is none today.
  * ``is_active $ne False`` (dropdown) -> ``is_active IS NOT FALSE``.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional, Sequence

from sqlalchemy import delete, func, or_, select, update

from db.models.crm import ContactRow
from models import Contact
from repositories._rows import apply_patch, fields_for, test_data_clause, to_model
from repositories.base import BaseRepository


def ilike_term(term: str) -> str:
    return "%" + term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


class ContactsRepository(BaseRepository):

    # ── reads ───────────────────────────────────────────────────────────────
    async def get_contact(self, contact_id: str) -> Optional[Contact]:
        return to_model(Contact, await self.session.get(ContactRow, contact_id))

    async def get_contact_in_account(self, account_id: str, contact_id: str) -> Optional[Contact]:
        row = (await self.session.execute(select(ContactRow).where(
            ContactRow.account_id == account_id, ContactRow.contact_id == contact_id))).scalar_one_or_none()
        return to_model(Contact, row)

    async def find_contact_by_email(self, account_id: str, email: str,
                                    *, exclude_contact_id: Optional[str] = None) -> Optional[Contact]:
        where = [ContactRow.account_id == account_id, ContactRow.email == email]
        if exclude_contact_id:
            where.append(ContactRow.contact_id != exclude_contact_id)
        row = (await self.session.execute(select(ContactRow).where(*where).limit(1))).scalar_one_or_none()
        return to_model(Contact, row)

    async def get_primary_contact(self, account_id: str) -> Optional[Contact]:
        row = (await self.session.execute(select(ContactRow).where(
            ContactRow.account_id == account_id, ContactRow.is_primary.is_(True)).limit(1))).scalar_one_or_none()
        return to_model(Contact, row)

    async def list_contacts(
        self, *, account_ids: Optional[Sequence[str]] = None, account_id: Optional[str] = None,
        is_active: Optional[bool] = None, test_only: bool = False, search: Optional[str] = None,
        skip: int = 0, limit: int = 1000,
    ) -> tuple[list[Contact], int]:
        """``GET /contacts``. ``account_ids`` = the view.own scope (None = view.all).

        As in Mongo, an explicit ``account_id`` replaces the scope's account filter
        (``base_filter["account_id"] = account_id`` overwrote the ``$in``).
        ``test_only`` False = ``is_test_data IS NOT TRUE``.
        """
        where = [test_data_clause(ContactRow.is_test_data, True if test_only else False)]
        if account_id:
            where.append(ContactRow.account_id == account_id)
        elif account_ids is not None:
            where.append(ContactRow.account_id.in_(list(account_ids)))
        if is_active is not None:
            where.append(ContactRow.is_active.is_(is_active))
        if search:
            t = ilike_term(search)
            where.append(or_(*(c.ilike(t, escape="\\") for c in (
                ContactRow.first_name, ContactRow.last_name, ContactRow.name,
                ContactRow.email, ContactRow.title))))
        rows = (await self.session.execute(
            select(ContactRow).where(*where).order_by(ContactRow.last_name).offset(skip).limit(limit)
        )).scalars().all()
        total = (await self.session.execute(
            select(func.count()).select_from(ContactRow).where(*where))).scalar_one()
        return [to_model(Contact, r) for r in rows], total

    async def list_contacts_for_account(self, account_id: str, limit: int = 1000) -> list[Contact]:
        rows = (await self.session.execute(select(ContactRow).where(
            ContactRow.account_id == account_id).limit(limit))).scalars().all()
        return [to_model(Contact, r) for r in rows]

    async def list_contacts_for_dropdown(self, account_id: Optional[str] = None, *, limit: int = 1000) -> list[dict]:
        """Projection ``contact_id, name, account_id, is_test_data`` (opportunities
        dropdown), active-not-false, sorted by name, cap 1000: the Mongo projection's keys only."""
        where = [ContactRow.is_active.is_not(False)]
        if account_id:
            where.append(ContactRow.account_id == account_id)
        rows = (await self.session.execute(
            select(ContactRow.contact_id, ContactRow.name, ContactRow.account_id, ContactRow.is_test_data)
            .where(*where).order_by(ContactRow.name).limit(limit))).all()
        return [{"contact_id": c, "name": n, "account_id": a, "is_test_data": t} for c, n, a, t in rows]

    async def count_contacts(self) -> int:
        return (await self.session.execute(select(func.count()).select_from(ContactRow))).scalar_one()

    async def count_contacts_by_account(self, limit: int = 50) -> list[dict]:
        cnt = func.count().label("count")
        rows = (await self.session.execute(
            select(ContactRow.account_id, func.min(ContactRow.account_name), cnt)
            .group_by(ContactRow.account_id).order_by(cnt.desc()).limit(limit)
        )).all()
        return [{"account_id": a, "account_name": n, "contact_count": c} for a, n, c in rows]

    async def count_seed_contacts(self) -> int:
        return (await self.session.execute(select(func.count()).select_from(ContactRow).where(
            ContactRow.is_test_data.is_(True), ContactRow.source == "seed"))).scalar_one()

    # ── writes ──────────────────────────────────────────────────────────────
    async def _clear_primary(self, account_id: str, except_id: Optional[str] = None) -> None:
        where = [ContactRow.account_id == account_id, ContactRow.is_primary.is_(True)]
        if except_id:
            where.append(ContactRow.contact_id != except_id)
        await self.session.execute(update(ContactRow).where(*where).values(
            is_primary=False, updated_at=datetime.now(timezone.utc)))

    async def create_contact(self, doc: dict) -> Contact:
        """Insert; when it is primary, other primaries of the account are cleared first."""
        if doc.get("is_primary"):
            await self._clear_primary(doc["account_id"])
        row = ContactRow(**fields_for(ContactRow, doc))
        self.session.add(row)
        await self.session.flush()
        await self.session.refresh(row)
        return to_model(Contact, row)

    async def create_contacts(self, docs: Sequence[dict]) -> int:
        self.session.add_all([ContactRow(**fields_for(ContactRow, d)) for d in docs])
        await self.session.flush()
        return len(docs)

    async def update_contact(self, contact_id: str, updates: dict) -> Optional[Contact]:
        row = await self.session.get(ContactRow, contact_id)
        if row is None:
            return None
        if updates.get("is_primary"):
            await self._clear_primary(updates.get("account_id") or row.account_id, except_id=contact_id)
        apply_patch(row, updates, immutable=("contact_id",))
        await self.session.flush()
        return to_model(Contact, row)

    async def set_linked_user(self, contact_id: str, user_id: Optional[str]) -> bool:
        res = await self.session.execute(update(ContactRow).where(ContactRow.contact_id == contact_id)
                                         .values(linked_user_id=user_id, updated_at=datetime.now(timezone.utc)))
        return res.rowcount > 0

    async def delete_contact(self, contact_id: str) -> bool:
        res = await self.session.execute(delete(ContactRow).where(ContactRow.contact_id == contact_id))
        return res.rowcount > 0

    async def delete_seed_contacts(self) -> int:
        res = await self.session.execute(delete(ContactRow).where(
            ContactRow.is_test_data.is_(True), ContactRow.source == "seed"))
        return res.rowcount

    async def delete_test_contacts(self) -> int:
        res = await self.session.execute(delete(ContactRow).where(ContactRow.is_test_data.is_(True)))
        return res.rowcount
