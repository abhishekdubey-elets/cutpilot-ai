"""Deterministic editing-style measurements for "Edit Like This".

Everything here is measured from pixels and samples — no LLM. A reference video is sampled at a
few frames per second and we derive:

* shot boundaries, classified as hard cuts, jump cuts (same scene, discontinuous motion),
  dissolves and dips to black, from colour-histogram and small-image differences;
* zoom moves inside shots and punch-ins across jump cuts, from ORB feature matching
  (similarity transform scale between consecutive samples);
* face presence (YuNet) per shot — shots without the on-camera speaker in a talking-head video are
  treated as B-roll;
* burned-in captions: text-like connected components per horizontal band and how often they change;
* colour look (saturation, brightness, contrast, warmth, colourfulness);
* intro / outro structure (fade-in, title card, cold open, fade-out, end card);
* audio: speech (Silero VAD), pauses between phrases, background-music bed level relative to the
  voice and its tonality.

The numbers are approximations designed for *matching a style*, not frame-accurate EDL recovery.
"""

from __future__ import annotations

import itertools
import math
import wave
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

SAMPLE_FPS = 8.0
SAMPLE_WIDTH = 320
FACE_EVERY = 2  # run the face detector on every 2nd sample
COLOR_EVERY = 4

HARD_CUT = 0.38  # half-L1 histogram distance between consecutive samples
DISSOLVE_STEP = (0.06, HARD_CUT)
DISSOLVE_SPAN = 0.42
JUMP_MIN = 0.055  # mean |Δ| of the 64x36 grey thumbnail
JUMP_RATIO = 3.5  # … and this many times the local motion level
BLACK = 0.07  # mean luma for "black"
TEXT_MIN = 0.02  # caption_score above which a band is considered to carry captions
MIN_SHOT = 0.25  # seconds between boundaries
PUNCH_IN = math.log(1.08)
ZOOM_STEP = 0.0035  # |log scale| per sample to count as zoom motion (~3 %/s at 8 fps)
ZOOM_MIN = math.log(1.05)


# ── frame features ───────────────────────────────────────────────────────────


@dataclass
class FrameFeatures:
    t: float
    hist: np.ndarray
    thumb: np.ndarray
    luma: float
    keypoints: Any = None
    descriptors: Any = None
    face: tuple[float, float, float] | None = None  # (width fraction, cx, cy) of largest face
    face_checked: bool = False
    text_bands: dict[str, float] = field(default_factory=dict)  # caption evidence per band
    text_cover: float = 0.0  # largest share of any band covered by text-like boxes (titles, cards)
    caption_profiles: dict[str, np.ndarray] = field(default_factory=dict)
    color: dict[str, float] | None = None


def _hist(hsv: np.ndarray) -> np.ndarray:
    import cv2

    h = cv2.calcHist([hsv], [0, 1], None, [16, 8], [0, 180, 0, 256]).flatten()
    v = cv2.calcHist([hsv], [2], None, [16], [0, 256]).flatten()
    out = np.concatenate([h / max(h.sum(), 1.0), v / max(v.sum(), 1.0)]) / 2.0
    return out.astype(np.float32)


def hist_distance(a: np.ndarray, b: np.ndarray) -> float:
    """Half L1 distance of two normalised histograms: 0 = identical, 1 = disjoint."""
    return float(np.abs(a - b).sum() / 2.0)


