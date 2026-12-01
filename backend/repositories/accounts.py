"""Accounts repository (Phase 3a): the one data-access path for ``accounts``.

Returns ``models.py:Account`` (extended with every stored key, D24). Visibility is
an explicit ``RowScope`` (D28). OWN on accounts means ``assigned_sales_rep_id`` /
``assigned_agent_id`` / ``created_by`` = the user, or ``account_id`` = the user's own
account (``auth_helper.get_account_filter``).

Ported Mongo specifics:
  * ``opportunities._SELECTABLE_PARTNER_FILTER`` -> ``selectable_partner_clause``:
    (account_type = 'partner_agency' OR is_partner) AND partnership_status IS DISTINCT
    FROM 'terminated'. Mongo's three-way ``$exists:false`` / ``None`` / ``$ne`` collapses
    to IS DISTINCT FROM, because a NULL column is the absent key.
  * The ``is_active $ne False`` filter (``opportunities.py:906``) has no writer: no
    account ever stores ``is_active``, so it matches every row and ports as no filter.

Deletion (D14): ``delete_account`` removes the row; the ``deals`` FK cascades (D26).
Commission rows are not FK-bound (D26), so the caller deletes them first through
``CommissionsRepository`` in the same transaction. The Mongo cascades (invoices,
contracts, field_jobs) run after commit, through the named write shims.
"""
from __future__ import annotations

from typing import Optional, Sequence

from sqlalchemy import and_, delete, func, or_, select

from db.models.crm import AccountRow
from models import Account
from repositories._rows import apply_patch, fields_for, test_data_clause, to_model
from repositories.base import BaseRepository
from repositories.scopes import RowScope, scope_clause


def selectable_partner_clause():
    return and_(
        or_(AccountRow.account_type == "partner_agency", AccountRow.is_partner.is_(True)),
        AccountRow.partnership_status.is_distinct_from("terminated"),
    )


