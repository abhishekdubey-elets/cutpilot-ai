"""Editing style profiles for "Edit Like This".

`build_profile()` turns the deterministic measurements from `cutpilot.analysis.style` into a
`StyleProfileData` — the JSON the user sees and the style applier consumes. An LLM is used only to
*describe* things pixels can't easily name (caption typography, a one-paragraph summary) from a few
sampled frames; every number in the profile comes from measurement.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Literal

import numpy as np
from pydantic import BaseModel, Field

from cutpilot.core.logging import get_logger

log = get_logger(__name__)

Pacing = Literal["slow", "medium", "fast", "very_fast"]
Level = Literal["none", "low", "medium", "high"]
CaptionStyleName = Literal["none", "clean", "dynamic", "karaoke", "boxed"]


class CaptionProfile(BaseModel):
    style: CaptionStyleName = "none"
    preset: str | None = None  # CutPilot caption preset that reproduces it
    position: Literal["top", "center", "bottom"] = "bottom"
    presence: float = 0.0  # share of the runtime with captions on screen
    changes_per_second: float = 0.0
    words_per_cue: int = 6
    uppercase: bool = False
    highlight_color: str | None = None
    text_color: str | None = None
    background: bool = False
    animation: Literal["none", "word", "karaoke", "pop"] = "none"


class ColorProfile(BaseModel):
    saturation: float = 0.0
    brightness: float = 0.0
    contrast: float = 0.0
    warmth: float = 0.0  # Lab b* offset; > 0 warmer
    colorfulness: float = 0.0
    look: str = "neutral"


class TransitionMix(BaseModel):
    cut: float = 1.0
    jump_cut: float = 0.0
    crossfade: float = 0.0
    fade_black: float = 0.0
    dominant: Literal["cut", "jump_cut", "crossfade", "fade_black"] = "cut"


class IntroProfile(BaseModel):
    style: Literal["cold_open", "title_card", "fade_in", "straight_in"] = "straight_in"
    hook_seconds: float = 0.0  # length of the first shot
    fade_in: bool = False
    title_card: bool = False
    cuts_first_5s: int = 0


class OutroProfile(BaseModel):
    style: Literal["fade_out", "end_card", "hard_end"] = "hard_end"
    fade_out: bool = False
    end_card_seconds: float = 0.0


class StyleProfileData(BaseModel):
    """The editing style of a reference video. Frequencies are events per second."""

    version: int = 1
    duration: float = 0.0
    average_shot_duration: float = 0.0
    median_shot_duration: float = 0.0
    cuts_per_minute: float = 0.0
    jump_cut_frequency: float = 0.0
    zoom_frequency: float = 0.0
    smooth_zoom_frequency: float = 0.0
    punch_in_ratio: float = 0.0  # share of jump cuts that change the framing
    punch_in_scale: float = 1.0
    zoom_scale: float = 1.0
    caption_style: CaptionStyleName = "none"
    caption: CaptionProfile = Field(default_factory=CaptionProfile)
    broll_density: Level = "none"
    broll_ratio: float = 0.0
    talking_head: bool = False
    framing: Literal["closeup", "medium", "wide"] = "medium"
    music_presence: bool = False
    music_level_db: float | None = None  # dBFS of the music bed
    music_to_voice_db: float | None = None  # bed level relative to the voice
    music_intensity: Level = "none"
    transitions: TransitionMix = Field(default_factory=TransitionMix)
    pacing: Pacing = "medium"
    pause_target: float = 0.6  # longest pause a typical sentence keeps
    speech_ratio: float = 0.0
    loudness_lufs: float | None = None
    color: ColorProfile = Field(default_factory=ColorProfile)
    intro: IntroProfile = Field(default_factory=IntroProfile)
    outro: OutroProfile = Field(default_factory=OutroProfile)
    summary: str = ""
    notes: list[str] = Field(default_factory=list)


class CaptionLook(BaseModel):
    present: bool = False
    uppercase: bool = False
    text_color: str = "#FFFFFF"
    highlight_color: str = ""
    background_box: bool = False
    animation: Literal["none", "word", "karaoke", "pop"] = "none"
    weight: Literal["regular", "bold", "heavy"] = "bold"


class StyleNarrative(BaseModel):
    name: str = ""
    summary: str = ""
    caption: CaptionLook = Field(default_factory=CaptionLook)
    editing_notes: list[str] = Field(default_factory=list)


# ── profile from measurements (deterministic) ────────────────────────────────


def pacing_for(avg_shot: float, cuts_per_minute: float) -> Pacing:
    if avg_shot <= 1.8 or cuts_per_minute >= 33:
        return "very_fast"
    if avg_shot <= 3.5 or cuts_per_minute >= 17:
        return "fast"
    if avg_shot <= 8.0:
        return "medium"
    return "slow"


def _level(ratio: float) -> Level:
    if ratio < 0.04:
        return "none"
    if ratio < 0.12:
        return "low"
    if ratio < 0.3:
        return "medium"
    return "high"


def _look(color: dict[str, float]) -> str:
    if not color:
        return "neutral"
    parts = []
    parts.append("warm" if color["warmth"] > 6 else "cool" if color["warmth"] < -4 else "neutral")
    parts.append(
        "vibrant"
        if color["saturation"] > 0.45
        else "muted"
        if color["saturation"] < 0.2
        else "natural"
    )
    if color["contrast"] > 0.27:
        parts.append("high-contrast")
    elif color["contrast"] < 0.14:
        parts.append("flat")
    if color["brightness"] > 0.62:
        parts.append("bright")
    elif color["brightness"] < 0.33:
        parts.append("moody")
    return ", ".join(parts)


def caption_from_measurement(cap: dict[str, Any], *, presence_min: float = 0.25) -> CaptionProfile:
    presence = float(cap.get("presence", 0.0))
    rate = float(cap.get("change_rate", 0.0))
    if presence < presence_min:
        return CaptionProfile(style="none", presence=round(presence, 3))
    # Words per cue ≈ speaking rate (~2.6 words/s) / caption changes per second.
    wpc = max(1, min(8, round(2.6 / rate))) if rate > 0 else 6
    if rate >= 1.3:
        style: CaptionStyleName = "dynamic"
        preset = "karaoke" if cap.get("band") == "center" else "bold"
    elif rate >= 0.45:
        style, preset = "dynamic", "bold"
    else:
        style, preset = "clean", "clean"
    return CaptionProfile(
        style=style,
        preset=preset,
        position=cap.get("band", "bottom"),
        presence=round(presence, 3),
        changes_per_second=round(rate, 3),
        words_per_cue=wpc,
        animation="word" if style == "dynamic" else "none",
        uppercase=style == "dynamic",
    )


def build_profile(
    visual: dict[str, Any], audio: dict[str, Any] | None, loudness: dict[str, Any] | None
) -> StyleProfileData:
    duration = float(visual["duration"])
    minutes = max(duration / 60.0, 1e-6)
    shots = visual["shots"] or [duration]
    bounds = visual["boundaries"]
    counts = {
        k: sum(1 for b in bounds if b["type"] == k)
        for k in ("cut", "jump_cut", "dissolve", "fade_black")
    }
    n = max(1, len(bounds))
    jump = counts["jump_cut"]
    punch = visual["punch_ins"]
    zooms = visual["zooms"]
    tmix = TransitionMix(
        cut=round(counts["cut"] / n, 3) if bounds else 1.0,
        jump_cut=round(jump / n, 3),
        crossfade=round(counts["dissolve"] / n, 3),
        fade_black=round(counts["fade_black"] / n, 3),
    )
    tmix.dominant = max(  # type: ignore[assignment]
        ("cut", "jump_cut", "crossfade", "fade_black"), key=lambda k: getattr(tmix, k)
    )
    avg = duration / len(shots)
    cpm = len(bounds) / minutes
    caption = caption_from_measurement(visual["caption"])
    broll_ratio = float(visual["broll_seconds"]) / duration if duration else 0.0
    color = visual.get("color") or {}
    intro_m, outro_m = visual["intro"], visual["outro"]
    if intro_m["title_card"]:
        intro_style = "title_card"
    elif intro_m["fade_in"]:
        intro_style = "fade_in"
    elif intro_m["first_shot_seconds"] <= 3.0 and intro_m["cuts_first_5s"] >= 2:
        intro_style = "cold_open"
    else:
        intro_style = "straight_in"
    outro_style = (
        "end_card" if outro_m["end_card"] else "fade_out" if outro_m["fade_out"] else "hard_end"
    )
    pauses = (audio or {}).get("pauses") or {}
    music = (audio or {}).get("music") or {}
    # Keep the reference's typical pause: its 75th percentile, bounded to sane editing values.
    pause_target = float(pauses.get("p75") or 0.6)
    pause_target = round(min(1.5, max(0.12, pause_target)), 3)
    profile = StyleProfileData(
        duration=round(duration, 3),
        average_shot_duration=round(avg, 3),
        median_shot_duration=round(float(np.median(shots)), 3),
        cuts_per_minute=round(cpm, 2),
        jump_cut_frequency=round(jump / duration, 4) if duration else 0.0,
        zoom_frequency=round((len(zooms) + len(punch)) / duration, 4) if duration else 0.0,
        smooth_zoom_frequency=round(len(zooms) / duration, 4) if duration else 0.0,
        punch_in_ratio=round(len(punch) / jump, 3) if jump else 0.0,
        punch_in_scale=round(float(np.median([p["scale"] for p in punch])), 3) if punch else 1.15,
        zoom_scale=round(float(np.median([z["scale"] for z in zooms])), 3) if zooms else 1.12,
        caption_style=caption.style,
        caption=caption,
        broll_density=_level(broll_ratio) if visual.get("talking_head") else "none",
        broll_ratio=round(broll_ratio, 3),
        talking_head=bool(visual.get("talking_head")),
        framing=visual.get("framing", "medium"),
        music_presence=bool(music.get("presence")),
        music_level_db=music.get("bed_db") if music.get("presence") else None,
        music_to_voice_db=music.get("relative_to_voice_db") if music.get("presence") else None,
        music_intensity=music.get("intensity", "none") if music.get("presence") else "none",
        transitions=tmix,
        pacing=pacing_for(avg, cpm),
        pause_target=pause_target,
        speech_ratio=float((audio or {}).get("speech_ratio", 0.0)),
        loudness_lufs=_finite((loudness or {}).get("integrated_lufs")),
        color=ColorProfile(
            **{
                k: round(float(color.get(k, 0.0)), 4)
                for k in ("saturation", "brightness", "contrast", "warmth", "colorfulness")
            },
            look=_look(color),
        ),
        intro=IntroProfile(
            style=intro_style,  # type: ignore[arg-type]
            hook_seconds=float(intro_m["first_shot_seconds"]),
            fade_in=bool(intro_m["fade_in"]),
            title_card=bool(intro_m["title_card"]),
            cuts_first_5s=int(intro_m["cuts_first_5s"]),
        ),
        outro=OutroProfile(
            style=outro_style,  # type: ignore[arg-type]
            fade_out=bool(outro_m["fade_out"]),
            end_card_seconds=float(outro_m["static_seconds"]) if outro_m["end_card"] else 0.0,
        ),
    )
    profile.summary = deterministic_summary(profile)
    return profile


def _finite(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return round(f, 2) if math.isfinite(f) else None


def deterministic_summary(p: StyleProfileData) -> str:
    bits = [
        f"{p.pacing.replace('_', ' ')} pacing with {p.average_shot_duration:.1f}s average shots ({p.cuts_per_minute:.0f} cuts/min)"
    ]
    if p.jump_cut_frequency > 0:
        jc = f"{p.jump_cut_frequency * 60:.0f} jump cuts/min"
        if p.punch_in_ratio >= 0.3:
            jc += f", {round(p.punch_in_ratio * 100)}% of them punch in (x{p.punch_in_scale:.2f})"
        bits.append(jc)
    if p.smooth_zoom_frequency > 0:
        bits.append(f"{p.smooth_zoom_frequency * 60:.1f} slow zooms/min")
    if p.caption.style != "none":
        bits.append(
            f"{p.caption.style} captions at the {p.caption.position} (~{p.caption.words_per_cue} words per cue)"
        )
    if p.broll_density != "none":
        bits.append(f"{p.broll_density} B-roll ({round(p.broll_ratio * 100)}% of runtime)")
    if p.music_presence and p.music_to_voice_db is not None:
        bits.append(f"music bed {abs(p.music_to_voice_db):.0f} dB under the voice")
    if p.color.look != "neutral":
        bits.append(f"{p.color.look} look")
    text = "; ".join(bits)
    return text[:1].upper() + text[1:] + "."


# ── narrative (optional LLM) ─────────────────────────────────────────────────

NARRATIVE_PROMPT = """You are an experienced video editor describing the editing style of a reference video.
Below are MEASURED statistics (trust them, do not change numbers) and a few sampled frames
(labelled with timestamps; some contain burned-in captions).

