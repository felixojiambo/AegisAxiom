"""Commissions ORM models (Phase 3a): commissions, commission_templates.

``commissions`` holds three document kinds in one table (D25), with an indexed
``kind`` discriminator derived from the fields, because the Mongo documents carry none:

    plan          the document has ``tiers``            (routes/commissions.py)
    referral_mrr  source == 'referral_mrr'              (routes/finance_referral_mrr.py)
    payout        otherwise                             (financials.py, crm.py, seeds)

``kind`` is NOT a model field and is never returned: writers never stored it,
so returning it would add a key. Every repository write sets it explicitly.

No FK to deals (D26): referral rows carry CSV deal ids that need not exist.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import Boolean, DateTime, Float, Integer, Text, func
from db.models.crm import MONEY
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from db.base import Base

COMMISSION_KINDS = ("payout", "plan", "referral_mrr")


def derive_commission_kind(doc: dict) -> str:
    """The D25 rule, applied to a writer's document (plan > referral_mrr > payout)."""
    if doc.get("tiers") is not None:
        return "plan"
    if doc.get("source") == "referral_mrr":
        return "referral_mrr"
    return "payout"


def _f() -> Mapped[Optional[float]]:
    return mapped_column(Float, nullable=True)


def _m() -> Mapped[Optional[float]]:
    return mapped_column(MONEY, nullable=True)


def _t() -> Mapped[Optional[str]]:
    return mapped_column(Text, nullable=True)


class CommissionRow(Base):
    """``models.py:Commission`` (stored model, all three kinds)."""

    __tablename__ = "commissions"

    commission_id: Mapped[str] = mapped_column(Text, primary_key=True)
    kind: Mapped[str] = mapped_column(Text, nullable=False, index=True)
    deal_id: Mapped[str] = mapped_column(Text, nullable=False)
    deal_name: Mapped[Optional[str]] = _t()
    user_id: Mapped[Optional[str]] = _t()
    user_name: Mapped[Optional[str]] = _t()
    commission_type: Mapped[Optional[str]] = _t()
    amount_owed: Mapped[Optional[float]] = _m()
    amount_paid: Mapped[Optional[float]] = _m()
    potential_amount: Mapped[Optional[float]] = _m()
    commission_rate: Mapped[Optional[float]] = _f()
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="pending")
    notes: Mapped[Optional[str]] = _t()
    paid_date: Mapped[Optional[str]] = _t()
    approved_by: Mapped[Optional[str]] = _t()
    approved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    rejected_by: Mapped[Optional[str]] = _t()
    rejected_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    rejection_reason: Mapped[Optional[str]] = _t()
    paid_by: Mapped[Optional[str]] = _t()
    source: Mapped[Optional[str]] = _t()
    source_record_id: Mapped[Optional[str]] = _t()
    tier_number: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    tier_name: Mapped[Optional[str]] = _t()
    period: Mapped[Optional[str]] = _t()
    partner_name: Mapped[Optional[str]] = _t()
    account_number: Mapped[Optional[str]] = _t()
    template_id: Mapped[Optional[str]] = _t()
    revenue: Mapped[Optional[float]] = _m()
    cost_type: Mapped[Optional[str]] = _t()
    cost_value: Mapped[Optional[float]] = _m()
    tiers: Mapped[Optional[list]] = mapped_column(JSONB, nullable=True)
    totals: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    created_by: Mapped[Optional[str]] = _t()
    is_test_data: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class CommissionTemplateRow(Base):
    """``commission_templates``: no Mongo-era stored model (local DTO in the repository).

    Shape = ``routes/commissions.py:CommissionTemplateCreate`` + template_id,
    created_by, created_at, updated_at (writer keys, phase3a-writer-keys.json).
    """

    __tablename__ = "commission_templates"

    template_id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    tier1_percentage: Mapped[float] = mapped_column(Float, nullable=False)
    tier2_percentage: Mapped[float] = mapped_column(Float, nullable=False)
    tier3_percentage: Mapped[float] = mapped_column(Float, nullable=False)
    cost_type: Mapped[str] = mapped_column(Text, nullable=False)
    cost_default: Mapped[float] = mapped_column(MONEY, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")
    tier1_default_user: Mapped[Optional[str]] = _t()
    tier2_default_user: Mapped[Optional[str]] = _t()
    tier3_default_user: Mapped[Optional[str]] = _t()
    created_by: Mapped[Optional[str]] = _t()
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
