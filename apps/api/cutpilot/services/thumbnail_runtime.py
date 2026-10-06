"""Thumbnail runtime (worker side): candidate frame scoring and designed-thumbnail rendering."""

from __future__ import annotations

import contextlib
import re
import shutil
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from cutpilot.ai.expansion import latest_result
from cutpilot.core.config import get_settings
from cutpilot.core.errors import ValidationFailed
from cutpilot.core.logging import get_logger
from cutpilot.db.models import AnalysisResult, MediaAsset, MediaMetadata, Project
from cutpilot.media.proxy import extract_frames
from cutpilot.media.thumbnails import candidate_times, score_frame
from cutpilot.services.events import sync_publisher
from cutpilot.storage import build_key, get_storage

log = get_logger(__name__)


def score_candidates(
    session: Session,
    asset: MediaAsset,
    *,
    top: int = 6,
    progress: Callable[[float, str], None] | None = None,
    work_id: str | None = None,
    times: list[float] | None = None,
    merge: bool = False,
) -> list[dict[str, Any]]:
    """Score candidate frames (sharpness, exposure, faces, framing, text-safe area) and store the
    best ones as full-resolution JPEGs (`thumbnail_candidate` assets). Returns the candidate list."""
    if asset.media_type != "video":
        raise ValidationFailed("Thumbnails need a video asset")

    def report(f: float, msg: str) -> None:
        if progress:
            progress(f, msg)

    project = session.get(Project, asset.project_id)
    assert project is not None
    _prior = (
        (latest_result(session, asset.id, "thumbnails") or AnalysisResult(data={})).data.get(
            "candidates"
        )
        if merge
        else None
    )
    meta = session.execute(
        select(MediaMetadata).where(MediaMetadata.asset_id == asset.id)
    ).scalar_one_or_none()
    duration = float(meta.duration or 0.0) if meta else 0.0
    scenes = (latest_result(session, asset.id, "scenes") or AnalysisResult(data={})).data.get(
        "scenes", []
    )
    content = (latest_result(session, asset.id, "content") or AnalysisResult(data={})).data
    vision = (latest_result(session, asset.id, "vision") or AnalysisResult(data={})).data
    key_times = [
        float(k["start"]) for k in content.get("aggregate", {}).get("key_statements", [])[:10]
    ]
    key_times += [
        float(f["t"])
        for f in vision.get("frames", [])
        if float(f.get("thumbnail_candidate", 0)) >= 0.6
    ]
    if times is None:
        times = candidate_times(duration, scenes, key_times)
    work = Path(get_settings().work_dir) / "jobs" / (work_id or uuid.uuid4().hex)
    storage = get_storage()
    try:
        report(0.1, f"Scoring {len(times)} candidate frames")
        proxy = (
            session.execute(
                select(MediaAsset).where(
                    MediaAsset.parent_asset_id == asset.id, MediaAsset.kind == "proxy"
                )
            )
            .scalars()
            .first()
            or asset
        )
        with storage.as_local_file(proxy.storage_key, suffix=".mp4") as video:
            frames = extract_frames(video, work / "cand", times, width=640)
            scored = []
            for t, f in zip(times, frames, strict=True):
                s = score_frame(f)
                scored.append({"time": t, **s})
            scored.sort(key=lambda x: -x["score"])
            best = scored[:top]
            report(0.7, "Extracting full-resolution thumbnails")
        with storage.as_local_file(
            asset.storage_key, suffix=Path(asset.filename).suffix
        ) as original:
            full = extract_frames(original, work / "full", [b["time"] for b in best], width=1920)
        candidates = []
        for b, path in zip(best, full, strict=True):
            out = MediaAsset(
                id=uuid.uuid4(),
                project_id=project.id,
                parent_asset_id=asset.id,
                kind="thumbnail_candidate",
                media_type="image",
                filename=f"thumbnail_{b['time']:.1f}s.jpg",
                mime_type="image/jpeg",
                status="ready",
                storage_key="",
            )
            out.storage_key = build_key(project.id, "thumbnails", f"cand_{out.id}.jpg")
            storage.put_file(out.storage_key, path, "image/jpeg")
            out.size_bytes = storage.size(out.storage_key)
            out.extra = {"score": b["score"], "factors": b["factors"], "time": b["time"]}
            session.add(out)
            session.flush()
            candidates.append(
                {
                    "asset_id": str(out.id),
                    "time": b["time"],
                    "score": b["score"],
                    "factors": b["factors"],
                    "face": b.get("face"),
                }
            )
        session.add(
            AnalysisResult(
                project_id=project.id,
                asset_id=asset.id,
                kind="thumbnails",
                content_hash=asset.content_hash,
                params_hash="v1",
                provider="opencv",
                data={
                    "candidates": (
                        sorted([*candidates, *(_prior or [])], key=lambda c: -float(c["score"]))
                        if merge
                        else candidates
                    ),
                    "evaluated": len(scored),
                },
            )
        )
        session.commit()
    finally:
        shutil.rmtree(work, ignore_errors=True)
    sync_publisher.publish(
        "thumbnail_generation.completed",
        {"asset_id": str(asset.id), "count": len(candidates)},
        project_id=project.id,
    )
    return candidates


