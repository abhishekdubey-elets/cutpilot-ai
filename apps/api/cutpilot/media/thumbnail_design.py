"""Thumbnail designer: frame + headline → a click-worthy, legible thumbnail (Pillow, deterministic).

Pipeline: face-aware crop to the target aspect (subject on a third, away from the text) → optional
punch-in → enhancement (auto-levels, contrast, saturation, clarity, vignette) → a legibility layer on
the text side → headline set in a heavy display face, auto-fitted, with one highlighted word.

Templates
* ``bold``    — huge outlined caps over a darkening gradient (classic YouTube look)
* ``split``   — solid colour panel with an angled edge; text on the panel, subject on the other side
* ``boxed``   — each line on its own slightly tilted label; the highlighted line in the accent colour
* ``minimal`` — clean mixed-case title on a soft bottom bar
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

Template = Literal["bold", "split", "boxed", "minimal"]
Aspect = Literal["16:9", "9:16", "1:1"]
Side = Literal["auto", "left", "right", "top", "bottom"]

TEMPLATES: tuple[Template, ...] = ("bold", "split", "boxed", "minimal")
SIZES: dict[str, tuple[int, int]] = {"16:9": (1280, 720), "9:16": (1080, 1920), "1:1": (1080, 1080)}
ACCENTS = ("#FFD400", "#FF3B30", "#00E5FF", "#7CFF4F", "#FF7A00", "#B388FF")

FONT_CANDIDATES = {
    "heavy": [
        "/usr/share/fonts/opentype/inter/InterDisplay-Black.otf",
        "/usr/share/fonts/opentype/inter/Inter-Black.otf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/System/Library/Fonts/Supplemental/Arial Black.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    ],
    "bold": [
        "/usr/share/fonts/opentype/inter/InterDisplay-Bold.otf",
        "/usr/share/fonts/opentype/inter/Inter-Bold.otf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    ],
}


@dataclass
class DesignSpec:
    headline: str
    template: Template = "bold"
    aspect: Aspect = "16:9"
    highlight: str | None = None  # word to colour in the accent (default: the longest word)
    side: Side = "auto"
    accent: str = "#FFD400"
    text_color: str = "#FFFFFF"
    zoom: float = 1.0  # extra punch-in on the subject (1.0 = auto framing only)
    enhance: bool = True
    face: dict[str, float] | None = None  # normalised x,y,w,h of the main face in the frame
    # Cut-out ("pop") look — needs a subject mask from cutpilot.media.segmentation
    cutout: bool = False
    background: Literal["original", "blur", "dim", "color", "gradient"] = "blur"
    outline: Literal["none", "white", "accent"] = "white"
    glow: bool = True
    subject_scale: float = 1.0  # 1.0-1.4, anchored at the bottom of the subject
    text_behind: bool = False  # headline behind the subject (subject overlaps the letters)
    extra: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DesignSpec:
        keys = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in data.items() if k in keys})

    def to_dict(self) -> dict[str, Any]:
        return {k: getattr(self, k) for k in self.__dataclass_fields__}  # type: ignore[attr-defined]


@lru_cache(maxsize=32)
def font(kind: str, size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in FONT_CANDIDATES[kind]:
        if Path(path).is_file():
            return ImageFont.truetype(path, size)
    return ImageFont.load_default(size=size)


def _rgb(hex_color: str) -> tuple[int, int, int]:
    h = hex_color.lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _luma(rgb: tuple[int, int, int]) -> float:
    def ch(c: int) -> float:
        v = c / 255
        return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4

    r, g, b = (ch(c) for c in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_ratio(a: tuple[int, int, int], b: tuple[int, int, int]) -> float:
    la, lb = sorted((_luma(a), _luma(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def readable_on(bg: tuple[int, int, int]) -> str:
    return (
        "#111111"
        if contrast_ratio(bg, (17, 17, 17)) > contrast_ratio(bg, (255, 255, 255))
        else "#FFFFFF"
    )


# ── layout ───────────────────────────────────────────────────────────────────


def resolve_side(spec: DesignSpec) -> Side:
    if spec.side != "auto":
        return spec.side
    face = spec.face
    if spec.aspect == "9:16":
        if face is None:
            return "top"
        return "bottom" if face["y"] + face["h"] / 2 < 0.45 else "top"
    if spec.template == "minimal":
        return "bottom"
    if face is None:
        return "left"
    return "right" if face["x"] + face["w"] / 2 < 0.5 else "left"


def crop_box(src_w: int, src_h: int, spec: DesignSpec, side: Side) -> tuple[int, int, int, int]:
    """Crop to the target aspect, framing the subject on the third opposite the text."""
    tw, th = SIZES[spec.aspect]
    target = tw / th
    face = spec.face
    # Auto punch-in: small faces get pulled closer (thumbnails are viewed tiny).
    auto_zoom = 1.0
    if face is not None and spec.aspect == "16:9":
        auto_zoom = min(1.5, max(1.0, 0.22 / max(face["w"], 0.05)))
    zoom = max(1.0, min(2.5, auto_zoom * spec.zoom))
    if src_w / src_h > target:
        ch = src_h / zoom
        cw = ch * target
    else:
        cw = src_w / zoom
        ch = cw / target
    cx_face = (face["x"] + face["w"] / 2) * src_w if face else src_w / 2
    cy_face = (face["y"] + face["h"] / 2) * src_h if face else src_h / 2
    # Where the face should sit inside the crop
    if side == "right":
        fx = 1 / 3
    elif side == "left":
        fx = 2 / 3
    else:
        fx = 0.5
    fy = 0.42
    if spec.aspect == "9:16":
        fy = 0.62 if side == "top" else 0.36
    x0 = cx_face - fx * cw if face else (src_w - cw) / 2
    y0 = cy_face - fy * ch if face else (src_h - ch) / 2
    x0 = max(0.0, min(src_w - cw, x0))
    y0 = max(0.0, min(src_h - ch, y0))
    return round(x0), round(y0), round(x0 + cw), round(y0 + ch)


def wrap_lines(words: list[str], max_lines: int) -> list[list[str]]:
    """Split words into ≤ max_lines lines with balanced character counts."""
    if len(words) <= 1:
        return [words]
    best: list[list[str]] | None = None
    best_cost = math.inf
    n = len(words)
    lines_n = min(max_lines, n)
    for k in range(1, lines_n + 1):
        # Greedy balanced split for k lines
        total = sum(len(w) for w in words) + n - 1
        target = total / k
        lines: list[list[str]] = []
        cur: list[str] = []
        for w in words:
            cand = len(" ".join([*cur, w]))
            if cur and cand > target * 1.15 and len(lines) < k - 1:
                lines.append(cur)
                cur = [w]
            else:
                cur.append(w)
        lines.append(cur)
        widths = [len(" ".join(line)) for line in lines]
        cost = max(widths) * 1.0 + 0.15 * (len(lines) - 1) * max(widths)
        if cost < best_cost:
            best, best_cost = lines, cost
    return best or [words]


def _text_width(text: str, f: Any, stroke: int = 0) -> int:
    box = f.getbbox(text, stroke_width=stroke)
    return box[2] - box[0]


def fit_text(
    lines: list[list[str]],
    kind: str,
    box_w: int,
    box_h: int,
    *,
    stroke_ratio: float,
    line_gap: float,
    max_size: int,
) -> tuple[int, int]:
    """Largest font size whose block fits the box. Returns (size, block height)."""
    lo, hi = 12, max_size
    best = (lo, 0)
    while lo <= hi:
        mid = (lo + hi) // 2
        f = font(kind, mid)
        stroke = max(1, int(mid * stroke_ratio))
        widest = max(_text_width(" ".join(line), f, stroke) for line in lines)
        asc, desc = f.getmetrics()
        lh = asc + desc
        height = int(lh * len(lines) + lh * line_gap * (len(lines) - 1))
        if widest <= box_w and height <= box_h:
            best = (mid, height)
            lo = mid + 1
        else:
            hi = mid - 1
    return best


# ── image treatment ──────────────────────────────────────────────────────────


def enhance(img: Image.Image) -> Image.Image:
    img = ImageOps.autocontrast(img, cutoff=1)
    img = ImageEnhance.Color(img).enhance(1.22)
    img = ImageEnhance.Contrast(img).enhance(1.12)
    img = img.filter(ImageFilter.UnsharpMask(radius=2.2, percent=90, threshold=3))
    return vignette(img, 0.32)


def vignette(img: Image.Image, strength: float) -> Image.Image:
    w, h = img.size
    mask = Image.radial_gradient("L").resize((w, h), Image.Resampling.BICUBIC)
    mask = mask.point(lambda v: int(max(0, v - 90) * strength * 1.6))
    dark = Image.new("RGB", (w, h), (0, 0, 0))
    return Image.composite(dark, img, mask)


def side_gradient(
    size: tuple[int, int], side: Side, coverage: float, max_alpha: int
) -> Image.Image:
    """Alpha mask darkening the text side, fading out towards the subject."""
    w, h = size
    horizontal = side in ("left", "right")
    length = w if horizontal else h
    span = max(1, int(length * coverage))
    values = [int(max_alpha * (1 - p / span) ** 1.4) if p < span else 0 for p in range(length)]
    if side in ("right", "bottom"):
        values.reverse()
    line = Image.new("L", (length, 1) if horizontal else (1, length))
    line.putdata(values)
    return line.resize((w, h))


# ── text rendering ───────────────────────────────────────────────────────────


def _draw_line(
    canvas: Image.Image,
    xy: tuple[int, int],
    words: list[str],
    f: Any,
    *,
    fill: str,
    accent: str,
    highlight: set[str] | None,
    stroke: int,
    stroke_fill: str = "#000000",
    shadow: bool = True,
) -> None:
    draw = ImageDraw.Draw(canvas)
    x, y = xy
    space = _text_width(" ", f) or int(f.size * 0.28)  # type: ignore[union-attr]
    if shadow:
        shadow_layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        sd = ImageDraw.Draw(shadow_layer)
        off = max(2, int(f.size * 0.05))  # type: ignore[union-attr]
        sx = x
        for w in words:
            sd.text(
                (sx + off, y + off),
                w,
                font=f,
                fill=(0, 0, 0, 170),
                stroke_width=stroke,
                stroke_fill=(0, 0, 0, 170),
            )
            sx += _text_width(w, f, stroke) + space
        canvas.alpha_composite(shadow_layer.filter(ImageFilter.GaussianBlur(max(2, off))))
    for w in words:
        color = accent if highlight and _norm(w) in highlight else fill
        draw.text((x, y), w, font=f, fill=color, stroke_width=stroke, stroke_fill=stroke_fill)
        x += _text_width(w, f, stroke) + space


def _norm(word: str) -> str:
    return "".join(ch for ch in word.lower() if ch.isalnum())


STOPWORDS = {
    "the",
    "a",
    "an",
    "and",
    "or",
    "to",
    "of",
    "in",
    "on",
    "for",
    "with",
    "this",
    "that",
    "is",
    "i",
    "you",
    "my",
    "your",
    "it",
    "how",
    "why",
    "what",
}


def pick_highlight(words: list[str], requested: str | None) -> set[str]:
    """Words to set in the accent colour: the requested word(s), else a number and the word after
    it ("30 DAYS"), else the longest meaningful word."""
    if requested:
        wanted = {_norm(w) for w in requested.split()}
        hit = {_norm(w) for w in words if _norm(w) in wanted}
        if hit:
            return hit
    for i, w in enumerate(words):
        if any(ch.isdigit() for ch in w):
            nxt = words[i + 1] if i + 1 < len(words) else ""
            return {_norm(w)} | ({_norm(nxt)} if nxt and _norm(nxt) not in STOPWORDS else set())
    candidates = [w for w in words if _norm(w) not in STOPWORDS and len(_norm(w)) >= 3] or words
    return {_norm(max(candidates, key=lambda w: len(_norm(w))))} if candidates else set()


# ── cut-out compositing ──────────────────────────────────────────────────────


def subject_focus(mask: Image.Image) -> dict[str, float] | None:
    """Normalised box of the subject's upper part (heads sit at the top) — a framing anchor for
    frames without a detected face (animals, objects, people facing away)."""
    small = mask.convert("L").resize((256, max(1, round(256 * mask.height / mask.width))))
    bbox = small.point(lambda v: 255 if v > 127 else 0).getbbox()
    if not bbox:
        return None
    sw, sh = small.size
    x0, y0, x1, y1 = bbox
    w, h = (x1 - x0) / sw, (y1 - y0) / sh
    if w * h < 0.01:
        return None
    head_h = min(h, w * 0.9 * sw / sh) * 0.6
    return {"x": x0 / sw + w * 0.15, "y": y0 / sh, "w": w * 0.7, "h": head_h}


def cutout_background(img: Image.Image, spec: DesignSpec) -> Image.Image:
    w, h = img.size
    mode = spec.background
    if mode == "blur":
        bg = img.filter(ImageFilter.GaussianBlur(max(6, w // 70)))
        return ImageEnhance.Brightness(bg).enhance(0.72)
    if mode == "dim":
        grey = ImageOps.grayscale(img).convert("RGB")
        return ImageEnhance.Brightness(Image.blend(img, grey, 0.7)).enhance(0.5)
    if mode in ("color", "gradient"):
        base = _rgb(spec.accent)
        inner = tuple(int(c * 0.62) for c in base)
        outer = tuple(int(c * 0.12) for c in base)
        if mode == "color":  # radial: lit behind the subject, dark at the edges
            m = Image.radial_gradient("L").resize((w, h), Image.Resampling.BICUBIC)
        else:  # diagonal sweep, bright top-left → dark bottom-right
            import numpy as np

            yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
            t = (xx / max(w - 1, 1)) * 0.6 + (yy / max(h - 1, 1)) * 0.4
            m = Image.fromarray((np.clip(t, 0, 1) * 255).astype(np.uint8), "L")
        return Image.composite(Image.new("RGB", (w, h), outer), Image.new("RGB", (w, h), inner), m)
    return img


def subject_layers(img: Image.Image, mask: Image.Image, spec: DesignSpec) -> list[Image.Image]:
    """Glow, shadow, outline and the subject itself as full-canvas RGBA layers (bottom to top)."""
    import cv2
    import numpy as np

    w, h = img.size
    subject = img.convert("RGBA")
    subject.putalpha(mask)
    scale = max(1.0, min(1.4, float(spec.subject_scale)))
    if scale > 1.001 and (bbox := mask.point(lambda v: 255 if v > 127 else 0).getbbox()):
        ax, ay = (bbox[0] + bbox[2]) / 2, bbox[3]  # bottom centre of the subject stays put
        big = subject.resize((round(w * scale), round(h * scale)), Image.Resampling.LANCZOS)
        layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        layer.paste(big, (round(ax - ax * scale), round(ay - ay * scale)), big)
        subject = layer
    alpha = np.asarray(subject.getchannel("A"))
    r = max(3, int(h * 0.011))
    layers: list[Image.Image] = []
    if spec.glow:
        g = cv2.dilate(alpha, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (4 * r + 1, 4 * r + 1)))
        g = cv2.GaussianBlur(g, (0, 0), sigmaX=max(4, h * 0.022))
        glow = Image.new("RGBA", (w, h), (*_rgb(spec.accent), 0))
        glow.putalpha(Image.fromarray((g * 0.9).astype(np.uint8)))
        layers.append(glow)
    shadow_a = cv2.GaussianBlur(alpha, (0, 0), sigmaX=max(3, h * 0.012))
    shadow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    shadow.paste(
        Image.new("RGBA", (w, h), (0, 0, 0, 255)),
        (int(r * 1.2), int(r * 1.8)),
        Image.fromarray((shadow_a * 0.5).astype(np.uint8)),
    )
    layers.append(shadow)
    if spec.outline != "none":
        d = cv2.dilate(alpha, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1)))
        color = (255, 255, 255) if spec.outline == "white" else _rgb(spec.accent)
        ring = Image.new("RGBA", (w, h), (*color, 0))
        ring.putalpha(Image.fromarray(d))
        layers.append(ring)
    layers.append(subject)
    return layers


def render(
    frame: Path | Image.Image, spec: DesignSpec, mask: Image.Image | None = None
) -> tuple[Image.Image, dict[str, Any]]:
    """Compose the thumbnail. Returns (RGB image, layout facts used for scoring)."""
    src = frame if isinstance(frame, Image.Image) else Image.open(frame)
    src = ImageOps.exif_transpose(src).convert("RGB")
    W, H = SIZES[spec.aspect]  # noqa: N806 - canvas size, conventional caps
    if spec.face is None and mask is not None:
        focus = subject_focus(mask)
        if focus is not None:
            spec = replace(spec, face=focus)
    side = resolve_side(spec)
    box = crop_box(src.width, src.height, spec, side)
    img = src.crop(box).resize((W, H), Image.Resampling.LANCZOS)
    if spec.enhance:
        img = enhance(img)
    layers: list[Image.Image] = []
    cut = spec.cutout and mask is not None
    if cut:
        assert mask is not None
        mask_c = (
            mask.convert("L").resize(src.size).crop(box).resize((W, H), Image.Resampling.BILINEAR)
        )
        layers = subject_layers(img, mask_c, spec)
        canvas = cutout_background(img, spec).convert("RGBA")
    else:
        canvas = img.convert("RGBA")
    accent = spec.accent
    raw_words = [w for w in spec.headline.replace("\n", " ").split() if w.strip()][:9]
    if not raw_words:
        for layer in layers:
            canvas.alpha_composite(layer)
        return canvas.convert("RGB"), {"font_size": 0, "side": side, "lines": 0, "cutout": cut}
    upper = spec.template != "minimal"
    words = [w.upper() if upper else w for w in raw_words]
    highlight = pick_highlight(
        words, spec.highlight.upper() if spec.highlight and upper else spec.highlight
    )
    margin = int(min(W, H) * 0.055)
    horizontal = side in ("left", "right")
    if spec.aspect == "9:16":
        area_w, area_h = W - 2 * margin, int(H * 0.34)
    elif spec.template == "minimal":
        area_w, area_h = int(W * 0.86), int(H * 0.30)
    elif horizontal:
        area_w, area_h = int(W * (0.50 if spec.template != "split" else 0.40)), int(H * 0.78)
    else:
        area_w, area_h = W - 2 * margin, int(H * 0.38)
    max_lines = (
        2 if spec.template == "minimal" and spec.aspect != "9:16" else 3 if len(words) > 2 else 2
    )
    lines = wrap_lines(words, max_lines)
    kind = "bold" if spec.template == "minimal" else "heavy"
    stroke_ratio = {"bold": 0.10, "split": 0.0, "boxed": 0.0, "minimal": 0.0}[spec.template]
    line_gap = {"bold": -0.08, "split": -0.02, "boxed": 0.32, "minimal": 0.05}[spec.template]
    max_size = int(H * (0.30 if spec.aspect == "16:9" else 0.14))
    size, block_h = fit_text(
        lines, kind, area_w, area_h, stroke_ratio=stroke_ratio, line_gap=line_gap, max_size=max_size
    )
    f = font(kind, size)
    stroke = max(1, int(size * stroke_ratio)) if stroke_ratio else 0
    asc, desc = f.getmetrics()
    lh = asc + desc
    step = int(lh * (1 + line_gap))

    # Anchor of the text block
    if side == "left":
        x_anchor, y0 = margin, (H - block_h) // 2
    elif side == "right":
        x_anchor, y0 = W - margin - area_w, (H - block_h) // 2
    elif side == "top":
        x_anchor, y0 = margin, margin + max(0, (area_h - block_h) // 3)
    else:
        x_anchor, y0 = (
            margin,
            H - margin - block_h - (int(H * 0.02) if spec.template != "minimal" else 0),
        )

    tpl = spec.template
    above_subject: list[Image.Image] = []
    if tpl == "bold":
        shade = side_gradient((W, H), side, 0.62 if horizontal else 0.5, 175)
        canvas.alpha_composite(Image.merge("RGBA", (*Image.new("RGB", (W, H)).split(), shade)))
    elif tpl == "split":
        panel = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        pd = ImageDraw.Draw(panel)
        base = _rgb(accent)
        dark = tuple(int(c * 0.22) for c in base)
        if horizontal:
            pw = int(W * 0.47)
            slant = int(W * 0.06)
            pts = (
                [(0, 0), (pw + slant, 0), (pw - slant, H), (0, H)]
                if side == "left"
                else [(W, 0), (W - pw + slant, 0), (W - pw - slant, H), (W, H)]
            )
        else:
            ph = int(H * 0.36)
            pts = (
                [(0, 0), (W, 0), (W, ph), (0, ph + int(H * 0.04))]
                if side == "top"
                else [(0, H), (W, H), (W, H - ph - int(H * 0.04)), (0, H - ph)]
            )
        pd.polygon(pts, fill=(*dark, 236))
        # accent edge
        edge = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        ImageDraw.Draw(edge).line(
            [*pts[1:3]] if horizontal else [pts[2], pts[3]],
            fill=(*base, 255),
            width=max(6, W // 120),
        )
        if cut:  # the panel sits above the cut-out so text never lands on the subject
            above_subject.extend([panel, edge])
        else:
            canvas.alpha_composite(panel)
            canvas.alpha_composite(edge)
    elif tpl == "minimal":
        bar = side_gradient((W, H), "bottom" if side != "top" else "top", 0.42, 205)
        canvas.alpha_composite(Image.merge("RGBA", (*Image.new("RGB", (W, H)).split(), bar)))

    def draw_text() -> None:
        widths = [_text_width(" ".join(line), f, stroke) for line in lines]
        for i, line in enumerate(lines):
            y = y0 + i * step
            lw = widths[i]
            if side == "right":
                x = W - margin - lw
            elif horizontal:
                x = x_anchor
            else:
                x = (W - lw) // 2
            if tpl == "boxed":
                is_hl = bool(highlight) and any(_norm(w) in highlight for w in line)
                bg = _rgb(accent) if is_hl else (255, 255, 255)
                fg = readable_on(bg)
                pad_x, pad_y = int(size * 0.22), int(size * 0.10)
                label = Image.new("RGBA", (lw + 2 * pad_x, lh + 2 * pad_y), (*bg, 255))
                _draw_line(
                    label,
                    (pad_x, pad_y - int(desc * 0.2)),
                    line,
                    f,
                    fill=fg,
                    accent=fg,
                    highlight=None,
                    stroke=0,
                    shadow=False,
                )
                label = label.rotate(
                    -2.5 if i % 2 == 0 else 2.0, expand=True, resample=Image.Resampling.BICUBIC
                )
                shadow = Image.new("RGBA", label.size, (0, 0, 0, 0))
                shadow.putalpha(label.getchannel("A").point(lambda a: int(a * 0.55)))
                canvas.alpha_composite(
                    shadow.filter(ImageFilter.GaussianBlur(8)),
                    (max(0, x - pad_x + 8), max(0, y - pad_y + 10)),
                )
                canvas.alpha_composite(label, (max(0, x - pad_x), max(0, y - pad_y)))
            else:
                fill = spec.text_color
                if tpl == "split":
                    fill = "#FFFFFF"
                _draw_line(
                    canvas,
                    (x, y),
                    line,
                    f,
                    fill=fill,
                    accent=accent,
                    highlight=highlight,
                    stroke=stroke,
                    shadow=tpl != "split",
                )

    behind = cut and spec.text_behind
    text_hidden = 0.0
    if behind and layers:
        # Don't bury the headline: if the subject covers most of the text block, keep text in front.
        tx, ty, tw, th = x_anchor, y0, area_w, max(1, block_h)
        if not horizontal:
            tx, tw = margin, W - 2 * margin
        alpha_box = layers[-1].getchannel("A").crop((tx, ty, tx + tw, ty + th))
        text_hidden = sum(1 for v in alpha_box.getdata() if v > 127) / max(1, tw * th)
        behind = text_hidden <= 0.45
    if behind:
        draw_text()
        for layer in layers:
            canvas.alpha_composite(layer)
    else:
        for layer in layers:
            canvas.alpha_composite(layer)
        for layer in above_subject:
            canvas.alpha_composite(layer)
        draw_text()
    facts = {
        "font_size": size,
        "font_ratio": round(size / H, 4),
        "side": side,
        "lines": len(lines),
        "highlight": sorted(highlight),
        "crop": box,
        "text_box": [x_anchor, y0, area_w, block_h],
        "cutout": cut,
        "text_behind": bool(behind),
        "text_hidden_share": round(text_hidden, 3),
    }
    return canvas.convert("RGB"), facts


# ── scoring ──────────────────────────────────────────────────────────────────


def design_score(
    frame_score: float, facts: dict[str, Any], spec: DesignSpec, img: Image.Image
) -> dict[str, float]:
    """Explainable quality estimate: subject, text size, text/background separation, colour pop."""
    face = spec.face
    subject = min(1.0, (face["w"] if face else 0.0) / 0.22) if face else 0.25
    text_size = min(1.0, facts.get("font_ratio", 0.0) / (0.11 if spec.aspect == "16:9" else 0.05))
    words = len(spec.headline.split())
    brevity = 1.0 if words <= 4 else max(0.3, 1 - 0.15 * (words - 4))
    small = img.resize((64, 36))
    stat = ImageChops.difference(small, small.filter(ImageFilter.GaussianBlur(4)))
    detail = min(1.0, sum(stat.convert("L").getdata()) / (64 * 36 * 18))
    hsv = small.convert("HSV")
    sat = sum(hsv.getchannel("S").getdata()) / (64 * 36 * 255)
    pop = min(1.0, sat / 0.5)
    factors = {
        "frame": round(frame_score, 3),
        "subject": round(subject, 3),
        "text_size": round(text_size, 3),
        "brevity": round(brevity, 3),
        "colour_pop": round(pop, 3),
        "clarity": round(detail, 3),
    }
    total = (
        0.25 * factors["frame"]
        + 0.2 * factors["subject"]
        + 0.2 * factors["text_size"]
        + 0.15 * factors["brevity"]
        + 0.12 * factors["colour_pop"]
        + 0.08 * factors["clarity"]
    )
    return {"score": round(total, 4), **factors}
