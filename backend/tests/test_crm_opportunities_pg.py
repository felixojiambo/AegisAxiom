"""Phase 3a step 5: OpportunitiesRepository against real Postgres.

Every method that has a caller, the soft-delete rule (``deleted_at IS NULL``
unless ``include_deleted``), the JSONB ``$push``/``$pull`` ports, the hierarchy
``$group``s and the stats/by-stage input (census §3) against the Mongo shape, and
D4 numbering on one connection. The cross-connection races live in
``test_crm_concurrency_pg.py``. Rolled-back ``pg_session``; nothing commits.
"""
import functools
from datetime import datetime, timedelta, timezone

import pytest

from repositories.opportunities import OpportunitiesRepository, format_tracking_number
from repositories.scopes import RowScope

pytestmark = pytest.mark.asyncio

T0 = datetime(2026, 11, 1, tzinfo=timezone.utc)


def _opp(opportunity_id, *, minutes=0, **kw):
    at = T0 + timedelta(minutes=minutes)
    return {"opportunity_id": opportunity_id, "name": kw.pop("name", f"Opp {opportunity_id}"),
            "account_id": kw.pop("account_id", "acc_o_1"),
            "opportunity_owner_id": kw.pop("opportunity_owner_id", "u_owner"),
            "created_at": at, "updated_at": at, **kw}


async def _seed(pg):
    repo = OpportunitiesRepository(pg)
    await repo.create_opportunities([
        _opp("opp_o_1", minutes=1, stage="proposal_development", amount=100, priority="high",
             account_name="Acme Widgets", contact_id="con_1", is_test_data=True),
        _opp("opp_o_2", minutes=2, stage="scoping_complete", amount=50, account_id="acc_o_2",
             assigned_sales_ops_id="u_so", description="needs 50% discount_review"),
        _opp("opp_o_3", minutes=3, stage="closed_won", amount=25, opportunity_owner_id="u_other",
             agent_of_record_id="u_aor", contact_id="con_1"),
    ])
    await repo.soft_delete("opp_o_3", deleted_by="u_del", at=T0 + timedelta(hours=1))
    return repo


async def test_soft_delete_rule_on_point_reads(pg_session):
    repo = await _seed(pg_session)
    assert await repo.get_opportunity("opp_o_3") is None
    deleted = await repo.get_opportunity("opp_o_3", include_deleted=True)
    assert deleted.deleted_by == "u_del"
    assert (await repo.get_deleted_opportunity("opp_o_3")).opportunity_id == "opp_o_3"
    assert await repo.get_deleted_opportunity("opp_o_1") is None
    assert {o.opportunity_id for o in await repo.get_opportunities_by_ids(["opp_o_1", "opp_o_3"])} == {"opp_o_1"}
    got = await repo.get_opportunities_by_ids(["opp_o_1", "opp_o_3"], include_deleted=True)
    assert {o.opportunity_id for o in got} == {"opp_o_1", "opp_o_3"}
    assert await repo.get_opportunities_by_ids([]) == []


async def test_list_filters(pg_session):
    repo = await _seed(pg_session)
    # test_only defaults to False (the route default, which hides test rows); None = all.
    lst = functools.partial(repo.list_opportunities, test_only=None)
    rows, total = await lst()
    assert total == 2 and [o.opportunity_id for o in rows] == ["opp_o_2", "opp_o_1"]
    rows, _ = await lst(stage="proposal_development, ,scoping_complete,")
    assert {o.opportunity_id for o in rows} == {"opp_o_1", "opp_o_2"}
    rows, _ = await lst(stage=["scoping_complete"])
    assert [o.opportunity_id for o in rows] == ["opp_o_2"]
    rows, _ = await lst(stage="proposal_development")
    assert [o.opportunity_id for o in rows] == ["opp_o_1"]
    rows, _ = await lst(account_id="acc_o_2")
    assert [o.opportunity_id for o in rows] == ["opp_o_2"]
    rows, _ = await lst(priority="high", owner_id="u_owner")
    assert [o.opportunity_id for o in rows] == ["opp_o_1"]
    rows, _ = await lst(test_only=True)
    assert [o.opportunity_id for o in rows] == ["opp_o_1"]
    rows, _ = await lst(test_only=False)
    assert [o.opportunity_id for o in rows] == ["opp_o_2"]
    # $regex (i) on name / account_name / description -> ILIKE, matched literally.
    rows, _ = await lst(search="acme")
    assert [o.opportunity_id for o in rows] == ["opp_o_1"]
    rows, _ = await lst(search="50%")
    assert [o.opportunity_id for o in rows] == ["opp_o_2"]
    rows, total = await lst(skip=1, limit=1)
    assert total == 2 and [o.opportunity_id for o in rows] == ["opp_o_1"]


async def test_scopes(pg_session):
    repo = await _seed(pg_session)
    await repo.restore("opp_o_3")
    own = lambda u: repo.list_opportunities(scope=RowScope.own(u), test_only=None)  # noqa: E731
    assert {o.opportunity_id for o in (await own("u_owner"))[0]} == {"opp_o_1", "opp_o_2"}
    assert {o.opportunity_id for o in (await own("u_so"))[0]} == {"opp_o_2"}
    assert {o.opportunity_id for o in (await own("u_aor"))[0]} == {"opp_o_3"}
    assert (await repo.list_opportunities(scope=RowScope.none(), test_only=None))[1] == 0
    recent = await repo.list_recent_opportunities(scope=RowScope.own("u_owner"), newest_first=False)
    assert [o.opportunity_id for o in recent] == ["opp_o_1", "opp_o_2"]