# ── designed thumbnails ──────────────────────────────────────────────────────

# Default cut-out looks per template (only used when a clear subject was segmented).
CUTOUT_LOOKS: dict[str, dict[str, Any]] = {
    "bold": {
        "cutout": True,
        "background": "blur",
        "outline": "white",
        "glow": True,
        "subject_scale": 1.06,
    },
    "split": {"cutout": True, "background": "original", "outline": "white", "glow": False},
    "boxed": {
        "cutout": True,
        "background": "color",
        "outline": "white",
        "glow": True,
        "subject_scale": 1.04,
    },
}

TEMPLATE_ACCENT = {"bold": "#FFD400", "split": "#FF3B30", "boxed": "#FFD400", "minimal": "#FFD400"}


def compute_mask_to_storage(
    *, project_id: uuid.UUID, frame_id: uuid.UUID, frame_key: str, keep_loaded: bool = True
) -> tuple[str, dict[str, Any]]:
    """Segment the subject of a stored frame and save the mask PNG. Pure (no DB)."""
    import tempfile

    from PIL import Image

    from cutpilot.media.segmentation import quality, segment

    storage = get_storage()
    with storage.as_local_file(frame_key, suffix=".jpg") as frame:
        mask = segment(Image.open(frame), keep_loaded=keep_loaded)
    key = build_key(project_id, "thumbnails", f"mask_{frame_id}.png")
    with tempfile.TemporaryDirectory(prefix="mask-") as tmp:
        out = Path(tmp) / "mask.png"
        mask.save(out, optimize=True)
        storage.put_file(key, out, "image/png")
    return key, quality(mask).to_dict()


def ensure_mask(session: Session, frame: MediaAsset) -> tuple[str | None, dict[str, Any] | None]:
    """Worker-side: subject mask for a candidate frame, computed once and cached on the asset."""
    from cutpilot.media.segmentation import is_available

    extra = frame.extra or {}
    if extra.get("mask_key"):
        return extra["mask_key"], extra.get("mask_quality")
    if not is_available():
        return None, None
    try:
        key, q = compute_mask_to_storage(
            project_id=frame.project_id, frame_id=frame.id, frame_key=frame.storage_key
        )
    except Exception as exc:  # cut-outs are an enhancement; designs still render without them
        log.warning("subject_mask_failed", frame_id=str(frame.id), error=str(exc)[:300])
        return None, None
    frame.extra = {**extra, "mask_key": key, "mask_quality": q}
    session.commit()
    return key, q


def render_to_storage(
    *,
    project_id: uuid.UUID,
    design_id: uuid.UUID,
    revision: int,
    frame_key: str,
    spec: Any,
    frame_score: float,
    old_key: str | None = None,
    mask_key: str | None = None,
) -> dict[str, Any]:
    """Render a DesignSpec from a stored frame and save it as JPEG. Pure (no DB) so the API can call it
    from a thread for instant re-renders while editing."""
    import tempfile

    from PIL import Image

    from cutpilot.media.thumbnail_design import design_score, render

    storage = get_storage()
    mask = None
    if mask_key:  # framing uses the subject even without a cut-out
        with storage.as_local_file(mask_key, suffix=".png") as mpath:
            mask = Image.open(mpath).convert("L")
            mask.load()
    with storage.as_local_file(frame_key, suffix=".jpg") as frame:
        img, facts = render(frame, spec, mask=mask)
    key = build_key(project_id, "thumbnails", f"design_{design_id}_{revision}.jpg")
    with tempfile.TemporaryDirectory(prefix="thumb-") as tmp:
        out = Path(tmp) / "design.jpg"
        img.save(out, "JPEG", quality=90, optimize=True, progressive=True)
        storage.put_file(key, out, "image/jpeg")
    if old_key and old_key != key:
        with contextlib.suppress(Exception):  # an orphaned old revision is harmless
            storage.delete(old_key)
    scores = design_score(frame_score, facts, spec, img)
    return {
        "image_key": key,
        "revision": revision,
        "width": img.width,
        "height": img.height,
        "score": scores["score"],
        "factors": {**{k: v for k, v in scores.items() if k != "score"}, "layout": facts},
    }


