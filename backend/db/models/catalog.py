"""Catalog ORM models (Phase 3a): products, distributors, default_resource_types,
sow_milestone_templates (+ milestones child).

Same column rules as ``db/models/crm.py`` (Phase 3 D24). Notes:

  * ``products.created_at`` / ``updated_at`` are TEXT: the stored model types
    them ``str`` (ISO strings). Writers that hold a datetime store its
    ``isoformat()``, which is the string FastAPI already rendered for the
    Mongo-stored datetime.
  * ``products.retail_pricing`` / ``msp_pricing`` / ``contractor_pricing`` are
    JSONB: 6-key pricing objects read and written whole (§A3). NULL on
    contractor-created products until Procurement prices them.
  * ``products.distributor_id -> distributors ON DELETE SET NULL`` (D26). This is a
    behaviour change, declared at step 6: today a distributor delete leaves
    dangling ids.
  * ``distributors.name`` is UNIQUE across all rows (Mongo ``server.py:909``). The
    Mongo ``deleted_at`` filter has no writer, so it gets no column and its
    ``(deleted_at, status)`` index is retired.
  * ``default_resource_types`` is keyed on ``name`` (every lookup, update and
    delete uses it; the field_registry id_field is ``name``).
  * ``sow_milestone_templates.milestones`` is a relational child, with bullets as
    JSONB per §A3 (kept by the plan; census §4 flags that no site queries
    milestones individually).
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, Text, func
from db.models.crm import MONEY
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from db.base import Base


class DistributorRow(Base):
    """``models.py:Distributor``."""

    __tablename__ = "distributors"

    distributor_id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    contact_name: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    contact_email: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    contact_phone: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    website: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="active")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class ProductRow(Base):
    """``routes/products.py:Product`` (the stored model)."""

    __tablename__ = "products"

    product_id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    sku: Mapped[str] = mapped_column(Text, nullable=False)
    product_type: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    item_category: Mapped[str] = mapped_column(Text, nullable=False)
    retail_pricing: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    msp_pricing: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    cost_monthly: Mapped[float] = mapped_column(MONEY, nullable=False, server_default="0")
    cost_one_time: Mapped[float] = mapped_column(MONEY, nullable=False, server_default="0")
    distributor_id: Mapped[Optional[str]] = mapped_column(
        Text, ForeignKey("distributors.distributor_id", ondelete="SET NULL"), nullable=True
    )
    distributor_sku: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")
    is_test_data: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    item_type: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    recurrency: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    contractor_pricing: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    created_by_contractor_business_id: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_by_contractor_business_name: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    approval_status: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    approved_by: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    approved_date: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[str] = mapped_column(Text, nullable=False)


class DefaultResourceTypeRow(Base):
    """``default_resource_types``: no Mongo-era model (local DTO in the repository)."""

    __tablename__ = "default_resource_types"

    name: Mapped[str] = mapped_column(Text, primary_key=True)
    sell_rate: Mapped[float] = mapped_column(MONEY, nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class SowMilestoneTemplateRow(Base):
    """``models.py:SOWMilestoneTemplate`` (parent)."""

    __tablename__ = "sow_milestone_templates"

    template_id: Mapped[str] = mapped_column(Text, primary_key=True)
    template_name: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    line_of_business: Mapped[str] = mapped_column(Text, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")
    created_by: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_by_name: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    milestones: Mapped[list["SowMilestoneTemplateMilestoneRow"]] = relationship(
        order_by="SowMilestoneTemplateMilestoneRow.ord",
        cascade="all, delete-orphan",
        lazy="selectin",
    )


class SowMilestoneTemplateMilestoneRow(Base):
    """One milestone of a template (``models.py:SOWMilestoneTemplateMilestone``)."""

    __tablename__ = "sow_milestone_template_milestones"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    template_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey("sow_milestone_templates.template_id", ondelete="CASCADE"),
        nullable=False,
    )
    ord: Mapped[int] = mapped_column(Integer, nullable=False)
    milestone_name: Mapped[str] = mapped_column(Text, nullable=False)
    bullets: Mapped[list] = mapped_column(JSONB, nullable=False, server_default="[]")
