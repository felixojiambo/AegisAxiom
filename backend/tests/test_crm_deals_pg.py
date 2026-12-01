"""Phase 3a step 5: DealsRepository against real Postgres.

Every method that has a caller, the ported ``$group``s (admin stats by stage,
hierarchy by owner; census §3) against the Mongo pipeline shape, and D41: a Zoho
deal with no account stores NULL and still lists, while the account FK cascade
still applies to deals that have one. Rolled-back ``pg_session``; nothing commits.
"""
from datetime import datetime, timedelta, timezone

import pytest

from repositories.accounts import AccountsRepository
from repositories.deals import DealsRepository
from repositories.scopes import RowScope

pytestmark = pytest.mark.asyncio

T0 = datetime(2026, 11, 1, tzinfo=timezone.utc)


def _deal(deal_id, account_id, *, minutes=0, **kw):
    return {"deal_id": deal_id, "name": f"Deal {deal_id}", "account_id": account_id,
            "deal_owner_id": kw.pop("deal_owner_id", "u_owner"),
            "created_at": T0 + timedelta(minutes=minutes), **kw}


async def _seed(pg):
    await AccountsRepository(pg).create_accounts([
        {"account_id": "acc_d_1", "name": "One", "created_at": T0},
        {"account_id": "acc_d_2", "name": "Two", "created_at": T0},
    ])
    repo = DealsRepository(pg)
    await repo.create_deals([
        _deal("deal_d_1", "acc_d_1", minutes=1, stage="Prospecting", amount=100,
              zoho_deal_id="z_1", assigned_sales_rep_id="u_rep", is_test_data=True),
        _deal("deal_d_2", "acc_d_1", minutes=2, stage="Closed Won", amount=250.5,
              assigned_agent_id="u_agent"),
        _deal("deal_d_3", "acc_d_2", minutes=3, stage="Closed Won", amount=0,
              deal_owner_id="u_other", zoho_deal_id="z_3"),
    ])
    return repo


async def test_point_reads(pg_session):
    repo = await _seed(pg_session)
    assert (await repo.get_deal("deal_d_1")).amount == 100
    assert await repo.get_deal("deal_missing") is None
    assert (await repo.get_deal_by_zoho_id("z_3")).deal_id == "deal_d_3"
    # import_deal_to_contract accepts either id.
    assert (await repo.get_deal_by_id_or_zoho_id("deal_d_2")).deal_id == "deal_d_2"
    assert (await repo.get_deal_by_id_or_zoho_id("z_1")).deal_id == "deal_d_1"
    assert await repo.get_deal_by_id_or_zoho_id("nope") is None
    assert {d.deal_id for d in await repo.get_deals_by_zoho_ids(["z_1", "z_3", "z_x"])} == {"deal_d_1", "deal_d_3"}
    assert await repo.get_deals_by_zoho_ids([]) == []
    assert {d.deal_id for d in await repo.get_deals_by_ids(["deal_d_2", "x"])} == {"deal_d_2"}
    assert await repo.get_deals_by_ids([]) == []


async def test_scopes(pg_session):
    repo = await _seed(pg_session)
    assert await repo.count_deals(RowScope.all()) == 3
    assert await repo.count_deals(RowScope.none()) == 0
    # OWN: owner, sales rep or agent; contractor ACCOUNTS: account_id IN (...).
    assert await repo.count_deals(RowScope.own("u_owner")) == 2
    assert await repo.count_deals(RowScope.own("u_rep")) == 1
    assert await repo.count_deals(RowScope.own("u_agent")) == 1
    assert await repo.count_deals(RowScope.accounts(["acc_d_2"])) == 1
    assert await repo.get_deal("deal_d_3", scope=RowScope.own("u_owner")) is None


async def test_list_deals_newest_first_with_stage_and_paging(pg_session):
    repo = await _seed(pg_session)
    rows, total = await repo.list_deals(None)
    assert total == 3 and [d.deal_id for d in rows] == ["deal_d_3", "deal_d_2", "deal_d_1"]
    rows, total = await repo.list_deals(None, stage="Closed Won", skip=1, limit=1)
    assert total == 2 and [d.deal_id for d in rows] == ["deal_d_2"]


async def test_list_deals_in_stage_test_only(pg_session):
    repo = await _seed(pg_session)
    assert [d.deal_id for d in await repo.list_deals_in_stage("Closed Won")] == ["deal_d_3", "deal_d_2"]
    assert await repo.list_deals_in_stage("Prospecting", test_only=False) == []
    assert [d.deal_id for d in await repo.list_deals_in_stage("Prospecting", test_only=True)] == ["deal_d_1"]


