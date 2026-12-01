"""Pins the API timestamp format (Phase 3 D34): ``…+00:00``, as Phase 2b ships it.

Pure unit test (no database).
"""
from datetime import datetime, timedelta, timezone

from pydantic import BaseModel

from services.api_time import api_doc, api_timestamp

PATTERN = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{6})?\+00:00$"


def test_aware_utc_keeps_microseconds_and_offset():
    assert api_timestamp(datetime(2026, 11, 28, 19, 46, 29, 68105, tzinfo=timezone.utc)) == \
        "2026-11-28T19:46:29.068105+00:00"


def test_naive_is_treated_as_utc_not_shifted():
    # Mongo/Motor returned naive UTC (Mongo-era baselines: '2026-10-19T18:48:34.020000').
    assert api_timestamp(datetime(2026, 10, 19, 18, 48, 34, 20000)) == "2026-10-19T18:48:34.020000+00:00"


def test_other_zones_are_converted_to_utc():
    plus_three = timezone(timedelta(hours=3))
    assert api_timestamp(datetime(2026, 1, 1, 3, 0, 0, 1, tzinfo=plus_three)) == "2026-01-01T00:00:00.000001+00:00"


def test_zero_microseconds_matches_isoformat_like_2b():
    assert api_timestamp(datetime(2026, 1, 1, tzinfo=timezone.utc)) == "2026-01-01T00:00:00+00:00"


def test_never_emits_z():
    import re
    for dt in (datetime.now(timezone.utc), datetime.utcnow(), datetime(2026, 5, 5, 5, 5, 5, 5)):
        out = api_timestamp(dt)
        assert not out.endswith("Z")
        assert re.match(PATTERN, out), out


class _Inner(BaseModel):
    at: datetime


class _Outer(BaseModel):
    created_at: datetime
    paid_date: str | None = None
    items: list[_Inner] = []
    blob: dict = {}


def test_api_doc_walks_models_dicts_and_lists():
    t = datetime(2026, 11, 28, 1, 2, 3, 4, tzinfo=timezone.utc)
    doc = api_doc(_Outer(created_at=t, paid_date="2026-11-28", items=[_Inner(at=t)], blob={"x": [t]}))
    s = "2026-11-28T01:02:03.000004+00:00"
    assert doc == {"created_at": s, "paid_date": "2026-11-28", "items": [{"at": s}], "blob": {"x": [s]}}


def test_api_doc_passes_strings_through_unchanged():
    assert api_doc({"created_at": "2026-11-28T00:00:00.000000+00:00"}) == {"created_at": "2026-11-28T00:00:00.000000+00:00"}
