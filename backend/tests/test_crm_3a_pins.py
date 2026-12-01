"""Phase 3a step 5: pins that need no database.

* KD2 / KD3 (D29): the dead automation_engine queries were replaced with explicit
  code returning exactly what they returned. These tests pin those values so a
  later edit cannot silently start "working" against the wrong data.
* D45: AI schema discovery skips every collection in the migrated registry, so the
  AI never samples a dead Mongo copy.
"""
from types import SimpleNamespace

import pytest

from db.migrated_collections import MIGRATED_COLLECTIONS


class _ExplodingDb:
    """Any Mongo access fails the test: the pinned code must not touch the db."""

    def __getattr__(self, name):
        raise AssertionError(f"unexpected Mongo access: db.{name}")

    def __getitem__(self, name):
        raise AssertionError(f"unexpected Mongo access: db[{name!r}]")


@pytest.mark.asyncio
async def test_kd2_expected_completion_auto_progress_is_always_false():
    from services.automation_engine import check_expected_completion_auto_progress

    assert await check_expected_completion_auto_progress(_ExplodingDb(), "opp_any", "sow_any") is False


def test_kd3_assignee_opportunity_count_is_always_zero():
    from services.automation_engine import AutomationEngine

    engine = AutomationEngine(_ExplodingDb())
    opp = {"opportunity_id": "opp_any", "assigned_to": "u_x", "stage": "discovery"}
    assert engine._get_field_value("assignee_opportunity_count", opp) == 0


class _SchemaDb:
    def __init__(self, names):
        self._names = names
        self.sampled = []

    async def list_collection_names(self):
        return list(self._names)

    def __getitem__(self, name):
        self.sampled.append(name)

        class _Cursor:
            def limit(self, _n):
                return self

            async def to_list(self, _n):
                return [{"field_a": 1, "field_b": "x"}]

        return SimpleNamespace(find=lambda *_a, **_k: _Cursor())


@pytest.mark.asyncio
async def test_d45_schema_discovery_skips_migrated_collections(monkeypatch):
    from services.ai import schema

    monkeypatch.setattr(schema, "_SCHEMA_CACHE", {})
    migrated = sorted(MIGRATED_COLLECTIONS)
    db = _SchemaDb(["zoho_deals", *migrated, "invoices"])
    await schema.discover(db)
    assert db.sampled == ["zoho_deals", "invoices"]
    assert set(schema._SCHEMA_CACHE) == {"zoho_deals", "invoices"}
    # An explicit list is filtered the same way.
    db = _SchemaDb([])
    await schema.discover(db, collections=["deals", "contracts"])
    assert db.sampled == ["contracts"]
    assert schema.get_schema("deals") == {}