async def test_per_user_and_account_lists(pg_session):
    repo = await _seed(pg_session)
    assert {d.deal_id for d in await repo.list_deals_for_account("acc_d_1")} == {"deal_d_1", "deal_d_2"}
    assert sorted(await repo.list_deal_ids_for_account("acc_d_1")) == ["deal_d_1", "deal_d_2"]
    assert [d.deal_id for d in await repo.list_deals_for_agent("u_agent")] == ["deal_d_2"]
    # time_entries visibility: owner or sales rep, never the agent column.
    assert sorted(await repo.list_deal_ids_for_owner_or_rep("u_owner")) == ["deal_d_1", "deal_d_2"]
    assert await repo.list_deal_ids_for_owner_or_rep("u_rep") == ["deal_d_1"]
    assert await repo.list_deal_ids_for_owner_or_rep("u_agent") == []
    assert await repo.list_deal_ids_for_agent("u_agent") == ["deal_d_2"]
    assert [d.deal_id for d in await repo.list_recent_deals(2)] == ["deal_d_3", "deal_d_2"]
    assert [d.deal_id for d in await repo.list_all_deals(newest_first=False)] == ["deal_d_1", "deal_d_2", "deal_d_3"]
    assert len(await repo.list_all_deals(limit=1)) == 1


async def test_group_counts_match_the_mongo_group_shape(pg_session):
    """admin.get_stats `$group stage` and hierarchy `$group deal_owner_id` (census §3)."""
    repo = await _seed(pg_session)
    by_stage = sorted(await repo.count_deals_by_stage(), key=lambda r: r["_id"])
    assert by_stage == [{"_id": "Closed Won", "count": 2}, {"_id": "Prospecting", "count": 1}]
    by_owner = sorted(await repo.count_deals_by_owner(), key=lambda r: r["_id"])
    assert by_owner == [{"_id": "u_other", "count": 1}, {"_id": "u_owner", "count": 2}]


async def test_writes(pg_session):
    repo = await _seed(pg_session)
    updated = await repo.update_deal("deal_d_1", {"stage": "Negotiation", "deal_id": "ignored"})
    assert updated.stage == "Negotiation" and updated.deal_id == "deal_d_1"
    assert await repo.update_deal("deal_missing", {"stage": "x"}) is None
    assert (await repo.update_deal_by_zoho_id("z_3", {"amount": 75})).amount == 75
    assert await repo.update_deal_by_zoho_id("z_missing", {"amount": 1}) is None
    assert await repo.link_commission_plan("deal_d_2", "com_plan_1") is True
    assert await repo.mark_zoho_synced("z_1", T0) is True
    assert await repo.mark_zoho_synced("z_missing", T0) is False
    pg_session.expire_all()
    d2 = await repo.get_deal("deal_d_2")
    assert d2.commission_id == "com_plan_1" and d2.commission_plan_id == "com_plan_1"
    assert (await repo.get_deal("deal_d_1")).zoho_synced_at == T0


async def test_deletes(pg_session):
    repo = await _seed(pg_session)
    await repo.create_deal(_deal("demo_deal_1", "acc_d_2"))
    assert await repo.delete_deals_with_id_prefix("demo_deal") == 1
    assert await repo.delete_test_deals() == 1
    assert await repo.delete_deal("deal_d_2") is True
    assert await repo.delete_deal("deal_d_2") is False
    assert await repo.count_deals() == 1


# ── D41: Zoho deal with no account ────────────────────────────────────────────


async def test_deal_without_account_stores_null_and_still_lists(pg_session):
    repo = await _seed(pg_session)
    created = await repo.create_deal(_deal("deal_d_noacct", None, minutes=9, zoho_deal_id="z_na"))
    assert created.account_id is None
    rows, total = await repo.list_deals(None)
    assert total == 4 and rows[0].deal_id == "deal_d_noacct" and rows[0].account_id is None
    assert (await repo.get_deal("deal_d_noacct")).account_id is None
    # A contractor scope (account_id IN ...) never matches NULL, as Mongo's $in
    # never matched the empty string.
    assert await repo.get_deal("deal_d_noacct", scope=RowScope.accounts(["acc_d_1"])) is None


async def test_account_fk_still_rejects_unknown_and_cascades_known(pg_session):
    from sqlalchemy.exc import IntegrityError

    repo = await _seed(pg_session)
    await repo.create_deal(_deal("deal_d_noacct", None))
    assert await AccountsRepository(pg_session).delete_account("acc_d_1") is True
    pg_session.expire_all()
    assert await repo.get_deal("deal_d_1") is None and await repo.get_deal("deal_d_2") is None
    assert await repo.get_deal("deal_d_noacct") is not None  # NULL is untouched by the cascade
    nested = await pg_session.begin_nested()
    with pytest.raises(IntegrityError):
        await repo.create_deal(_deal("deal_d_bad", "acc_does_not_exist"))
    await nested.rollback()
