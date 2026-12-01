"""Phase 3a step 5: AccountsRepository + ContactsRepository against real Postgres.

Every method that has a caller, plus the ported ``$group`` (contacts by account,
census §3) asserted against the shape the Mongo pipeline produced. Runs on the
rolled-back ``pg_session``; nothing is committed.
"""
from datetime import datetime, timezone

import pytest

from repositories.accounts import AccountsRepository
from repositories.contacts import ContactsRepository
from repositories.deals import DealsRepository
from repositories.scopes import RowScope

pytestmark = pytest.mark.asyncio

T0 = datetime(2026, 11, 1, tzinfo=timezone.utc)


def _acct(account_id, name, **kw):
    return {"account_id": account_id, "name": name, "created_at": T0, **kw}


def _contact(contact_id, account_id, first, last, **kw):
    return {"contact_id": contact_id, "account_id": account_id, "first_name": first,
            "last_name": last, "name": f"{first} {last}", "created_at": T0, **kw}


async def _seed_accounts(pg):
    repo = AccountsRepository(pg)
    await repo.create_accounts([
        _acct("acc_t_a", "Alpha", assigned_sales_rep_id="u_rep", zoho_account_id="z_a",
              account_type="customer", source="zoho", is_test_data=True),
        _acct("acc_t_b", "Bravo", assigned_agent_id="u_agent", account_type="partner_agency",
              is_test_data=False),
        _acct("acc_t_c", "Charlie", created_by="u_creator", is_partner=True,
              partnership_status="terminated"),
        _acct("acc_t_d", "Delta", is_partner=True, partnership_status="active", is_test_data=True),
    ])
    return repo


# ── accounts: reads ───────────────────────────────────────────────────────────


async def test_get_account_and_lookups(pg_session):
    repo = await _seed_accounts(pg_session)
    assert (await repo.get_account("acc_t_a")).name == "Alpha"
    assert await repo.get_account("acc_missing") is None
    assert (await repo.get_account_by_zoho_id("z_a")).account_id == "acc_t_a"
    assert (await repo.get_account_by_name("Bravo")).account_id == "acc_t_b"
    got = await repo.get_accounts_by_ids(["acc_t_a", "acc_t_c", "acc_missing"])
    assert {a.account_id for a in got} == {"acc_t_a", "acc_t_c"}
    assert await repo.get_accounts_by_ids([]) == []


async def test_account_scopes_match_the_mongo_filter_outcomes(pg_session):
    repo = await _seed_accounts(pg_session)
    assert await repo.count_accounts(RowScope.all()) == 4
    assert await repo.count_accounts(RowScope.none()) == 0
    # OWN: rep / agent / creator columns, or the user's own account.
    assert (await repo.get_account("acc_t_a", scope=RowScope.own("u_rep"))) is not None
    assert (await repo.get_account("acc_t_a", scope=RowScope.own("u_agent"))) is None
    assert (await repo.get_account("acc_t_b", scope=RowScope.own("u_agent"))) is not None
    assert (await repo.get_account("acc_t_c", scope=RowScope.own("u_creator"))) is not None
    assert (await repo.get_account("acc_t_d", scope=RowScope.own("u_x", "acc_t_d"))) is not None
    # ACCOUNTS (contractor): only the listed ids; an empty list is NONE.
    rows, total = await repo.list_accounts(RowScope.accounts(["acc_t_b", "acc_t_d"]))
    assert total == 2 and [a.name for a in rows] == ["Bravo", "Delta"]
    assert RowScope.accounts([]).kind == "none"


async def test_list_accounts_filters_sort_and_page(pg_session):
    repo = await _seed_accounts(pg_session)
    rows, total = await repo.list_accounts(None)
    assert total == 4 and [a.name for a in rows] == ["Alpha", "Bravo", "Charlie", "Delta"]
    rows, total = await repo.list_accounts(None, test_only=True)
    assert {a.account_id for a in rows} == {"acc_t_a", "acc_t_d"}
    # test_only=False is `IS NOT TRUE`: NULL (never stored) counts as non-test.
    rows, _ = await repo.list_accounts(None, test_only=False)
    assert {a.account_id for a in rows} == {"acc_t_b", "acc_t_c"}
    rows, total = await repo.list_accounts(None, source="zoho")
    assert total == 1 and rows[0].account_id == "acc_t_a"
    rows, total = await repo.list_accounts(None, skip=1, limit=2)
    assert total == 4 and [a.name for a in rows] == ["Bravo", "Charlie"]


