from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import Field

from cutpilot.schemas.common import APIModel


class StyleProfileOut(APIModel):
    id: uuid.UUID
    project_id: uuid.UUID | None
    source_asset_id: uuid.UUID | None
    job_id: uuid.UUID | None
    name: str
    status: str
    error: str | None
    source_filename: str
    source_duration: float | None
    profile: dict[str, Any]
    thumbnail_url: str | None = None
    created_at: datetime
    updated_at: datetime


class StyleProfileDetailOut(StyleProfileOut):
    metrics: dict[str, Any]


class StyleProfileCreate(APIModel):
    asset_id: uuid.UUID
    name: str | None = Field(default=None, max_length=120)


class StyleProfileUpdate(APIModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    # Partial StyleProfileData overrides (e.g. {"pacing": "fast", "caption": {"preset": "karaoke"}}).
    profile: dict[str, Any] | None = None


class StyleApplyRequest(APIModel):
    asset_id: uuid.UUID | None = None
    timeline_id: uuid.UUID | None = None
    intensity: float = Field(default=1.0, ge=0.25, le=1.0)
    pacing: bool = True
    jump_cuts: bool = True
    zooms: bool = True
    captions: bool = True
    broll: bool = True
    music: bool = True
    color: bool = True
    transitions: bool = True
    intro_outro: bool = True
