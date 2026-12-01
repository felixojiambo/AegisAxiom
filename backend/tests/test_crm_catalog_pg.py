"""Phase 3a step 5: the small 3a repositories against real Postgres.

Products, distributors (incl. the D26 ON DELETE SET NULL on products), dashboards
(widgets ``$push``/``$pull``), default resource types, partner applications and
SOW milestone templates (child rows replaced whole). Every method that has a
caller. Rolled-back ``pg_session``; nothing commits.
"""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import delete

from db.models.catalog import DistributorRow
from repositories.dashboards import DashboardsRepository
from repositories.distributors import DistributorsRepository, DuplicateDistributorName
from repositories.partner_applications import PartnerApplicationsRepository
from repositories.products import ProductsRepository
from repositories.resource_types import ResourceTypesRepository
from repositories.sow_milestone_templates import SowMilestoneTemplatesRepository

pytestmark = pytest.mark.asyncio

T0 = datetime(2026, 11, 1, tzinfo=timezone.utc)


def _dist(distributor_id, name, **kw):
    return {"distributor_id": distributor_id, "name": name, "created_at": T0, "updated_at": T0, **kw}


def _prod(product_id, sku, **kw):
    return {"product_id": product_id, "name": f"Product {product_id}", "sku": sku,
            "item_category": kw.pop("item_category", "hardware"), "created_at": T0, "updated_at": T0, **kw}


# ── distributors ──────────────────────────────────────────────────────────────


async def test_distributors(pg_session):
    repo = DistributorsRepository(pg_session)
    await repo.create_distributor(_dist("dist_b", "Bravo Supply", status="active"))
    created = await repo.create_distributor(_dist("dist_a", "Alpha Supply", status="inactive",
                                                  website="https://alpha.example.com"))
    assert created.distributor_id == "dist_a"
    assert (await repo.get_distributor("dist_a")).name == "Alpha Supply"
    assert await repo.get_distributor("dist_a", status="active") is None
    assert (await repo.get_distributor_by_name("Bravo Supply")).distributor_id == "dist_b"
    assert await repo.get_distributor_names(["dist_a", "dist_b", "x"]) == {
        "dist_a": "Alpha Supply", "dist_b": "Bravo Supply"}
    assert await repo.get_distributor_names(["dist_a", "dist_b"], status="active") == {"dist_b": "Bravo Supply"}
    assert await repo.get_distributor_names([]) == {}
    rows, total = await repo.list_distributors()
    assert total == 2 and [d.name for d in rows] == ["Alpha Supply", "Bravo Supply"]
    rows, total = await repo.list_distributors(status="active", offset=0, limit=10)
    assert total == 1 and rows[0].distributor_id == "dist_b"
    assert (await repo.update_distributor("dist_a", {"contact_phone": "555"})).contact_phone == "555"
    assert await repo.update_distributor("dist_missing", {"contact_phone": "1"}) is None
    assert await repo.set_status("dist_a", "active", at=T0) is True
    assert await repo.set_status("dist_missing", "active", at=T0) is False


async def test_distributor_name_is_unique_and_the_session_survives(pg_session):
    repo = DistributorsRepository(pg_session)
    await repo.create_distributor(_dist("dist_a", "Same Name"))
    with pytest.raises(DuplicateDistributorName):
        await repo.create_distributor(_dist("dist_b", "Same Name"))
    await repo.create_distributor(_dist("dist_c", "Other Name"))  # savepoint kept the tx usable
    with pytest.raises(DuplicateDistributorName):
        await repo.update_distributor("dist_c", {"name": "Same Name"})
    assert (await repo.get_distributor("dist_c")).name == "Other Name"


# ── products ──────────────────────────────────────────────────────────────────


async def test_products(pg_session):
    await DistributorsRepository(pg_session).create_distributor(_dist("dist_p", "Prod Dist"))
    repo = ProductsRepository(pg_session)
    await repo.create_product(_prod("prod_1", "SKU-1", distributor_id="dist_p", is_active=True))
    await repo.create_product(_prod("prod_2", "SKU-2", item_category="service", is_active=True))
    await repo.create_product(_prod("prod_3", "SKU-1", is_active=False))
    assert (await repo.get_product("prod_1")).sku == "SKU-1"
    assert {p.product_id for p in await repo.get_products_by_ids(["prod_1", "prod_3"])} == {"prod_1", "prod_3"}
    assert await repo.get_products_by_ids([]) == []
    assert (await repo.get_active_by_sku("SKU-1")).product_id == "prod_1"
    assert await repo.get_active_by_sku("SKU-1", exclude_product_id="prod_1") is None
    assert len(await repo.list_products()) == 3
    assert {p.product_id for p in await repo.list_active_products()} == {"prod_1", "prod_2"}
    assert [p.product_id for p in await repo.list_active_products(item_category="service")] == ["prod_2"]
    assert await repo.count_active_for_distributor("dist_p") == 1
    assert (await repo.update_product("prod_2", {"name": "Renamed", "product_id": "x"})).name == "Renamed"
    assert await repo.update_product("prod_missing", {"name": "x"}) is None
    assert await repo.delete_products_with_sku_prefixes(["SKU-1"]) == 2


