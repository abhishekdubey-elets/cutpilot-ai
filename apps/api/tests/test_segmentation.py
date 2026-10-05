"""Background removal: mask refinement/quality, preprocessing, cut-out compositing, API flow."""

from __future__ import annotations

import io
import os
from pathlib import Path

import numpy as np
import pytest
from httpx import AsyncClient
from PIL import Image, ImageDraw

from tests.fakes import FakeLLM, FakeTranscription
from tests.media_fixtures import make_test_video
from tests.test_media import _upload


def _ellipse_mask(size: tuple[int, int], box: tuple[float, float, float, float]) -> Image.Image:
    w, h = size
    m = Image.new("L", size, 0)
    ImageDraw.Draw(m).ellipse([box[0] * w, box[1] * h, box[2] * w, box[3] * h], fill=255)
    return m


def _photo(size: tuple[int, int] = (1600, 900)) -> Image.Image:
    rng = np.random.default_rng(3)
    bg = (rng.random((size[1], size[0], 3)) * 60 + 40).astype(np.uint8)
    img = Image.fromarray(bg, "RGB")
    ImageDraw.Draw(img).ellipse(
        [size[0] * 0.2, size[1] * 0.15, size[0] * 0.5, size[1] * 1.1], fill=(230, 180, 150)
    )
    return img


def test_refine_drops_islands_and_quality_flags_usable_subjects() -> None:
    from cutpilot.media.segmentation import quality, refine

    prob = np.zeros((200, 300), np.float32)
    prob[40:190, 60:160] = 0.95  # subject
    prob[5:9, 280:284] = 0.9  # speck of noise
    alpha = refine(prob)
    assert alpha[100, 100] == 255 and alpha[7, 282] == 0
    q = quality(Image.fromarray(alpha))
    assert q.usable and 0.2 < q.foreground < 0.3 and q.main_component == 1.0
    assert not quality(Image.new("L", (100, 100), 255)).usable  # everything "subject" = no subject
    assert not quality(Image.new("L", (100, 100), 0)).usable


def test_segment_preprocesses_like_isnet(monkeypatch: pytest.MonkeyPatch) -> None:
    from cutpilot.media import segmentation

    seen: dict[str, object] = {}

    class FakeSession:
        def get_inputs(self):  # type: ignore[no-untyped-def]
            return [type("I", (), {"name": "input_image"})()]

        def run(self, _outputs, feeds):  # type: ignore[no-untyped-def]
            x = feeds["input_image"]
            seen["shape"], seen["range"] = x.shape, (float(x.min()), float(x.max()))
            out = np.zeros((1, 1, 1024, 1024), np.float32)
            out[0, 0, 200:900, 300:700] = 5.0  # unnormalised logits-ish; min-max normalised later
            return [out]

    monkeypatch.setattr(segmentation, "_get_session", lambda keep_loaded: FakeSession())
    mask = segmentation.segment(_photo((800, 450)))
    assert seen["shape"] == (1, 3, 1024, 1024)
    lo, hi = seen["range"]  # type: ignore[misc]
    assert -0.51 <= lo and hi <= 0.51  # (x/255 - 0.5) / 1.0
    assert mask.size == (800, 450) and mask.mode == "L"
    a = np.asarray(mask)
    assert a[225, 400] == 255 and a[10, 10] == 0


def test_cutout_render_replaces_background_and_outlines_subject() -> None:
    from cutpilot.media.thumbnail_design import DesignSpec, render

    photo = _photo()
    mask = _ellipse_mask(photo.size, (0.2, 0.15, 0.5, 1.1))
    spec = DesignSpec(
        headline="Big Reveal",
        template="bold",
        cutout=True,
        background="color",
        accent="#FF3B30",
        glow=False,
        enhance=False,
    )
    img, facts = render(photo, spec, mask=mask)
    assert facts["cutout"] is True
    a = np.asarray(img).astype(int)
    corner = a[10:40, 10:40].mean(axis=(0, 1))
    assert (
        corner[0] > 2 * corner[1] and corner[0] > 2 * corner[2]
    )  # red-tinted backdrop (dark vignette edge), not the grey photo
    plain, _ = render(photo, DesignSpec(headline="Big Reveal", template="bold", enhance=False))
    assert np.abs(np.asarray(plain).astype(int)[10:40, 10:40] - a[10:40, 10:40]).mean() > 10
    # A white outline ring exists just outside the subject edge.
    whites = (a[:, :, 0] > 240) & (a[:, :, 1] > 240) & (a[:, :, 2] > 240)
    assert whites[:, : int(img.width * 0.55)].sum() > 300


