"""Shared test constants for HTTP-integration tests.

Imported by test_distributors.py, test_hardware_material_requests.py, etc.
to avoid copy-pasted admin credentials across files.

Required environment variables for integration tests:
    TEST_ADMIN_EMAIL     — admin user email (defaults to support@simplimeta.io)
    TEST_ADMIN_PASSWORD  — admin user password (no default; tests should skip if unset)
"""

import os

import pytest
import pytest_asyncio

TEST_EMAIL = os.environ.get("TEST_ADMIN_EMAIL", "support@simplimeta.io")
TEST_PASSWORD = os.environ.get("TEST_ADMIN_PASSWORD", "")


# ---------------------------------------------------------------------------
# PostgreSQL test fixtures (Phase 0 — Postgres re-platform, plan §A11)
#
# These run repository/ORM tests against a REAL Postgres (never a mock). Two
# ways to provide one:
#   1. CI (primary):  set TEST_DATABASE_URL to a compose test database
#                     (docker-compose.test.yml).
#   2. Local (fallback): testcontainers spins an ephemeral pgvector container.
#
# If NEITHER is available (no TEST_DATABASE_URL and no Docker/testcontainers),
# the fixtures SKIP — they never fail. This keeps the existing mongomock-motor
# suite completely unaffected: those tests don't use these fixtures, and all
# heavy imports (sqlalchemy/alembic/testcontainers) live INSIDE the fixtures so
# merely importing this conftest never requires the new dependencies.
# ---------------------------------------------------------------------------


def _normalize_async_url(url: str) -> str:
    """Ensure the URL uses the asyncpg driver."""
    if url.startswith("postgresql+asyncpg://"):
        return url
    if url.startswith("postgresql://"):
        return url.replace("postgresql://", "postgresql+asyncpg://", 1)
    if url.startswith("postgres://"):
        return url.replace("postgres://", "postgresql+asyncpg://", 1)
    return url


@pytest.fixture(scope="session")
def pg_url():
    """Session-scoped Postgres URL: env-provided, else a testcontainer, else skip."""
    env_url = os.getenv("TEST_DATABASE_URL")
    if env_url:
        yield _normalize_async_url(env_url)
        return

    try:
        from testcontainers.postgres import PostgresContainer
    except Exception:
        pytest.skip(
            "Postgres unavailable: set TEST_DATABASE_URL or install testcontainers "
            "(+running Docker) to run the Postgres repository tests."
        )
        return

    try:
        with PostgresContainer("pgvector/pgvector:pg16", driver="asyncpg") as container:
            yield _normalize_async_url(container.get_connection_url())
    except Exception as exc:  # docker not running, image pull failed, etc.
        pytest.skip(f"Could not start Postgres testcontainer (Docker unavailable?): {exc}")


@pytest.fixture(scope="session")
def pg_migrated_url(pg_url):
    """Apply `alembic upgrade head` once per session against the ephemeral DB."""
    import pathlib

    from alembic import command
    from alembic.config import Config

    backend_dir = pathlib.Path(__file__).resolve().parents[1]
    os.environ["DATABASE_URL"] = pg_url  # env.py reads this

    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    command.upgrade(cfg, "head")

    yield pg_url


@pytest_asyncio.fixture
async def pg_session(pg_migrated_url):
    """Function-scoped AsyncSession with transaction-rollback-per-test isolation.

    Each test runs inside a transaction that is rolled back on teardown, so tests
    never see each other's writes and the schema is set up exactly once per
    session. For parallel CI (`pytest -n`), give each worker its own database or
    schema (see repositories/CONVENTIONS.md); Phase 0 ships single-worker.
    """
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

    engine = create_async_engine(pg_migrated_url)
    conn = await engine.connect()
    trans = await conn.begin()
    session = AsyncSession(bind=conn, expire_on_commit=False)
    try:
        yield session
    finally:
        await session.close()
        if trans.is_active:
            await trans.rollback()
        await conn.close()
        await engine.dispose()


