"""AI query port for the Phase 3a repositories (D28, D33(4)); private to ``repositories/``.

The Mongo era built AI queries as raw filter dicts (``services/ai/query_interpreter.py``
``build_deal/opportunity/commission_filters``) and ran LLM-chosen ``$match``+``$group``
pipelines through ``services/ai/data_fetcher.run_aggregations``. For Postgres tables the
caller passes an ``AiQuery`` (data, no SQL) plus a ``RowScope``. The owning repository
turns it into a WHERE clause on its own table.

Semantics carried over from the Mongo builders:
  * name terms: case-insensitive literal substring (``$regex re.escape(t), $options i``)
    -> ``ILIKE '%t%'``, OR'd across every (term, field) pair;
  * date range: ``$gte start`` / ``$lt end`` on one field. TEXT date columns
    (``close_date``) compare as text, as Mongo compared strings. TIMESTAMPTZ columns
    compare against the parsed ISO date;
  * amount range: per field ``>= min AND <= max``, OR'd across fields;
  * ``in_filters``: ``$in`` on a column.

Aggregations: every LLM-chosen ``field`` / ``group_by`` must be a scalar column of the
table (whitelist, D28: "injection-adjacent today"). ``sum``/``avg`` need a numeric
column. Invalid specs are skipped with a warning, as the Mongo builder skipped them.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Optional, Sequence

from sqlalchemy import BigInteger, DateTime, Float, Integer, Numeric, and_, func, or_, select
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

logger = logging.getLogger(__name__)

_VALID_OPS = ("sum", "avg", "count", "min", "max")
_NUMERIC_TYPES = (Float, Integer, BigInteger, Numeric)
MAX_GROUPS = 500


@dataclass(frozen=True)
class AiQuery:
    name_terms: tuple[str, ...] = ()
    name_fields: tuple[str, ...] = ()
    date_field: Optional[str] = None
    date_start: Optional[str] = None
    date_end: Optional[str] = None
    amount_fields: tuple[str, ...] = ()
    amount_min: Optional[float] = None
    amount_max: Optional[float] = None
    in_filters: tuple[tuple[str, tuple[Any, ...]], ...] = field(default_factory=tuple)


def _ilike_term(term: str) -> str:
    return "%" + term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _columns(row_cls) -> dict:
    return {c.key: c for c in sa_inspect(row_cls).columns}


def _column(row_cls, name: str) -> ColumnElement:
    cols = _columns(row_cls)
    if name not in cols:
        # The query interpreter names these fields statically; a miss is a code bug.
        raise ValueError(f"{row_cls.__tablename__}: AI query names unknown column {name!r}")
    return getattr(row_cls, name)


def _date_value(column: ColumnElement, value: str) -> Any:
    if isinstance(column.type, DateTime):
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    return str(value)


def ai_where(row_cls, q: AiQuery) -> list[ColumnElement]:
    """The AiQuery as WHERE conjuncts on ``row_cls`` (scope not included)."""
    where: list[ColumnElement] = []
    terms = [t for t in q.name_terms if isinstance(t, str) and t]
    if terms and q.name_fields:
        where.append(or_(*[_column(row_cls, f).ilike(_ilike_term(t), escape="\\")
                           for t in terms for f in q.name_fields]))
    if q.date_field and (q.date_start or q.date_end):
        col = _column(row_cls, q.date_field)
        if q.date_start:
            where.append(col >= _date_value(col, q.date_start))
        if q.date_end:
            where.append(col < _date_value(col, q.date_end))
    if q.amount_fields and (q.amount_min is not None or q.amount_max is not None):
        ors = []
        for f in q.amount_fields:
            col = _column(row_cls, f)
            conds = []
            if q.amount_min is not None:
                conds.append(col >= q.amount_min)
            if q.amount_max is not None:
                conds.append(col <= q.amount_max)
            ors.append(and_(*conds))
        where.append(or_(*ors))
    for name, values in q.in_filters:
        where.append(_column(row_cls, name).in_(list(values)))
    return where


async def ai_search(session: AsyncSession, row_cls, where: Sequence[ColumnElement], *,
                    sort_field: Optional[str], descending: bool, limit: int,
                    default_sort: str = "created_at") -> list:
    cols = _columns(row_cls)
    key = sort_field if sort_field in cols and not isinstance(cols[sort_field].type, JSONB) else default_sort
    col = getattr(row_cls, key)
    # Mongo order: nulls sort lowest (first ascending, last descending).
    order = col.desc().nulls_last() if descending else col.asc().nulls_first()
    return list((await session.execute(
        select(row_cls).where(*where).order_by(order).limit(max(int(limit), 0)))).scalars().all())


async def ai_count(session: AsyncSession, row_cls, where: Sequence[ColumnElement]) -> int:
    return (await session.execute(select(func.count()).select_from(row_cls).where(*where))).scalar_one()


async def ai_aggregate(session: AsyncSession, row_cls, where: Sequence[ColumnElement],
                       specs: Sequence[tuple[str, Optional[str], Optional[str]]]) -> list[dict]:
    """Run normalized ``(op, field, group_by)`` specs. Returns, per valid spec,
    ``{"op", "field", "group_by", "results": [{"group", "value"}], "truncated"}``."""
    cols = _columns(row_cls)
    out: list[dict] = []
    for op, fld, group_by in specs:
        if op not in _VALID_OPS:
            continue
        bad = [n for n in (fld, group_by) if n and (n not in cols or isinstance(cols[n].type, JSONB))]
        if bad:
            logger.warning(f"AI aggregation on {row_cls.__tablename__}: rejected non-column field(s) {bad}")
            continue
        if op != "count" and not fld:
            continue
        if op in ("sum", "avg") and not isinstance(cols[fld].type, _NUMERIC_TYPES):
            logger.warning(f"AI aggregation on {row_cls.__tablename__}: {op} needs a numeric column, got {fld!r}")
            continue
        if op == "count":
            value = func.count()
        elif op == "sum":
            value = func.coalesce(func.sum(getattr(row_cls, fld)), 0)
        else:
            value = getattr(func, op)(getattr(row_cls, fld))
        if group_by:
            gcol = getattr(row_cls, group_by)
            stmt = (select(gcol, value.label("value")).select_from(row_cls).where(*where).group_by(gcol)
                    .order_by(value.desc().nulls_last()).limit(MAX_GROUPS + 1))
            rows = [(g, v) for g, v in (await session.execute(stmt)).all()]
        else:
            # Mongo's {$group: {_id: null}} emits no row for an empty match; SQL's
            # ungrouped aggregate always emits one, so drop it when nothing matched.
            v, n = (await session.execute(
                select(value.label("value"), func.count().label("n")).select_from(row_cls).where(*where))).one()
            rows = [(None, v)] if n else []
        results = []
        for g, v in rows[:MAX_GROUPS]:
            if isinstance(v, Decimal):   # avg() over NUMERIC money (D36)
                v = float(v)
            if isinstance(v, float):
                v = round(v, 2)
            results.append({"group": g or "Total", "value": v})
        out.append({"op": op, "field": fld or "", "group_by": group_by or "",
                    "results": results, "truncated": len(rows) > MAX_GROUPS})
    return out
