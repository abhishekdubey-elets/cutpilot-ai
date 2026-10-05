"""Designed thumbnails (API side): generate variants, edit with instant re-render, pick one."""

from __future__ import annotations

import contextlib
import uuid
from typing import Any

from fastapi.concurrency import run_in_threadpool
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from cutpilot.core.errors import NotFoundError, ValidationFailed
from cutpilot.db.models import AnalysisResult, Job, MediaAsset, Project, ThumbnailDesign, User
from cutpilot.media.thumbnail_design import DesignSpec
from cutpilot.schemas.thumbnail import ThumbnailDesignOut, ThumbnailDesignUpdate
from cutpilot.services import job_service
from cutpilot.storage import get_storage


def image_url(row: ThumbnailDesign) -> str:
    # The revision busts browser caches after every edit.
    return f"/api/projects/{row.project_id}/thumbnail-designs/{row.id}/image?v={row.revision}"


def serialize(row: ThumbnailDesign) -> ThumbnailDesignOut:
    subject = (row.spec or {}).get("subject") or {}
    return ThumbnailDesignOut.model_validate(
        {
            **{
                c: getattr(row, c)
                for c in ThumbnailDesignOut.model_fields
                if c not in ("image_url", "cutout_url")
            },
            "image_url": image_url(row),
            "cutout_url": (
                f"/api/projects/{row.project_id}/thumbnail-designs/{row.id}/cutout"
                if subject.get("usable")
                else None
            ),
        }
    )


async def list_designs(db: AsyncSession, project: Project) -> list[ThumbnailDesign]:
    return list(
        (
            await db.execute(
                select(ThumbnailDesign)
                .where(ThumbnailDesign.project_id == project.id)
                .order_by(ThumbnailDesign.created_at.desc(), ThumbnailDesign.score.desc())
            )
        )
        .scalars()
        .all()
    )


async def get_design(db: AsyncSession, project: Project, design_id: uuid.UUID) -> ThumbnailDesign:
    row = await db.get(ThumbnailDesign, design_id)
    if row is None or row.project_id != project.id:
        raise NotFoundError("Thumbnail not found")
    return row


async def start_generation(
    db: AsyncSession,
    *,
    project: Project,
    user: User,
    asset_id: uuid.UUID | None,
    count: int,
    aspect: str,
    templates: list[str] | None,
    headline: str | None,
) -> Job:
    from cutpilot.services.analysis_service import primary_source_asset
    from cutpilot.workers.tasks.design import generate_thumbnail_designs

    asset = await primary_source_asset(db, project, asset_id)
    if asset.media_type != "video":
        raise ValidationFailed("Thumbnails need a video")
    job = await job_service.create_job(
        db,
        user_id=user.id,
        project_id=project.id,
        job_type="THUMBNAIL_DESIGN",
        meta={"asset_id": str(asset.id), "count": count, "aspect": aspect},
        max_retries=0,
    )
    task = generate_thumbnail_designs.apply_async(
        kwargs={
            "job_id": str(job.id),
            "asset_id": str(asset.id),
            "count": count,
            "aspect": aspect,
            "templates": templates,
            "headline": headline,
        },
        queue="ai",
    )
    job.celery_task_id = task.id
    await db.commit()
    return job


async def _frame(
    db: AsyncSession, project: Project, frame_asset_id: uuid.UUID | None
) -> tuple[MediaAsset, dict[str, Any] | None, float]:
    frame = await db.get(MediaAsset, frame_asset_id) if frame_asset_id else None
    if frame is None or frame.project_id != project.id or not frame.storage_key:
        raise ValidationFailed("That frame is no longer available — pick another one")
    if frame.kind != "thumbnail_candidate":
        raise ValidationFailed("Pick one of the suggested frames")
    face = None
    if frame.parent_asset_id:
        row = (
            (
                await db.execute(
                    select(AnalysisResult)
                    .where(
                        AnalysisResult.asset_id == frame.parent_asset_id,
                        AnalysisResult.kind == "thumbnails",
                    )
                    .order_by(AnalysisResult.created_at.desc())
                )
            )
            .scalars()
            .first()
        )
        for c in row.data.get("candidates", []) if row else []:
            if c.get("asset_id") == str(frame.id):
                face = c.get("face")
                break
    return frame, face, float((frame.extra or {}).get("score", 0.5))


async def subject_mask(db: AsyncSession, frame: MediaAsset) -> tuple[str, dict[str, Any]]:
    """Cached subject mask of a candidate frame; computed on demand (once) if missing."""
    from cutpilot.media.segmentation import is_available
    from cutpilot.services.thumbnail_runtime import compute_mask_to_storage

    extra = frame.extra or {}
    if extra.get("mask_key"):
        return extra["mask_key"], extra.get("mask_quality") or {}
    if not is_available():
        raise ValidationFailed("Background removal isn't available on this server")
    key, q = await run_in_threadpool(
        lambda: compute_mask_to_storage(
            project_id=frame.project_id,
            frame_id=frame.id,
            frame_key=frame.storage_key,
            keep_loaded=False,
        )
    )
    frame.extra = {**extra, "mask_key": key, "mask_quality": q}
    return key, q


