"""Edit Like This: analyse a reference video into a style profile; apply a profile to footage."""

from __future__ import annotations

import shutil
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from cutpilot.ai.context import load_context
from cutpilot.ai.style_apply import StyleApplyOptions
from cutpilot.core.config import get_settings
from cutpilot.core.errors import ValidationFailed
from cutpilot.db.models import ChatMessage, MediaAsset, StyleProfile
from cutpilot.services.events import sync_publisher
from cutpilot.services.job_service import JobContext
from cutpilot.services.style_runtime import (
    asset_duration,
    derived,
    load_profile,
    prepare_style_plan,
)
from cutpilot.services.timeline_sync import current_version
from cutpilot.storage import get_storage
from cutpilot.workers.base import job_task
from cutpilot.workers.celery_app import celery_app
from cutpilot.workers.tasks.ai import _fail_message, _finish_message, _load


def _publish(row: StyleProfile) -> None:
    payload = {"profile_id": str(row.id), "status": row.status, "name": row.name}
    # The user channel reaches the style library and every open project stream of this user.
    sync_publisher.publish("style.updated", payload, user_id=row.owner_id)


def _trim_metrics(visual: dict[str, Any]) -> dict[str, Any]:
    keep = dict(visual)
    keep["caption"] = {k: v for k, v in visual["caption"].items() if k != "sample_times"}
    return keep


@celery_app.task(bind=True, name="cutpilot.workers.tasks.style.analyze_style_task", max_retries=0)
@job_task
def analyze_style_task(ctx: JobContext, session: Session, *, profile_id: str) -> dict[str, Any]:
    from cutpilot.ai.router import AIRouter, available_providers
    from cutpilot.ai.style import (
        build_profile,
        describe_style,
        frame_times_for_narrative,
        merge_narrative,
    )
    from cutpilot.analysis.style import analyze_audio, analyze_visual
    from cutpilot.media.proxy import make_thumbnail
    from cutpilot.media.silence import measure_loudness

    row = session.get(StyleProfile, uuid.UUID(profile_id))
    if row is None:
        raise ValidationFailed("Style profile not found")
    try:
        asset = session.get(MediaAsset, row.source_asset_id) if row.source_asset_id else None
        if asset is None:
            raise ValidationFailed("The reference video was deleted")
        if asset.status != "ready":
            raise ValidationFailed("The reference video has not finished processing")
        if asset.media_type != "video":
            raise ValidationFailed("A reference must be a video")
        row.status, row.error = "analyzing", None
        session.commit()
        _publish(row)
        storage = get_storage()
        duration = asset_duration(session, asset)
        video_src = derived(session, asset, "proxy") or asset
        work = Path(get_settings().work_dir) / "jobs" / str(ctx.id)
        work.mkdir(parents=True, exist_ok=True)
        try:
            ctx.progress(0.03, "Reading the reference")
            with storage.as_local_file(video_src.storage_key, suffix=".mp4") as video:
                visual = analyze_visual(
                    video,
                    duration,
                    on_progress=lambda f: ctx.progress(
                        0.05 + 0.6 * f, "Measuring cuts, zooms and captions"
                    ),
                )
                frames: list[tuple[float, Path]] = []
                for i, t in enumerate(frame_times_for_narrative(visual)):
                    out = work / f"frame_{i}.jpg"
                    try:
                        make_thumbnail(video, out, at=t, width=640)
                        frames.append((t, out))
                    except Exception:
                        continue
            audio: dict[str, Any] | None = None
            loudness: dict[str, Any] | None = None
            audio_src = derived(session, asset, "audio")
            if audio_src is not None:
                ctx.progress(0.7, "Measuring speech, pauses and music")
                with storage.as_local_file(audio_src.storage_key, suffix=".wav") as wav:
                    audio = analyze_audio(wav)
                    loudness = measure_loudness(wav)
            profile = build_profile(visual, audio, loudness)
            name = None
            if available_providers() and frames:
                ctx.progress(0.85, "Describing the style")
                router = AIRouter(session, project_id=row.project_id, user_id=ctx.job.user_id)
                profile, name = merge_narrative(profile, describe_style(router, profile, frames))
        finally:
            shutil.rmtree(work, ignore_errors=True)
        row.profile = profile.model_dump(mode="json")
        row.metrics = {"visual": _trim_metrics(visual), "audio": audio, "loudness": loudness}
        row.source_duration = duration or profile.duration
        if name and row.name == Path(row.source_filename).stem[:120]:
            row.name = name
        row.status, row.error = "ready", None
        session.commit()
        _publish(row)
        return {"profile_id": str(row.id), "name": row.name, "pacing": profile.pacing}
    except Exception as exc:
        session.rollback()
        row = session.get(StyleProfile, uuid.UUID(profile_id))
        if row is not None:
            row.status, row.error = "failed", str(exc)[:500]
            session.commit()
            _publish(row)
        raise


@celery_app.task(bind=True, name="cutpilot.workers.tasks.style.apply_style_task", max_retries=0)
@job_task
def apply_style_task(
    ctx: JobContext,
    session: Session,
    *,
    message_id: str,
    profile_id: str,
    asset_id: str,
    timeline_id: str,
    options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    msg = session.get(ChatMessage, uuid.UUID(message_id))
    if msg is None:
        raise ValidationFailed("Message not found")
    project, asset, timeline = _load(session, asset_id, timeline_id)
    try:
        row = load_profile(session, uuid.UUID(profile_id), ctx.job.user_id)
        version = current_version(session, timeline)
        assert version is not None
        pctx = load_context(session, project, asset, version)
        ctx.progress(0.2, f"Matching the “{row.name}” style")
        plan = prepare_style_plan(session, pctx, row, StyleApplyOptions.from_dict(options))
        proposal = {
            "status": "proposed" if plan.operations else "none",
            "summary": plan.summary,
            "operations": [op.model_dump(mode="json") for op in plan.operations],
            "estimated_duration_delta": plan.estimated_duration_delta,
            "duration_after": plan.document.duration(),
            "warnings": plan.warnings + plan.notes,
            "rejected": plan.rejected,
            "side_effects": [],
            "timeline_id": str(timeline.id),
            "base_version_id": str(version.id),
            "style": {"id": str(row.id), "name": row.name},
            "style_report": plan.report,
            "provider": "style",
            "model": "deterministic",
        }
        content = (
            plan.summary
            if plan.operations
            else (
                f"Nothing to change to match “{row.name}”. " + " ".join(plan.warnings + plan.notes)
            )
        )
        _finish_message(
            session, msg, content=content, proposal=proposal, tool_calls=[], project_id=project.id
        )
        return {"message_id": str(msg.id), "operations": len(plan.operations)}
    except Exception as exc:
        session.rollback()
        _fail_message(session, msg, str(exc), project.id)
        raise
