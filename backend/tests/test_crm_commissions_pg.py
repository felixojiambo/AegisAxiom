"""Phase 3a step 5: CommissionsRepository + CommissionTemplatesRepository on real Postgres.

Every method that has a caller: the D25 ``kind`` discriminator (never on the DTO),
the ``/finance/commissions`` payment-record query (plans excluded, Mongo null
ordering), the D3 status transitions on one connection (the cross-connection races
are in ``test_crm_concurrency_pg.py``), and the referral-MRR probes used by D43b.
Rolled-back ``pg_session``; nothing commits.
"""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from db.models.commissions import CommissionRow, derive_commission_kind
from repositories.commissions import CommissionsRepository, CommissionTemplatesRepository
from repositories.scopes import RowScope

pytestmark = pytest.mark.asyncio

T0 = datetime(2026, 11, 1, tzinfo=timezone.utc)


def _com(commission_id, deal_id="deal_c_1", *, minutes=0, **kw):
    return {"commission_id": commission_id, "deal_id": deal_id,
            "created_at": T0 + timedelta(minutes=minutes), **kw}


async def _seed(pg):
    repo = CommissionsRepository(pg)
    await repo.create_commissions([
        _com("com_plan", minutes=1, tiers=[{"tier": 1, "pct": 10}], totals={"owed": 0}),
        _com("com_pay_1", minutes=2, user_id="u_a", status="pending", amount_owed=100,
             commission_type="agent", paid_date=None),
        _com("com_pay_2", minutes=3, user_id="u_b", status="paid", amount_owed=50, amount_paid=50,
             commission_type="sales_rep", paid_date="2026-11-10"),
        _com("com_ref_1", deal_id="deal_c_2", minutes=4, user_id="u_a", status="approved",
             amount_owed=30, source="referral_mrr", commission_type="referral_mrr",
             account_number="AN-1", period="2026-10", paid_date="2026-11-20"),
    ])
    return repo


async def _kind(pg, commission_id):
    return (await pg.execute(select(CommissionRow.kind).where(
        CommissionRow.commission_id == commission_id))).scalar_one()


async def test_kind_is_derived_on_insert_and_never_returned(pg_session):
    repo = await _seed(pg_session)
    assert [await _kind(pg_session, c) for c in ("com_plan", "com_pay_1", "com_ref_1")] == [
        "plan", "payout", "referral_mrr"]
    assert "kind" not in (await repo.get_commission("com_plan")).model_dump()
    # Precedence plan > referral_mrr > payout.
    assert derive_commission_kind({"tiers": [], "source": "referral_mrr"}) == "plan"
    assert derive_commission_kind({"tiers": None, "source": "referral_mrr"}) == "referral_mrr"
    single = await repo.create_commission(_com("com_single", source="referral_mrr"))
    assert single.commission_id == "com_single" and await _kind(pg_session, "com_single") == "referral_mrr"
    # A document-supplied kind is ignored: the rule decides.
    await repo.create_commission(_com("com_forged", kind="plan"))
    assert await _kind(pg_session, "com_forged") == "payout"


async def test_reads_and_scope(pg_session):
    repo = await _seed(pg_session)
    assert (await repo.get_commission("com_pay_1", scope=RowScope.own("u_a"))) is not None
    assert await repo.get_commission("com_pay_1", scope=RowScope.own("u_b")) is None
    assert await repo.get_commission("com_pay_1", scope=RowScope.none()) is None
    assert (await repo.get_plan_for_deal("deal_c_1")).commission_id == "com_plan"
    assert await repo.get_plan_for_deal("deal_c_2") is None
    assert (await repo.get_first_for_deal("deal_c_2")).commission_id == "com_ref_1"
    assert {c.commission_id for c in await repo.list_commissions_for_deal("deal_c_1")} == {
        "com_plan", "com_pay_1", "com_pay_2"}
    assert await repo.count_commissions() == 4
    assert await repo.count_commissions(RowScope.own("u_a")) == 2


async def test_referral_line_probe_treats_null_as_a_value(pg_session):
    repo = await _seed(pg_session)
    hit = await repo.find_referral_line(source="referral_mrr", deal_id="deal_c_2",
                                        account_number="AN-1", user_id="u_a", period="2026-10")
    assert hit.commission_id == "com_ref_1"
    assert await repo.find_referral_line(source="referral_mrr", deal_id="deal_c_2",
                                         account_number=None, user_id="u_a", period="2026-10") is None


async def test_list_commissions_order_and_paging(pg_session):
    repo = await _seed(pg_session)
    assert [c.commission_id for c in await repo.list_commissions()] == [
        "com_ref_1", "com_pay_2", "com_pay_1", "com_plan"]
    assert [c.commission_id for c in await repo.list_commissions(RowScope.own("u_a"), skip=1, limit=5)] == [
        "com_pay_1"]