async def test_distributor_delete_sets_product_distributor_null(pg_session):
    """D26: products.distributor_id ON DELETE SET NULL (declared behaviour change)."""
    await DistributorsRepository(pg_session).create_distributor(_dist("dist_gone", "Gone"))
    repo = ProductsRepository(pg_session)
    await repo.create_product(_prod("prod_orphan", "SKU-O", distributor_id="dist_gone"))
    await pg_session.execute(delete(DistributorRow).where(DistributorRow.distributor_id == "dist_gone"))
    pg_session.expire_all()
    assert (await repo.get_product("prod_orphan")).distributor_id is None


# ── dashboards ────────────────────────────────────────────────────────────────


def _widget(widget_id):
    return {"widget_id": widget_id, "widget_type": "kpi", "title": f"Widget {widget_id}"}


def _dash(dashboard_id, user_id, order, **kw):
    return {"dashboard_id": dashboard_id, "user_id": user_id, "name": f"Dash {dashboard_id}",
            "order": order, "created_at": T0, "updated_at": T0, **kw}


async def test_dashboards(pg_session):
    repo = DashboardsRepository(pg_session)
    assert await repo.max_order_for_user("u_d") == -1
    await repo.create_dashboard(_dash("dash_2", "u_d", 1, is_default=True))
    created = await repo.create_dashboard(_dash("dash_1", "u_d", 0, is_default=True, is_test_data=True,
                                                widgets=[_widget("w1")]))
    assert created.widgets[0].widget_id == "w1"
    await repo.create_dashboard(_dash("dash_other", "u_other", 0))
    assert await repo.max_order_for_user("u_d") == 1
    assert [d.dashboard_id for d in await repo.list_dashboards_for_user("u_d")] == ["dash_1", "dash_2"]
    assert await repo.get_dashboard("dash_1", user_id="u_other") is None
    assert (await repo.get_dashboard("dash_1", user_id="u_d")).dashboard_id == "dash_1"
    assert await repo.clear_default("u_d", except_dashboard_id="dash_1") == 1
    pg_session.expire_all()
    assert (await repo.get_dashboard("dash_2")).is_default is False
    assert (await repo.get_dashboard("dash_1")).is_default is True
    assert await repo.update_dashboard("dash_1", {"name": "x"}, user_id="u_other") is None
    up = await repo.update_dashboard("dash_1", {"name": "Main", "user_id": "u_hijack"}, user_id="u_d")
    assert up.name == "Main" and up.user_id == "u_d"


async def test_dashboard_widgets_push_pull_and_delete(pg_session):
    repo = DashboardsRepository(pg_session)
    await repo.create_dashboard(_dash("dash_w", "u_d", 0, is_test_data=True))
    assert await repo.add_widget("dash_w", _widget("w1"), user_id="u_d") is True
    assert await repo.add_widget("dash_w", _widget("w2")) is True
    assert await repo.add_widget("dash_w", _widget("w3"), user_id="u_other") is False
    assert await repo.remove_widget("dash_w", "w1", user_id="u_d") is True
    pg_session.expire_all()
    widgets = (await repo.get_dashboard("dash_w")).widgets
    assert [w.widget_id for w in widgets] == ["w2"]
    assert await repo.delete_dashboard("dash_w", user_id="u_other") is False
    assert await repo.delete_dashboard("dash_w", user_id="u_d") is True
    await repo.create_dashboard(_dash("dash_t", "u_d", 0, is_test_data=True))
    assert await repo.delete_test_dashboards() == 1


# ── default resource types ────────────────────────────────────────────────────


