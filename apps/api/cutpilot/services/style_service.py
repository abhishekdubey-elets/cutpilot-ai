"""Edit Like This — style profile library and "apply this style" (API side, async)."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from cutpilot.ai.style import StyleProfileData
from cutpilot.core.errors import NotFoundError, ValidationFailed
from cutpilot.db.models import ChatMessage, ChatSession, MediaAsset, Project, StyleProfile, User
from cutpilot.schemas.style import StyleProfileDetailOut, StyleProfileOut
from cutpilot.services import job_service
from cutpilot.services import timeline_service as ts


def serialize(row: StyleProfile, *, detail: bool = False) -> StyleProfileOut:
    data = {
        "id": row.id,
        "project_id": row.project_id,
        "source_asset_id": row.source_asset_id,
        "job_id": row.job_id,
        "name": row.name,
        "status": row.status,
        "error": row.error,
        "source_filename": row.source_filename,
        "source_duration": row.source_duration,
        "profile": row.profile or {},
        "thumbnail_url": f"/api/assets/{row.source_asset_id}/thumbnail"
        if row.source_asset_id
        else None,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }
    if detail:
        return StyleProfileDetailOut(**data, metrics=row.metrics or {})
    return StyleProfileOut(**data)


async def _sync_waiting_status(db: AsyncSession, rows: list[StyleProfile]) -> None:
    """A reference that failed to ingest can never be analysed: surface that on its profile."""
    changed = False
    for row in rows:
        if row.status != "waiting" or row.source_asset_id is None:
            continue
        asset = await db.get(MediaAsset, row.source_asset_id)
        if asset is None or asset.status == "failed":
            row.status = "failed"
            row.error = (
                asset.error if asset else None
            ) or "The reference video could not be processed"
            changed = True
    if changed:
        await db.commit()


async def list_profiles(db: AsyncSession, user: User) -> list[StyleProfile]:
    rows = list(
        (
            await db.execute(
                select(StyleProfile)
                .where(StyleProfile.owner_id == user.id)
                .order_by(StyleProfile.created_at.desc())
            )
        )
        .scalars()
        .all()
    )
    await _sync_waiting_status(db, rows)
    return rows


async def get_profile(db: AsyncSession, user: User, profile_id: uuid.UUID) -> StyleProfile:
    row = await db.get(StyleProfile, profile_id)
    if row is None or row.owner_id != user.id:
        raise NotFoundError("Style profile not found")
    await _sync_waiting_status(db, [row])
    return row


async def create_from_asset(
    db: AsyncSession, *, project: Project, user: User, asset_id: uuid.UUID, name: str | None
) -> StyleProfile:
    from cutpilot.workers.tasks.style import analyze_style_task

    asset = await db.get(MediaAsset, asset_id)
    if asset is None or asset.project_id != project.id:
        raise NotFoundError("Asset not found")
    if asset.media_type != "video" or asset.kind not in ("reference", "original", "broll"):
        raise ValidationFailed("Pick a video to learn the editing style from")
    if asset.status == "failed":
        raise ValidationFailed("That video failed to process")
    row = StyleProfile(
        owner_id=user.id,
        project_id=project.id,
        source_asset_id=asset.id,
        name=(name or Path(asset.filename).stem)[:120],
        source_filename=asset.filename,
        status="waiting",
    )
    db.add(row)
    await db.flush()
    job = await job_service.create_job(
        db,
        user_id=user.id,
        project_id=project.id,
        job_type="STYLE_ANALYSIS",
        meta={"profile_id": str(row.id), "asset_id": str(asset.id), "name": row.name},
        max_retries=0,
    )
    row.job_id = job.id
    await db.commit()
    if (
        asset.status == "ready"
    ):  # otherwise the ingest worker starts it when the upload is processed
        task = analyze_style_task.apply_async(
            kwargs={"job_id": str(job.id), "profile_id": str(row.id)}, queue="ai"
        )
        job.celery_task_id = task.id
        await db.commit()
    await db.refresh(row)
    return row


async def reanalyze(db: AsyncSession, *, user: User, profile_id: uuid.UUID) -> StyleProfile:
    from cutpilot.workers.tasks.style import analyze_style_task

    row = await get_profile(db, user, profile_id)
    if row.source_asset_id is None or await db.get(MediaAsset, row.source_asset_id) is None:
        raise ValidationFailed("The reference video was deleted; upload it again to re-analyse")
    job = await job_service.create_job(
        db,
        user_id=user.id,
        project_id=row.project_id,
        job_type="STYLE_ANALYSIS",
        meta={"profile_id": str(row.id), "name": row.name},
        max_retries=0,
    )
    row.job_id, row.status, row.error = job.id, "waiting", None
    await db.commit()
    task = analyze_style_task.apply_async(
        kwargs={"job_id": str(job.id), "profile_id": str(row.id)}, queue="ai"
    )
    job.celery_task_id = task.id
    await db.commit()
    await db.refresh(row)
    return row


def _deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in patch.items():
        out[k] = (
            _deep_merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
        )
    return out


async def update_profile(
    db: AsyncSession,
    *,
    user: User,
    profile_id: uuid.UUID,
    name: str | None,
    profile: dict[str, Any] | None,
) -> StyleProfile:
    row = await get_profile(db, user, profile_id)
    if name is not None:
        row.name = name.strip()[:120]
    if profile:
        if row.status != "ready":
            raise ValidationFailed("Only analysed styles can be edited")
        merged = _deep_merge(row.profile or {}, profile)
        try:
            data = StyleProfileData.model_validate(merged)
        except ValidationError as exc:
            raise ValidationFailed(
                "Invalid style values", details={"errors": exc.errors(include_url=False)}
            ) from exc
        if "caption" in profile and "style" in profile["caption"]:
            data.caption_style = data.caption.style
        row.profile = data.model_dump(mode="json")
    await db.commit()
    await db.refresh(row)
    return row


async def delete_profile(db: AsyncSession, *, user: User, profile_id: uuid.UUID) -> None:
    row = await get_profile(db, user, profile_id)
    await db.delete(row)
    await db.commit()


async def apply_profile(
    db: AsyncSession,
    *,
    project: Project,
    user: User,
    profile_id: uuid.UUID,
    options: dict[str, Any],
    asset_id: uuid.UUID | None,
    timeline_id: uuid.UUID | None,
) -> tuple[ChatSession, ChatMessage, ChatMessage, uuid.UUID]:
    """Create a chat proposal that restyles the footage (preview / apply / reject like any edit)."""
    from cutpilot.services.analysis_service import primary_source_asset
    from cutpilot.services.chat_service import get_or_create_session, reload_session
    from cutpilot.workers.tasks.style import apply_style_task

    row = await get_profile(db, user, profile_id)
    if row.status != "ready":
        raise ValidationFailed(
            f"“{row.name}” is still {row.status}; wait for the analysis to finish"
        )
    asset = await primary_source_asset(db, project, asset_id)
    timeline = await ts.get_timeline(db, project, timeline_id)
    session = await get_or_create_session(db, project, user, None)
    user_msg = ChatMessage(
        session_id=session.id, role="user", content=f"Edit my footage like “{row.name}”."
    )
    db.add(user_msg)
    assistant = ChatMessage(
        session_id=session.id,
        role="assistant",
        content="",
        proposal={
            "status": "pending",
            "summary": "",
            "operations": [],
            "estimated_duration_delta": None,
            "warnings": [],
        },
    )
    db.add(assistant)
    await db.commit()
    job = await job_service.create_job(
        db,
        user_id=user.id,
        project_id=project.id,
        job_type="STYLE_APPLY",
        meta={
            "kind": "style",
            "profile_id": str(row.id),
            "message_id": str(assistant.id),
            "session_id": str(session.id),
        },
        max_retries=0,
    )
    assistant.job_id = job.id
    await db.commit()
    task = apply_style_task.apply_async(
        kwargs={
            "job_id": str(job.id),
            "message_id": str(assistant.id),
            "profile_id": str(row.id),
            "asset_id": str(asset.id),
            "timeline_id": str(timeline.id),
            "options": options,
        },
        queue="ai",
    )
    job.celery_task_id = task.id
    await db.commit()
    session = await reload_session(db, session.id)
    await db.refresh(assistant)
    await db.refresh(user_msg)
    return session, user_msg, assistant, job.id