def text_boxes(gray: np.ndarray) -> list[tuple[int, int, int, int]]:
    """Text-like boxes: dense, high-contrast edge clusters that are wider than tall."""
    import cv2

    h, w = gray.shape
    grad = cv2.morphologyEx(
        gray, cv2.MORPH_GRADIENT, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    )
    _, bw = cv2.threshold(grad, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
    joined = cv2.morphologyEx(
        bw, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (max(3, w // 40), 1))
    )
    contours, _ = cv2.findContours(joined, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    boxes: list[tuple[int, int, int, int]] = []
    for c in contours:
        x, y, bw_, bh = cv2.boundingRect(c)
        if not (0.025 * h <= bh <= 0.16 * h) or bw_ < 1.15 * bh or bw_ > 0.97 * w:
            continue
        roi = bw[y : y + bh, x : x + bw_]
        fill = float(np.count_nonzero(roi)) / max(roi.size, 1)
        contrast = float(gray[y : y + bh, x : x + bw_].std())
        if fill >= 0.22 and contrast >= 38:
            boxes.append((x, y, bw_, bh))
    return boxes


BANDS = {"top": (0.0, 1 / 3), "center": (1 / 3, 2 / 3), "bottom": (2 / 3, 1.0)}


def caption_features(
    gray: np.ndarray, band: tuple[float, float]
) -> tuple[float, np.ndarray | None]:
    """Burned-in caption evidence in a horizontal band: (score, normalised glyph patch).

    Social captions are bright glyphs with a dark outline/shadow, laid out as a compact,
    horizontally centred block of rows. Busy backgrounds produce bright/dark edges too, but spread
    across every row; requiring a short block of *dense* stroke rows separates the two. The glyph
    patch changes shape when the caption text changes, even between words of similar width.
    """
    import cv2

    h, w = gray.shape
    bright = gray >= 200
    dark_near = cv2.dilate((gray <= 70).astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    stroke = (bright & dark_near)[int(band[0] * h) : int(band[1] * h)]
    rows = stroke.mean(axis=1)
    if rows.max(initial=0.0) < 0.012:  # fewer than ~4 stroke pixels on the densest row
        return 0.0, None
    active = rows >= 0.45 * rows.max()
    n = int(active.sum())
    if n < 2 or n > 0.6 * stroke.shape[0]:
        return 0.0, None
    cols = np.flatnonzero(stroke[active].any(axis=0))
    if not len(cols) or not 0.25 <= cols.mean() / w <= 0.75:
        return 0.0, None
    # Glyph patch: the stroke block between the first and last active row, normalised in size.
    r = np.flatnonzero(active)
    block = stroke[r[0] : r[-1] + 1].astype(np.float32)
    patch = cv2.resize(block, (96, 8), interpolation=cv2.INTER_AREA)
    return round(float(rows[active].mean()), 4), patch


def caption_score(gray: np.ndarray, band: tuple[float, float]) -> float:
    return caption_features(gray, band)[0]


def profile_change(a: np.ndarray, b: np.ndarray) -> float:
    """0 = same glyph layout, 1 = completely different."""
    return float(np.abs(a - b).sum() / max(a.sum() + b.sum(), 1e-6))


def band_coverage(boxes: list[tuple[int, int, int, int]], h: int, w: int) -> dict[str, float]:
    cov = dict.fromkeys(BANDS, 0.0)
    for _x, y, bw, bh in boxes:
        cy = (y + bh / 2) / h
        for name, (a, b) in BANDS.items():
            if a <= cy < b:
                cov[name] += bw * bh / (w * h / 3)
    return {k: round(min(1.0, v), 4) for k, v in cov.items()}


def color_stats(bgr: np.ndarray) -> dict[str, float]:
    """Look statistics on a 0..1 scale (warmth on Lab b* units, positive = warmer)."""
    import cv2

    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
    b, g, r = (bgr[..., i].astype(np.float32) for i in range(3))
    rg, yb = r - g, 0.5 * (r + g) - b
    colorfulness = math.sqrt(rg.std() ** 2 + yb.std() ** 2) + 0.3 * math.sqrt(
        rg.mean() ** 2 + yb.mean() ** 2
    )
    return {
        "saturation": float(hsv[..., 1].mean() / 255.0),
        "brightness": float(hsv[..., 2].mean() / 255.0),
        "contrast": float(lab[..., 0].std() / 255.0),
        "warmth": float(lab[..., 2].mean() - 128.0),
        "tint": float(lab[..., 1].mean() - 128.0),
        "colorfulness": float(colorfulness / 255.0),
    }


def _frame_features(t: float, bgr: np.ndarray, index: int, orb: Any, faces: Any) -> FrameFeatures:
    import cv2

    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    h, w = gray.shape
    ff = FrameFeatures(
        t=t,
        hist=_hist(hsv),
        thumb=cv2.resize(gray, (64, 36), interpolation=cv2.INTER_AREA).astype(np.float32) / 255.0,
        luma=float(gray.mean() / 255.0),
    )
    kp, des = orb.detectAndCompute(gray, None)
    ff.keypoints, ff.descriptors = kp, des
    for name, rng in BANDS.items():
        score, prof = caption_features(gray, rng)
        ff.text_bands[name] = score
        if prof is not None:
            ff.caption_profiles[name] = prof
    ff.text_cover = max(band_coverage(text_boxes(gray), h, w).values())
    if faces is not None and index % FACE_EVERY == 0:
        ff.face_checked = True
        found = [f for f in faces.detect(bgr) if f[2] >= 0.04 * w]
        if found:
            x, y, fw, fh, _ = max(found, key=lambda f: f[2] * f[3])
            ff.face = (fw / w, (x + fw / 2) / w, (y + fh / 2) / h)
    if index % COLOR_EVERY == 0:
        ff.color = color_stats(bgr)
    return ff


def _scale_between(a: FrameFeatures, b: FrameFeatures, matcher: Any) -> float | None:
    """log(scale) of the similarity transform mapping frame a onto b, or None if unreliable."""
    import cv2

    if (
        a.descriptors is None
        or b.descriptors is None
        or len(a.keypoints) < 12
        or len(b.keypoints) < 12
    ):
        return None
    matches = matcher.match(a.descriptors, b.descriptors)
    if len(matches) < 12:
        return None
    src = np.float32([a.keypoints[m.queryIdx].pt for m in matches]).reshape(-1, 1, 2)
    dst = np.float32([b.keypoints[m.trainIdx].pt for m in matches]).reshape(-1, 1, 2)
    m, inliers = cv2.estimateAffinePartial2D(src, dst, method=cv2.RANSAC, ransacReprojThreshold=3.0)
    if m is None or inliers is None or int(inliers.sum()) < 10:
        return None
    scale = math.hypot(float(m[0, 0]), float(m[1, 0]))
    if not 0.5 < scale < 2.0:
        return None
    return math.log(scale)


# ── boundary classification (pure; unit-tested) ──────────────────────────────


def classify_boundaries(
    times: list[float],
    hist_d: list[float],
    pix_d: list[float],
    luma: list[float],
    *,
    fps: float = SAMPLE_FPS,
) -> list[dict[str, Any]]:
    """Return boundaries [{"t", "type": cut|jump_cut|dissolve|fade_black}] from per-step distances.

    `hist_d[i]` / `pix_d[i]` describe the step from sample i-1 to sample i (index 0 is unused).
    """
    n = len(times)
    out: list[dict[str, Any]] = []
    black = [lum < BLACK for lum in luma]
    win = max(3, int(fps))
    i = 1
    # Dips to black: a run of black samples between non-black ones.
    in_black_run = set()
    j = 0
    while j < n:
        if black[j]:
            k = j
            while k + 1 < n and black[k + 1]:
                k += 1
            if j > 0 and k < n - 1:
                out.append({"t": round((times[j] + times[k]) / 2, 3), "type": "fade_black"})
            in_black_run.update(range(max(0, j - 2), min(n, k + 3)))
            j = k + 1
        else:
            j += 1
    while i < n:
        if i in in_black_run:
            i += 1
            continue
        h = hist_d[i]
        local = [pix_d[k] for k in range(max(1, i - win), min(n, i + win + 1)) if abs(k - i) > 1]
        motion = float(np.median(local)) if local else 0.0
        neighbours = [hist_d[k] for k in (i - 1, i + 1) if 1 <= k < n]
        if h >= HARD_CUT and all(h >= x for x in neighbours):
            out.append({"t": round((times[i - 1] + times[i]) / 2, 3), "type": "cut"})
            i += 2
            continue
        pn = [pix_d[k] for k in (i - 1, i + 1) if 1 <= k < n]
        if (
            pix_d[i] >= max(JUMP_MIN, JUMP_RATIO * motion)
            and all(pix_d[i] >= x for x in pn)
            and h < HARD_CUT
        ):
            out.append({"t": round((times[i - 1] + times[i]) / 2, 3), "type": "jump_cut"})
            i += 2
            continue
        i += 1
    out.sort(key=lambda b: b["t"])
    # Dissolves: several moderate steps adding up to a large change, with no single hard step.
    taken = [b["t"] for b in out]
    for i in range(3, n):
        steps = hist_d[i - 2 : i + 1]
        if all(DISSOLVE_STEP[0] <= s < DISSOLVE_STEP[1] for s in steps):
            t = times[i - 1]
            if all(abs(t - x) > 0.75 for x in taken):
                out.append({"t": round(t, 3), "type": "dissolve", "_span": i})
                taken.append(t)
    out.sort(key=lambda b: b["t"])
    # Enforce a minimum shot length.
    merged: list[dict[str, Any]] = []
    for b in out:
        if merged and b["t"] - merged[-1]["t"] < MIN_SHOT:
            continue
        merged.append(b)
    return merged


def shot_lengths(boundaries: Iterable[float], duration: float) -> list[float]:
    edges = [0.0, *sorted(t for t in boundaries if 0.0 < t < duration), duration]
    return [round(b - a, 3) for a, b in itertools.pairwise(edges) if b - a > 1e-3]


def zoom_events(
    times: list[float], log_scales: list[float | None], boundaries: set[int], *, max_quiet: int = 2
) -> list[dict[str, Any]]:
    """Smooth zooms: runs of same-signed scale steps (within a shot) adding up to >= 5 %.

    Up to `max_quiet` unreliable or near-still samples may interrupt a run (noise, motion blur);
    a shot boundary always ends it.
    """
    events: list[dict[str, Any]] = []

    def close(start: int, last: int, acc: float) -> None:
        if abs(acc) >= ZOOM_MIN:
            events.append(
                {
                    # The run's first step goes from start-1 to start; never reach back across a cut.
                    "start": round(
                        times[start - 1 if start > 0 and start not in boundaries else start], 3
                    ),
                    "end": round(times[last], 3),
                    "scale": round(math.exp(abs(acc)), 3),
                    "direction": "in" if acc > 0 else "out",
                }
            )

    start: int | None = None
    last = 0
    acc, sign, quiet = 0.0, 0, 0
    for i, s in enumerate(log_scales):
        if i in boundaries:
            if start is not None:
                close(start, last, acc)
            start, acc, sign, quiet = None, 0.0, 0, 0
            continue
        moving = s is not None and abs(s) >= ZOOM_STEP
        cur = (1 if (s or 0.0) > 0 else -1) if moving else 0
        if moving and (start is None or cur == sign):
            if start is None:
                start, acc, sign = i, 0.0, cur
            acc += s or 0.0
            last, quiet = i, 0
            continue
        if start is not None and not moving and quiet < max_quiet:
            quiet += 1
            if s is not None and (s > 0) == (sign > 0):
                acc += s
            continue
        if start is not None:
            close(start, last, acc)
        start, acc, sign, quiet = (i, s or 0.0, cur, 0) if moving else (None, 0.0, 0, 0)
        last = i
    if start is not None:
        close(start, last, acc)
    return events


# ── visual analysis ──────────────────────────────────────────────────────────


def analyze_visual(
    video: Path,
    duration: float,
    *,
    fps: float = SAMPLE_FPS,
    on_progress: Callable[[float], None] | None = None,
    frames: Iterable[tuple[float, np.ndarray]] | None = None,
) -> dict[str, Any]:
    import cv2

    from cutpilot.media.reframe import FaceDetector
    from cutpilot.media.reframe import _iter_frames as iter_frames

    orb = cv2.ORB_create(nfeatures=400, fastThreshold=12)
    matcher = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True)
    try:
        faces: Any = FaceDetector(score_threshold=0.75)
    except Exception:  # model unavailable: B-roll detection degrades gracefully
        faces = None
    feats: list[FrameFeatures] = []
    source = frames if frames is not None else iter_frames(video, fps, SAMPLE_WIDTH)
    expected = max(1, int(duration * fps))
    for idx, (t, bgr) in enumerate(source):
        feats.append(_frame_features(t, bgr, idx, orb, faces))
        if on_progress and idx % 16 == 0:
            on_progress(min(0.99, idx / expected))
    if len(feats) < 2:
        raise ValueError("Reference video is too short to analyse")
    duration = max(duration, feats[-1].t + 1.0 / fps)
    times = [f.t for f in feats]
    hist_d = [0.0] + [hist_distance(feats[i - 1].hist, feats[i].hist) for i in range(1, len(feats))]
    pix_d = [0.0] + [
        float(np.abs(feats[i].thumb - feats[i - 1].thumb).mean()) for i in range(1, len(feats))
    ]
    luma = [f.luma for f in feats]
    scales: list[float | None] = [None] + [
        _scale_between(feats[i - 1], feats[i], matcher) for i in range(1, len(feats))
    ]

    boundaries = classify_boundaries(times, hist_d, pix_d, luma, fps=fps)
    # Sample index i such that the boundary lies on the step (i-1 → i).
    boundary_idx = {
        next((k for k, t in enumerate(times) if t > b["t"]), len(times) - 1) for b in boundaries
    }
    # Punch-ins: a jump cut whose framing scale changes (feature match across the cut, else face size).
    punch_ins: list[dict[str, Any]] = []
    for b in boundaries:
        if b["type"] != "jump_cut":
            continue
        i = next((k for k, t in enumerate(times) if t > b["t"]), None)
        if i is None or i == 0:
            continue
        # Median over the 3x3 frame pairs straddling the cut: one pair alone is noisy.
        pairs = [
            r
            for a in range(max(0, i - 3), i)
            for c in range(i, min(len(feats), i + 3))
            if (r := _scale_between(feats[a], feats[c], matcher)) is not None
        ]
        s = float(np.median(pairs)) if pairs else scales[i]
        if s is None:
            before = next(
                (feats[k].face for k in range(i - 1, max(-1, i - 5), -1) if feats[k].face), None
            )
            after = next(
                (feats[k].face for k in range(i, min(len(feats), i + 5)) if feats[k].face), None
            )
            if before and after:
                s = math.log(after[0] / before[0])
        if s is not None and abs(s) >= PUNCH_IN:
            punch_ins.append(
                {
                    "t": b["t"],
                    "scale": round(math.exp(abs(s)), 3),
                    "direction": "in" if s > 0 else "out",
                }
            )
            b["punch"] = round(math.exp(s), 3)
    zooms = zoom_events(times, scales, boundary_idx)
    # Re-measure each zoom robustly: summing per-step estimates accumulates a bias, and a single
    # end-to-end match fails on large changes. Median zoom rate over overlapping 4-frame pairs.
    for z in zooms:
        i0 = min(range(len(times)), key=lambda k: abs(times[k] - z["start"]))
        i1 = min(range(len(times)), key=lambda k: abs(times[k] - z["end"]))
        gap = min(4, max(1, i1 - i0))
        rates = [
            r / gap
            for k in range(i0, i1 - gap + 1)
            if (r := _scale_between(feats[k], feats[k + gap], matcher)) is not None
        ]
        if rates:
            z["scale"] = round(math.exp(abs(float(np.median(rates)) * (i1 - i0))), 3)
    # Drop runs that turn out to be noise once measured robustly.
    zooms = [z for z in zooms if math.log(z["scale"]) >= 0.8 * ZOOM_MIN]
    shots = shot_lengths([b["t"] for b in boundaries], duration)

    # Faces → talking head / B-roll
    checked = [f for f in feats if f.face_checked]
    face_presence = (sum(1 for f in checked if f.face) / len(checked)) if checked else 0.0
    edges = [0.0, *[b["t"] for b in boundaries], duration]
    shot_info: list[dict[str, Any]] = []
    for a, b in itertools.pairwise(edges):
        inside = [f for f in checked if a <= f.t < b]
        with_face = [f for f in inside if f.face]
        frac = len(with_face) / len(inside) if inside else 0.0
        size = float(np.median([f.face[0] for f in with_face])) if with_face else 0.0  # type: ignore[index]
        shot_info.append(
            {
                "start": round(a, 3),
                "end": round(b, 3),
                "face": frac >= 0.5,
                "face_size": round(size, 3),
            }
        )
    talking_head = face_presence >= 0.35
    broll_seconds = (
        sum(s["end"] - s["start"] for s in shot_info if not s["face"]) if talking_head else 0.0
    )
    sizes = [s["face_size"] for s in shot_info if s["face"]]
    framing = (
        "closeup"
        if sizes and float(np.median(sizes)) > 0.26
        else "medium"
        if sizes and float(np.median(sizes)) > 0.12
        else "wide"
    )

    # Captions: the band where text shows up most; how often its content changes while present.
    band_presence = {
        band: sum(1 for f in feats if f.text_bands.get(band, 0.0) >= TEXT_MIN) / len(feats)
        for band in BANDS
    }
    cap_band = max(band_presence, key=lambda k: band_presence[k])
    cap_presence = band_presence[cap_band]
    with_text = [i for i, f in enumerate(feats) if f.text_bands.get(cap_band, 0.0) >= TEXT_MIN]
    changes = observed = 0
    for a, b in itertools.pairwise(with_text):
        pa, pb = feats[a].caption_profiles.get(cap_band), feats[b].caption_profiles.get(cap_band)
        if b == a + 1 and pa is not None and pb is not None:
            observed += 1
            changes += profile_change(pa, pb) > 0.3
    # Changes per second over the time we could actually observe consecutive caption frames.
    caption_change_rate = changes * fps / observed if observed else 0.0
    caption_times = [round(feats[i].t, 2) for i in with_text]

    # Colour
    colors = [f.color for f in feats if f.color]
    color = (
        {k: round(float(np.median([c[k] for c in colors])), 4) for k in colors[0]} if colors else {}
    )

    # Intro / outro
    first_cut = next((b["t"] for b in boundaries), duration)
    intro_window = [f for f in feats if f.t < 3.0]
    outro_window = [f for f in feats if f.t > duration - 5.0]
    fade_in = luma[0] < BLACK or (
        len(luma) > 4 and luma[0] < 0.6 * max(luma[1:5]) and luma[0] < 0.15
    )
    title_card = bool(intro_window) and sum(
        1 for f in intro_window if f.text_cover >= 0.05 and not f.face
    ) >= max(2, len(intro_window) // 3)
    intro_face = any(f.face for f in intro_window if f.face_checked)
    before_end = luma[-int(fps * 3) : -int(fps)] or luma[:1]
    fade_out = luma[-1] < BLACK or (
        len(luma) > 6 and luma[-1] < 0.5 * float(np.median(before_end)) and luma[-1] < 0.3
    )
    static_tail = 0.0
    for k in range(len(pix_d) - 1, 0, -1):
        if pix_d[k] > 0.012:
            break
        static_tail = duration - times[k - 1]
    end_card = static_tail >= 2.5 and any(f.text_cover >= 0.03 for f in outro_window)
    cuts_first_5s = sum(1 for b in boundaries if b["t"] < 5.0)

    return {
        "sampled_frames": len(feats),
        "sample_fps": fps,
        "duration": round(duration, 3),
        "boundaries": [{k: v for k, v in b.items() if not k.startswith("_")} for b in boundaries],
        "shots": shots,
        "shot_info": shot_info,
        "punch_ins": punch_ins,
        "zooms": zooms,
        "face_presence": round(face_presence, 3),
        "talking_head": talking_head,
        "broll_seconds": round(broll_seconds, 3),
        "framing": framing,
        "caption": {
            "band": cap_band,
            "presence": round(cap_presence, 3),
            "band_presence": {k: round(v, 3) for k, v in band_presence.items()},
            "change_rate": round(caption_change_rate, 3),
            "sample_times": caption_times,
        },
        "color": color,
        "intro": {
            "first_shot_seconds": round(first_cut, 3),
            "fade_in": bool(fade_in),
            "title_card": bool(title_card),
            "speaker_on_camera": bool(intro_face),
            "cuts_first_5s": cuts_first_5s,
        },
        "outro": {
            "fade_out": bool(fade_out),
            "end_card": bool(end_card),
            "static_seconds": round(static_tail, 3),
        },
    }


# ── audio analysis ───────────────────────────────────────────────────────────


def read_wav_mono(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as wf:
        sr, ch, width, n = wf.getframerate(), wf.getnchannels(), wf.getsampwidth(), wf.getnframes()
        raw = wf.readframes(n)
    if width != 2:
        raise ValueError("expected 16-bit PCM")
    audio = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    if ch > 1:
        audio = audio.reshape(-1, ch).mean(axis=1)
    return audio, sr


def speech_segments(audio: np.ndarray, sr: int) -> list[tuple[float, float]]:
    """Silero VAD (bundled with faster-whisper). Falls back to an energy gate when unavailable."""
    try:
        from faster_whisper.vad import VadOptions, get_speech_timestamps

        if sr != 16000:
            raise ValueError("VAD needs 16 kHz")
        ts = get_speech_timestamps(
            audio,
            VadOptions(
                threshold=0.5,
                min_silence_duration_ms=120,
                speech_pad_ms=40,
                min_speech_duration_ms=120,
            ),
        )
        return [(t["start"] / sr, t["end"] / sr) for t in ts]
    except Exception:
        hop = int(0.03 * sr)
        rms = np.sqrt(np.convolve(audio**2, np.ones(hop) / hop, mode="same")[::hop] + 1e-12)
        db = 20 * np.log10(rms + 1e-9)
        gate = max(-45.0, float(np.percentile(db, 90)) - 25.0)
        out: list[tuple[float, float]] = []
        start = None
        for i, v in enumerate(db):
            if v >= gate and start is None:
                start = i
            elif v < gate and start is not None:
                if i - start >= 4:
                    out.append((start * hop / sr, i * hop / sr))
                start = None
        if start is not None:
            out.append((start * hop / sr, len(db) * hop / sr))
        return out


def _frames_db(audio: np.ndarray, sr: int, win: float = 0.05) -> tuple[np.ndarray, int]:
    hop = max(1, int(win * sr))
    n = len(audio) // hop
    if n == 0:
        return np.zeros(0), hop
    frames = audio[: n * hop].reshape(n, hop)
    rms = np.sqrt((frames**2).mean(axis=1) + 1e-12)
    return 20 * np.log10(rms + 1e-9), hop


def _flatness(x: np.ndarray) -> float:
    spec = np.abs(np.fft.rfft(x * np.hanning(len(x)))) + 1e-9
    return float(np.exp(np.mean(np.log(spec))) / np.mean(spec))


def analyze_audio(path: Path) -> dict[str, Any]:
    audio, sr = read_wav_mono(path)
    duration = len(audio) / sr if sr else 0.0
    if duration <= 0:
        return {"duration": 0.0, "speech_ratio": 0.0, "pauses": {}, "music": {"presence": False}}
    speech = speech_segments(audio, sr)
    speech_seconds = sum(b - a for a, b in speech)
    gaps = [b[0] - a[1] for a, b in itertools.pairwise(speech) if 0 < b[0] - a[1] < 3.0]
    db, hop = _frames_db(audio, sr)
    is_speech = np.zeros(len(db), dtype=bool)
    for a, b in speech:
        is_speech[int(a * sr / hop) : math.ceil(b * sr / hop)] = True
    audible = db > -62.0
    speech_db = float(np.median(db[is_speech & audible])) if (is_speech & audible).any() else None
    # The bed is judged where nobody speaks; digital silence there means "no music".
    outside_all = db[~is_speech]
    outside_seconds = len(outside_all) * hop / sr
    outside_db = float(np.median(np.maximum(outside_all, -90.0))) if len(outside_all) else None
    # Tightly cut references leave little non-speech audio: fall back to the dips inside speech.
    dips = []
    for a, b in speech:
        seg = db[int(a * sr / hop) : math.ceil(b * sr / hop)]
        if len(seg) >= 6:
            dips.append(float(np.percentile(seg, 10)))
    dip_db = float(np.median(dips)) if dips else None
    use_outside = outside_seconds >= 1.0 and outside_db is not None
    bed_db = outside_db if use_outside else dip_db
    # Tonality of non-speech audio: music is tonal (low flatness), room tone / hiss is flat.
    flat = []
    for i in np.flatnonzero((~is_speech) & audible)[:400]:
        chunk = audio[i * hop : i * hop + hop]
        if len(chunk) == hop:
            flat.append(_flatness(chunk))
    flatness = float(np.median(flat)) if flat else None
    rel = (bed_db - speech_db) if bed_db is not None and speech_db is not None else None
    if use_outside:
        presence = bool(bed_db > -50.0 and (flatness is None or flatness < 0.45))
    else:  # syllable dips are ~20-30 dB under the voice; only a loud, steady bed stands out
        presence = bool(rel is not None and rel > -15.0)
    if not presence:
        intensity = "none"
    elif rel is not None and rel > -12:
        intensity = "high"
    elif rel is not None and rel > -20:
        intensity = "medium"
    else:
        intensity = "low"
    return {
        "duration": round(duration, 3),
        "speech_ratio": round(speech_seconds / duration, 3),
        "speech_segments": len(speech),
        "speech_db": round(speech_db, 2) if speech_db is not None else None,
        "pauses": {
            "count": len(gaps),
            "median": round(float(np.median(gaps)), 3) if gaps else None,
            "p75": round(float(np.percentile(gaps, 75)), 3) if gaps else None,
            "p90": round(float(np.percentile(gaps, 90)), 3) if gaps else None,
            "max": round(max(gaps), 3) if gaps else None,
        },
        "music": {
            "presence": presence,
            "bed_db": round(bed_db, 2) if bed_db is not None else None,
            "relative_to_voice_db": round(rel, 2) if rel is not None else None,
            "flatness": round(flatness, 3) if flatness is not None else None,
            "intensity": intensity,
            "measured_on": "non_speech" if use_outside else "speech_dips",
        },
    }
