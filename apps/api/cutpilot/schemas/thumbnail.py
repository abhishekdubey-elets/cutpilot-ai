from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import Field

from cutpilot.schemas.common import APIModel

TemplateName = Literal["bold", "split", "boxed", "minimal"]
AspectName = Literal["16:9", "9:16", "1:1"]


class ThumbnailDesignOut(APIModel):
    id: uuid.UUID
    project_id: uuid.UUID
    source_asset_id: uuid.UUID | None
    frame_asset_id: uuid.UUID | None
    frame_time: float | None
    aspect: str
    template: str
    headline: str
    spec: dict[str, Any]
    revision: int
    width: int
    height: int
    score: float
    factors: dict[str, Any]
    is_project_thumbnail: bool
    image_url: str
    cutout_url: str | None = None
    created_at: datetime
    updated_at: datetime


class ThumbnailGenerateRequest(APIModel):
    asset_id: uuid.UUID | None = None
    count: int = Field(default=4, ge=1, le=8)
    aspect: AspectName = "16:9"
    templates: list[TemplateName] | None = None
    headline: str | None = Field(default=None, max_length=80)


class ThumbnailDesignUpdate(APIModel):
    headline: str | None = Field(default=None, min_length=1, max_length=80)
    highlight: str | None = Field(default=None, max_length=60)
    template: TemplateName | None = None
    aspect: AspectName | None = None
    side: Literal["auto", "left", "right", "top", "bottom"] | None = None
    accent: str | None = Field(default=None, pattern=r"^#[0-9A-Fa-f]{6}$")
    text_color: str | None = Field(default=None, pattern=r"^#[0-9A-Fa-f]{6}$")
    zoom: float | None = Field(default=None, ge=1.0, le=2.5)
    enhance: bool | None = None
    frame_asset_id: uuid.UUID | None = None
    # Subject cut-out (background removal)
    cutout: bool | None = None
    background: Literal["original", "blur", "dim", "color", "gradient"] | None = None
    outline: Literal["none", "white", "accent"] | None = None
    glow: bool | None = None
    subject_scale: float | None = Field(default=None, ge=1.0, le=1.4)
    text_behind: bool | None = None