async def test_resource_types(pg_session):
    repo = ResourceTypesRepository(pg_session)
    base = {"created_at": T0, "updated_at": T0}
    await repo.create_resource_types([
        {"name": "Engineer", "sell_rate": 150, "is_active": True, **base},
        {"name": "Architect", "sell_rate": 220, "is_active": False, **base},
    ])
    await repo.create_resource_type({"name": "Tech", "sell_rate": 90, **base})
    assert [r.name for r in await repo.list_resource_types()] == ["Architect", "Engineer", "Tech"]
    assert len(await repo.list_resource_types(limit=1)) == 1
    assert await repo.count_resource_types() == 3
    assert (await repo.get_resource_type("Architect")).sell_rate == 220
    assert await repo.get_resource_type("Architect", active_only=True) is None
    assert (await repo.update_resource_type("Tech", {"sell_rate": 95, "name": "x"})).sell_rate == 95
    assert await repo.update_resource_type("Missing", {"sell_rate": 1}) is None
    assert await repo.delete_resource_type("Tech") is True
    assert await repo.delete_resource_type("Tech") is False


# ── partner applications ──────────────────────────────────────────────────────


async def test_partner_applications(pg_session):
    repo = PartnerApplicationsRepository(pg_session)
    for i, status in enumerate(("pending", "pending", "approved")):
        await repo.create_application({
            "application_id": f"papp_{i}", "company_name": f"Co {i}", "contact_name": f"C {i}",
            "email": f"p{i}@x.test", "status": status, "applied_at": T0 + timedelta(days=i)})
    assert (await repo.get_application("papp_1")).company_name == "Co 1"
    assert (await repo.get_application_by_email("p2@x.test")).application_id == "papp_2"
    assert [a.application_id for a in await repo.list_applications()] == ["papp_2", "papp_1", "papp_0"]
    assert await repo.count_by_status("pending") == 2
    at = T0 + timedelta(days=5)
    assert await repo.review("papp_0", status="rejected", reviewed_by="u_adm", at=at,
                             notes="no", set_notes=True) is True
    assert await repo.review("papp_1", status="approved", reviewed_by="u_adm", at=at) is True
    assert await repo.review("papp_missing", status="approved", reviewed_by="u", at=at) is False
    pg_session.expire_all()
    rejected = await repo.get_application("papp_0")
    assert (rejected.status, rejected.notes, rejected.reviewed_by) == ("rejected", "no", "u_adm")
    assert (await repo.get_application("papp_1")).notes is None
    assert await repo.delete_application("papp_2") is True
    assert await repo.delete_application("papp_2") is False
    assert await repo.get_application("papp_2") is None


# ── SOW milestone templates ───────────────────────────────────────────────────


def _tpl(template_id, name, lob, **kw):
    return {"template_id": template_id, "template_name": name, "line_of_business": lob,
            "created_at": T0, "updated_at": T0, **kw}


async def test_sow_milestone_templates(pg_session):
    repo = SowMilestoneTemplatesRepository(pg_session)
    created = await repo.create_template(_tpl("tpl_b", "Beta", "professional_services", milestones=[
        {"milestone_name": "Kickoff", "bullets": [{"bullet_text": "Agenda", "estimated_hours": 2}]},
        {"milestone_name": "Delivery", "bullets": []},
    ]))
    assert [m.milestone_name for m in created.milestones] == ["Kickoff", "Delivery"]
    await repo.create_template(_tpl("tpl_a", "Alpha", "field_services", is_active=False))
    assert (await repo.get_template("tpl_b")).template_name == "Beta"
    assert (await repo.get_template_by_name("Alpha")).template_id == "tpl_a"
    assert await repo.get_template_by_name("Alpha", exclude_template_id="tpl_a") is None
    assert [t.template_id for t in await repo.list_templates()] == ["tpl_a", "tpl_b"]
    assert [t.template_id for t in await repo.list_templates(line_of_business="field_services")] == ["tpl_a"]
    assert [t.template_id for t in await repo.list_templates(is_active=True)] == ["tpl_b"]
    # Replacing milestones whole must not trip uq_(template_id, ord).
    updated = await repo.update_template("tpl_b", {"milestones": [
        {"milestone_name": "Plan"}, {"milestone_name": "Build"}, {"milestone_name": "Close"}],
        "description": "v2", "template_id": "ignored"})
    assert [m.milestone_name for m in updated.milestones] == ["Plan", "Build", "Close"]
    assert updated.description == "v2" and updated.template_id == "tpl_b"
    assert await repo.update_template("tpl_missing", {"description": "x"}) is None
    assert await repo.set_active("tpl_a", True, at=T0) is True
    assert await repo.set_active("tpl_missing", True, at=T0) is False
