"""Synchronous (worker-side) helpers for "Edit Like This": analysing references and preparing a
style plan for a project. Shared by the Celery tasks and the chat `apply_style` tool."""

from __future__ import annotations

import re
import subprocess
import uuid
from pathlib import Path
from typing import Any

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from cutpilot.ai.context import ProjectContext
from cutpilot.ai.expansion import current_transcript, latest_result, transcript_words
from cutpilot.ai.style import StyleProfileData
from cutpilot.ai.style_apply import (
    BrollCandidate,
    MusicCandidate,
    StyleApplyOptions,
    StyleInputs,
    StylePlan,
    build_style_plan,
)
from cutpilot.core.config import get_settings
from cutpilot.core.errors import ValidationFailed
from cutpilot.core.logging import get_logger
from cutpilot.db.models import AnalysisResult, MediaAsset, MediaMetadata, StyleProfile
from cutpilot.storage import get_storage
from cutpilot.timeline.model import TimelineDocument

log = get_logger(__name__)


def derived(session: Session, asset: MediaAsset, kind: str) -> MediaAsset | None:
    return session.execute(
        select(MediaAsset).where(MediaAsset.parent_asset_id == asset.id, MediaAsset.kind == kind)
    ).scalar_one_or_none()


def asset_duration(session: Session, asset: MediaAsset) -> float:
    meta = session.execute(
        select(MediaMetadata).where(MediaMetadata.asset_id == asset.id)
    ).scalar_one_or_none()
    return float(meta.duration or 0.0) if meta else 0.0


