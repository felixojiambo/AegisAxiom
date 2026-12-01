"""CRM core ORM models (Phase 3a): accounts, contacts, deals, opportunities,
opportunity_counters, partner_applications.

Columns are the union of every key any writer stores (Phase 3 D24;
``.claude/plans/phase3a-census.md`` §4 and ``phase3a-columns.txt``). Each row
class mirrors its STORED Pydantic model in ``models.py`` field for field, so
``Model.model_validate(row, from_attributes=True)`` drops nothing:

  * model field required            -> NOT NULL, no default
  * non-Optional field with default -> NOT NULL + the same server default
  * Optional field                  -> nullable

Date-only strings (``close_date``, ``desired_proposal_date``) stay TEXT: the
models type them ``Optional[str]`` and the API returns them verbatim. Money is
NUMERIC (D36), mapped with ``asdecimal=False`` so Python sees ``float`` as the
models declare; rates stay double precision. Opaque arrays (opportunity notes/attachments/call_recordings,
lines_of_business, deal_types, Zoho enrichment lists) are JSONB (§A3).

Foreign keys (D26): only ``deals.account_id -> accounts ON DELETE CASCADE``,
which mirrors the cascade ``routes/crm.py:delete_account`` already performs.
The column is nullable: a Zoho deal with no account stores NULL (D41).
Every other relationship is deferred integrity work (params
``phase_3a.deferred_integrity``).
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import BigInteger, Boolean, DateTime, Float, ForeignKey, Integer, Numeric, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from db.base import Base


# Money (D36): NUMERIC in Postgres, float in Python (the models declare float).
MONEY = Numeric(asdecimal=False)


def _now() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


def _opt_ts() -> Mapped[Optional[datetime]]:
    return mapped_column(DateTime(timezone=True), nullable=True)


def _opt(type_=Text) -> Mapped:
    return mapped_column(type_, nullable=True)


class AccountRow(Base):
    """``models.py:Account``."""

    __tablename__ = "accounts"

    account_id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    account_type: Mapped[str] = mapped_column(Text, nullable=False, server_default="company")
    email: Mapped[Optional[str]] = _opt()
    phone: Mapped[Optional[str]] = _opt()
    website: Mapped[Optional[str]] = _opt()
    address: Mapped[Optional[str]] = _opt()
    industry: Mapped[Optional[str]] = _opt()
    assigned_sales_rep_id: Mapped[Optional[str]] = _opt()
    assigned_sales_rep_name: Mapped[Optional[str]] = _opt()
    assigned_agent_id: Mapped[Optional[str]] = _opt()
    assigned_agent_name: Mapped[Optional[str]] = _opt()
    zoho_account_id: Mapped[Optional[str]] = _opt()
    qbo_customer_id: Mapped[Optional[str]] = _opt()   # QBO deleted in Phase 1; still a stored key
    is_partner: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    partner_tier: Mapped[Optional[str]] = _opt()
    partner_since: Mapped[Optional[datetime]] = _opt_ts()
    partner_commission_rate: Mapped[Optional[float]] = _opt(Float)
    # D38: nullable, no default: a row that never stored them returns null.
    partner_active_deals_count: Mapped[Optional[int]] = _opt(Integer)
    partner_total_revenue: Mapped[Optional[float]] = _opt(MONEY)
    partner_status: Mapped[Optional[str]] = _opt()
    partnership_status: Mapped[Optional[str]] = _opt()
    partnership_signed_date: Mapped[Optional[datetime]] = _opt_ts()
    commission_rate: Mapped[Optional[float]] = _opt(Float)
    created_by: Mapped[Optional[str]] = _opt()
    source: Mapped[Optional[str]] = _opt()
    account_owner_zoho_id: Mapped[Optional[str]] = _opt()
    account_owner_name: Mapped[Optional[str]] = _opt()
    account_owner_email: Mapped[Optional[str]] = _opt()
    account_manager_zoho_id: Mapped[Optional[str]] = _opt()
    account_manager_name: Mapped[Optional[str]] = _opt()
    account_manager_email: Mapped[Optional[str]] = _opt()
    is_test_data: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    created_at: Mapped[datetime] = _now()


class ContactRow(Base):
    """``models.py:Contact``. No FK to accounts (D26: delete_account leaves contacts)."""

    __tablename__ = "contacts"

    contact_id: Mapped[str] = mapped_column(Text, primary_key=True)
    account_id: Mapped[str] = mapped_column(Text, nullable=False)
    account_name: Mapped[Optional[str]] = _opt()
    first_name: Mapped[str] = mapped_column(Text, nullable=False)
    last_name: Mapped[str] = mapped_column(Text, nullable=False)
    name: Mapped[Optional[str]] = _opt()
    email: Mapped[Optional[str]] = _opt()
    phone: Mapped[Optional[str]] = _opt()
    mobile_phone: Mapped[Optional[str]] = _opt()
    title: Mapped[Optional[str]] = _opt()
    department: Mapped[Optional[str]] = _opt()
    linkedin_url: Mapped[Optional[str]] = _opt()
    preferred_contact_method: Mapped[Optional[str]] = _opt()
    is_primary: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")
    linked_user_id: Mapped[Optional[str]] = _opt()
    source: Mapped[str] = mapped_column(Text, nullable=False, server_default="local")
    zoho_contact_id: Mapped[Optional[str]] = _opt()
    notes: Mapped[Optional[str]] = _opt()
    assigned_sales_rep_id: Mapped[Optional[str]] = _opt()
    assigned_sales_rep_name: Mapped[Optional[str]] = _opt()
    # D39/D40: no assigned_agent_id / probability / description / zoho_deal_id
    is_test_data: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    created_at: Mapped[datetime] = _now()
    updated_at: Mapped[Optional[datetime]] = _opt_ts()


class DealRow(Base):
    """``models.py:Deal``. ``account_id`` cascades from accounts (D26)."""

    __tablename__ = "deals"

    deal_id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    account_id: Mapped[Optional[str]] = mapped_column(  # nullable: D41
        Text, ForeignKey("accounts.account_id", ondelete="CASCADE"), nullable=True
    )
    account_name: Mapped[Optional[str]] = _opt()
    stage: Mapped[str] = mapped_column(Text, nullable=False, server_default="Prospecting")
    amount: Mapped[float] = mapped_column(MONEY, nullable=False, server_default="0")
    close_date: Mapped[Optional[str]] = _opt()
    deal_owner_id: Mapped[str] = mapped_column(Text, nullable=False)
    deal_owner_name: Mapped[Optional[str]] = _opt()
    deal_owner_email: Mapped[Optional[str]] = _opt()
    deal_owner_zoho_id: Mapped[Optional[str]] = _opt()
    assigned_sales_rep_id: Mapped[Optional[str]] = _opt()
    assigned_sales_rep_name: Mapped[Optional[str]] = _opt()
    assigned_agent_id: Mapped[Optional[str]] = _opt()
    agent_of_record_id: Mapped[Optional[str]] = _opt()
    agent_of_record_name: Mapped[Optional[str]] = _opt()
    probability: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    description: Mapped[Optional[str]] = _opt()
    deal_types: Mapped[Optional[list]] = _opt(JSONB)
    source: Mapped[Optional[str]] = _opt()
    commission_payment_method: Mapped[Optional[str]] = _opt()
    converted_from_opportunity_id: Mapped[Optional[str]] = _opt()
    commission_id: Mapped[Optional[str]] = _opt()
    commission_plan_id: Mapped[Optional[str]] = _opt()
    zoho_deal_id: Mapped[Optional[str]] = _opt()
    zoho_synced_at: Mapped[Optional[datetime]] = _opt_ts()
    enriched_at: Mapped[Optional[datetime]] = _opt_ts()
    zoho_notes: Mapped[Optional[list]] = _opt(JSONB)
    zoho_attachments: Mapped[Optional[list]] = _opt(JSONB)
    pandadoc_documents: Mapped[Optional[list]] = _opt(JSONB)
    is_test_data: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    created_at: Mapped[datetime] = _now()


class OpportunityRow(Base):
    """``models.py:Opportunity``. No FK to accounts/contacts (D26).

    The legacy embedded ``sows`` array gets no column: no writer populates it,
    and automation_engine's dead reads of it are replaced in 3a (D29, KD2).
    """

    __tablename__ = "opportunities"

    opportunity_id: Mapped[str] = mapped_column(Text, primary_key=True)
    tracking_number: Mapped[Optional[str]] = mapped_column(Text, nullable=True, unique=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    account_id: Mapped[str] = mapped_column(Text, nullable=False)
    account_name: Mapped[Optional[str]] = _opt()
    contact_id: Mapped[Optional[str]] = _opt()
    contact_name: Mapped[Optional[str]] = _opt()
    agent_of_record_id: Mapped[Optional[str]] = _opt()
    agent_of_record_name: Mapped[Optional[str]] = _opt()
    description: Mapped[Optional[str]] = _opt()
    desired_proposal_date: Mapped[Optional[str]] = _opt()
    close_date: Mapped[Optional[str]] = _opt()
    priority: Mapped[str] = mapped_column(Text, nullable=False, server_default="medium")
    assigned_sales_ops_id: Mapped[Optional[str]] = _opt()
    assigned_sales_ops_name: Mapped[Optional[str]] = _opt()
    amount: Mapped[float] = mapped_column(MONEY, nullable=False, server_default="0")
    stage: Mapped[str] = mapped_column(Text, nullable=False, server_default="prospect_opp")
    commission_payment_method: Mapped[Optional[str]] = _opt()
    lines_of_business: Mapped[list] = mapped_column(JSONB, nullable=False, server_default="[]")
    sales_ops_stage: Mapped[Optional[str]] = _opt()
    opportunity_owner_id: Mapped[str] = mapped_column(Text, nullable=False)
    opportunity_owner_name: Mapped[Optional[str]] = _opt()
    converted_to_deal_id: Mapped[Optional[str]] = _opt()
    converted_at: Mapped[Optional[datetime]] = _opt_ts()
    notes: Mapped[list] = mapped_column(JSONB, nullable=False, server_default="[]")
    attachments: Mapped[list] = mapped_column(JSONB, nullable=False, server_default="[]")
    call_recordings: Mapped[list] = mapped_column(JSONB, nullable=False, server_default="[]")
    is_test_data: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    created_at: Mapped[datetime] = _now()
    updated_at: Mapped[datetime] = _now()
    deleted_at: Mapped[Optional[datetime]] = _opt_ts()
    deleted_by: Mapped[Optional[str]] = _opt()


class OpportunityCounterRow(Base):
    """Per-year tracking-number counter (D4): ``OPP-YYYY-NNNNNN``.

    Allocation is one statement (§A6.1, scoped counter):
    ``INSERT … ON CONFLICT (year) DO UPDATE SET seq = seq + 1 RETURNING seq``.
    """

    __tablename__ = "opportunity_counters"

    year: Mapped[int] = mapped_column(Integer, primary_key=True)
    seq: Mapped[int] = mapped_column(BigInteger, nullable=False)


class PartnerApplicationRow(Base):
    """``models.py:PartnerApplication`` (D2: partners = accounts rows + this)."""

    __tablename__ = "partner_applications"

    application_id: Mapped[str] = mapped_column(Text, primary_key=True)
    company_name: Mapped[str] = mapped_column(Text, nullable=False)
    contact_name: Mapped[str] = mapped_column(Text, nullable=False)
    email: Mapped[str] = mapped_column(Text, nullable=False)
    phone: Mapped[Optional[str]] = _opt()
    website: Mapped[Optional[str]] = _opt()
    business_description: Mapped[Optional[str]] = _opt()
    services_interested: Mapped[Optional[list]] = _opt(JSONB)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="pending")
    applied_at: Mapped[datetime] = _now()
    reviewed_at: Mapped[Optional[datetime]] = _opt_ts()
    reviewed_by: Mapped[Optional[str]] = _opt()
    notes: Mapped[Optional[str]] = _opt()