async def test_account_projections(pg_session):
    repo = await _seed_accounts(pg_session)
    assert await repo.list_account_ids_for_rep("u_rep") == ["acc_t_a"]
    drop = await repo.list_accounts_for_dropdown()
    assert drop[0] == {"account_id": "acc_t_a", "name": "Alpha", "is_test_data": True}
    assert [d["name"] for d in drop] == ["Alpha", "Bravo", "Charlie", "Delta"]
    names = await repo.list_account_names(["acc_t_b", "acc_t_c"])
    assert sorted(names, key=lambda d: d["account_id"]) == [
        {"account_id": "acc_t_b", "name": "Bravo"}, {"account_id": "acc_t_c", "name": "Charlie"}]
    assert await repo.list_account_names([]) == []
    typed = await repo.list_accounts_with_type()
    assert typed[1] == {"account_id": "acc_t_b", "name": "Bravo", "account_type": "partner_agency"}
    assert set(typed[0]) == {"account_id", "name", "account_type"}
    assert len(await repo.list_accounts_with_type(limit=2)) == 2


async def test_selectable_partners_exclude_terminated(pg_session):
    repo = await _seed_accounts(pg_session)
    # partner_agency OR is_partner, AND partnership_status IS DISTINCT FROM terminated.
    assert [a.account_id for a in await repo.list_selectable_partners()] == ["acc_t_b", "acc_t_d"]
    drop = await repo.list_selectable_partners_for_dropdown()
    assert [d["account_id"] for d in drop] == ["acc_t_b", "acc_t_d"]
    assert set(drop[0]) == {"account_id", "name", "is_test_data"}
    assert await repo.get_selectable_partner("acc_t_b") is not None
    assert await repo.get_selectable_partner("acc_t_c") is None


async def test_test_and_first_accounts(pg_session):
    repo = await _seed_accounts(pg_session)
    assert {a.account_id for a in await repo.list_test_accounts()} == {"acc_t_a", "acc_t_d"}
    first = await repo.list_first_accounts(10, exclude_ids=["acc_t_a"])
    assert "acc_t_a" not in {a.account_id for a in first} and len(first) == 3
    assert len(await repo.list_first_accounts(2)) == 2


# ── accounts: writes ──────────────────────────────────────────────────────────


async def test_account_create_update_and_unknown_key_refused(pg_session):
    repo = AccountsRepository(pg_session)
    created = await repo.create_account(_acct("acc_t_new", "New Co", zoho_account_id="z_new"))
    assert created.account_id == "acc_t_new"
    updated = await repo.update_account("acc_t_new", {"name": "Renamed", "account_id": "ignored"})
    assert updated.name == "Renamed" and updated.account_id == "acc_t_new"
    assert await repo.update_account("acc_missing", {"name": "x"}) is None
    by_zoho = await repo.update_account_by_zoho_id("z_new", {"industry": "Telecom"})
    assert by_zoho.industry == "Telecom"
    assert await repo.update_account_by_zoho_id("z_missing", {"industry": "x"}) is None
    # D24: a key that is not a column is refused, never silently dropped.
    with pytest.raises(ValueError, match="not columns"):
        await repo.create_account(_acct("acc_t_bad", "Bad", not_a_column=1))


async def test_delete_account_cascades_its_deals(pg_session):
    repo = await _seed_accounts(pg_session)
    deals = DealsRepository(pg_session)
    await deals.create_deal({"deal_id": "deal_t_casc", "name": "Casc", "account_id": "acc_t_a",
                             "deal_owner_id": "u_rep", "created_at": T0})
    assert await repo.delete_account("acc_t_a") is True
    assert await repo.delete_account("acc_t_a") is False
    pg_session.expire_all()
    assert await deals.get_deal("deal_t_casc") is None  # FK ON DELETE CASCADE (D26)


async def test_bulk_deletes(pg_session):
    repo = await _seed_accounts(pg_session)
    await repo.create_account(_acct("demo_acc_1", "Demo 1"))
    await repo.create_account(_acct("demo%acc_2", "Not a prefix match"))
    # Prefix match is literal (autoescape), as the anchored Mongo regex was.
    assert await repo.delete_accounts_with_id_prefix("demo_acc") == 1
    assert await repo.delete_test_accounts() == 2
    assert await repo.count_accounts() == 3


# ── contacts ──────────────────────────────────────────────────────────────────


async def _seed_contacts(pg):
    await _seed_accounts(pg)
    repo = ContactsRepository(pg)
    await repo.create_contacts([
        _contact("con_t_1", "acc_t_a", "Ann", "Zed", email="ann@x.test", account_name="Alpha",
                 is_primary=True, title="CTO", is_test_data=True, source="seed"),
        _contact("con_t_2", "acc_t_a", "Bob", "Young", email="bob@x.test", account_name="Alpha",
                 is_active=False),
        _contact("con_t_3", "acc_t_b", "Cy", "Xu", email="cy_100%@x.test", account_name="Bravo"),
    ])
    return repo