async def _render(db: AsyncSession, project: Project, row: ThumbnailDesign) -> None:
    frame, face, frame_score = await _frame(db, project, row.frame_asset_id)
    mask_key: str | None = (frame.extra or {}).get("mask_key")  # cached mask also guides framing
    if row.spec.get("cutout"):
        mask_key, q = await subject_mask(db, frame)
        row.spec = {**row.spec, "subject": q}
    spec = DesignSpec.from_dict(
        {**row.spec, "headline": row.headline, "template": row.template, "aspect": row.aspect}
    )
    spec.face = face
    from cutpilot.services.thumbnail_runtime import render_to_storage

    result = await run_in_threadpool(
        lambda: render_to_storage(
            project_id=project.id,
            design_id=row.id,
            revision=row.revision + 1,
            frame_key=frame.storage_key,
            spec=spec,
            frame_score=frame_score,
            old_key=row.image_key or None,
            mask_key=mask_key,
        )
    )
    for k, v in result.items():
        setattr(row, k, v)
    row.spec = {
        **row.spec,
        "face": face,
        "extra": {**(row.spec.get("extra") or {}), "frame_score": frame_score},
    }


async def update_design(
    db: AsyncSession, project: Project, design_id: uuid.UUID, body: ThumbnailDesignUpdate
) -> ThumbnailDesign:
    row = await get_design(db, project, design_id)
    data = body.model_dump(exclude_unset=True)
    if "headline" in data:
        row.headline = data.pop("headline").strip()
    if "template" in data:
        row.template = data.pop("template")
    if "aspect" in data:
        row.aspect = data.pop("aspect")
    if "frame_asset_id" in data:
        frame_id = data.pop("frame_asset_id")
        frame, _, _ = await _frame(db, project, frame_id)
        row.frame_asset_id = frame.id
        row.frame_time = float((frame.extra or {}).get("time", row.frame_time or 0.0))
    if "highlight" in data and data["highlight"] == "":
        data["highlight"] = None
    row.spec = {**row.spec, **data}
    await _render(db, project, row)
    await db.commit()
    await db.refresh(row)
    return row


async def subject_cutout_png(
    db: AsyncSession, project: Project, design_id: uuid.UUID
) -> tuple[bytes, str]:
    """Transparent PNG of the design's subject at the frame's full resolution."""
    import io

    from PIL import Image

    from cutpilot.media.segmentation import cutout

    row = await get_design(db, project, design_id)
    frame, _, _ = await _frame(db, project, row.frame_asset_id)
    mask_key, _q = await subject_mask(db, frame)
    await db.commit()
    storage = get_storage()

    def build() -> bytes:
        with (
            storage.as_local_file(frame.storage_key, suffix=".jpg") as fp,
            storage.as_local_file(mask_key, suffix=".png") as mp,
        ):
            img = cutout(Image.open(fp), Image.open(mp))
        bbox = img.getchannel("A").point(lambda v: 255 if v > 8 else 0).getbbox()
        if bbox:
            img = img.crop(bbox)
        buf = io.BytesIO()
        img.save(buf, "PNG", optimize=True)
        return buf.getvalue()

    data = await run_in_threadpool(build)
    words = "-".join("".join(c if c.isalnum() else " " for c in row.headline).lower().split()[:5])
    return data, f"subject-{words or 'cutout'}.png"


async def duplicate_design(
    db: AsyncSession, project: Project, design_id: uuid.UUID
) -> ThumbnailDesign:
    src = await get_design(db, project, design_id)
    row = ThumbnailDesign(
        id=uuid.uuid4(),
        project_id=project.id,
        source_asset_id=src.source_asset_id,
        frame_asset_id=src.frame_asset_id,
        frame_time=src.frame_time,
        aspect=src.aspect,
        template=src.template,
        headline=src.headline,
        spec=dict(src.spec),
        revision=0,
    )
    db.add(row)
    await _render(db, project, row)
    await db.commit()
    await db.refresh(row)
    return row


async def use_as_project_thumbnail(
    db: AsyncSession, project: Project, design_id: uuid.UUID
) -> ThumbnailDesign:
    row = await get_design(db, project, design_id)
    await db.execute(
        update(ThumbnailDesign)
        .where(ThumbnailDesign.project_id == project.id)
        .values(is_project_thumbnail=False)
    )
    row.is_project_thumbnail = True
    await db.commit()
    await db.refresh(row)
    return row


async def delete_design(db: AsyncSession, project: Project, design_id: uuid.UUID) -> None:
    row = await get_design(db, project, design_id)
    if row.image_key:
        with contextlib.suppress(Exception):  # file cleanup is best-effort; the row is what matters
            get_storage().delete(row.image_key)
    await db.delete(row)
    await db.commit()


async def project_thumbnail_urls(
    db: AsyncSession, project_ids: list[uuid.UUID]
) -> dict[uuid.UUID, str]:
    if not project_ids:
        return {}
    rows = (
        (
            await db.execute(
                select(ThumbnailDesign).where(
                    ThumbnailDesign.project_id.in_(project_ids),
                    ThumbnailDesign.is_project_thumbnail.is_(True),
                )
            )
        )
        .scalars()
        .all()
    )
    return {r.project_id: image_url(r) for r in rows}
