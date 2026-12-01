"""Shared helpers for the Phase 3a repositories (private to ``repositories/``).

* ``to_model``: the CONVENTIONS §2 boundary conversion.
* ``fields_for``: keep only the keys that are columns of a row class. Writers pass
  their Mongo-era documents unchanged; a key that is not a column means a writer
  stores something the census missed. That raises instead of silently dropping
  the key (D24: nothing is dropped).
* ``jsonb_append`` / ``jsonb_remove_where``: the Mongo ``$push`` / ``$pull`` on an
  embedded array, as ONE ``UPDATE`` that rebuilds the array server-side. Never
  read-modify-write, so concurrent appends cannot lose each other (§A6).
* ``test_data_clause``: the Mongo ``is_test_data`` filters
  (``True`` -> ``= true``; ``{"$ne": True}`` -> ``IS NOT TRUE``, which also matches NULL,
  as Mongo matched a missing key).
"""
from __future__ import annotations

import json
from typing import Any, Iterable, Optional, Type, TypeVar

from pydantic import BaseModel
from sqlalchemy import inspect as sa_inspect, text, true
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

M = TypeVar("M", bound=BaseModel)


def to_model(model: Type[M], row: Any) -> Optional[M]:
    return model.model_validate(row, from_attributes=True) if row is not None else None


def column_names(row_cls) -> frozenset[str]:
    return frozenset(c.key for c in sa_inspect(row_cls).column_attrs)


def fields_for(row_cls, doc: dict, *, ignore: Iterable[str] = ("_id",)) -> dict:
    cols = column_names(row_cls)
    skip = set(ignore)
    unknown = sorted(k for k in doc if k not in cols and k not in skip)
    if unknown:
        raise ValueError(
            f"{row_cls.__tablename__}: keys {unknown} are not columns "
            "(Phase 3 D24: extend the model + migration rather than drop a stored key)"
        )
    return {k: v for k, v in doc.items() if k in cols}


def apply_patch(row: Any, updates: dict, *, immutable: Iterable[str] = ()) -> None:
    cols = column_names(type(row))
    frozen = set(immutable)
    for key, value in updates.items():
        if key in frozen:
            continue
        if key not in cols:
            raise ValueError(f"{type(row).__tablename__}: cannot patch unknown key {key!r}")
        setattr(row, key, value)


def test_data_clause(column: ColumnElement, test_only: Optional[bool]) -> ColumnElement:
    if test_only is True:
        return column.is_(True)
    if test_only is False:
        return column.is_not(True)
    return true()


async def jsonb_append(
    session: AsyncSession, *, table: str, id_col: str, id_value: str, array_col: str,
    item: Any, touch: Optional[str] = "updated_at", where_extra: str = "", params: Optional[dict] = None,
) -> bool:
    """``$push`` one element onto ``table.array_col``; returns hit/miss."""
    sets = f"{array_col} = COALESCE({array_col}, '[]'::jsonb) || jsonb_build_array(CAST(:item AS jsonb))"
    if touch:
        sets += f", {touch} = now()"
    sql = f"UPDATE {table} SET {sets} WHERE {id_col} = :id {where_extra} RETURNING {id_col}"
    p = {"id": id_value, "item": json.dumps(item, default=str), **(params or {})}
    return (await session.execute(text(sql), p)).first() is not None


async def jsonb_remove_where(
    session: AsyncSession, *, table: str, id_col: str, id_value: str, array_col: str,
    key: str, key_value: str, touch: Optional[str] = "updated_at", where_extra: str = "",
    params: Optional[dict] = None,
) -> bool:
    """``$pull {array_col: {key: key_value}}``; order of the rest preserved; hit/miss."""
    sets = (
        f"{array_col} = COALESCE((SELECT jsonb_agg(e ORDER BY ord) FROM "
        f"jsonb_array_elements({array_col}) WITH ORDINALITY AS t(e, ord) "
        f"WHERE e->>:key IS DISTINCT FROM :kv), '[]'::jsonb)"
    )
    if touch:
        sets += f", {touch} = now()"
    sql = f"UPDATE {table} SET {sets} WHERE {id_col} = :id {where_extra} RETURNING {id_col}"
    p = {"id": id_value, "key": key, "kv": key_value, **(params or {})}
    return (await session.execute(text(sql), p)).first() is not None