async def test_contact_reads(pg_session):
    repo = await _seed_contacts(pg_session)
    assert (await repo.get_contact("con_t_1")).first_name == "Ann"
    assert await repo.get_contact_in_account("acc_t_b", "con_t_1") is None
    assert (await repo.get_contact_in_account("acc_t_a", "con_t_1")).contact_id == "con_t_1"
    assert (await repo.find_contact_by_email("acc_t_a", "bob@x.test")).contact_id == "con_t_2"
    assert await repo.find_contact_by_email("acc_t_a", "bob@x.test", exclude_contact_id="con_t_2") is None
    assert (await repo.get_primary_contact("acc_t_a")).contact_id == "con_t_1"
    assert await repo.get_primary_contact("acc_t_b") is None
    assert {c.contact_id for c in await repo.list_contacts_for_account("acc_t_a")} == {"con_t_1", "con_t_2"}
    assert await repo.count_contacts() == 3
    assert await repo.count_seed_contacts() == 1


async def test_list_contacts_scope_filters_and_literal_search(pg_session):
    repo = await _seed_contacts(pg_session)
    rows, total = await repo.list_contacts()
    # test_only False = IS NOT TRUE; sorted by last_name.
    assert total == 2 and [c.last_name for c in rows] == ["Xu", "Young"]
    rows, _ = await repo.list_contacts(test_only=True)
    assert [c.contact_id for c in rows] == ["con_t_1"]
    rows, _ = await repo.list_contacts(account_ids=["acc_t_b"])
    assert [c.contact_id for c in rows] == ["con_t_3"]
    # An explicit account_id replaces the scope's $in, as the Mongo dict overwrite did.
    rows, _ = await repo.list_contacts(account_ids=["acc_t_b"], account_id="acc_t_a")
    assert [c.contact_id for c in rows] == ["con_t_2"]
    rows, _ = await repo.list_contacts(is_active=False)
    assert [c.contact_id for c in rows] == ["con_t_2"]
    rows, _ = await repo.list_contacts(search="YOU")
    assert [c.contact_id for c in rows] == ["con_t_2"]
    # `%` and `_` in a search term are literal (the route re.escape'd them for Mongo).
    rows, _ = await repo.list_contacts(search="100%")
    assert [c.contact_id for c in rows] == ["con_t_3"]
    rows, _ = await repo.list_contacts(search="_")
    assert [c.contact_id for c in rows] == ["con_t_3"]


async def test_contact_dropdown_projection(pg_session):
    repo = await _seed_contacts(pg_session)
    drop = await repo.list_contacts_for_dropdown()
    # is_active IS NOT FALSE: con_t_2 is excluded.
    assert [d["contact_id"] for d in drop] == ["con_t_1", "con_t_3"]
    assert set(drop[0]) == {"contact_id", "name", "account_id", "is_test_data"}
    assert [d["contact_id"] for d in await repo.list_contacts_for_dropdown("acc_t_b")] == ["con_t_3"]


async def test_contacts_by_account_matches_the_mongo_group_shape(pg_session):
    """census §3: $group account_id, $first account_name, count, $sort count desc, $limit 50."""
    repo = await _seed_contacts(pg_session)
    out = await repo.count_contacts_by_account()
    assert out == [
        {"account_id": "acc_t_a", "account_name": "Alpha", "contact_count": 2},
        {"account_id": "acc_t_b", "account_name": "Bravo", "contact_count": 1},
    ]
    assert len(await repo.count_contacts_by_account(limit=1)) == 1


async def test_one_primary_per_account_on_create_and_update(pg_session):
    repo = await _seed_contacts(pg_session)
    await repo.create_contact(_contact("con_t_4", "acc_t_a", "Dee", "West", is_primary=True))
    pg_session.expire_all()
    assert (await repo.get_contact("con_t_1")).is_primary is False
    assert (await repo.get_primary_contact("acc_t_a")).contact_id == "con_t_4"
    await repo.update_contact("con_t_2", {"is_primary": True, "contact_id": "ignored"})
    pg_session.expire_all()
    assert (await repo.get_contact("con_t_4")).is_primary is False
    assert (await repo.get_primary_contact("acc_t_a")).contact_id == "con_t_2"
    assert await repo.update_contact("con_missing", {"title": "x"}) is None


async def test_contact_link_and_deletes(pg_session):
    repo = await _seed_contacts(pg_session)
    assert await repo.set_linked_user("con_t_3", "u_linked") is True
    pg_session.expire_all()
    assert (await repo.get_contact("con_t_3")).linked_user_id == "u_linked"
    assert await repo.set_linked_user("con_missing", "u") is False
    assert await repo.delete_contact("con_t_3") is True
    assert await repo.delete_contact("con_t_3") is False
    assert await repo.delete_seed_contacts() == 1
    await repo.create_contact(_contact("con_t_5", "acc_t_a", "Eve", "Test", is_test_data=True))
    assert await repo.delete_test_contacts() == 1
    assert await repo.count_contacts() == 1
