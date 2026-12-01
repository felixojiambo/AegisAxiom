"""Dashboards ORM model (Phase 3a).

``widgets`` is JSONB (§A3: a layout artifact read and written whole). The Mongo
``$push``/``$pull`` by ``widget_id`` become single-statement JSONB updates in the
repository. ``user_id`` has no FK to users (D26: deferred integrity work).
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import Boolean, DateTime, Integer, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from db.base import Base


class DashboardRow(Base):
    """``models.py:Dashboard``."""

    __tablename__ = "dashboards"

    dashboard_id: Mapped[str] = mapped_column(Text, primary_key=True)
    user_id: Mapped[str] = mapped_column(Text, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    widgets: Mapped[list] = mapped_column(JSONB, nullable=False, server_default="[]")
    order: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    is_test_data: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
