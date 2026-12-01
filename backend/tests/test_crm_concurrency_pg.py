"""Phase 3a step 5: CAS and counter races against real Postgres (plan §A6).

Each race needs COMMITTED rows and SEPARATE connections, so this file builds its
own engine/sessions from ``pg_migrated_url`` instead of the rolled-back
``pg_session`` (the pattern of ``test_platform_core_concurrency_pg.py``). Rows are
committed under ids that no other test uses, and every test deletes them.

Covered: the D3 commission transitions (approve / pay / reject), the opportunity
stage CAS behind mark-client-sent, soft-delete / restore, D4 tracking numbers
(no collision under concurrent allocators) and concurrent JSONB appends (no lost
update, which a read-modify-write would allow).
"""
import asyncio
from datetime import datetime, timezone

import pytest
import pytest_asyncio
from sqlalchemy import delete, text

from db.models.commissions import CommissionRow
from db.models.crm import OpportunityRow
from repositories.commissions import CommissionsRepository
from repositories.opportunities import OpportunitiesRepository

pytestmark = pytest.mark.asyncio

RACERS = 8
NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)


@pytest_asyncio.fixture
async def sessionmaker_pg(pg_migrated_url):
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

    engine = create_async_engine(pg_migrated_url, pool_size=RACERS + 2, max_overflow=4)
    maker = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    try:
        yield maker
    finally:
        await engine.dispose()


async def _race(maker, fn, n=RACERS):
    """Run ``fn(repo_session)`` n times concurrently, each in its own committed tx."""
    async def one():
        async with maker() as s:
            out = await fn(s)
            await s.commit()
            return out
    return await asyncio.gather(*(one() for _ in range(n)))


# ── commissions (D3) ──────────────────────────────────────────────────────────


@pytest_asyncio.fixture
async def commission(sessionmaker_pg):
    cid = "com_race_d3"
    async with sessionmaker_pg() as s:
        await CommissionsRepository(s).create_commission({
            "commission_id": cid, "deal_id": "deal_race", "status": "pending",
            "amount_owed": 120, "created_at": NOW})
        await s.commit()
    try:
        yield cid
    finally:
        async with sessionmaker_pg() as s:
            await s.execute(delete(CommissionRow).where(CommissionRow.commission_id == cid))
            await s.commit()


async def test_approve_race_has_one_winner(sessionmaker_pg, commission):
    results = await _race(sessionmaker_pg, lambda s: CommissionsRepository(s).approve(
        commission, by="u_fin", at=NOW))
    winners = [r for r in results if r is not None]
    assert len(winners) == 1 and winners[0].status == "approved"


async def test_pay_race_has_one_winner_and_copies_amount(sessionmaker_pg, commission):
    async with sessionmaker_pg() as s:
        await CommissionsRepository(s).approve(commission, by="u_fin", at=NOW)
        await s.commit()
    results = await _race(sessionmaker_pg, lambda s: CommissionsRepository(s).pay(
        commission, by="u_fin", paid_date="2026-12-01"))
    winners = [r for r in results if r is not None]
    assert len(winners) == 1 and winners[0].amount_paid == 120


async def test_reject_race_has_one_winner(sessionmaker_pg, commission):
    results = await _race(sessionmaker_pg, lambda s: CommissionsRepository(s).reject(
        commission, by="u_fin", at=NOW, reason="dup"))
    assert len([r for r in results if r is not None]) == 1


async def test_approve_against_reject_never_approves_a_rejected_row(sessionmaker_pg, commission):
    """Mixed race: whatever the interleaving, the end state is reachable by some
    serial order (approve may precede reject; nothing approves after a reject)."""
    async def approve(s):
        return ("approve", await CommissionsRepository(s).approve(commission, by="u", at=NOW))

    async def reject(s):
        return ("reject", await CommissionsRepository(s).reject(commission, by="u", at=NOW, reason="r"))

    async def one(fn):
        async with sessionmaker_pg() as s:
            out = await fn(s)
            await s.commit()
            return out

    results = await asyncio.gather(*(one(approve if i % 2 else reject) for i in range(RACERS)))
    async with sessionmaker_pg() as s:
        final = await CommissionsRepository(s).get_commission(commission)
    rejects = [r for kind, r in results if kind == "reject" and r is not None]
    approves = [r for kind, r in results if kind == "approve" and r is not None]
    assert final.status == "rejected" and len(rejects) == 1 and len(approves) <= 1


# ── opportunities: stage CAS, soft delete, D4, JSONB ──────────────────────────


@pytest_asyncio.fixture
async def opportunity(sessionmaker_pg):
    oid = "opp_race_cas"
    async with sessionmaker_pg() as s:
        await OpportunitiesRepository(s).create_opportunity({
            "opportunity_id": oid, "name": "Race", "account_id": "acc_race",
            "opportunity_owner_id": "u_race", "stage": "proposal_development",
            "created_at": NOW, "updated_at": NOW})
        await s.commit()
    try:
        yield oid
    finally:
        async with sessionmaker_pg() as s:
            await s.execute(delete(OpportunityRow).where(OpportunityRow.opportunity_id == oid))
            await s.commit()


async def test_stage_cas_has_one_winner(sessionmaker_pg, opportunity):
    results = await _race(sessionmaker_pg, lambda s: OpportunitiesRepository(s).set_stage(
        opportunity, "proposal_sent", expected_stage="proposal_development"))
    assert results.count(True) == 1


async def test_soft_delete_and_restore_races_have_one_winner(sessionmaker_pg, opportunity):
    deleted = await _race(sessionmaker_pg, lambda s: OpportunitiesRepository(s).soft_delete(
        opportunity, deleted_by="u", at=NOW))
    assert deleted.count(True) == 1
    restored = await _race(sessionmaker_pg, lambda s: OpportunitiesRepository(s).restore(opportunity))
    assert restored.count(True) == 1


async def test_concurrent_note_appends_are_not_lost(sessionmaker_pg, opportunity):
    counter = iter(range(RACERS))

    async def add(s):
        i = next(counter)
        return await OpportunitiesRepository(s).add_note(opportunity, {"note_id": f"n{i}"})

    assert all(await _race(sessionmaker_pg, add))
    async with sessionmaker_pg() as s:
        notes = (await OpportunitiesRepository(s).get_opportunity(opportunity)).notes
    assert sorted(n["note_id"] for n in notes) == sorted(f"n{i}" for i in range(RACERS))


async def test_tracking_numbers_never_collide_under_concurrency(sessionmaker_pg):
    """D4: concurrent allocators for one year get distinct, gap-free numbers."""
    year = 2099
    async with sessionmaker_pg() as s:
        await s.execute(text("DELETE FROM opportunity_counters WHERE year = :y"), {"y": year})
        await s.commit()
    try:
        numbers = await _race(sessionmaker_pg, lambda s: OpportunitiesRepository(s).allocate_tracking_number(
            year=year), n=RACERS * 2)
        assert len(set(numbers)) == RACERS * 2
        assert sorted(numbers) == [f"OPP-{year}-{i:06d}" for i in range(1, RACERS * 2 + 1)]
    finally:
        async with sessionmaker_pg() as s:
            await s.execute(text("DELETE FROM opportunity_counters WHERE year = :y"), {"y": year})
            await s.commit()