def test_text_behind_falls_back_when_subject_would_hide_it() -> None:
    from cutpilot.media.thumbnail_design import DesignSpec, render

    photo = _photo()
    full = _ellipse_mask(photo.size, (-0.2, -0.2, 1.2, 1.4))  # subject covers everything
    spec = DesignSpec(
        headline="Hidden Text",
        template="bold",
        cutout=True,
        text_behind=True,
        side="top",
        aspect="16:9",
    )
    _img, facts = render(photo, spec, mask=full)
    assert facts["text_behind"] is False and facts["text_hidden_share"] > 0.45
    small = _ellipse_mask(photo.size, (0.35, 0.55, 0.65, 1.1))
    _img2, facts2 = render(
        photo,
        DesignSpec(headline="Peek", template="bold", cutout=True, text_behind=True, side="top"),
        mask=small,
    )
    assert facts2["text_behind"] is True


@pytest.mark.skipif(
    not any(
        Path(p).is_file()
        for p in (
            os.environ.get("SEGMENTATION_MODEL_PATH", ""),
            "/opt/cutpilot-models/isnet-general-use.onnx",
            "/data/models/isnet-general-use.onnx",
        )
    ),
    reason="ISNet model not installed",
)
def test_real_model_segments_a_salient_object(monkeypatch: pytest.MonkeyPatch) -> None:
    from cutpilot.core import config
    from cutpilot.media.segmentation import quality, segment

    for p in (
        os.environ.get("SEGMENTATION_MODEL_PATH", ""),
        "/opt/cutpilot-models/isnet-general-use.onnx",
        "/data/models/isnet-general-use.onnx",
    ):
        if p and Path(p).is_file():
            monkeypatch.setattr(config.get_settings(), "segmentation_model_path", p)
            break
    img = Image.new("RGB", (960, 540), (120, 160, 200))
    d = ImageDraw.Draw(img)
    d.ellipse([360, 120, 600, 520], fill=(200, 40, 40))  # a red "object" on a flat sky
    mask = segment(img, keep_loaded=False)
    a = np.asarray(mask)
    assert a[320, 480] > 200 and a[40, 40] < 40
    assert quality(mask).usable


def _install(monkeypatch: pytest.MonkeyPatch) -> None:
    from cutpilot.ai import router, transcription
    from cutpilot.media import segmentation
    from cutpilot.workers.tasks import analysis as tasks

    llm = FakeLLM()
    llm.responses["ThumbnailHeadlines"] = {
        "headlines": [{"text": "You Need This", "highlight": "Need"}]
    }
    monkeypatch.setattr(router, "available_providers", lambda: ["openai"])
    monkeypatch.setattr(router, "_provider", lambda name: llm)
    monkeypatch.setattr(transcription, "get_transcription_provider", lambda: FakeTranscription())
    monkeypatch.setattr(tasks, "get_transcription_provider", lambda: FakeTranscription())
    monkeypatch.setattr(segmentation, "is_available", lambda: True)
    monkeypatch.setattr(
        segmentation,
        "segment",
        lambda image, keep_loaded=True: _ellipse_mask(image.size, (0.25, 0.2, 0.6, 1.05)),
    )