async def test_payment_records_exclude_plans_and_filter(pg_session):
    repo = await _seed(pg_session)
    rows, total = await repo.list_payment_records()
    assert total == 3 and "com_plan" not in {c.commission_id for c in rows}
    rows, total = await repo.list_payment_records(status="paid")
    assert total == 1 and rows[0].commission_id == "com_pay_2"
    rows, _ = await repo.list_payment_records(user_id="u_a", commission_type="referral_mrr")
    assert [c.commission_id for c in rows] == ["com_ref_1"]
    # paid_date is TEXT and compares as a string, as Mongo did.
    rows, _ = await repo.list_payment_records(paid_from="2026-11-15", paid_to="2026-11-30")
    assert [c.commission_id for c in rows] == ["com_ref_1"]
    rows, total = await repo.list_payment_records(skip=1, limit=1)
    assert total == 3 and len(rows) == 1


async def test_payment_records_sort_nulls_like_mongo(pg_session):
    repo = await _seed(pg_session)
    desc, _ = await repo.list_payment_records(sort_by="paid_date", descending=True)
    assert [c.commission_id for c in desc] == ["com_ref_1", "com_pay_2", "com_pay_1"]  # null last
    asc, _ = await repo.list_payment_records(sort_by="paid_date", descending=False)
    assert [c.commission_id for c in asc] == ["com_pay_1", "com_pay_2", "com_ref_1"]  # null first
    # A name that is no scalar column sorts nothing (Mongo: absent field, natural order).
    rows, total = await repo.list_payment_records(sort_by="tiers")
    assert total == 3 and len(rows) == 3
    rows, _ = await repo.list_payment_records(sort_by="no_such_column")
    assert len(rows) == 3


async def test_update_is_scope_gated_and_patch(pg_session):
    repo = await _seed(pg_session)
    assert await repo.update_commission("com_pay_1", {"notes": "x"}, scope=RowScope.own("u_b")) is None
    up = await repo.update_commission("com_pay_1", {"notes": "x", "kind": "plan", "commission_id": "z"},
                                      scope=RowScope.own("u_a"))
    assert up.notes == "x" and up.commission_id == "com_pay_1"
    assert await _kind(pg_session, "com_pay_1") == "payout"  # kind is not writable
    assert (await repo.update_commission("com_pay_1", {})).commission_id == "com_pay_1"
    patched = await repo.patch_commission("com_pay_2", {"amount_owed": 60})
    assert patched.amount_owed == 60
    assert await repo.patch_commission("com_missing", {"amount_owed": 1}) is None


async def test_status_transitions_follow_the_expected_states(pg_session):
    repo = await _seed(pg_session)
    at = T0 + timedelta(days=2)
    approved = await repo.approve("com_pay_1", by="u_fin", at=at)
    assert approved.status == "approved" and approved.approved_by == "u_fin"
    assert await repo.approve("com_pay_1", by="u_fin", at=at) is None  # no longer pending
    paid = await repo.pay("com_pay_1", by="u_fin", paid_date="2026-12-01")
    # amount_paid copied from amount_owed server-side, as the Mongo pipeline update did.
    assert paid.status == "paid" and paid.amount_paid == 100 and paid.paid_by == "u_fin"
    assert await repo.pay("com_pay_1", by="u_fin", paid_date="2026-12-01") is None
    assert await repo.reject("com_pay_1", by="u_fin", at=at, reason="late") is None  # paid
    rejected = await repo.reject("com_ref_1", by="u_fin", at=at, reason="dup")
    assert rejected.status == "rejected" and rejected.rejection_reason == "dup"


async def test_deletes(pg_session):
    repo = await _seed(pg_session)
    await repo.create_commissions([_com("demo_com_1", is_test_data=True), _com("demo_com_2")])
    assert await repo.delete_commissions_with_id_prefix("demo_com") == 2
    assert await repo.delete_commission("com_plan") is True
    assert await repo.delete_commission("com_plan") is False
    assert await repo.delete_commissions([]) == 0
    assert await repo.delete_commissions(["com_pay_2", "nope"]) == 1
    assert await repo.delete_for_deals([]) == 0
    assert await repo.delete_for_deals(["deal_c_2"]) == 1
    await repo.create_commission(_com("com_t", is_test_data=True))
    assert await repo.delete_test_commissions() == 1
    assert await repo.count_commissions() == 1


async def test_commission_templates(pg_session):
    repo = CommissionTemplatesRepository(pg_session)
    base = {"tier1_percentage": 10, "tier2_percentage": 5, "tier3_percentage": 2.5,
            "cost_type": "percentage", "cost_default": 0, "created_at": T0, "updated_at": T0}
    await repo.create_template({"template_id": "ct_b", "name": "Bravo", **base})
    created = await repo.create_template({"template_id": "ct_a", "name": "Alpha", **base})
    assert created.is_active is True and created.tier3_percentage == 2.5
    assert [t.template_id for t in await repo.list_active_templates()] == ["ct_a", "ct_b"]
    assert (await repo.update_template("ct_a", {"name": "Alpha 2", "template_id": "x"})).name == "Alpha 2"
    assert await repo.update_template("ct_missing", {"name": "x"}) is None
    assert await repo.set_active("ct_b", False, at=T0) is True
    assert await repo.set_active("ct_missing", False, at=T0) is False
    pg_session.expire_all()
    assert [t.template_id for t in await repo.list_active_templates()] == ["ct_a"]
    assert (await repo.get_template("ct_b")).is_active is False
