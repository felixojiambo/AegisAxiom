"""Locks the Opportunity close_date end-to-end contract.

The Opportunity Management close-date alert (see
``frontend/src/components/OpportunityManagement.js``) reads only the
real close-date column on the payload. These tests lock the backend
half of that contract:

  1. Create persists ``close_date`` verbatim.
  2. Create with no ``close_date`` defaults to ``None`` (legacy rows
     and minimal forms still work).
  3. Update writes ``close_date`` when supplied.
  4. Update with ``close_date=None`` does NOT clobber an existing
     value (Pydantic's exclude_unset semantics — the route only
     mutates fields the caller actually supplied).
  5. ``desired_proposal_date`` never auto-populates ``close_date``.
  6. GET returns the persisted ``close_date`` verbatim.
  7. Existing legacy rows with no ``close_date`` field still load.

Phase 3a step 5 (D49, as D42): opportunities live in Postgres. Each test
goes through the app over HTTP with ``get_session`` overridden to the test's
``pg_session`` (``conftest.pg_app_client``); rows are seeded and read back
there. Synthetic identifiers only.
"""
from __future__ import annotations

import os
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from conftest import call_route, seed_opportunity

os.environ.setdefault(
    "JWT_SECRET", "test-secret-for-unit-tests-only-not-for-production"
)


_OPP_ID = "opp_synth_close_date_001"
_ACCOUNT_ID = "acct_synth_close_date_001"
_FUTURE_DATE = "2099-08-15"
_OTHER_DATE = "2099-09-20"


def _user(*perms: str, role: str = "sales_rep") -> SimpleNamespace:
    return SimpleNamespace(
        user_id="u_synth_close_date_tester",
        email="close-date-tester@aegisaxiom.test",
        name="Close Date Tester",
        role=role,
        permissions=list(perms),
    )


def _seed_opportunity(*, close_date: str | None = None, desired_proposal_date: str | None = None) -> dict:
    return {
        "opportunity_id": _OPP_ID,
        "tracking_number": "OPP-2099-000001",
        "name": "Synth Opportunity",
        "account_id": _ACCOUNT_ID,
        "account_name": "Synth Account",
        "description": None,
        "desired_proposal_date": desired_proposal_date,
        # Some seeds intentionally omit close_date (legacy rows).
        **({"close_date": close_date} if close_date is not None else {}),
        "priority": "medium",
        "amount": 1000.0,
        "stage": "proposal_development",
        "commission_payment_method": None,
        "lines_of_business": ["professional_services"],
        "opportunity_owner_id": "u_synth_close_date_tester",
        "opportunity_owner_name": "Close Date Tester",
        "is_test_data": True,
    }


# ---------------------------------------------------------------------------
# HTTP seam (D42 / D49)
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _no_event_bus(monkeypatch):
    # The routes emit domain events; stub them so no broker is required.
    from routes import opportunities as opp_routes

    monkeypatch.setattr(opp_routes, "emit_event", AsyncMock(return_value=None))


async def _api(make_client, user, method, path, *, body=None):
    from routes.opportunities import router

    return await call_route(make_client, [(router, "/api")], user, method, path, body=body)


async def _seed_account(pg_session):
    from repositories.accounts import AccountsRepository

    await AccountsRepository(pg_session).create_account({
        "account_id": _ACCOUNT_ID, "name": "Synth Account", "created_at": datetime.now(timezone.utc)})


async def _stored(pg_session, opportunity_id):
    from repositories.opportunities import OpportunitiesRepository

    pg_session.expire_all()
    return await OpportunitiesRepository(pg_session).get_opportunity(opportunity_id, include_deleted=True)


# ---------------------------------------------------------------------------
# Model field presence — locks the Pydantic schema
# ---------------------------------------------------------------------------


def test_opportunity_models_carry_close_date():
    from models import Opportunity, OpportunityCreate, OpportunityUpdate

    assert "close_date" in Opportunity.model_fields
    assert "close_date" in OpportunityCreate.model_fields
    assert "close_date" in OpportunityUpdate.model_fields
    # The field is independent of desired_proposal_date.
    assert "desired_proposal_date" in Opportunity.model_fields


# ---------------------------------------------------------------------------
# Create
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_create_persists_close_date(pg_session, pg_app_client):
    from models import OpportunityCreate

    await _seed_account(pg_session)
    body = OpportunityCreate(
        name="Synth Opp",
        account_id=_ACCOUNT_ID,
        amount=5000.0,
        close_date=_FUTURE_DATE,
        is_test_data=True,
    )
    result = await _api(pg_app_client, _user("opportunities.create"), "POST", "/api/opportunities", body=body)
    assert result["close_date"] == _FUTURE_DATE
    # Persisted on the underlying row too.
    persisted = await _stored(pg_session, result["opportunity_id"])
    assert persisted.close_date == _FUTURE_DATE