class AccountsRepository(BaseRepository):

    def _scope(self, scope: Optional[RowScope]):
        return scope_clause(
            scope,
            owner_columns=(AccountRow.assigned_sales_rep_id, AccountRow.assigned_agent_id,
                           AccountRow.created_by),
            account_column=AccountRow.account_id,
        )

    # ── reads ───────────────────────────────────────────────────────────────
    async def get_account(self, account_id: str, *, scope: Optional[RowScope] = None) -> Optional[Account]:
        row = (await self.session.execute(
            select(AccountRow).where(AccountRow.account_id == account_id, self._scope(scope))
        )).scalar_one_or_none()
        return to_model(Account, row)

    async def get_account_by_zoho_id(self, zoho_account_id: str) -> Optional[Account]:
        row = (await self.session.execute(
            select(AccountRow).where(AccountRow.zoho_account_id == zoho_account_id).limit(1)
        )).scalar_one_or_none()
        return to_model(Account, row)

    async def get_account_by_name(self, name: str) -> Optional[Account]:
        row = (await self.session.execute(
            select(AccountRow).where(AccountRow.name == name).limit(1)
        )).scalar_one_or_none()
        return to_model(Account, row)

    async def get_accounts_by_ids(self, account_ids: Sequence[str]) -> list[Account]:
        if not account_ids:
            return []
        rows = (await self.session.execute(
            select(AccountRow).where(AccountRow.account_id.in_(list(account_ids)))
        )).scalars().all()
        return [to_model(Account, r) for r in rows]

    async def list_accounts(
        self, scope: Optional[RowScope], *, source: Optional[str] = None,
        test_only: Optional[bool] = None, skip: int = 0, limit: int = 5000,
    ) -> tuple[list[Account], int]:
        """``GET /accounts``: sorted by name; ``test_only`` None = all (crm.py semantics)."""
        where = [self._scope(scope), test_data_clause(AccountRow.is_test_data, test_only)]
        if source:
            where.append(AccountRow.source == source)
        rows = (await self.session.execute(
            select(AccountRow).where(*where).order_by(AccountRow.name).offset(skip).limit(limit)
        )).scalars().all()
        total = (await self.session.execute(
            select(func.count()).select_from(AccountRow).where(*where)
        )).scalar_one()
        return [to_model(Account, r) for r in rows], total

    async def list_account_ids_for_rep(self, user_id: str) -> list[str]:
        """contacts.view.own: accounts whose ``assigned_sales_rep_id`` is the user."""
        return list((await self.session.execute(
            select(AccountRow.account_id).where(AccountRow.assigned_sales_rep_id == user_id)
        )).scalars().all())

    async def list_accounts_for_dropdown(self, *, limit: int = 1000) -> list[dict]:
        """``account_id, name, is_test_data`` sorted by name, cap 1000 (opportunities
        dropdown). The Mongo ``is_active $ne False`` filter matched every row (no writer)."""
        rows = (await self.session.execute(
            select(AccountRow.account_id, AccountRow.name, AccountRow.is_test_data)
            .order_by(AccountRow.name).limit(limit)
        )).all()
        return [{"account_id": a, "name": n, "is_test_data": t} for a, n, t in rows]

    async def list_account_names(self, account_ids: Sequence[str], *, limit: int = 200) -> list[dict]:
        """``account_id, name`` for the given ids (hierarchy view; Mongo cap 200)."""
        if not account_ids:
            return []
        rows = (await self.session.execute(
            select(AccountRow.account_id, AccountRow.name)
            .where(AccountRow.account_id.in_(list(account_ids))).limit(limit))).all()
        return [{"account_id": a, "name": n} for a, n in rows]

    async def list_accounts_with_type(self, *, limit: int = 2000) -> list[dict]:
        """``account_id, name, account_type`` sorted by name (agent dashboard dropdown, cap 2000)."""
        rows = (await self.session.execute(
            select(AccountRow.account_id, AccountRow.name, AccountRow.account_type)
            .order_by(AccountRow.name).limit(limit))).all()
        return [{"account_id": a, "name": n, "account_type": t} for a, n, t in rows]

    async def list_selectable_partners(self) -> list[Account]:
        rows = (await self.session.execute(
            select(AccountRow).where(selectable_partner_clause()).order_by(AccountRow.name)
        )).scalars().all()
        return [to_model(Account, r) for r in rows]

    async def list_selectable_partners_for_dropdown(self, *, limit: int = 500) -> list[dict]:
        rows = (await self.session.execute(
            select(AccountRow.account_id, AccountRow.name, AccountRow.is_test_data)
            .where(selectable_partner_clause()).order_by(AccountRow.name).limit(limit))).all()
        return [{"account_id": a, "name": n, "is_test_data": t} for a, n, t in rows]

    async def get_selectable_partner(self, account_id: str) -> Optional[Account]:
        row = (await self.session.execute(
            select(AccountRow).where(AccountRow.account_id == account_id, selectable_partner_clause())
        )).scalar_one_or_none()
        return to_model(Account, row)

    async def list_test_accounts(self, limit: int = 50) -> list[Account]:
        rows = (await self.session.execute(
            select(AccountRow).where(AccountRow.is_test_data.is_(True)).limit(limit)
        )).scalars().all()
        return [to_model(Account, r) for r in rows]

    async def list_first_accounts(self, limit: int, *, exclude_ids: Sequence[str] = ()) -> list[Account]:
        """Seeders: the first ``limit`` accounts (exclusion applied before the limit)."""
        q = select(AccountRow)
        if exclude_ids:
            q = q.where(AccountRow.account_id.not_in(list(exclude_ids)))
        rows = (await self.session.execute(q.limit(limit))).scalars().all()
        return [to_model(Account, r) for r in rows]

    async def count_accounts(self, scope: Optional[RowScope] = None) -> int:
        return (await self.session.execute(
            select(func.count()).select_from(AccountRow).where(self._scope(scope))
        )).scalar_one()

    # ── writes ──────────────────────────────────────────────────────────────
    async def create_account(self, doc: dict) -> Account:
        row = AccountRow(**fields_for(AccountRow, doc))
        self.session.add(row)
        await self.session.flush()
        await self.session.refresh(row)
        return to_model(Account, row)

    async def create_accounts(self, docs: Sequence[dict]) -> int:
        self.session.add_all([AccountRow(**fields_for(AccountRow, d)) for d in docs])
        await self.session.flush()
        return len(docs)

    async def update_account(self, account_id: str, updates: dict) -> Optional[Account]:
        row = await self.session.get(AccountRow, account_id)
        if row is None:
            return None
        apply_patch(row, updates, immutable=("account_id",))
        await self.session.flush()
        return to_model(Account, row)

    async def update_account_by_zoho_id(self, zoho_account_id: str, updates: dict) -> Optional[Account]:
        row = (await self.session.execute(
            select(AccountRow).where(AccountRow.zoho_account_id == zoho_account_id).limit(1)
        )).scalar_one_or_none()
        if row is None:
            return None
        apply_patch(row, updates, immutable=("account_id",))
        await self.session.flush()
        return to_model(Account, row)

    async def delete_account(self, account_id: str) -> bool:
        """Deletes the account; its deals cascade (FK, D26)."""
        res = await self.session.execute(delete(AccountRow).where(AccountRow.account_id == account_id))
        return res.rowcount > 0

    async def delete_accounts_with_id_prefix(self, prefix: str) -> int:
        """``cleanup_seed.py`` legacy demo rows (Mongo: ``account_id $regex ^<prefix>``)."""
        res = await self.session.execute(delete(AccountRow).where(
            AccountRow.account_id.startswith(prefix, autoescape=True)))
        return res.rowcount

    async def delete_test_accounts(self) -> int:
        res = await self.session.execute(delete(AccountRow).where(AccountRow.is_test_data.is_(True)))
        return res.rowcount
