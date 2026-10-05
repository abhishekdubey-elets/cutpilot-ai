"""Editing style profiles ("Edit Like This"): a reusable, per-user library of measured styles."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import Float, ForeignKey, String, Text, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from cutpilot.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class StyleProfile(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "style_profiles"

    owner_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    # Where the reference was uploaded; profiles stay usable in every project of the owner.
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("projects.id", ondelete="SET NULL"), index=True
    )
    source_asset_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("media_assets.id", ondelete="SET NULL"), index=True
    )
    job_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("jobs.id", ondelete="SET NULL")
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    # waiting (reference still ingesting) | analyzing | ready | failed
    status: Mapped[str] = mapped_column(String(16), default="waiting", nullable=False, index=True)
    error: Mapped[str | None] = mapped_column(Text)
    source_filename: Mapped[str] = mapped_column(String(512), default="", nullable=False)
    source_duration: Mapped[float | None] = mapped_column(Float)
    # StyleProfileData (what the editor applies) and the raw measurements behind it.
    profile: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    metrics: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