@pytest.mark.asyncio
async def test_create_without_close_date_defaults_to_none(pg_session, pg_app_client):
    from models import OpportunityCreate

    await _seed_account(pg_session)
    body = OpportunityCreate(
        name="Synth Opp No Close Date",
        account_id=_ACCOUNT_ID,
        amount=1.0,
        is_test_data=True,
    )
    result = await _api(pg_app_client, _user("opportunities.create"), "POST", "/api/opportunities", body=body)
    assert result["close_date"] is None


@pytest.mark.asyncio
async def test_create_does_not_copy_desired_proposal_date_into_close_date(pg_session, pg_app_client):
    """Regression lock for the prior alert-helper bug. Even when the
    caller supplies desired_proposal_date, close_date must remain
    independently null until set explicitly."""
    from models import OpportunityCreate

    await _seed_account(pg_session)
    body = OpportunityCreate(
        name="Synth Opp DP Only",
        account_id=_ACCOUNT_ID,
        desired_proposal_date=_FUTURE_DATE,
        is_test_data=True,
    )
    result = await _api(pg_app_client, _user("opportunities.create"), "POST", "/api/opportunities", body=body)
    assert result["desired_proposal_date"] == _FUTURE_DATE
    assert result["close_date"] is None


# ---------------------------------------------------------------------------
# Update
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_update_sets_close_date(pg_session, pg_app_client):
    from models import OpportunityUpdate

    await seed_opportunity(pg_session, **_seed_opportunity())
    updated = await _api(pg_app_client, _user("opportunities.edit.all"), "PUT",
                         f"/api/opportunities/{_OPP_ID}", body=OpportunityUpdate(close_date=_FUTURE_DATE))
    assert updated["close_date"] == _FUTURE_DATE


@pytest.mark.asyncio
async def test_update_omitting_close_date_keeps_existing_value(pg_session, pg_app_client):
    """``OpportunityUpdate(...)`` without ``close_date`` must NOT clear
    a persisted value — only fields the caller actually supplied get
    written. This matches Pydantic's exclude_unset semantics that the
    route relies on for partial updates."""
    from models import OpportunityUpdate

    await seed_opportunity(pg_session, **_seed_opportunity(close_date=_FUTURE_DATE))
    updated = await _api(pg_app_client, _user("opportunities.edit.all"), "PUT",
                         f"/api/opportunities/{_OPP_ID}", body=OpportunityUpdate(amount=99999.0))
    assert updated["amount"] == 99999.0
    assert updated["close_date"] == _FUTURE_DATE


@pytest.mark.asyncio
async def test_update_can_clear_close_date_with_empty_string(pg_session, pg_app_client):
    """The UI sends an empty string when the user removes the date.
    The route normalises that to ``None`` on the stored row so the
    alert helper's ``empty-string returns normal`` test in the
    frontend suite matches the persisted shape."""
    from models import OpportunityUpdate

    await seed_opportunity(pg_session, **_seed_opportunity(close_date=_FUTURE_DATE))
    updated = await _api(pg_app_client, _user("opportunities.edit.all"), "PUT",
                         f"/api/opportunities/{_OPP_ID}", body=OpportunityUpdate(close_date=""))
    assert updated["close_date"] is None


@pytest.mark.asyncio
async def test_update_close_date_does_not_touch_desired_proposal_date(pg_session, pg_app_client):
    from models import OpportunityUpdate

    await seed_opportunity(pg_session, **_seed_opportunity(desired_proposal_date=_OTHER_DATE))
    updated = await _api(pg_app_client, _user("opportunities.edit.all"), "PUT",
                         f"/api/opportunities/{_OPP_ID}", body=OpportunityUpdate(close_date=_FUTURE_DATE))
    assert updated["close_date"] == _FUTURE_DATE
    assert updated["desired_proposal_date"] == _OTHER_DATE


# ---------------------------------------------------------------------------
# Read
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_returns_close_date(pg_session, pg_app_client):
    await seed_opportunity(pg_session, **_seed_opportunity(close_date=_FUTURE_DATE))
    result = await _api(pg_app_client, _user("opportunities.view.all"), "GET", f"/api/opportunities/{_OPP_ID}")
    assert result["close_date"] == _FUTURE_DATE


@pytest.mark.asyncio
async def test_get_legacy_opportunity_without_close_date_loads(pg_session, pg_app_client):
    """Backwards compatibility: rows persisted before this feature have
    no ``close_date`` value. They must still load — the helper resolves a
    missing value to ``normal`` (no alert), which is the correct UX.

    On Mongo the key was absent from the response; on Postgres it is present
    as null (D24 additive null key, declared on opportunities_list under D37).
    The frontend alert helper treats absent and null alike."""
    legacy = _seed_opportunity()  # no close_date key at all
    assert "close_date" not in legacy
    await seed_opportunity(pg_session, **legacy)
    result = await _api(pg_app_client, _user("opportunities.view.all"), "GET", f"/api/opportunities/{_OPP_ID}")
    assert result["opportunity_id"] == _OPP_ID
    assert result.get("close_date") is None