@pytest_asyncio.fixture
async def pg_app_client(pg_session):
    """Factory for an HTTP client over a FastAPI app bound to ``pg_session`` (D42).

    Route tests reach Postgres the way production does: through the
    ``get_session`` dependency, overridden in ``app.dependency_overrides`` to
    yield the test's ``pg_session``. Nothing about the session is mocked, so
    the request runs real SQL inside the test's rolled-back transaction and
    the test can seed and inspect rows through the same session.

        client = await pg_app_client([(router, "/api/sales-ops")], user=user)
        resp = await client.post("/api/sales-ops/...", json={...})

    ``user`` overrides ``get_current_user``. ``overrides`` adds any further
    ``{dependency: callable}`` pairs. Mongo collections that are not migrated
    stay on whatever ``get_db`` the test patches.
    """
    import httpx
    from fastapi import FastAPI

    from auth_helper import get_current_user
    from db.session import get_session

    clients = []

    async def _session():
        # The test owns the transaction: no commit, no rollback here.
        yield pg_session

    async def make(routers, *, user=None, overrides=None):
        app = FastAPI()
        for router, prefix in routers:
            app.include_router(router, prefix=prefix)
        app.dependency_overrides[get_session] = _session
        if user is not None:
            app.dependency_overrides[get_current_user] = lambda: user
        app.dependency_overrides.update(overrides or {})
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test")
        clients.append(client)
        return client

    try:
        yield make
    finally:
        for client in clients:
            await client.aclose()


# ---------------------------------------------------------------------------
# Route-test helpers for tests ported onto Postgres (Phase 3a step 5, D42).
# Plain functions, imported with ``from conftest import ...``.
# ---------------------------------------------------------------------------


def _wire_body(body):
    """A Pydantic body goes over the wire as the client would send it: only
    the fields the test set, so PATCH semantics match the direct call."""
    if body is None or isinstance(body, (dict, list)):
        return body
    return body.model_dump(mode="json", exclude_unset=True)


async def request_route(make_client, routers, user, method, path, *,
                        body=None, params=None, overrides=None):
    """Send one request through a fresh app from ``pg_app_client``; return the response."""
    client = await make_client(routers, user=user, overrides=overrides)
    return await client.request(method, path, json=_wire_body(body), params=params)


async def call_route(make_client, routers, user, method, path, *,
                     body=None, params=None, overrides=None):
    """Like ``request_route`` but returns the JSON body. A 4xx/5xx is raised as
    ``HTTPException(status_code, detail)`` so assertions written against the
    direct handler call still hold after the port."""
    from fastapi import HTTPException

    resp = await request_route(make_client, routers, user, method, path,
                               body=body, params=params, overrides=overrides)
    if resp.status_code >= 400:
        try:
            detail = resp.json().get("detail")
        except ValueError:
            detail = resp.text
        raise HTTPException(status_code=resp.status_code, detail=detail)
    return resp.json()


async def seed_opportunity(pg_session, opportunity_id, **fields):
    """Insert one opportunity row through the repository (the Mongo-era tests
    stubbed ``db.opportunities.find_one``)."""
    from datetime import datetime, timezone

    from repositories.opportunities import OpportunitiesRepository

    now = datetime.now(timezone.utc)
    doc = {
        "opportunity_id": opportunity_id,
        "name": "Synth Opp",
        "account_id": "acc_synth",
        "opportunity_owner_id": "u_synth_owner",
        "lines_of_business": [],
        "created_at": now,
        "updated_at": now,
    }
    doc.update(fields)
    return await OpportunitiesRepository(pg_session).create_opportunity(doc)


async def seed_opportunities_from_fake(pg_session, db):
    """Copy every opportunity a Mongo-era fake ``db`` holds into Postgres.

    Understands the fakes the route tests use: a collection object keeping
    its documents in ``_docs`` or ``_rows``, or a ``find_one`` AsyncMock whose
    ``return_value`` is the one document (None = no opportunity)."""
    opps = getattr(db, "opportunities", None)
    docs = getattr(opps, "_docs", None)
    if docs is None:
        docs = getattr(opps, "_rows", None)
    if docs is None:
        found = getattr(getattr(opps, "find_one", None), "return_value", None)
        docs = [found] if isinstance(found, dict) else []
    for doc in docs:
        await seed_opportunity(pg_session, **doc)
