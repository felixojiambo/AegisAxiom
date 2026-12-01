"""One serializer for every API timestamp (Phase 3 D34).

The format is what Phase 2b ships today (live 2026-11-28: ``/api/roles``,
``/api/audit``, ``/api/admin/policies``):

    YYYY-MM-DDTHH:MM:SS[.ffffff]+00:00

This is exactly ``datetime.isoformat()`` of a UTC-aware value. Like 2b, it
omits the fraction when microseconds are 0 (``isoformat`` default).

* Naive datetimes are UTC (Mongo/Motor returned naive UTC), so they get the UTC
  offset rather than being shifted.
* Aware datetimes in any zone are converted to UTC first.
* Pydantic's JSON mode would emit ``Z`` instead, so routes never hand a model to
  FastAPI to serialize. They return ``api_doc(model)``, whose timestamps are
  already strings.
* Strings, dates and other values pass through unchanged. Stored ISO strings
  (e.g. ``products.created_at``) are returned exactly as stored.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any


def api_timestamp(value: datetime) -> str:
    """The one API timestamp format: UTC, ``+00:00`` offset, ``isoformat()``."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    else:
        value = value.astimezone(timezone.utc)
    return value.isoformat()


def api_doc(value: Any) -> Any:
    """A JSON-ready copy of ``value`` with every datetime rendered by ``api_timestamp``.

    Accepts a Pydantic model (dumped in python mode), dict, list/tuple, or scalar.
    """
    if hasattr(value, "model_dump") and callable(value.model_dump):
        value = value.model_dump()
    if isinstance(value, datetime):
        return api_timestamp(value)
    if isinstance(value, dict):
        return {k: api_doc(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [api_doc(v) for v in value]
    return value
