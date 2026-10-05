"""Designed thumbnails (frame + headline + template)."""

from __future__ import annotations

import shutil
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from cutpilot.core.config import get_settings
from cutpilot.core.errors import ValidationFailed
from cutpilot.db.models import MediaAsset
from cutpilot.services.job_service import JobContext
from cutpilot.services.thumbnail_runtime import generate_designs
from cutpilot.workers.base import job_task
from cutpilot.workers.celery_app import celery_app


@celery_app.task(
    bind=True, name="cutpilot.workers.tasks.design.generate_thumbnail_designs", max_retries=0
)
@job_task
def generate_thumbnail_designs(
    ctx: JobContext,
    session: Session,
    *,
    asset_id: str,
    count: int = 4,
    aspect: str = "16:9",
    templates: list[str] | None = None,
    headline: str | None = None,
) -> dict[str, Any]:
    asset = session.get(MediaAsset, uuid.UUID(asset_id))
    if asset is None or asset.media_type != "video":
        raise ValidationFailed("Thumbnails need a video")
    try:
        rows = generate_designs(
            session,
            asset,
            count=count,
            aspect=aspect,
            templates=templates,
            headline=headline,
            user_id=ctx.job.user_id,
            job_id=ctx.job.id,
            progress=ctx.progress,
            work_id=str(ctx.id),
        )
    finally:
        shutil.rmtree(Path(get_settings().work_dir) / "jobs" / str(ctx.id), ignore_errors=True)
    best = max(rows, key=lambda r: r.score)
    return {"designs": [str(r.id) for r in rows], "best": str(best.id)}