async def test_trash_and_counts(pg_session):
    repo = await _seed(pg_session)
    rows, total = await repo.list_deleted_opportunities()
    assert total == 1 and rows[0].opportunity_id == "opp_o_3"
    assert await repo.count_opportunities() == 2
    assert await repo.count_opportunities(include_deleted=True) == 3
    assert await repo.count_opportunities(test_only=True) == 1
    # contacts.delete_contact counts soft-deleted rows too.
    assert await repo.count_for_contact("con_1") == 1
    assert await repo.count_for_contact("con_1", include_deleted=True) == 2
    # Opportunities carry no project_id / tenant_id: the Mongo count was always 0 (D33(4)).
    assert await repo.count_referencing_project("proj_x", "ten_x") == 0


async def test_hierarchy_groups_match_the_mongo_group_shape(pg_session):
    """opportunities.py:316,331 `$group` by owner / account over live rows, null groups out."""
    repo = await _seed(pg_session)
    await repo.create_opportunity(_opp("opp_o_4", opportunity_owner_id="u_owner", account_id="acc_o_2"))
    assert sorted(await repo.count_by_owner(), key=lambda r: r["_id"]) == [{"_id": "u_owner", "count": 3}]
    assert sorted(await repo.count_by_account(), key=lambda r: r["_id"]) == [
        {"_id": "acc_o_1", "count": 1}, {"_id": "acc_o_2", "count": 2}]


async def test_stage_amounts_feed_stats_by_stage(pg_session):
    repo = await _seed(pg_session)
    assert sorted(await repo.list_stage_amounts()) == [("proposal_development", 100), ("scoping_complete", 50)]
    assert await repo.list_stage_amounts(owner_id="u_other") == []
    assert await repo.list_stage_amounts(test_only=True) == [("proposal_development", 100)]


async def test_update_set_stage_and_conversion(pg_session):
    repo = await _seed(pg_session)
    updated = await repo.update_opportunity("opp_o_1", {"priority": "low", "opportunity_id": "ignored"})
    assert updated.priority == "low" and updated.opportunity_id == "opp_o_1"
    assert await repo.update_opportunity("opp_o_3", {"priority": "low"}) is None  # deleted
    assert await repo.set_stage("opp_o_1", "proposal_sent") is True
    # CAS: the expected stage must hold, and deleted rows never move (D43a).
    assert await repo.set_stage("opp_o_2", "proposal_sent", expected_stage="proposal_development") is False
    assert await repo.set_stage("opp_o_2", "proposal_sent", expected_stage="scoping_complete") is True
    assert await repo.set_stage("opp_o_3", "proposal_sent") is False
    at = T0 + timedelta(days=1)
    assert await repo.mark_converted("opp_o_1", deal_id="deal_x", at=at) is True
    pg_session.expire_all()
    o1 = await repo.get_opportunity("opp_o_1")
    assert o1.stage == "proposal_sent" and o1.converted_to_deal_id == "deal_x" and o1.converted_at == at


async def test_soft_delete_and_restore_are_cas(pg_session):
    repo = await _seed(pg_session)
    assert await repo.soft_delete("opp_o_3", deleted_by="u", at=T0) is False  # already deleted
    assert await repo.restore("opp_o_3") is True
    assert await repo.restore("opp_o_3") is False  # already live
    pg_session.expire_all()
    restored = await repo.get_opportunity("opp_o_3")
    assert restored.deleted_at is None and restored.deleted_by is None


async def test_notes_and_attachments_push_pull(pg_session):
    repo = await _seed(pg_session)
    assert await repo.add_note("opp_o_1", {"note_id": "n1", "text": "a"}) is True
    assert await repo.add_note("opp_o_1", {"note_id": "n2", "text": "b"}) is True
    assert await repo.add_note("opp_o_3", {"note_id": "n3"}) is False  # deleted
    assert await repo.remove_note("opp_o_1", "n1") is True
    assert await repo.add_attachment("opp_o_1", {"attachment_id": "a1", "filename": "f.pdf"}) is True
    assert await repo.remove_attachment("opp_o_1", "a1") is True
    pg_session.expire_all()
    o1 = await repo.get_opportunity("opp_o_1")
    assert o1.notes == [{"note_id": "n2", "text": "b"}] and o1.attachments == []


async def test_tracking_numbers_are_sequential_per_year(pg_session):
    repo = OpportunitiesRepository(pg_session)
    first = await repo.allocate_tracking_number(year=2091)
    second = await repo.allocate_tracking_number(year=2091)
    other = await repo.allocate_tracking_number(year=2092)
    assert (first, second, other) == ("OPP-2091-000001", "OPP-2091-000002", "OPP-2092-000001")
    assert format_tracking_number(2026, 1234567) == "OPP-2026-1234567"


async def test_delete_test_opportunities(pg_session):
    repo = await _seed(pg_session)
    assert await repo.delete_test_opportunities() == 1
    assert await repo.count_opportunities(include_deleted=True) == 2