def _candidates_for(session: Session, asset: MediaAsset) -> list[dict[str, Any]]:
    row = latest_result(session, asset.id, "thumbnails")
    if row is None:
        return []
    out = []
    for c in row.data.get("candidates", []):
        frame = session.get(MediaAsset, uuid.UUID(c["asset_id"]))
        if frame is not None and frame.storage_key:
            out.append({**c, "storage_key": frame.storage_key})
    return out


_WORD = re.compile(r"[a-z0-9]+")
_STOP = {
    "the",
    "a",
    "an",
    "and",
    "or",
    "of",
    "to",
    "in",
    "on",
    "for",
    "with",
    "this",
    "that",
    "is",
    "are",
    "you",
    "your",
    "my",
    "i",
    "it",
    "its",
    "how",
    "why",
    "what",
    "can",
    "do",
    "does",
    "will",
    "just",
    # channel talk that says nothing about the subject
    "back",
    "welcome",
    "channel",
    "today",
    "next",
    "first",
    "finally",
    "thanks",
    "watching",
    "time",
    "video",
    "subscribe",
    "here",
    "there",
    "really",
    "very",
    "about",
}


def _stems(text: str) -> set[str]:
    out = set()
    for w in _WORD.findall(text.lower().replace("'s", "")):
        if w in _STOP or len(w) < 3:
            continue
        out.add(w[:-1] if w.endswith("s") and len(w) > 4 else w)
    return out


def headline_moment(headline: str, segments: list[dict[str, Any]]) -> tuple[float, float] | None:
    """The transcript segment a headline is about (most shared words), as (start, end)."""
    want = _stems(headline)
    best, best_score = None, 0.0
    for seg in segments:
        # Longer shared words are more distinctive ("parrot" beats "talk").
        overlap = sum(len(w) for w in want & _stems(seg["text"]))
        if overlap > best_score:
            best, best_score = seg, overlap
    return (float(best["start"]), float(best["end"])) if best else None


def frame_in(candidates: list[dict[str, Any]], start: float, end: float) -> dict[str, Any] | None:
    inside = [c for c in candidates if start - 0.3 <= float(c["time"]) <= end + 0.6]
    return max(inside, key=lambda c: float(c["score"])) if inside else None


def diverse(candidates: list[dict[str, Any]], n: int, gap: float = 3.0) -> list[dict[str, Any]]:
    picked: list[dict[str, Any]] = []
    for c in sorted(candidates, key=lambda c: -float(c["score"])):
        if all(abs(float(c["time"]) - float(p["time"])) >= gap for p in picked):
            picked.append(c)
        if len(picked) >= n:
            break
    return picked or candidates[:n]