Measurements:
{measurements}

Return JSON:
{{
  "name": "2-4 word name for this style, e.g. 'Punchy Talking Head'",
  "summary": "2-3 sentences describing pacing, framing changes, captions, B-roll, music and look, using the measurements",
  "caption": {{"present": true/false, "uppercase": true/false, "text_color": "#RRGGBB", "highlight_color": "#RRGGBB or empty",
               "background_box": true/false, "animation": "none|word|karaoke|pop", "weight": "regular|bold|heavy"}},
  "editing_notes": ["3-6 short, concrete notes an editor would follow to reproduce this style"]
}}
Describe captions only from what is visible in the frames. Be concrete and brief."""


def describe_style(
    router: Any, profile: StyleProfileData, frames: list[tuple[float, Path]]
) -> StyleNarrative | None:
    from cutpilot.ai.providers.base import ImagePart, Message

    try:
        images = [ImagePart.from_file(p, label=f"frame at {t:.1f}s") for t, p in frames[:8]]
        prompt = NARRATIVE_PROMPT.format(
            measurements=profile.model_dump_json(exclude={"summary", "notes"}, indent=1)
        )
        parsed, _ = router.complete_structured(
            StyleNarrative,
            operation="style_profile",
            messages=[Message(role="user", content=prompt, images=images)],
            purpose="vision",
            max_tokens=4000,
            meta={"frames": len(images)},
        )
        return parsed
    except Exception as exc:  # narrative is optional: the measured profile stands on its own
        log.warning("style_narrative_failed", error=str(exc)[:300])
        return None


def merge_narrative(
    profile: StyleProfileData, narrative: StyleNarrative | None
) -> tuple[StyleProfileData, str | None]:
    """Fold the LLM's typography observations into the caption profile. Returns (profile, name)."""
    if narrative is None:
        return profile, None
    cap = profile.caption
    look = narrative.caption
    if cap.style != "none" and look.present:
        cap.uppercase = look.uppercase
        cap.text_color = look.text_color or None
        cap.highlight_color = look.highlight_color or None
        cap.background = look.background_box
        if look.background_box:
            cap.style, cap.preset = "boxed", "boxed"
        elif look.animation == "karaoke":
            cap.style, cap.preset = "karaoke", "karaoke"
        if look.animation != "none":
            cap.animation = look.animation
    profile.caption_style = cap.style
    if narrative.summary:
        profile.summary = narrative.summary.strip()
    profile.notes = [n.strip() for n in narrative.editing_notes if n.strip()][:8]
    return profile, (narrative.name.strip()[:80] or None)


def frame_times_for_narrative(visual: dict[str, Any], *, limit: int = 6) -> list[float]:
    """Caption frames first (spread out), then one intro and one mid frame."""
    duration = float(visual["duration"])
    times: list[float] = []
    caps = visual["caption"].get("sample_times") or []
    if caps:
        step = max(1, len(caps) // 4)
        times.extend(caps[::step][:4])
    times.extend([min(1.0, duration / 4), duration / 2])
    out: list[float] = []
    for t in times:
        if all(abs(t - x) > 0.5 for x in out):
            out.append(round(t, 2))
    return out[:limit]