def mean_volume_db(path: Path) -> float | None:
    s = get_settings()
    proc = subprocess.run(
        [
            s.ffmpeg_path,
            "-hide_banner",
            "-nostdin",
            "-i",
            str(path),
            "-af",
            "volumedetect",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
        timeout=600,
    )
    m = re.search(r"mean_volume:\s*(-?[0-9.]+)", proc.stderr)
    return float(m.group(1)) if m else None


def target_color_stats(session: Session, asset: MediaAsset) -> dict[str, float] | None:
    """Median look statistics of the footage (cached as analysis kind `color_stats`)."""
    cached = latest_result(session, asset.id, "color_stats")
    if cached is not None:
        return cached.data
    from cutpilot.analysis.style import color_stats
    from cutpilot.media.reframe import _iter_frames as iter_frames

    source = derived(session, asset, "proxy") or asset
    if asset.media_type != "video":
        return None
    duration = asset_duration(session, asset) or 60.0
    fps = min(1.0, 30.0 / duration)  # ~30 samples across the clip
    samples: list[dict[str, float]] = []
    with get_storage().as_local_file(source.storage_key, suffix=".mp4") as video:
        for _t, bgr in iter_frames(video, fps, 320):
            samples.append(color_stats(bgr))
            if len(samples) >= 40:
                break
    if not samples:
        return None
    data = {k: round(float(np.median([s[k] for s in samples])), 4) for k in samples[0]}
    session.add(
        AnalysisResult(
            project_id=asset.project_id,
            asset_id=asset.id,
            kind="color_stats",
            content_hash=asset.content_hash,
            params_hash="v1",
            data=data,
        )
    )
    session.commit()
    return data


def music_candidate(session: Session, project_id: uuid.UUID) -> MusicCandidate | None:
    asset = (
        session.execute(
            select(MediaAsset)
            .where(
                MediaAsset.project_id == project_id,
                MediaAsset.kind == "music",
                MediaAsset.status == "ready",
            )
            .order_by(MediaAsset.created_at.desc())
        )
        .scalars()
        .first()
    )
    if asset is None:
        return None
    level = (asset.extra or {}).get("mean_volume_db")
    if level is None:
        source = derived(session, asset, "audio") or asset
        try:
            with get_storage().as_local_file(source.storage_key) as path:
                level = mean_volume_db(path)
            asset.extra = {**(asset.extra or {}), "mean_volume_db": level}
            session.commit()
        except Exception as exc:  # level is a refinement; fall back to a safe default gain
            log.warning("music_level_failed", asset_id=str(asset.id), error=str(exc)[:200])
    return MusicCandidate(
        asset_id=str(asset.id),
        name=asset.filename,
        duration=asset_duration(session, asset) or 60.0,
        level_db=level,
    )


def broll_candidates(session: Session, project_id: uuid.UUID) -> list[BrollCandidate]:
    from cutpilot.services.broll_service import tokens

    out: list[BrollCandidate] = []
    for a in (
        session.execute(
            select(MediaAsset).where(
                MediaAsset.project_id == project_id,
                MediaAsset.kind.in_(["broll", "image"]),
                MediaAsset.status == "ready",
            )
        )
        .scalars()
        .all()
    ):
        words = tokens(a.filename)
        vision = latest_result(session, a.id, "vision")
        if vision:
            for f in vision.data.get("frames", [])[:12]:
                words |= tokens(" ".join([f.get("description", ""), *f.get("objects", [])]))
        out.append(
            BrollCandidate(
                asset_id=str(a.id),
                name=a.filename,
                tokens=words,
                duration=asset_duration(session, a) or None,
            )
        )
    return out


def load_profile(
    session: Session, profile_id: uuid.UUID, owner_id: uuid.UUID | None
) -> StyleProfile:
    row = session.get(StyleProfile, profile_id)
    if row is None or (owner_id is not None and row.owner_id != owner_id):
        raise ValidationFailed("Style profile not found")
    if row.status != "ready" or not row.profile:
        raise ValidationFailed(f"Style '{row.name}' is not ready yet ({row.status})")
    return row


def find_profile_by_name(session: Session, owner_id: uuid.UUID, name: str) -> StyleProfile | None:
    rows = (
        session.execute(
            select(StyleProfile)
            .where(StyleProfile.owner_id == owner_id, StyleProfile.status == "ready")
            .order_by(StyleProfile.created_at.desc())
        )
        .scalars()
        .all()
    )
    want = name.strip().lower()
    for r in rows:
        if r.name.lower() == want or str(r.id) == want:
            return r
    return next((r for r in rows if want and want in r.name.lower()), None)


def prepare_style_plan(
    session: Session,
    ctx: ProjectContext,
    row: StyleProfile,
    options: StyleApplyOptions,
    *,
    base_document: TimelineDocument | None = None,
) -> StylePlan:
    profile = StyleProfileData.model_validate(row.profile)
    transcript = current_transcript(session, ctx.project.id, ctx.asset.id)
    inputs = StyleInputs(
        words=transcript_words(session, transcript) if transcript else [],
        target_color=target_color_stats(session, ctx.asset) if options.color else None,
        music=music_candidate(session, ctx.project.id)
        if options.music and profile.music_presence
        else None,
        broll=broll_candidates(session, ctx.project.id) if options.broll else [],
    )
    return build_style_plan(
        session, ctx, profile, options, inputs, style_name=row.name, base_document=base_document
    )


def dispatch_waiting_profiles(session: Session, asset: MediaAsset) -> int:
    """Start analysis for profiles that were created while their reference was still ingesting."""
    from cutpilot.workers.tasks.style import analyze_style_task

    rows = (
        session.execute(
            select(StyleProfile).where(
                StyleProfile.source_asset_id == asset.id, StyleProfile.status == "waiting"
            )
        )
        .scalars()
        .all()
    )
    for row in rows:
        if row.job_id is None:
            continue
        analyze_style_task.apply_async(
            kwargs={"job_id": str(row.job_id), "profile_id": str(row.id)}, queue="ai"
        )
    return len(rows)


def profile_summary_line(row: StyleProfile) -> dict[str, Any]:
    p = row.profile or {}
    return {
        "id": str(row.id),
        "name": row.name,
        "pacing": p.get("pacing"),
        "average_shot_duration": p.get("average_shot_duration"),
        "caption_style": p.get("caption_style"),
        "summary": (p.get("summary") or "")[:300],
    }
