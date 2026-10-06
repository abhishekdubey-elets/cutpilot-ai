"""Apply an editing style profile to the user's footage ("Edit Like This").

Deterministic: the profile's measurements plus the project's own analysis (pauses, fillers,
transcript word timings, content analysis, scenes, colour stats) become ordinary `EditOperation`s.
Nothing here calls an LLM, so the same profile on the same footage always yields the same proposal,
and every change can be previewed, applied or rejected like any other edit.

Order matters: pauses/fillers are removed first, then shots are split at word gaps (timeline time
of the tightened cut) to reach the reference's shot length, alternating punch-ins make those jump
cuts visible, and the remaining layers (zooms, captions, B-roll, music, colour, transitions, fades)
go on top.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from cutpilot.ai.context import ProjectContext
from cutpilot.ai.expansion import estimate_duration_delta, expand_operations
from cutpilot.ai.style import StyleProfileData
from cutpilot.timeline.engine import apply_operations
from cutpilot.timeline.model import Clip, TimelineDocument
from cutpilot.timeline.operations import EditOperation

COMPONENTS = (
    "pacing",
    "jump_cuts",
    "zooms",
    "captions",
    "broll",
    "music",
    "color",
    "transitions",
    "intro_outro",
)


@dataclass
class StyleApplyOptions:
    pacing: bool = True
    jump_cuts: bool = True
    zooms: bool = True
    captions: bool = True
    broll: bool = True
    music: bool = True
    color: bool = True
    transitions: bool = True
    intro_outro: bool = True
    intensity: float = 1.0  # 0.25 (a hint of the style) .. 1.0 (match the reference)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> StyleApplyOptions:
        data = data or {}
        opts = cls(**{k: bool(data[k]) for k in COMPONENTS if k in data})
        if "intensity" in data:
            opts.intensity = min(1.0, max(0.25, float(data["intensity"])))
        return opts


@dataclass
class MusicCandidate:
    asset_id: str
    name: str
    duration: float
    level_db: float | None  # mean volume (dBFS) of the track


@dataclass
class BrollCandidate:
    asset_id: str
    name: str
    tokens: set[str]
    duration: float | None


@dataclass
class StyleInputs:
    words: list[dict[str, Any]] = field(default_factory=list)  # transcript words, source time
    target_color: dict[str, float] | None = None
    music: MusicCandidate | None = None
    broll: list[BrollCandidate] = field(default_factory=list)


@dataclass
class StylePlan:
    operations: list[EditOperation]
    summary: str
    notes: list[str]
    warnings: list[str]
    report: dict[str, Any]
    document: TimelineDocument
    rejected: list[dict[str, Any]]
    estimated_duration_delta: float


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


# ── measuring a timeline the same way we measure the reference ──────────────


def timeline_style_stats(
    doc: TimelineDocument, scenes_by_asset: dict[str, list[float]] | None = None
) -> dict[str, Any]:
    """Shot length / cut rate / zoom rate of a timeline, comparable with a StyleProfileData."""
    duration = doc.duration()
    track = doc.primary_video_track()
    clips = [c for c in track.sorted_clips() if c.kind in ("video", "image", "broll")]
    cuts = max(0, len(clips) - 1)
    for c in clips:  # scene changes baked into the footage count as cuts too
        for t in (scenes_by_asset or {}).get(c.asset_id or "", []):
            if c.source_in + 0.2 < t < c.source_out - 0.2:
                cuts += 1
    # Zoom *moves* only: held punch-ins are framing changes on cuts, not zooms.
    zooms = sum(
        1
        for c in clips
        for fx in c.effects
        if fx.type == "zoom"
        and fx.enabled
        and fx.params.get("ease") != "hold"
        and not fx.params.get("continues")  # the same zoom continuing across a cut
    )
    captions = [c for t in doc.tracks_of_kind("caption") for c in t.clips]
    broll = sum(
        c.duration
        for t in doc.tracks_of_kind("video")[1:]
        for c in t.clips
        if c.kind in ("broll", "image")
    )
    minutes = max(duration / 60.0, 1e-6)
    return {
        "duration": round(duration, 2),
        "average_shot_duration": round(duration / (cuts + 1), 2) if duration else 0.0,
        "cuts_per_minute": round(cuts / minutes, 1) if duration else 0.0,
        "zooms_per_minute": round(zooms / minutes, 1) if duration else 0.0,
        "captions": bool(captions),
        "broll_ratio": round(broll / duration, 3) if duration else 0.0,
        "music": any(c.kind == "music" for t in doc.tracks_of_kind("audio") for c in t.clips),
    }


# ── planning ────────────────────────────────────────────────────────────────


def _word_gaps_timeline(
    doc: TimelineDocument, asset_id: str, words: list[dict[str, Any]]
) -> list[float]:
    """Mid-points of the gaps between consecutive words, mapped to timeline time."""
    gaps: list[float] = []
    for a, b in itertools.pairwise(words):
        mid = (float(a["end"]) + float(b["start"])) / 2
        for start, _end in doc.source_to_timeline_ranges(asset_id, mid - 1e-3, mid + 1e-3):
            gaps.append(start)
    return sorted(gaps)


def _split_points(clip: Clip, target: float, gaps: list[float]) -> list[float]:
    dur = clip.duration
    if dur < 1.6 * target:
        return []
    n = max(2, round(dur / target))
    step = dur / n
    min_piece = 0.55 * target
    points: list[float] = []
    for k in range(1, n):
        want = clip.timeline_start + k * step
        inside = [
            g
            for g in gaps
            if clip.timeline_start + min_piece <= g <= clip.timeline_end - min_piece
            and abs(g - want) <= 0.45 * step
        ]
        at = min(inside, key=lambda g: abs(g - want)) if inside else (want if not gaps else None)
        if at is not None and (not points or at - points[-1] >= min_piece):
            points.append(round(at, 3))
    return points


def build_style_plan(
    session: Session,
    ctx: ProjectContext,
    profile: StyleProfileData,
    options: StyleApplyOptions,
    inputs: StyleInputs,
    *,
    style_name: str,
    base_document: TimelineDocument | None = None,
) -> StylePlan:
    base = base_document or ctx.document
    asset_id = str(ctx.asset.id)
    k = options.intensity
    notes: list[str] = []
    warnings: list[str] = []
    caption_style = base.settings.caption_style.model_dump()

    # 1 ── pacing: tighten pauses to the reference's typical pause, drop fillers ─────────────
    stage1: list[EditOperation] = []
    keep = profile.pause_target + (1 - k) * 0.5
    if options.pacing and ctx.silence:
        segs = []
        for s in ctx.silence.get("segments", []):
            if s["end"] - s["start"] >= keep + 0.2:
                a, b = s["start"] + keep / 2, s["end"] - keep / 2
                # Only the parts of the pause still on the timeline (earlier edits may have cut it).
                for c in [c for t, c in base.clips_for_asset(asset_id) if t.kind == "video"]:
                    x, y = max(a, c.source_in), min(b, c.source_out)
                    if y - x >= 0.15:
                        segs.append({"start": round(x, 3), "end": round(y, 3), "label": "pause"})
        if segs:
            stage1.append(
                EditOperation(
                    type="silence_removal",
                    asset_id=asset_id,
                    segments=segs,
                    reason=f"Tighten pauses to ~{keep:.1f}s like the reference",
                    source="ai",
                    confidence=0.9,
                    params={"style": style_name},
                )
            )
    elif options.pacing:
        warnings.append("Run audio analysis to tighten pauses to the reference's pacing.")
    if options.pacing and profile.pacing != "slow" and (ctx.filler or {}).get("segments"):
        stage1.append(
            EditOperation(
                type="filler_word_removal",
                asset_id=asset_id,
                params={"auto": True, "style": style_name},
                reason="Remove filler words (reference pacing)",
                source="ai",
                confidence=0.9,
            )
        )
    expanded1, n1 = expand_operations(
        session,
        project_id=ctx.project.id,
        asset_id=ctx.asset.id,
        operations=stage1,
        caption_style=caption_style,
    )
    notes += n1
    doc1 = apply_operations(base, expanded1).document
    after_pacing = doc1.duration()

    # 2 ── jump cuts at word gaps + alternating punch-ins ──────────────────────────────────
    stage2: list[EditOperation] = []
    vtrack = doc1.primary_video_track()
    shots: list[tuple[float, float]] = []
    target = _clamp(profile.average_shot_duration, 0.8, 30.0) / max(0.25, k)
    gaps = _word_gaps_timeline(doc1, asset_id, inputs.words) if inputs.words else []
    jump_style = profile.jump_cut_frequency > 0 and profile.punch_in_ratio >= 0.25
    # A hard-cut reference (many short shots, no jump cuts) still means "cut more often": split long
    # takes too, and punch in on alternate pieces so each cut reads as a new shot.
    current_avg = timeline_style_stats(
        doc1, {asset_id: [float(sc["start"]) for sc in ctx.scenes[1:]]}
    )["average_shot_duration"]
    hard_cut_pacing = (
        profile.jump_cut_frequency == 0 and current_avg > 1.5 * profile.average_shot_duration
    )
    want_punch = options.jump_cuts and (jump_style or hard_cut_pacing)
    for clip in [c for c in vtrack.sorted_clips() if c.kind == "video"]:
        pts = _split_points(clip, target, gaps) if want_punch else []
        for (
            at
        ) in pts:  # by position: clip ids from this dry run are not stable across re-application
            stage2.append(
                EditOperation(
                    type="split",
                    time_ref="timeline",
                    timestamp=at,
                    params={"primary_only": True},
                    reason=f"Cut to match the reference's {profile.average_shot_duration:.1f}s shots",
                    source="ai",
                    confidence=0.8,
                )
            )
        edges = [clip.timeline_start, *pts, clip.timeline_end]
        shots.extend(itertools.pairwise(edges))
    punch = _clamp(profile.punch_in_scale, 1.06, 1.35)
    punched: set[int] = set()
    if want_punch:
        # As many punch-ins as the reference has per second (its punched jump cuts), spread evenly
        # and never on consecutive shots, so framing alternates like a real jump-cut edit.
        rate = (
            profile.jump_cut_frequency * profile.punch_in_ratio
            if jump_style
            else 0.5 * len(shots) / max(after_pacing, 1e-6)  # hard cuts: every other piece
        )
        target_n = round(rate * after_pacing * k)
        target_n = max(1, min(target_n, len(shots) // 2))
        stride = max(2, len(shots) / target_n)
        picks = sorted({min(len(shots) - 1, round(1 + j * stride)) for j in range(target_n)})
        for i, (a, b) in enumerate(shots):
            if i in picks and b - a >= 0.6:
                punched.add(i)
                stage2.append(
                    EditOperation(
                        type="zoom",
                        time_ref="timeline",
                        timestamp=round(a + 0.02, 3),
                        duration=round(b - a - 0.04, 3),
                        scale=round(1 + (punch - 1) * (0.6 + 0.4 * k), 3),
                        params={"ease": "hold", "x": 0.5, "y": 0.42, "style": style_name},
                        reason="Punch-in on the jump cut",
                        source="ai",
                        confidence=0.75,
                    )
                )
    elif options.jump_cuts and profile.jump_cut_frequency > 0:
        notes.append("Reference uses plain jump cuts; tightened pauses already create them.")

    # 3 ── emphasis zooms on key statements ────────────────────────────────────────────────
    if options.zooms and profile.smooth_zoom_frequency > 0:
        wanted = round(profile.smooth_zoom_frequency * after_pacing * k)
        wanted = min(wanted, int(after_pacing // 6) or 1)
        aggregate = (ctx.content or {}).get("aggregate", {})
        candidates = sorted(
            aggregate.get("key_statements", []) + aggregate.get("hooks", []),
            key=lambda x: -(x.get("importance") or x.get("score") or 0.0),
        ) or sorted(ctx.transcript_segments, key=lambda s: -(s["end"] - s["start"]))
        placed: list[float] = []
        scale = round(1 + (_clamp(profile.zoom_scale, 1.05, 1.3) - 1) * (0.6 + 0.4 * k), 3)
        for c in candidates:
            if len(placed) >= wanted:
                break
            ranges = doc1.source_to_timeline_ranges(asset_id, float(c["start"]), float(c["end"]))
            if not ranges:
                continue
            t0 = ranges[0][0]
            shot = next((i for i, (a, b) in enumerate(shots) if a <= t0 < b), None)
            if shot in punched or any(abs(t0 - p) < 5.0 for p in placed):
                continue
            a, b = shots[shot] if shot is not None else (t0, t0 + 2.5)
            dur = _clamp(min(b, ranges[0][1]) - t0, 1.2, 3.0)
            placed.append(t0)
            stage2.append(
                EditOperation(
                    type="zoom",
                    time_ref="timeline",
                    timestamp=round(t0 + 0.05, 3),
                    duration=round(dur, 3),
                    scale=scale,
                    params={"ease": "in_out", "style": style_name},
                    reason=f"Emphasis zoom: {str(c.get('text', ''))[:60]}",
                    source="ai",
                    confidence=0.7,
                )
            )
        if wanted and not placed:
            notes.append(
                "No suitable sentences found for emphasis zooms (run Analyze for key statements)."
            )

    # 4 ── B-roll ──────────────────────────────────────────────────────────────────────────
    if options.broll and profile.broll_density in ("medium", "high"):
        opps = (ctx.content or {}).get("aggregate", {}).get("broll_opportunities", [])
        want = max(1, round(profile.broll_ratio * after_pacing * k / 3.5))
        if not opps:
            warnings.append(
                "The reference cuts to B-roll often — run Analyze to get B-roll suggestions."
            )
        else:
            from cutpilot.services.broll_service import tokens

            step = max(1, len(opps) // want)
            for opp in opps[::step][:want]:
                query = str(opp.get("query") or opp.get("text") or "").strip()
                q = tokens(query)
                best = max(inputs.broll, key=lambda b: len(q & b.tokens), default=None)
                match = best if best and q and len(q & best.tokens) / len(q) >= 0.34 else None
                dur = _clamp(float(opp["end"]) - float(opp["start"]), 2.0, 4.0)
                if match and match.duration:
                    dur = min(dur, match.duration)
                stage2.append(
                    EditOperation(
                        type="insert_broll",
                        asset_id=asset_id,
                        timestamp=float(opp["start"]),
                        duration=round(dur, 3),
                        query=query or "b-roll",
                        params={"broll_asset_id": match.asset_id} if match else {},
                        reason=f"B-roll like the reference ({profile.broll_density} density)",
                        source="ai",
                        confidence=0.65,
                    )
                )
            if not any(b.tokens for b in inputs.broll):
                notes.append("B-roll spots are marked on the timeline; upload B-roll to fill them.")

    # 5 ── captions ────────────────────────────────────────────────────────────────────────
    if options.captions and profile.caption.style != "none":
        cap = profile.caption
        if any(c for t in doc1.tracks_of_kind("caption") for c in t.clips):
            notes.append(
                f"Timeline already has captions; set their style to '{cap.preset}' in Sequence settings to match."
            )
        elif not inputs.words:
            warnings.append("Captions need a transcript — transcribe the footage first.")
        else:
            style = {
                "preset": cap.preset or "bold",
                "position": cap.position,
                "uppercase": cap.uppercase,
                "max_words_per_cue": cap.words_per_cue,
            }
            if cap.highlight_color:
                style["highlight_color"] = cap.highlight_color
            if cap.text_color and cap.style != "boxed":
                style["color"] = cap.text_color
            if cap.animation != "none":
                style["animation"] = cap.animation
            stage2.append(
                EditOperation(
                    type="caption",
                    asset_id=asset_id,
                    params={"auto": True, "style": style, "max_words": cap.words_per_cue},
                    reason=f"{cap.style.title()} captions like the reference",
                    source="ai",
                )
            )

    # 6 ── music bed at the reference's level ──────────────────────────────────────────────
    if options.music and profile.music_presence:
        if inputs.music is None:
            rel = (
                f" ~{abs(profile.music_to_voice_db):.0f} dB under the voice"
                if profile.music_to_voice_db
                else ""
            )
            warnings.append(
                f"The reference has background music{rel}; upload a music track and re-apply to match it."
            )
        else:
            voice = (ctx.audio_stats or {}).get("mean_volume_db")
            rel = profile.music_to_voice_db if profile.music_to_voice_db is not None else -20.0
            gain = -18.0
            if voice is not None and inputs.music.level_db is not None:
                gain = _clamp(float(voice) + rel - inputs.music.level_db, -40.0, 0.0)
            stage2.append(
                EditOperation(
                    type="music",
                    asset_id=inputs.music.asset_id,
                    time_ref="timeline",
                    timestamp=0.0,
                    duration=round(after_pacing, 3),
                    params={
                        "gain_db": round(gain, 1),
                        "loop": True,
                        "ducking": True,
                        "source_duration": inputs.music.duration,
                        "name": inputs.music.name,
                        "fade_in": 1.0,
                        "fade_out": 2.0,
                    },
                    reason=f"Music bed at {rel:.0f} dB relative to the voice, like the reference",
                    source="ai",
                    confidence=0.8,
                )
            )

    # 7 ── colour match ────────────────────────────────────────────────────────────────────
    if options.color and inputs.target_color and profile.color.saturation > 0:
        ref, tgt = profile.color, inputs.target_color
        params: dict[str, float] = {}
        sat = _clamp(ref.saturation / max(tgt["saturation"], 0.02), 0.6, 1.6)
        con = _clamp(ref.contrast / max(tgt["contrast"], 0.02), 0.85, 1.3)
        bri = _clamp((ref.brightness - tgt["brightness"]) * 0.8, -0.12, 0.12)
        warm = _clamp((ref.warmth - tgt["warmth"]) / 40.0, -0.25, 0.25)
        if abs(sat - 1) >= 0.05:
            params["saturation"] = round(1 + (sat - 1) * k, 3)
        if abs(con - 1) >= 0.04:
            params["contrast"] = round(1 + (con - 1) * k, 3)
        if abs(bri) >= 0.02:
            params["brightness"] = round(bri * k, 3)
        if abs(warm) >= 0.03:
            params["warmth"] = round(warm * k, 3)
        if params:
            stage2.append(
                EditOperation(
                    type="color_adjustment",
                    params={**params, "style": style_name},
                    reason=f"Match the reference look ({ref.look})",
                    source="ai",
                    confidence=0.7,
                )
            )

    # 8 ── transitions at real scene changes ───────────────────────────────────────────────
    tmix = profile.transitions
    soft = max(("crossfade", "fade_black"), key=lambda n: getattr(tmix, n))
    if options.transitions and getattr(tmix, soft) >= 0.15:
        scene_points = [
            s
            for sc in ctx.scenes[1:]
            for s, _ in doc1.source_to_timeline_ranges(
                asset_id, float(sc["start"]), float(sc["start"]) + 0.05
            )
        ]
        boundaries = [(c, c.timeline_end) for c in vtrack.sorted_clips()[:-1]]
        used = 0
        for _clip, end in boundaries:
            if any(abs(end - p) <= 0.5 for p in scene_points):
                stage2.append(
                    EditOperation(
                        type="transition",
                        time_ref="timeline",  # by position: dry-run clip ids are not stable
                        timestamp=round(end, 3),
                        params={
                            "kind": soft,
                            "duration": 0.5 if soft == "crossfade" else 0.8,
                            "position": "out",
                        },
                        reason=f"{soft.replace('_', ' ')} at a scene change, like the reference",
                        source="ai",
                        confidence=0.6,
                    )
                )
                used += 1
        if not used:
            notes.append(
                f"The reference uses {soft.replace('_', ' ')}s between scenes; your footage has no scene changes to apply them to."
            )

    # 9 ── intro / outro ───────────────────────────────────────────────────────────────────
    if options.intro_outro:
        if profile.intro.fade_in:
            stage2.append(
                EditOperation(
                    type="fade_video",
                    params={"position": "in", "duration": 0.6},
                    reason="Fade in like the reference",
                    source="ai",
                )
            )
        if profile.outro.fade_out:
            stage2 += [
                EditOperation(
                    type="fade_video",
                    params={"position": "out", "duration": 1.0},
                    reason="Fade out like the reference",
                    source="ai",
                ),
                EditOperation(
                    type="fade_audio",
                    params={"position": "out", "duration": 1.0},
                    reason="Fade audio out",
                    source="ai",
                ),
            ]
        if profile.intro.style == "cold_open":
            hooks = (ctx.content or {}).get("summary", {}).get("best_hooks", [])
            if hooks and float(hooks[0]["start"]) > 5.0:
                notes.append(
                    f"The reference opens cold on a hook — consider moving '{str(hooks[0].get('text', ''))[:60]}' "
                    f"({hooks[0]['start']:.0f}s) to the start."
                )
        if profile.intro.title_card:
            notes.append("The reference opens with a title card — add one with a text overlay.")
        if profile.outro.style == "end_card":
            notes.append(
                f"The reference ends on a ~{profile.outro.end_card_seconds:.0f}s end card."
            )
    if profile.loudness_lufs is not None:
        stage2.append(
            EditOperation(
                type="normalize_audio", reason="Normalise loudness for delivery", source="ai"
            )
        )

    expanded2, n2 = expand_operations(
        session,
        project_id=ctx.project.id,
        asset_id=ctx.asset.id,
        operations=stage2,
        caption_style=caption_style,
    )
    notes += n2
    final = apply_operations(base, [*expanded1, *expanded2])
    rejected = [
        {"operation": op.model_dump(mode="json"), "reason": why} for op, why in final.rejected
    ]
    scenes = {asset_id: [float(s["start"]) for s in ctx.scenes[1:]]}
    before = timeline_style_stats(base, scenes)
    after = timeline_style_stats(final.document, scenes)
    reference = {
        "duration": profile.duration,
        "average_shot_duration": profile.average_shot_duration,
        "cuts_per_minute": profile.cuts_per_minute,
        "zooms_per_minute": round(profile.smooth_zoom_frequency * 60, 1),
        "captions": profile.caption.style != "none",
        "broll_ratio": profile.broll_ratio,
        "music": profile.music_presence,
    }
    counts: dict[str, int] = {}
    for op in final.applied:
        key = "punch_in" if op.type == "zoom" and op.params.get("ease") == "hold" else op.type
        counts[key] = counts.get(key, 0) + 1
    parts = [
        f"average shot {before['average_shot_duration']:.1f}s → {after['average_shot_duration']:.1f}s "
        f"(reference {profile.average_shot_duration:.1f}s)"
    ]
    if counts.get("punch_in"):
        parts.append(f"{counts['punch_in']} punch-in jump cuts")
    if counts.get("zoom"):
        parts.append(f"{counts['zoom']} emphasis zooms")
    if counts.get("caption"):
        parts.append(f"{profile.caption.style} captions")
    if counts.get("insert_broll"):
        parts.append(f"{counts['insert_broll']} B-roll spots")
    if counts.get("music"):
        parts.append("music bed")
    if counts.get("color_adjustment"):
        parts.append("colour match")
    summary = f"Applied the “{style_name}” style: " + ", ".join(parts) + "."
    return StylePlan(
        operations=final.applied,
        summary=summary,
        notes=notes,
        warnings=warnings,
        report={
            "reference": reference,
            "before": before,
            "after": after,
            "operation_counts": counts,
            "intensity": k,
        },
        document=final.document,
        rejected=rejected,
        estimated_duration_delta=round(final.document.duration() - base.duration(), 3)
        if final.applied
        else estimate_duration_delta(final.applied),
    )
