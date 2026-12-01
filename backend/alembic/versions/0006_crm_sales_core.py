"""CRM & Sales core (Phase 3a)

Creates accounts, contacts, deals, opportunities, opportunity_counters,
partner_applications, distributors, products, default_resource_types,
sow_milestone_templates (+ sow_milestone_template_milestones), commissions,
commission_templates and dashboards.

Derived from the Phase 3a census (``.claude/plans/phase3a-census.md``), not from
the plan sketch: the columns are the union of every key any writer stores (D24,
``phase3a-writer-keys.json`` / ``phase3a-columns.txt``), and the constraints follow
the stored Pydantic models. Highlights:

  * String ids stay TEXT primary keys (CLAUDE.md §3). ``default_resource_types``
    is keyed on ``name``; ``opportunity_counters`` on the integer ``year`` (D4).
  * ``commissions`` holds three document kinds plus an indexed ``kind``
    discriminator (D25; rule in ``db/models/commissions.py``).
  * Foreign keys (D26): ``deals.account_id`` ON DELETE CASCADE (mirrors the
    existing code cascade); the column is nullable (D41: a Zoho deal
    with no account stores NULL) and ``products.distributor_id`` ON DELETE SET NULL
    (behaviour change, declared at step 6). Every other FK is deferred.
  * JSONB for opaque arrays and objects (§A3): opportunity notes, attachments,
    call_recordings and lines_of_business; deal Zoho enrichment lists and
    deal_types; dashboard widgets; product pricing objects; commission
    tiers/totals; milestone bullets.
  * §A4 trigram GIN on every column a former ``$regex`` reached: contacts
    first_name/last_name/name/email/title, opportunities
    name/account_name/description.
  * The Mongo indexes this replaces (``server.py`` startup block, §A7) are
    carried over where the column still exists.
    ``distributors (deleted_at, status)`` is retired: no writer sets
    ``deleted_at``.

Revision ID: 0006_crm_sales_core
Revises: 0005_platform_core_rbac
Create Date: 2026-11-28

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0006_crm_sales_core"
down_revision: Union[str, None] = "0005_platform_core_rbac"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

JSONB = postgresql.JSONB


def _t(name, nullable=True, **kw):
    return sa.Column(name, sa.Text(), nullable=nullable, **kw)


def _f(name, nullable=True, **kw):
    return sa.Column(name, sa.Float(), nullable=nullable, **kw)


def _m(name, nullable=True, **kw):
    # Money (Phase 3 D36): exact NUMERIC, unscaled so no stored value is rounded.
    return sa.Column(name, sa.Numeric(), nullable=nullable, **kw)


def _b(name, default=None, nullable=False):
    if default is None:
        return sa.Column(name, sa.Boolean(), nullable=True)
    return sa.Column(name, sa.Boolean(), nullable=nullable, server_default=default)


def _ts(name, nullable=True):
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        nullable=nullable,
        server_default=None if nullable else sa.func.now(),
    )


def _j(name, nullable=True, default=None):
    return sa.Column(name, JSONB(), nullable=nullable, server_default=default)


def _trgm(table, *cols):
    for col in cols:
        op.create_index(
            f"ix_{table}_{col}_trgm", table, [col],
            postgresql_using="gin", postgresql_ops={col: "gin_trgm_ops"},
        )


def upgrade() -> None:
    # ── accounts ────────────────────────────────────────────────────────────
    op.create_table(
        "accounts",
        _t("account_id", primary_key=True, nullable=False),
        _t("name", nullable=False),
        _t("account_type", nullable=False, server_default="company"),
        _t("email"), _t("phone"), _t("website"), _t("address"), _t("industry"),
        _t("assigned_sales_rep_id"), _t("assigned_sales_rep_name"),
        _t("assigned_agent_id"), _t("assigned_agent_name"),
        _t("zoho_account_id"), _t("qbo_customer_id"),
        _b("is_partner", "false"),
        _t("partner_tier"), _ts("partner_since"), _f("partner_commission_rate"),
        sa.Column("partner_active_deals_count", sa.Integer(), nullable=True),
        _m("partner_total_revenue"),
        _t("partner_status"),
        _t("partnership_status"), _ts("partnership_signed_date"), _f("commission_rate"),
        _t("created_by"), _t("source"),
        _t("account_owner_zoho_id"), _t("account_owner_name"), _t("account_owner_email"),
        _t("account_manager_zoho_id"), _t("account_manager_name"), _t("account_manager_email"),
        _b("is_test_data", "false"),
        _ts("created_at", nullable=False),
    )
    op.create_index("ix_accounts_zoho_account_id", "accounts", ["zoho_account_id"],
                    postgresql_where=sa.text("zoho_account_id IS NOT NULL"))
    op.create_index("ix_accounts_assigned_sales_rep_id", "accounts", ["assigned_sales_rep_id"])
    op.create_index("ix_accounts_name", "accounts", ["name"])
    # opportunities._SELECTABLE_PARTNER_FILTER
    op.create_index("ix_accounts_partner_select", "accounts",
                    ["account_type", "is_partner", "partnership_status"])

    # ── contacts (no FK: delete_account leaves contacts, D26) ───────────────
    op.create_table(
        "contacts",
        _t("contact_id", primary_key=True, nullable=False),
        _t("account_id", nullable=False), _t("account_name"),
        _t("first_name", nullable=False), _t("last_name", nullable=False), _t("name"),
        _t("email"), _t("phone"), _t("mobile_phone"), _t("title"), _t("department"),
        _t("linkedin_url"), _t("preferred_contact_method"),
        _b("is_primary", "false"), _b("is_active", "true"),
        _t("linked_user_id"), _t("source", nullable=False, server_default="local"),
        _t("zoho_contact_id"), _t("notes"),
        _t("assigned_sales_rep_id"), _t("assigned_sales_rep_name"),
        # D39/D40: no assigned_agent_id / probability / description / zoho_deal_id
        # (no contact writer stores them)
        _b("is_test_data", "false"),
        _ts("created_at", nullable=False), _ts("updated_at"),
    )
    op.create_index("ix_contacts_account_id", "contacts", ["account_id"])
    op.create_index("ix_contacts_last_name", "contacts", ["last_name"])
    _trgm("contacts", "first_name", "last_name", "name", "email", "title")

    # ── deals (account_id CASCADE, D26) ─────────────────────────────────────
    op.create_table(
        "deals",
        _t("deal_id", primary_key=True, nullable=False),
        _t("name", nullable=False),
        sa.Column("account_id", sa.Text(),
                  sa.ForeignKey("accounts.account_id", ondelete="CASCADE",
                                name="fk_deals_account_id_accounts"),
                  nullable=True),  # D41: NULL = Zoho deal with no account
        _t("account_name"),
        _t("stage", nullable=False, server_default="Prospecting"),
        _m("amount", nullable=False, server_default="0"),
        _t("close_date"),
        _t("deal_owner_id", nullable=False), _t("deal_owner_name"),
        _t("deal_owner_email"), _t("deal_owner_zoho_id"),
        _t("assigned_sales_rep_id"), _t("assigned_sales_rep_name"), _t("assigned_agent_id"),
        _t("agent_of_record_id"), _t("agent_of_record_name"),
        sa.Column("probability", sa.Integer(), nullable=False, server_default="0"),
        _t("description"), _j("deal_types"), _t("source"),
        _t("commission_payment_method"), _t("converted_from_opportunity_id"),
        _t("commission_id"), _t("commission_plan_id"),
        _t("zoho_deal_id"), _ts("zoho_synced_at"), _ts("enriched_at"),
        _j("zoho_notes"), _j("zoho_attachments"), _j("pandadoc_documents"),
        _b("is_test_data", "false"),
        _ts("created_at", nullable=False),
    )
    op.create_index("ix_deals_account_id", "deals", ["account_id"])
    op.create_index("ix_deals_deal_owner_id", "deals", ["deal_owner_id"])
    op.create_index("ix_deals_assigned_sales_rep_id", "deals", ["assigned_sales_rep_id"],
                    postgresql_where=sa.text("assigned_sales_rep_id IS NOT NULL"))
    op.create_index("ix_deals_zoho_deal_id", "deals", ["zoho_deal_id"],
                    postgresql_where=sa.text("zoho_deal_id IS NOT NULL"))
    op.create_index("ix_deals_created_at", "deals", [sa.text("created_at DESC")])
    op.create_index("ix_deals_stage", "deals", ["stage"])

    # ── opportunities (no FK, D26) ──────────────────────────────────────────
    op.create_table(
        "opportunities",
        _t("opportunity_id", primary_key=True, nullable=False),
        _t("tracking_number"),
        _t("name", nullable=False),
        _t("account_id", nullable=False), _t("account_name"),
        _t("contact_id"), _t("contact_name"),
        _t("agent_of_record_id"), _t("agent_of_record_name"),
        _t("description"), _t("desired_proposal_date"), _t("close_date"),
        _t("priority", nullable=False, server_default="medium"),
        _t("assigned_sales_ops_id"), _t("assigned_sales_ops_name"),
        _m("amount", nullable=False, server_default="0"),
        _t("stage", nullable=False, server_default="prospect_opp"),
        _t("commission_payment_method"),
        _j("lines_of_business", nullable=False, default="[]"),
        _t("sales_ops_stage"),
        _t("opportunity_owner_id", nullable=False), _t("opportunity_owner_name"),
        _t("converted_to_deal_id"), _ts("converted_at"),
        _j("notes", nullable=False, default="[]"),
        _j("attachments", nullable=False, default="[]"),
        _j("call_recordings", nullable=False, default="[]"),
        _b("is_test_data", "false"),
        _ts("created_at", nullable=False), _ts("updated_at", nullable=False),
        _ts("deleted_at"), _t("deleted_by"),
        sa.UniqueConstraint("tracking_number", name="uq_opportunities_tracking_number"),
    )
    op.create_index("ix_opportunities_owner_id", "opportunities", ["opportunity_owner_id"])
    op.create_index("ix_opportunities_account_id", "opportunities", ["account_id"])
    op.create_index("ix_opportunities_stage", "opportunities", ["stage"])
    op.create_index("ix_opportunities_live_created_at", "opportunities",
                    [sa.text("created_at DESC")], postgresql_where=sa.text("deleted_at IS NULL"))
    _trgm("opportunities", "name", "account_name", "description")

    # ── opportunity_counters (per-year, D4) ─────────────────────────────────
    op.create_table(
        "opportunity_counters",
        sa.Column("year", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("seq", sa.BigInteger(), nullable=False),
    )

    # ── partner_applications ────────────────────────────────────────────────
    op.create_table(
        "partner_applications",
        _t("application_id", primary_key=True, nullable=False),
        _t("company_name", nullable=False), _t("contact_name", nullable=False),
        _t("email", nullable=False), _t("phone"), _t("website"), _t("business_description"),
        _j("services_interested"),
        _t("status", nullable=False, server_default="pending"),
        _ts("applied_at", nullable=False), _ts("reviewed_at"), _t("reviewed_by"), _t("notes"),
    )
    op.create_index("ix_partner_applications_status", "partner_applications", ["status"])
    op.create_index("ix_partner_applications_email", "partner_applications", ["email"])
    op.create_index("ix_partner_applications_applied_at", "partner_applications",
                    [sa.text("applied_at DESC")])

    # ── distributors ────────────────────────────────────────────────────────
    op.create_table(
        "distributors",
        _t("distributor_id", primary_key=True, nullable=False),
        _t("name", nullable=False),
        _t("contact_name"), _t("contact_email"), _t("contact_phone"), _t("website"), _t("notes"),
        _t("status", nullable=False, server_default="active"),
        _ts("created_at", nullable=False), _ts("updated_at", nullable=False),
        sa.UniqueConstraint("name", name="uq_distributors_name"),
    )

    # ── products (distributor_id SET NULL, D26) ─────────────────────────────
    op.create_table(
        "products",
        _t("product_id", primary_key=True, nullable=False),
        _t("name", nullable=False),
        _t("description", nullable=False, server_default=""),
        _t("sku", nullable=False),
        _t("product_type"),
        _t("item_category", nullable=False),
        _j("retail_pricing"), _j("msp_pricing"),
        _m("cost_monthly", nullable=False, server_default="0"),
        _m("cost_one_time", nullable=False, server_default="0"),
        sa.Column("distributor_id", sa.Text(),
                  sa.ForeignKey("distributors.distributor_id", ondelete="SET NULL",
                                name="fk_products_distributor_id_distributors"),
                  nullable=True),
        _t("distributor_sku"),
        _b("is_active", "true"),
        _b("is_test_data"),
        _t("item_type"), _t("recurrency"), _j("contractor_pricing"),
        _t("created_by_contractor_business_id"), _t("created_by_contractor_business_name"),
        _t("approval_status"), _t("approved_by"), _ts("approved_date"),
        _t("created_at", nullable=False), _t("updated_at", nullable=False),
    )
    op.create_index("ix_products_product_type", "products", ["product_type"])
    op.create_index("ix_products_distributor_id", "products", ["distributor_id"])
    op.create_index("ix_products_sku", "products", ["sku"])

    # ── default_resource_types (keyed on name) ──────────────────────────────
    op.create_table(
        "default_resource_types",
        _t("name", primary_key=True, nullable=False),
        _m("sell_rate", nullable=False),
        _t("description"),
        _b("is_active", "true"),
        _ts("created_at", nullable=False), _ts("updated_at", nullable=False),
    )
    op.create_index("ix_default_resource_types_sell_rate", "default_resource_types", ["sell_rate"])

    # ── sow_milestone_templates (+ milestones child; bullets JSONB, §A3) ────
    op.create_table(
        "sow_milestone_templates",
        _t("template_id", primary_key=True, nullable=False),
        _t("template_name", nullable=False), _t("description"),
        _t("line_of_business", nullable=False),
        _b("is_active", "true"),
        _t("created_by"), _t("created_by_name"),
        _ts("created_at"), _ts("updated_at"),
    )
    op.create_index("ix_sow_milestone_templates_template_name", "sow_milestone_templates",
                    ["template_name"])
    op.create_index("ix_sow_milestone_templates_lob", "sow_milestone_templates",
                    ["line_of_business"])
    op.create_table(
        "sow_milestone_template_milestones",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("template_id", sa.Text(),
                  sa.ForeignKey("sow_milestone_templates.template_id", ondelete="CASCADE",
                                name="fk_sow_milestone_template_milestones_template_id"),
                  nullable=False),
        sa.Column("ord", sa.Integer(), nullable=False),
        _t("milestone_name", nullable=False),
        _j("bullets", nullable=False, default="[]"),
        sa.UniqueConstraint("template_id", "ord", name="uq_sow_milestone_template_milestones_ord"),
    )

    # ── commissions (three kinds + discriminator, D25) ──────────────────────
    op.create_table(
        "commissions",
        _t("commission_id", primary_key=True, nullable=False),
        _t("kind", nullable=False),
        _t("deal_id", nullable=False), _t("deal_name"),
        _t("user_id"), _t("user_name"), _t("commission_type"),
        _m("amount_owed"), _m("amount_paid"), _m("potential_amount"), _f("commission_rate"),
        _t("status", nullable=False, server_default="pending"),
        _t("notes"), _t("paid_date"),
        _t("approved_by"), _ts("approved_at"),
        _t("rejected_by"), _ts("rejected_at"), _t("rejection_reason"), _t("paid_by"),
        _t("source"), _t("source_record_id"),
        sa.Column("tier_number", sa.Integer(), nullable=True),
        _t("tier_name"), _t("period"), _t("partner_name"), _t("account_number"),
        _t("template_id"), _m("revenue"), _t("cost_type"), _m("cost_value"),
        _j("tiers"), _j("totals"),
        _t("created_by"), _b("is_test_data"),
        _ts("created_at", nullable=False), _ts("updated_at"),
        sa.CheckConstraint("kind IN ('payout', 'plan', 'referral_mrr')",
                           name="ck_commissions_kind"),
    )
    op.create_index("ix_commissions_kind", "commissions", ["kind"])
    op.create_index("ix_commissions_deal_id", "commissions", ["deal_id"])
    op.create_index("ix_commissions_user_id", "commissions", ["user_id"])
    op.create_index("ix_commissions_status", "commissions", ["status"])
    op.create_index("ix_commissions_created_at", "commissions", [sa.text("created_at DESC")])
    # Plan lookup by deal (finance_referral_mrr.py:676 {deal_id, tiers: {$exists: true}}).
    op.create_index("ix_commissions_plan_deal_id", "commissions", ["deal_id"],
                    postgresql_where=sa.text("kind = 'plan'"))

    # ── commission_templates ────────────────────────────────────────────────
    op.create_table(
        "commission_templates",
        _t("template_id", primary_key=True, nullable=False),
        _t("name", nullable=False),
        _f("tier1_percentage", nullable=False), _f("tier2_percentage", nullable=False),
        _f("tier3_percentage", nullable=False),
        _t("cost_type", nullable=False), _m("cost_default", nullable=False),
        _b("is_active", "true"),
        _t("tier1_default_user"), _t("tier2_default_user"), _t("tier3_default_user"),
        _t("created_by"),
        _ts("created_at", nullable=False), _ts("updated_at", nullable=False),
    )
    op.create_index("ix_commission_templates_name", "commission_templates", ["name"])

    # ── dashboards ──────────────────────────────────────────────────────────
    op.create_table(
        "dashboards",
        _t("dashboard_id", primary_key=True, nullable=False),
        _t("user_id", nullable=False), _t("name", nullable=False),
        _b("is_default", "false"),
        _j("widgets", nullable=False, default="[]"),
        sa.Column("order", sa.Integer(), nullable=False, server_default="0"),
        _b("is_test_data"),
        _ts("created_at", nullable=False), _ts("updated_at", nullable=False),
    )
    op.create_index("ix_dashboards_user_order", "dashboards", ["user_id", "order"])


def downgrade() -> None:
    # Reverse dependency order: children / FK holders first.
    op.drop_table("dashboards")
    op.drop_table("commission_templates")
    op.drop_table("commissions")
    op.drop_table("sow_milestone_template_milestones")
    op.drop_table("sow_milestone_templates")
    op.drop_table("default_resource_types")
    op.drop_table("products")
    op.drop_table("distributors")
    op.drop_table("partner_applications")
    op.drop_table("opportunity_counters")
    op.drop_table("opportunities")
    op.drop_table("deals")
    op.drop_table("contacts")
    op.drop_table("accounts")