def generate_designs(
    session: Session,
    asset: MediaAsset,
    *,
    count: int = 4,
    aspect: str = "16:9",
    templates: list[str] | None = None,
    headline: str | None = None,
    user_id: uuid.UUID | None = None,
    job_id: uuid.UUID | None = None,
    progress: Callable[[float, str], None] | None = None,
    work_id: str | None = None,
) -> list[Any]:
    from cutpilot.ai.context import format_transcript
    from cutpilot.ai.expansion import current_transcript
    from cutpilot.ai.router import AIRouter, available_providers
    from cutpilot.ai.thumbnail_text import clean_headline, generate_headlines
    from cutpilot.db.models import ThumbnailDesign, TranscriptSegment
    from cutpilot.media.thumbnail_design import TEMPLATES, DesignSpec

    def report(f: float, msg: str) -> None:
        if progress:
            progress(f, msg)

    project = session.get(Project, asset.project_id)
    assert project is not None
    report(0.05, "Finding the best frames")
    candidates = _candidates_for(session, asset)
    if not candidates:
        score_candidates(
            session, asset, top=8, progress=lambda f, m: report(0.05 + 0.4 * f, m), work_id=work_id
        )
        candidates = _candidates_for(session, asset)
    if not candidates:
        raise ValidationFailed("Could not extract usable frames from this video")
    frames = diverse(candidates, max(1, min(count, 4)))

    segments: list[dict[str, Any]] = []
    transcript_row = current_transcript(session, project.id, asset.id)
    if transcript_row is not None:
        segments = [
            {"start": s.start, "end": s.end, "text": s.text}
            for s in session.execute(
                select(TranscriptSegment)
                .where(TranscriptSegment.transcript_id == transcript_row.id)
                .order_by(TranscriptSegment.index)
            ).scalars()
        ]

    report(0.5, "Writing headline options")
    if headline and headline.strip():
        heads = [{"text": clean_headline(headline) or headline.strip()[:60], "highlight": ""}]
    else:
        content = (latest_result(session, asset.id, "content") or AnalysisResult(data={})).data
        excerpt = ""
        transcript = current_transcript(session, project.id, asset.id)
        if transcript is not None:
            segs = session.execute(
                select(TranscriptSegment)
                .where(TranscriptSegment.transcript_id == transcript.id)
                .order_by(TranscriptSegment.index)
                .limit(40)
            ).scalars()
            excerpt = format_transcript(
                [{"start": s.start, "end": s.end, "text": s.text} for s in segs]
            )
        router = (
            AIRouter(session, project_id=project.id, user_id=user_id)
            if available_providers()
            else None
        )
        heads, _source = generate_headlines(
            router,
            project_name=project.name,
            content=content,
            transcript_excerpt=excerpt,
            count=max(3, count),
        )
    tpls = [t for t in (templates or list(TEMPLATES)) if t in TEMPLATES] or list(TEMPLATES)

    # Show what each headline is about: pick (or extract) a frame from the moment it refers to.
    head_frames: list[dict[str, Any] | None] = []
    for head in heads[:count]:
        moment = headline_moment(head["text"], segments) if segments else None
        cand = frame_in(candidates, *moment) if moment else None
        if moment and cand is None:
            mid = moment[0] + (moment[1] - moment[0]) * 0.4
            score_candidates(session, asset, top=1, times=[mid], merge=True, work_id=work_id)
            candidates = _candidates_for(session, asset)
            cand = frame_in(candidates, *moment)
        head_frames.append(cand)
    picked = {c["asset_id"] for c in head_frames if c}
    frames = [c for c in head_frames if c] + [c for c in frames if c["asset_id"] not in picked]

    report(0.52, "Cutting out the subject")
    masks: dict[str, tuple[str | None, dict[str, Any] | None]] = {}
    for cand in frames:
        frame_asset = session.get(MediaAsset, uuid.UUID(cand["asset_id"]))
        masks[cand["asset_id"]] = ensure_mask(session, frame_asset) if frame_asset else (None, None)

    created = []
    for i in range(count):
        report(0.55 + 0.4 * i / max(1, count), f"Designing thumbnail {i + 1} of {count}")
        tpl = tpls[i % len(tpls)]
        head = heads[i % len(heads)]
        cand = (head_frames[i] if i < len(head_frames) else None) or frames[i % len(frames)]
        mask_key, mask_q = masks.get(cand["asset_id"], (None, None))
        look = CUTOUT_LOOKS.get(tpl) if mask_key and (mask_q or {}).get("usable") else None
        spec = DesignSpec(
            headline=head["text"],
            template=tpl,  # type: ignore[arg-type]
            aspect=aspect if aspect in ("16:9", "9:16", "1:1") else "16:9",  # type: ignore[arg-type]
            highlight=head.get("highlight") or None,
            accent=TEMPLATE_ACCENT.get(tpl, "#FFD400")
            if i < len(tpls)
            else ["#FFD400", "#FF3B30", "#00E5FF", "#7CFF4F"][i % 4],
            face=cand.get("face"),
            extra={"frame_score": float(cand["score"])},
            **(look or {}),
        )
        row = ThumbnailDesign(
            id=uuid.uuid4(),
            project_id=project.id,
            source_asset_id=asset.id,
            frame_asset_id=uuid.UUID(cand["asset_id"]),
            job_id=job_id,
            frame_time=float(cand["time"]),
            aspect=spec.aspect,
            template=spec.template,
            headline=spec.headline,
            spec={
                **{
                    k: v
                    for k, v in spec.to_dict().items()
                    if k not in ("headline", "template", "aspect")
                },
                "subject": mask_q,
            },
        )
        result = render_to_storage(
            project_id=project.id,
            design_id=row.id,
            revision=1,
            frame_key=cand["storage_key"],
            spec=spec,
            frame_score=float(cand["score"]),
            mask_key=mask_key,
        )
        for k, v in result.items():
            setattr(row, k, v)
        session.add(row)
        session.commit()
        created.append(row)
    sync_publisher.publish(
        "thumbnail_design.completed",
        {"asset_id": str(asset.id), "designs": [str(d.id) for d in created]},
        project_id=project.id,
    )
    return created
