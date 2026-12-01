"""
Cleanup all test/seed data from the AEGISAXIOM-1 database.
Covers ALL collections that seed_all.py populates plus legacy demo data.

Run:  cd backend && python cleanup_seed.py
"""
import asyncio
from motor.motor_asyncio import AsyncIOMotorClient
import os

# Every collection that may contain is_test_data: True documents
TEST_DATA_COLLECTIONS = [
    "users",
    "contractor_businesses",
    "accounts",
    "contacts",
    "opportunities",
    "deals",
    "contracts",
    "projects",
    "pm_projects",
    "time_entries",
    "commissions",
    "invoices",
    "ap_bills",
    "field_jobs",
    "dashboards",
    "opportunity_resource_assignments",
    "opportunity_line_items",
    "job_activity",
    "account_operating_hours",
    "site_profiles",
]

# Collections cleaned by linkage (no is_test_data flag)
PM_LINKED_COLLECTIONS = ["pm_milestones", "pm_tasks"]

# Deterministic PM project IDs used by seed_all.py
SEED_PM_PROJECT_IDS = [f"pmproj_test_{i:03d}" for i in range(1, 4)]


async def _cleanup_pg() -> tuple[dict, dict]:
    """Postgres side (Phase 3 D28): test users (2a) + Phase 3a test rows, then the
    legacy demo rows by id prefix. One transaction. Returns (test counts, demo counts)."""
    from db.session import get_sessionmaker
    from repositories.accounts import AccountsRepository
    from repositories.commissions import CommissionsRepository
    from repositories.deals import DealsRepository
    from repositories.users import UserRepository
    from seeds.seed_all import _clean_pg

    # seed_all._clean_pg runs its own transaction (accounts/contacts/opportunities/
    # deals/commissions/dashboards); the rest goes in a second one.
    counts = await _clean_pg()
    demo: dict = {}
    async with get_sessionmaker()() as pg:
        async with pg.begin():
            users = UserRepository(pg)
            test_users = await users.list_users(is_test_data=True, limit=100000)
            n = 0
            for u in test_users:
                n += int(await users.delete_user(u.user_id))
            counts["users"] = n
            demo["commissions"] = await CommissionsRepository(pg).delete_commissions_with_id_prefix("comm_demo")
            demo["deals"] = await DealsRepository(pg).delete_deals_with_id_prefix("deal_demo")
            demo["accounts"] = await AccountsRepository(pg).delete_accounts_with_id_prefix("acc_demo")
    return counts, demo


async def _pg_remaining() -> dict:
    from db.session import get_sessionmaker
    from repositories.accounts import AccountsRepository
    from repositories.commissions import CommissionsRepository
    from repositories.contacts import ContactsRepository
    from repositories.deals import DealsRepository
    from repositories.opportunities import OpportunitiesRepository
    from repositories.users import UserRepository

    async with get_sessionmaker()() as pg:
        return {
            "users": await UserRepository(pg).count_users(),
            "accounts": await AccountsRepository(pg).count_accounts(),
            "contacts": await ContactsRepository(pg).count_contacts(),
            "opportunities": await OpportunitiesRepository(pg).count_opportunities(include_deleted=True),
            "deals": await DealsRepository(pg).count_deals(),
            "commissions": await CommissionsRepository(pg).count_commissions(),
        }


async def cleanup():
    from db.migrated_collections import migrated_in

    client = AsyncIOMotorClient(os.environ.get("MONGO_URL", "mongodb://localhost:27017"))
    db = client[os.environ.get("DB_NAME", "test_database")]

    print("Cleaning test data (is_test_data: True)...\n")
    total_deleted = 0

    # 0. Migrated collections live in Postgres (users: 2a; Phase 3a CRM): repositories.
    pg_counts, pg_demo = await _cleanup_pg()
    for coll, n in pg_counts.items():
        if n:
            print(f"  {coll} (postgres): deleted {n}")
            total_deleted += n
    for coll, n in pg_demo.items():
        if n:
            print(f"  {coll} (postgres): deleted {n} legacy demo rows")
            total_deleted += n

    # 1. Collections with is_test_data flag (still on Mongo; registry collections skipped)
    for coll in TEST_DATA_COLLECTIONS:
        if migrated_in(coll) is not None:
            continue
        result = await db[coll].delete_many({"is_test_data": True})
        if result.deleted_count > 0:
            print(f"  {coll}: deleted {result.deleted_count}")
            total_deleted += result.deleted_count

    # 2. PM milestones & tasks (cleaned by project_id linkage)
    for coll in PM_LINKED_COLLECTIONS:
        result = await db[coll].delete_many({"project_id": {"$in": SEED_PM_PROJECT_IDS}})
        if result.deleted_count > 0:
            print(f"  {coll}: deleted {result.deleted_count}")
            total_deleted += result.deleted_count

    # 3. Legacy demo data still on Mongo (acc_demo*/deal_demo*/comm_demo* went in step 0)
    legacy = [
        ("invoices", "invoice_id", "^inv_demo"),
        ("field_jobs", "job_id", "^job_demo"),
    ]
    for coll, field, pattern in legacy:
        r = await db[coll].delete_many({field: {"$regex": pattern}})
        if r.deleted_count:
            print(f"  {coll}: deleted {r.deleted_count} legacy demo docs")
            total_deleted += r.deleted_count

    print(f"\nTotal deleted: {total_deleted}")

    # 4. Show remaining counts
    print("\n--- Remaining counts ---")
    all_collections = sorted(set(TEST_DATA_COLLECTIONS + PM_LINKED_COLLECTIONS + [
        "field_jobs", "jobs", "tasks", "commissions", "invoices",
    ]))
    for coll in all_collections:
        if migrated_in(coll) is not None:
            continue
        c = await db[coll].count_documents({})
        if c > 0:
            print(f"  {coll}: {c}")
    for coll, c in (await _pg_remaining()).items():
        if c > 0:
            print(f"  {coll} (postgres): {c}")

    print("\nDone.")


asyncio.run(cleanup())
