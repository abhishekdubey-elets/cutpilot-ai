"""Subject segmentation (background removal) with ISNet / DIS (Apache-2.0) on onnxruntime, CPU.

Used by the thumbnail designer for cut-out "pop" looks and transparent subject PNGs. The model
(~178 MB) is baked into the Docker images at /opt/cutpilot-models; elsewhere it is downloaded once to
<data>/models and verified by SHA-256.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import tempfile
import threading
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from cutpilot.core.config import get_settings
from cutpilot.core.errors import MediaProcessingError
from cutpilot.core.logging import get_logger

log = get_logger(__name__)

MODEL_FILENAME = "isnet-general-use.onnx"
MODEL_URL = "https://github.com/danielgatis/rembg/releases/download/v0.0.0/isnet-general-use.onnx"
MODEL_SHA256 = "60920e99c45464f2ba57bee2ad08c919a52bbf852739e96947fbb4358c0d964a"
INPUT_SIZE = 1024

_lock = threading.Lock()
_session: Any = None


def model_candidates() -> list[Path]:
    s = get_settings()
    paths = []
    if s.segmentation_model_path:
        paths.append(Path(s.segmentation_model_path))
    paths.append(Path("/opt/cutpilot-models") / MODEL_FILENAME)
    paths.append(Path(s.work_dir).resolve().parent / "models" / MODEL_FILENAME)
    return paths


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def model_path(*, download: bool | None = None) -> Path:
    for p in model_candidates():
        if p.is_file() and p.stat().st_size > 1_000_000:
            return p
    allow = get_settings().segmentation_auto_download if download is None else download
    if not allow:
        raise MediaProcessingError("Background removal model is not installed")
    target = model_candidates()[-1]
    target.parent.mkdir(parents=True, exist_ok=True)
    with _lock:
        if target.is_file():
            return target
        log.info("segmentation_model_download", url=MODEL_URL, target=str(target))
        fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".isnet-", suffix=".part")
        os.close(fd)
        tmp_path = Path(tmp)
        try:
            urllib.request.urlretrieve(MODEL_URL, tmp_path)
            if _sha256(tmp_path) != MODEL_SHA256:
                raise MediaProcessingError(
                    "Downloaded background removal model failed verification"
                )
            tmp_path.replace(target)  # atomic: concurrent workers never see a partial file
        finally:
            with contextlib.suppress(FileNotFoundError):
                tmp_path.unlink()
    return target


def is_available() -> bool:
    try:
        import onnxruntime  # noqa: F401
    except ImportError:
        return False
    return any(p.is_file() for p in model_candidates()) or get_settings().segmentation_auto_download


def _new_session() -> Any:
    try:
        import onnxruntime as ort
    except ImportError as exc:
        raise MediaProcessingError("onnxruntime is not installed") from exc
    opts = ort.SessionOptions()
    threads = get_settings().ffmpeg_threads
    if threads > 0:
        opts.intra_op_num_threads = threads
    return ort.InferenceSession(
        str(model_path()), sess_options=opts, providers=["CPUExecutionProvider"]
    )


def _get_session(keep_loaded: bool) -> Any:
    global _session
    if not keep_loaded:
        return _new_session()
    with _lock:
        if _session is None:
            _session = _new_session()
        return _session


@dataclass
class MaskQuality:
    foreground: float  # share of the frame that is subject
    main_component: float  # share of the subject in its largest connected piece
    edge_softness: float  # share of subject pixels that are semi-transparent
    usable: bool

    def to_dict(self) -> dict[str, Any]:
        return {**self.__dict__}


def refine(prob: np.ndarray) -> np.ndarray:
    """Probability map (0..1) → alpha (0..255): crisp edges, small islands removed."""
    import cv2

    alpha = np.clip((prob - 0.12) / 0.76, 0.0, 1.0)
    solid = (alpha > 0.5).astype(np.uint8)
    n, labels, stats, _ = cv2.connectedComponentsWithStats(solid, connectivity=8)
    if n > 2:
        areas = stats[1:, cv2.CC_STAT_AREA]
        keep = {i + 1 for i, a in enumerate(areas) if a >= 0.04 * areas.max()}
        blob = np.isin(labels, list(keep)).astype(np.uint8)
        # keep soft edges next to kept blobs, drop isolated haze elsewhere
        near = cv2.dilate(blob, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9)))
        alpha = alpha * near
    return (alpha * 255).astype(np.uint8)


def quality(mask: Image.Image) -> MaskQuality:
    import cv2

    a = np.asarray(mask.convert("L"), dtype=np.uint8)
    solid = (a > 127).astype(np.uint8)
    fg = float(solid.mean())
    n, _labels, stats, _ = cv2.connectedComponentsWithStats(solid, connectivity=8)
    main = float(stats[1:, cv2.CC_STAT_AREA].max() / max(solid.sum(), 1)) if n > 1 else 0.0
    soft = float(((a > 20) & (a < 235)).sum() / max((a > 20).sum(), 1))
    return MaskQuality(
        foreground=round(fg, 4),
        main_component=round(main, 4),
        edge_softness=round(soft, 4),
        usable=0.03 <= fg <= 0.88 and main >= 0.55,
    )


def segment(image: Image.Image, *, keep_loaded: bool = True) -> Image.Image:
    """Return an L-mode alpha mask (255 = subject) at the image's size."""
    rgb = image.convert("RGB")
    x = (
        np.asarray(
            rgb.resize((INPUT_SIZE, INPUT_SIZE), Image.Resampling.BILINEAR), dtype=np.float32
        )
        / 255.0
    )
    x = ((x - 0.5) / 1.0).transpose(2, 0, 1)[None]
    sess = _get_session(keep_loaded)
    pred = sess.run(None, {sess.get_inputs()[0].name: x})[0][0, 0]
    pred = (pred - pred.min()) / max(float(pred.max() - pred.min()), 1e-8)
    prob = (
        np.asarray(
            Image.fromarray((pred * 255).astype(np.uint8)).resize(
                rgb.size, Image.Resampling.BILINEAR
            ),
            dtype=np.float32,
        )
        / 255.0
    )
    return Image.fromarray(refine(prob), "L")


def cutout(image: Image.Image, mask: Image.Image) -> Image.Image:
    """Transparent PNG-ready RGBA of the subject."""
    out = image.convert("RGBA")
    out.putalpha(mask.convert("L").resize(out.size))
    return out
