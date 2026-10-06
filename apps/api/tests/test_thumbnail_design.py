"""Designed thumbnails: compositor layout/legibility, headlines, API flow."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from httpx import AsyncClient
from PIL import Image, ImageDraw

from tests.fakes import FakeLLM, FakeTranscription
from tests.media_fixtures import make_test_video
from tests.test_media import _upload


def _frame(tmp_path: Path) -> Path:
    """A 16:9 'photo': gradient background with a bright subject blob on the left third."""
    img = Image.new("RGB", (1920, 1080))
    d = ImageDraw.Draw(img)
    for x in range(0, 1920, 8):
        d.rectangle([x, 0, x + 8, 1080], fill=(40 + x // 30, 70, 120 - x // 40))
    d.ellipse([420, 260, 820, 760], fill=(235, 190, 160))
    p = tmp_path / "frame.jpg"
    img.save(p, quality=92)
    return p


FACE = {"x": 0.22, "y": 0.24, "w": 0.21, "h": 0.46}


def _changed_share(a: Image.Image, b: Image.Image, box: tuple[int, int, int, int]) -> float:
    from PIL import ImageChops

    diff = ImageChops.difference(a.crop(box), b.crop(box)).convert("L")
    data = list(diff.getdata())
    return sum(1 for v in data if v > 40) / len(data)


def test_layout_puts_text_opposite_the_subject(tmp_path: Path) -> None:
    from cutpilot.media.thumbnail_design import DesignSpec, render

    img, facts = render(
        _frame(tmp_path),
        DesignSpec(headline="I tried this for 30 days", template="bold", face=FACE),
    )
    assert img.size == (1280, 720)
    assert facts["side"] == "right" and facts["lines"] >= 2
    assert facts["highlight"] == ["30", "days"]  # number phrase gets the accent colour
    # The headline (what changes vs. the same design without text) sits on the right; the subject
    # on the left stays clear.
    bare, _ = render(_frame(tmp_path), DesignSpec(headline="", template="bold", face=FACE))
    right = _changed_share(img, bare, (680, 60, 1260, 660))
    left = _changed_share(img, bare, (20, 60, 600, 660))
    assert right > 0.08 and left < right / 4, (left, right)
    assert facts["font_ratio"] >= 0.09  # readable at phone size


@pytest.mark.parametrize("template", ["bold", "split", "boxed", "minimal"])
@pytest.mark.parametrize(
    "aspect,size", [("16:9", (1280, 720)), ("9:16", (1080, 1920)), ("1:1", (1080, 1080))]
)
def test_every_template_and_aspect_renders(
    tmp_path: Path, template: str, aspect: str, size: tuple[int, int]
) -> None:
    from cutpilot.media.thumbnail_design import DesignSpec, design_score, render

    spec = DesignSpec(
        headline="Stop editing like this", template=template, aspect=aspect, face=FACE
    )  # type: ignore[arg-type]
    img, facts = render(_frame(tmp_path), spec)
    assert img.size == size and facts["font_size"] > 20
    s = design_score(0.6, facts, spec, img)
    assert 0 < s["score"] <= 1 and set(s) >= {"subject", "text_size", "brevity", "colour_pop"}


def test_wrapping_highlight_and_contrast_helpers() -> None:
    from cutpilot.media.thumbnail_design import (
        contrast_ratio,
        pick_highlight,
        readable_on,
        wrap_lines,
    )

    lines = wrap_lines("THE ONE EDIT THAT CHANGED EVERYTHING".split(), 3)
    assert 2 <= len(lines) <= 3 and sum(len(line) for line in lines) == 6
    assert pick_highlight(["WATCH", "THIS", "BEFORE", "YOU", "EDIT"], None) == {"before"}
    assert pick_highlight(["WATCH", "THIS"], "this") == {"this"}
    assert readable_on((255, 212, 0)) == "#111111" and readable_on((20, 20, 60)) == "#FFFFFF"
    assert contrast_ratio((255, 255, 255), (0, 0, 0)) == pytest.approx(21.0)


def test_headline_cleanup_and_fallbacks() -> None:
    from cutpilot.ai.thumbnail_text import clean_headline, fallback_headlines, generate_headlines

    assert clean_headline('"How I Edit My Videos In Half The Time."') == "How I Edit My Videos"
    content = {
        "summary": {
            "title_suggestions": ["Edit Videos Twice As Fast With AI", "x"],
            "best_hooks": [{"text": "Nobody tells you this about editing"}],
        }
    }
    heads = fallback_headlines("My project", content, 3)
    assert heads[0]["text"] == "Edit Videos Twice As Fast" and len(heads) == 3
    assert generate_headlines(None, project_name="Demo Day", content=None)[0] == [
        {"text": "Demo Day", "highlight": ""}
    ]


def _install(monkeypatch: pytest.MonkeyPatch, *, ai: bool = True) -> FakeLLM:
    from cutpilot.ai import router, transcription
    from cutpilot.workers.tasks import analysis as tasks

    llm = FakeLLM()
    llm.responses["ThumbnailHeadlines"] = {
        "headlines": [
            {"text": "I Edited This In 5 Minutes", "highlight": "5"},
            {"text": "Stop Wasting Hours", "highlight": "Hours"},
            {"text": "The Lazy Editing Trick", "highlight": "Lazy"},
            {"text": "AI Did My Edit?!", "highlight": "AI"},
        ]
    }
    monkeypatch.setattr(router, "available_providers", (lambda: ["openai"]) if ai else (lambda: []))
    monkeypatch.setattr(router, "_provider", lambda name: llm)
    monkeypatch.setattr(transcription, "get_transcription_provider", lambda: FakeTranscription())
    monkeypatch.setattr(tasks, "get_transcription_provider", lambda: FakeTranscription())
    return llm


async def test_thumbnail_designer_end_to_end(
    auth_client: AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    llm = _install(monkeypatch)
    pid = (await auth_client.post("/api/projects", json={"name": "Thumbs"})).json()["id"]
    await _upload(
        auth_client, pid, make_test_video(tmp_path / "v.mp4", duration=12, width=640, height=360)
    )

    res = await auth_client.post(
        f"/api/projects/{pid}/thumbnail-designs/generate", json={"count": 4}
    )
    assert res.status_code == 200, res.text
    designs = (await auth_client.get(f"/api/projects/{pid}/thumbnail-designs")).json()
    assert len(designs) == 4
    assert {d["template"] for d in designs} == {"bold", "split", "boxed", "minimal"}
    assert {d["headline"] for d in designs} <= {
        "I Edited This In 5 Minutes",
        "Stop Wasting Hours",
        "The Lazy Editing Trick",
        "AI Did My Edit?!",
    }
    assert any(c["schema"] == "ThumbnailHeadlines" for c in llm.calls)
    d = designs[0]
    assert (
        d["width"] == 1280
        and d["height"] == 720
        and 0 < d["score"] <= 1
        and "text_size" in d["factors"]
    )

    img = await auth_client.get(d["image_url"].replace("/api", "/api", 1))
    assert img.status_code == 200 and img.headers["content-type"] == "image/jpeg"
    assert Image.open(io.BytesIO(img.content)).size == (1280, 720)
    dl = await auth_client.get(
        f"/api/projects/{pid}/thumbnail-designs/{d['id']}/image?download=true"
    )
    assert "attachment" in dl.headers.get("content-disposition", "")

    # Edit: new text, template, colour, vertical cover → instant re-render with a new revision.
    upd = await auth_client.patch(
        f"/api/projects/{pid}/thumbnail-designs/{d['id']}",
        json={
            "headline": "Watch Before Editing",
            "highlight": "Before",
            "template": "boxed",
            "accent": "#FF3B30",
            "aspect": "9:16",
        },
    )
    assert upd.status_code == 200, upd.text
    u = upd.json()
    assert u["revision"] == d["revision"] + 1 and (u["width"], u["height"]) == (1080, 1920)
    assert u["spec"]["accent"] == "#FF3B30" and u["factors"]["layout"]["highlight"] == ["before"]
    bad = await auth_client.patch(
        f"/api/projects/{pid}/thumbnail-designs/{d['id']}", json={"accent": "red"}
    )
    assert bad.status_code == 422

    # Pick another suggested frame
    frames = (await auth_client.get(f"/api/projects/{pid}/thumbnails")).json()["candidates"]
    assert len(frames) >= 2
    other = next(f for f in frames if f["asset_id"] != u["frame_asset_id"])
    moved = (
        await auth_client.patch(
            f"/api/projects/{pid}/thumbnail-designs/{d['id']}",
            json={"frame_asset_id": other["asset_id"]},
        )
    ).json()
    assert moved["frame_asset_id"] == other["asset_id"] and moved["frame_time"] == pytest.approx(
        other["time"]
    )

    dup = await auth_client.post(f"/api/projects/{pid}/thumbnail-designs/{d['id']}/duplicate")
    assert dup.status_code == 201 and dup.json()["headline"] == "Watch Before Editing"

    used = await auth_client.post(f"/api/projects/{pid}/thumbnail-designs/{dup.json()['id']}/use")
    assert used.json()["is_project_thumbnail"] is True
    listing = (await auth_client.get("/api/projects")).json()["items"]
    assert listing[0]["thumbnail_url"] == used.json()["image_url"]
    assert (await auth_client.get(f"/api/projects/{pid}")).json()["thumbnail_url"] == used.json()[
        "image_url"
    ]

    assert (
        await auth_client.delete(f"/api/projects/{pid}/thumbnail-designs/{d['id']}")
    ).status_code == 200
    assert len((await auth_client.get(f"/api/projects/{pid}/thumbnail-designs")).json()) == 4


async def test_thumbnails_without_ai_use_fallback_headlines(
    auth_client: AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(monkeypatch, ai=False)
    pid = (
        await auth_client.post("/api/projects", json={"name": "Weekend Vlog Highlights"})
    ).json()["id"]
    await _upload(auth_client, pid, make_test_video(tmp_path / "v.mp4", duration=8))
    res = await auth_client.post(
        f"/api/projects/{pid}/thumbnail-designs/generate",
        json={"count": 2, "aspect": "1:1", "templates": ["bold"]},
    )
    assert res.status_code == 200, res.text
    designs = (await auth_client.get(f"/api/projects/{pid}/thumbnail-designs")).json()
    assert len(designs) == 2 and all(
        d["template"] == "bold" and d["aspect"] == "1:1" for d in designs
    )
    assert all(d["headline"] == "Weekend Vlog Highlights" for d in designs)


async def test_thumbnail_designs_are_project_scoped(
    auth_client: AsyncClient, client: AsyncClient
) -> None:
    pid = (await auth_client.post("/api/projects", json={"name": "Mine"})).json()["id"]
    other = await client.post(
        "/api/auth/register",
        json={"email": "eve@example.com", "password": "password123", "display_name": "Eve"},
    )
    headers = {"authorization": f"Bearer {other.json()['access_token']}"}
    assert (
        await client.get(f"/api/projects/{pid}/thumbnail-designs", headers=headers)
    ).status_code in (403, 404)


def test_headline_is_paired_with_the_moment_it_describes() -> None:
    from cutpilot.services.thumbnail_runtime import frame_in, headline_moment

    segs = [
        {"start": 0.0, "end": 5.0, "text": "Welcome back to the channel."},
        {
            "start": 5.5,
            "end": 11.0,
            "text": "First up, the bald eagle. It can spot a rabbit from two miles away.",
        },
        {"start": 40.0, "end": 47.0, "text": "Every zebra has a unique stripe pattern."},
    ]
    assert headline_moment("Eagle's Vision Secret", segs) == (5.5, 11.0)
    assert headline_moment("Zebra Stripes Explained", segs) == (40.0, 47.0)
    assert headline_moment("Mind Blown", segs) is None
    cands = [
        {"asset_id": "a", "time": 1.0, "score": 0.9},
        {"asset_id": "b", "time": 42.0, "score": 0.5},
    ]
    assert frame_in(cands, 40.0, 47.0)["asset_id"] == "b"  # type: ignore[index]
    assert frame_in(cands, 5.5, 11.0) is None  # caller extracts a frame from that moment


def test_headline_matching_ignores_channel_filler_words() -> None:
    from cutpilot.services.thumbnail_runtime import headline_moment

    segs = [
        {"start": 0.0, "end": 1.8, "text": "Welcome back to the channel."},
        {"start": 24.2, "end": 25.0, "text": "This is a parrot."},
    ]
    assert headline_moment("Parrots Talk Back!", segs) == (24.2, 25.0)


def test_wrap_lines_balances_exactly() -> None:
    from cutpilot.media.thumbnail_design import wrap_lines

    assert wrap_lines("Zebra Stripes: Unique ID".split(), 2) == [
        ["Zebra", "Stripes:"],
        ["Unique", "ID"],
    ]
    assert wrap_lines(["Hi"], 3) == [["Hi"]]