async def test_cutout_thumbnails_end_to_end(
    auth_client: AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(monkeypatch)
    pid = (await auth_client.post("/api/projects", json={"name": "Cut"})).json()["id"]
    await _upload(
        auth_client, pid, make_test_video(tmp_path / "v.mp4", duration=10, width=640, height=360)
    )
    res = await auth_client.post(
        f"/api/projects/{pid}/thumbnail-designs/generate", json={"count": 4}
    )
    assert res.status_code == 200, res.text
    designs = {
        d["template"]: d
        for d in (await auth_client.get(f"/api/projects/{pid}/thumbnail-designs")).json()
    }
    for tpl in ("bold", "split", "boxed"):
        assert (
            designs[tpl]["spec"]["cutout"] is True
            and designs[tpl]["spec"]["subject"]["usable"] is True
        )
        assert designs[tpl]["cutout_url"].endswith("/cutout")
    assert designs["minimal"]["spec"].get("cutout") is not True
    bold = designs["bold"]
    assert bold["factors"]["layout"]["cutout"] is True

    upd = await auth_client.patch(
        f"/api/projects/{pid}/thumbnail-designs/{bold['id']}",
        json={
            "background": "gradient",
            "subject_scale": 1.2,
            "outline": "accent",
            "glow": False,
            "text_behind": True,
            "side": "top",
        },
    )
    assert upd.status_code == 200, upd.text
    u = upd.json()
    assert (
        u["spec"]["background"] == "gradient"
        and u["spec"]["subject_scale"] == 1.2
        and u["revision"] == bold["revision"] + 1
    )
    assert (
        await auth_client.patch(
            f"/api/projects/{pid}/thumbnail-designs/{bold['id']}", json={"subject_scale": 2}
        )
    ).status_code == 422

    off = (
        await auth_client.patch(
            f"/api/projects/{pid}/thumbnail-designs/{bold['id']}", json={"cutout": False}
        )
    ).json()
    assert off["factors"]["layout"]["cutout"] is False

    # Minimal had no cut-out: turning it on computes nothing new (mask cached on the frame) and works.
    mini = (
        await auth_client.patch(
            f"/api/projects/{pid}/thumbnail-designs/{designs['minimal']['id']}",
            json={"cutout": True, "background": "dim"},
        )
    ).json()
    assert mini["factors"]["layout"]["cutout"] is True

    png = await auth_client.get(f"/api/projects/{pid}/thumbnail-designs/{bold['id']}/cutout")
    assert png.status_code == 200 and png.headers["content-type"] == "image/png"
    assert "attachment" in png.headers["content-disposition"]
    cut = Image.open(io.BytesIO(png.content))
    assert cut.mode == "RGBA"
    alpha = np.asarray(cut.getchannel("A"))
    assert alpha.max() == 255 and alpha.min() == 0  # transparent background, opaque subject


async def test_cutout_unavailable_is_reported(
    auth_client: AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(monkeypatch)
    from cutpilot.media import segmentation

    monkeypatch.setattr(segmentation, "is_available", lambda: False)
    pid = (await auth_client.post("/api/projects", json={"name": "NoCut"})).json()["id"]
    await _upload(auth_client, pid, make_test_video(tmp_path / "v.mp4", duration=8))
    await auth_client.post(f"/api/projects/{pid}/thumbnail-designs/generate", json={"count": 2})
    designs = (await auth_client.get(f"/api/projects/{pid}/thumbnail-designs")).json()
    assert designs and all(not d["spec"].get("cutout") and d["cutout_url"] is None for d in designs)
    res = await auth_client.patch(
        f"/api/projects/{pid}/thumbnail-designs/{designs[0]['id']}", json={"cutout": True}
    )
    assert res.status_code == 422 and "Background removal" in res.json()["error"]["message"]


def test_subject_mask_guides_framing_without_a_face() -> None:
    """A small subject on the right edge (no face detected): the crop punches in and keeps it in frame,
    on the third opposite the text."""
    from cutpilot.media.thumbnail_design import DesignSpec, render, subject_focus

    photo = _photo()
    mask = _ellipse_mask(photo.size, (0.74, 0.1, 0.9, 0.62))
    focus = subject_focus(mask)
    assert focus is not None and 0.74 <= focus["x"] <= 0.8 and focus["y"] < 0.15
    _img, facts = render(photo, DesignSpec(headline="Tiny Subject", template="bold"), mask=mask)
    x0, _y0, x1, _y1 = facts["crop"]
    assert x1 - x0 < photo.width  # punched in
    sub_cx = (0.82 * photo.width - x0) / (x1 - x0)
    assert (
        0.5 < sub_cx < 0.85 and facts["side"] == "left"
    )  # subject right of centre, text on the left
    _plain, plain_facts = render(photo, DesignSpec(headline="Tiny Subject", template="bold"))
    assert plain_facts["crop"] == (
        0,
        0,
        photo.width,
        photo.height,
    )  # without a mask: centre framing
