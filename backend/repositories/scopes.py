"""Explicit row-visibility scopes (Phase 3 D28).

The Mongo era built RBAC visibility as raw filter dicts (``auth_helper.get_deal_filter``,
``get_account_filter``, ``get_commission_filter``; ``services/ai/rbac.py``). Every one
of them has the same four outcomes:

    {}                              -> ALL      (view.all)
    {"_id": {"$exists": False}}     -> NONE     (no permission)
    {"account_id": {"$in": [...]}}  -> ACCOUNTS (contractor: accounts from their contracts)
    {"$or": [{<owner col>: uid}, ..., {"account_id": acct}]} -> OWN

A ``RowScope`` carries that outcome as data. The repository owning the table maps
OWN onto its own owner columns (deals: deal_owner_id / assigned_sales_rep_id /
assigned_agent_id; accounts: assigned_sales_rep_id / assigned_agent_id / created_by;
commissions: user_id; …). Callers never pass a filter dict and never learn about
SQL.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional, Sequence

from sqlalchemy import false, or_, true
from sqlalchemy.sql.elements import ColumnElement


@dataclass(frozen=True)
class RowScope:
    kind: str                                   # "all" | "none" | "accounts" | "own"
    user_id: Optional[str] = None               # OWN
    account_id: Optional[str] = None            # OWN: the user's own account (optional)
    account_ids: tuple[str, ...] = field(default_factory=tuple)  # ACCOUNTS

    @classmethod
    def all(cls) -> "RowScope":
        return cls("all")

    @classmethod
    def none(cls) -> "RowScope":
        return cls("none")

    @classmethod
    def own(cls, user_id: Optional[str], account_id: Optional[str] = None) -> "RowScope":
        return cls("own", user_id=user_id, account_id=account_id)

    @classmethod
    def accounts(cls, account_ids: Sequence[str]) -> "RowScope":
        ids = tuple(sorted({a for a in account_ids if a}))
        # Mongo returned {"_id": {"$exists": False}} for an empty contractor list.
        return cls("accounts", account_ids=ids) if ids else cls("none")

    def __post_init__(self) -> None:
        if self.kind not in ("all", "none", "accounts", "own"):
            raise ValueError(f"unknown RowScope kind {self.kind!r}")


def scope_clause(
    scope: Optional[RowScope],
    *,
    owner_columns: Sequence[ColumnElement],
    account_column: Optional[ColumnElement] = None,
) -> ColumnElement:
    """The WHERE clause for ``scope`` on one table.

    ``owner_columns`` are compared to ``scope.user_id``; ``account_column`` serves both
    the ACCOUNTS scope and OWN's optional own-account branch. ``None`` scope = ALL
    (an internal caller with no RBAC context).
    """
    if scope is None or scope.kind == "all":
        return true()
    if scope.kind == "none":
        return false()
    if scope.kind == "accounts":
        if account_column is None:
            raise ValueError("ACCOUNTS scope on a table with no account column")
        return account_column.in_(scope.account_ids)
    conds = [c == scope.user_id for c in owner_columns] if scope.user_id else []
    if scope.account_id and account_column is not None:
        conds.append(account_column == scope.account_id)
    return or_(*conds) if conds else false()
