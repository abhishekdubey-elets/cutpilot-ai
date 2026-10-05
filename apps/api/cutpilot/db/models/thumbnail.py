"""Designed thumbnails: frame + headline + template, rendered to an image and editable."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import Boolean, Float, ForeignKey, Integer, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from cutpilot.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class ThumbnailDesign(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "thumbnail_designs"

    project_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("projects.id", ondelete="CASCADE"), index=True, nullable=False
    )
    source_asset_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("media_assets.id", ondelete="SET NULL")
    )
    # Full-resolution frame (a `thumbnail_candidate` asset) the design is built on.
    frame_asset_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("media_assets.id", ondelete="SET NULL")
    )
    job_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("jobs.id", ondelete="SET NULL")
    )
    frame_time: Mapped[float | None] = mapped_column(Float)
    aspect: Mapped[str] = mapped_column(String(8), default="16:9", nullable=False)
    template: Mapped[str] = mapped_column(String(16), default="bold", nullable=False)
    headline: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    # DesignSpec (minus the headline/template/aspect columns' duplicates) — what the editor tweaks.
    spec: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    image_key: Mapped[str] = mapped_column(String(512), default="", nullable=False)
    revision: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    width: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    height: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    score: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    factors: Mapped[dict[str, Any]] = mapped_column(default=dict, nullable=False)
    is_project_thumbnail: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
