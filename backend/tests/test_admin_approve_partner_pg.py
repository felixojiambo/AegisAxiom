"""PUT /api/admin/partner-applications/{id}/approve against real Postgres (D46).

The route runs through the app with ``get_session`` overridden to yield the
test's ``pg_session`` (D42), so the user insert is real SQL.
"""
from types import SimpleNamespace

import pytest

import routes.admin as admin_routes
from repositories.partner_applications import PartnerApplicationsRepository
from repositories.users import UserRepository
from repositories.tenants import TenantRepository
from models import Tenant
from seeds.seed_tenants import SIMPLIMETA_ROOT_TENANT_ID

pytestmark = pytest.mark.asyncio

APP_ID = "papp_d46"
EMAIL = "partner.d46@aegisaxiom.test"


def _approver():
    return SimpleNamespace(user_id="user_d46_admin", tenant_id=None,
                           permissions=["partner_apps.approve"], role="admin")


async def test_approve_partner_creates_one_invited_user(pg_session, pg_app_client, monkeypatch):
    await TenantRepository(pg_session).create_tenant(Tenant(
        tenant_id=SIMPLIMETA_ROOT_TENANT_ID, name="Root", slug="root-d46",
        tenant_type="root", status="active"))
    await PartnerApplicationsRepository(pg_session).create_application({
        "application_id": APP_ID, "company_name": "D46 Co", "contact_name": "Dee Fortysix",
        "email": EMAIL, "status": "pending",
    })
    monkeypatch.setattr(admin_routes, "get_db", lambda: SimpleNamespace())
    client = await pg_app_client([(admin_routes.router, "/api/admin")], user=_approver())

    resp = await client.put(f"/api/admin/partner-applications/{APP_ID}/approve")

    assert resp.status_code == 200, resp.text
    user = await UserRepository(pg_session).get_user_by_email(EMAIL)
    assert user is not None and user.is_active is False
    app = await PartnerApplicationsRepository(pg_session).get_application(APP_ID)
    assert app.status == "approved"
