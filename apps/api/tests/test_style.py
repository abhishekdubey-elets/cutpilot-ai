"""Edit Like This: style measurement accuracy, profile building, style application, API flow."""

from __future__ import annotations

import itertools
import math
import subprocess
from pathlib import Path

import numpy as np
import pytest
from httpx import AsyncClient

from tests.fakes import FakeLLM, FakeTranscription
from tests.style_fixtures import TRUTH, make_style_reference

# ── pure measurement helpers ─────────────────────────────────────────────────


def test_classify_boundaries_separates_cuts_jump_cuts_and_dips() -> None:
    from cutpilot.analysis.style import classify_boundaries

    fps = 8.0
    n = 80
    times = [i / fps for i in range(n)]
    hist = [0.0] + [0.02] * (n - 1)
    pix = [0.0] + [0.01] * (n - 1)
    luma = [0.5] * n
    hist[16] = 0.7  # hard cut at ~2 s
    pix[40] = 0.12  # jump cut at ~5 s: big pixel change, same colours
    for i in range(56, 59):  # dip to black around 7 s
        luma[i] = 0.02
    out = classify_boundaries(times, hist, pix, luma, fps=fps)
    kinds = [(round(b["t"]), b["type"]) for b in out]
    assert kinds == [(2, "cut"), (5, "jump_cut"), (7, "fade_black")]


def test_zoom_events_and_shot_lengths() -> None:
    from cutpilot.analysis.style import shot_lengths, zoom_events

    times = [i / 8 for i in range(40)]
    scales: list[float | None] = [None] + [0.0] * 39
    for i in range(10, 26):  # 2 s of +1 %/sample zoom-in
        scales[i] = 0.01
    ev = zoom_events(times, scales, boundaries=set())
    assert len(ev) == 1 and ev[0]["direction"] == "in"
    assert abs(ev[0]["scale"] - math.exp(0.16)) < 0.01
    assert shot_lengths([2.0, 5.5], 8.0) == [2.0, 3.5, 2.5]


# ── analyser accuracy on a synthetic reference with known edits ──────────────


@pytest.fixture(scope="module")
def reference(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return make_style_reference(tmp_path_factory.mktemp("style") / "ref.mp4")


def test_visual_analysis_matches_ground_truth(reference: Path) -> None:
    from cutpilot.analysis.style import analyze_visual

    r = analyze_visual(reference, TRUTH["duration"])
    by_type: dict[str, list[float]] = {}
    for b in r["boundaries"]:
        by_type.setdefault(b["type"], []).append(b["t"])
    for t in TRUTH["cuts"]:
        assert any(abs(t - x) <= 0.2 for x in by_type.get("cut", [])), (t, by_type)
    assert any(abs(TRUTH["jump_cuts"][0] - x) <= 0.2 for x in by_type.get("jump_cut", [])), by_type
    assert any(abs(TRUTH["fade_black"] - x) <= 0.4 for x in by_type.get("fade_black", [])), by_type
    assert "dissolve" not in by_type
    assert len(r["punch_ins"]) == 1 and abs(r["punch_ins"][0]["scale"] - 1.25) < 0.04
    zoom = [z for z in r["zooms"] if z["start"] >= 5.5]
    assert len(zoom) == 1 and abs(zoom[0]["scale"] - 1.2) < 0.06 and zoom[0]["direction"] == "in"
    cap = r["caption"]
    assert cap["band"] == "bottom" and cap["presence"] >= 0.5
    assert 1.0 <= cap["change_rate"] <= 2.2  # 22 words over 14 s ≈ 1.57 changes/s


def test_caption_detection_rejects_uncaptioned_video(tmp_path: Path) -> None:
    from cutpilot.analysis.style import analyze_visual

    r = analyze_visual(
        make_style_reference(tmp_path / "plain.mp4", captions=False), TRUTH["duration"]
    )
    assert r["caption"]["presence"] < 0.3


def _write_wav(path: Path, x: np.ndarray, sr: int = 16000) -> Path:
    import wave

    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes((np.clip(x, -1, 1) * 32767).astype(np.int16).tobytes())
    return path


def test_audio_measures_pauses_and_music_bed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cutpilot.analysis import style

    sr = 16000
    t = np.arange(int(10 * sr)) / sr
    # "Speech" = noisy vowel-like bursts; known phrase boundaries (VAD stubbed to the truth).
    phrases = [(0.2, 2.0), (2.6, 4.5), (5.7, 7.5), (7.8, 9.6)]
    voice = np.zeros_like(t)
    rng = np.random.default_rng(1)
    for a, b in phrases:
        m = (t >= a) & (t < b)
        voice[m] = 0.25 * np.sin(2 * np.pi * 180 * t[m]) * (0.6 + 0.4 * rng.random(m.sum()))
    monkeypatch.setattr(style, "speech_segments", lambda audio, sr: phrases)
    voice_db = 20 * np.log10(np.sqrt((voice[voice != 0] ** 2).mean()))
    chord = sum(np.sin(2 * np.pi * f * t) for f in (220.0, 277.2, 329.6))
    music = chord / np.sqrt((chord**2).mean()) * 10 ** ((voice_db - 18) / 20)

    clean = style.analyze_audio(_write_wav(tmp_path / "v.wav", voice))
    assert clean["music"]["presence"] is False
    assert clean["pauses"]["count"] == 3 and abs(clean["pauses"]["max"] - 1.2) < 0.05
    bed = style.analyze_audio(_write_wav(tmp_path / "vm.wav", voice + music))["music"]
    assert bed["presence"] is True and abs(bed["relative_to_voice_db"] + 18) < 2.5
    noise = rng.normal(0, 1, len(t)) * 10 ** ((voice_db - 18) / 20)
    assert (
        style.analyze_audio(_write_wav(tmp_path / "vn.wav", voice + noise))["music"]["presence"]
        is False
    )


def test_build_profile_from_measurements(reference: Path) -> None:
    from cutpilot.ai.style import build_profile, caption_from_measurement, pacing_for
    from cutpilot.analysis.style import analyze_visual

    p = build_profile(
        analyze_visual(reference, TRUTH["duration"]),
        {
            "speech_ratio": 0.7,
            "pauses": {"p75": 0.4},
            "music": {
                "presence": True,
                "bed_db": -40.0,
                "relative_to_voice_db": -20.0,
                "intensity": "low",
            },
        },
        {"integrated_lufs": -14.0},
    )
    assert p.pacing in ("fast", "very_fast") and 1.8 <= p.average_shot_duration <= 3.0
    assert (
        p.jump_cut_frequency > 0 and p.punch_in_ratio == 1.0 and abs(p.punch_in_scale - 1.25) < 0.04
    )
    assert (
        p.caption_style == "dynamic"
        and p.caption.position == "bottom"
        and p.caption.words_per_cue <= 3
    )
    assert p.music_presence and p.music_to_voice_db == -20.0 and p.pause_target == 0.4
    assert p.summary and "dB" in p.summary
    assert pacing_for(12.0, 4) == "slow" and pacing_for(1.5, 40) == "very_fast"
    assert caption_from_measurement({"presence": 0.1}).style == "none"
    assert (
        caption_from_measurement({"presence": 0.8, "change_rate": 0.2, "band": "bottom"}).preset
        == "clean"
    )


# ── API: reference upload → profile → apply → proposal ───────────────────────


def _install(monkeypatch: pytest.MonkeyPatch) -> FakeLLM:
    from cutpilot.ai import router, transcription
    from cutpilot.workers.tasks import analysis as tasks

    llm = FakeLLM()
    llm.responses["StyleNarrative"] = {
        "name": "Punchy Explainer",
        "summary": "Fast jump cuts with punch-ins, bold word-by-word captions and a quiet music bed.",
        "caption": {
            "present": True,
            "uppercase": True,
            "text_color": "#FFFFFF",
            "highlight_color": "#FFD400",
            "background_box": False,
            "animation": "word",
            "weight": "heavy",
        },
        "editing_notes": ["Cut every pause", "Punch in on every other jump cut"],
    }
    monkeypatch.setattr(router, "available_providers", lambda: ["openai"])
    monkeypatch.setattr(router, "_provider", lambda name: llm)
    monkeypatch.setattr(transcription, "get_transcription_provider", lambda: FakeTranscription())
    monkeypatch.setattr(tasks, "get_transcription_provider", lambda: FakeTranscription())
    return llm


def _talking_video(path: Path, duration: float = 14.0) -> Path:
    """Footage with a pause every 4 s (1.2 s of silence) so pacing has something to tighten."""
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-nostdin",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"testsrc2=size=320x180:rate=25:duration={duration}",
            "-f",
            "lavfi",
            "-i",
            f"aevalsrc='0.4*sin(2*PI*220*t)*lt(mod(t,4),2.8)':s=44100:d={duration}",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
            str(path),
        ],
        check=True,
    )
    return path


async def _upload_kind(client: AsyncClient, pid: str, path: Path, kind: str) -> dict:
    data = path.read_bytes()
    init = (
        await client.post(
            f"/api/projects/{pid}/uploads",
            json={
                "filename": path.name,
                "mime_type": "video/mp4",
                "size_bytes": len(data),
                "kind": kind,
            },
        )
    ).json()
    uid, size = init["upload_id"], init["chunk_size"]
    for i in range(init["total_chunks"]):
        await client.put(
            f"/api/projects/{pid}/uploads/{uid}/chunks/{i}",
            content=data[i * size : (i + 1) * size],
            headers={"content-type": "application/octet-stream"},
        )
    done = await client.post(f"/api/projects/{pid}/uploads/{uid}/complete")
    assert done.status_code == 200, done.text
    return done.json()


async def test_edit_like_this_end_to_end(
    auth_client: AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reference: Path
) -> None:
    llm = _install(monkeypatch)
    pid = (await auth_client.post("/api/projects", json={"name": "style"})).json()["id"]
    footage = (
        await _upload_kind(auth_client, pid, _talking_video(tmp_path / "talk.mp4"), "original")
    )["asset"]
    res = await auth_client.post(
        f"/api/projects/{pid}/analyze", json={"steps": ["transcription", "audio"]}
    )
    assert res.status_code == 200, res.text

    ref = (await _upload_kind(auth_client, pid, reference, "reference"))["asset"]
    assert ref["kind"] == "reference"
    # References never land on the timeline or in the media bin.
    timeline = (await auth_client.get(f"/api/projects/{pid}/timeline")).json()
    assert ref["id"] not in {
        c["asset_id"] for t in timeline["document"]["tracks"] for c in t["clips"]
    }
    assert ref["id"] not in {
        a["id"] for a in (await auth_client.get(f"/api/projects/{pid}/assets")).json()
    }

    created = await auth_client.post(
        f"/api/projects/{pid}/style-profiles", json={"asset_id": ref["id"]}
    )
    assert created.status_code == 202, created.text
    sid = created.json()["id"]
    detail = (await auth_client.get(f"/api/style-profiles/{sid}")).json()
    assert detail["status"] == "ready", detail.get("error")
    prof = detail["profile"]
    assert (
        detail["name"] == "Punchy Explainer"
    )  # named by the narrative (filename stem was the default)
    assert prof["caption"]["highlight_color"] == "#FFD400" and prof["notes"]
    assert prof["punch_in_ratio"] == 1.0 and prof["caption_style"] == "dynamic"
    assert "visual" in detail["metrics"] and detail["thumbnail_url"].endswith("/thumbnail")
    assert any(c["schema"] == "StyleNarrative" and c["images"] > 0 for c in llm.calls)
    assert [p["id"] for p in (await auth_client.get("/api/style-profiles")).json()] == [sid]

    applied = await auth_client.post(
        f"/api/projects/{pid}/style-profiles/{sid}/apply", json={"music": False, "color": True}
    )
    assert applied.status_code == 200, applied.text
    msg = (
        await auth_client.get(
            f"/api/projects/{pid}/chat/messages/{applied.json()['assistant_message']['id']}"
        )
    ).json()
    proposal = msg["proposal"]
    assert proposal["status"] == "proposed", proposal
    types = [op["type"] for op in proposal["operations"]]
    # Pause removal alone brings shots near the reference length here, so no extra splits needed.
    assert "silence_removal" in types and "caption" in types
    # Structural ops must apply on the real base (only caption cues swallowed by a cut may drop).
    assert all(r["operation"]["type"] == "caption" for r in proposal["rejected"]), proposal[
        "rejected"
    ]
    holds = [
        op
        for op in proposal["operations"]
        if op["type"] == "zoom" and op["params"].get("ease") == "hold"
    ]
    assert holds and all(1.06 <= op["scale"] <= 1.35 for op in holds)
    report = proposal["style_report"]
    assert report["after"]["average_shot_duration"] < report["before"]["average_shot_duration"]
    assert abs(
        report["after"]["average_shot_duration"] - report["reference"]["average_shot_duration"]
    ) < abs(
        report["before"]["average_shot_duration"] - report["reference"]["average_shot_duration"]
    )
    assert report["after"]["captions"] is True and proposal["style"]["id"] == sid

    state = (await auth_client.post(f"/api/projects/{pid}/chat/messages/{msg['id']}/apply")).json()[
        "state"
    ]
    v1 = [c for t in state["document"]["tracks"] if t["id"] == "V1" for c in t["clips"]]
    assert len(v1) >= 4 and any(
        fx["params"].get("ease") == "hold" for c in v1 for fx in c["effects"]
    )
    assert any(c["kind"] == "caption" for t in state["document"]["tracks"] for c in t["clips"])

    # The applied document renders: held punch-ins compile to a constant crop window.
    from cutpilot.render.compiler import SourceMedia, compile_timeline
    from cutpilot.render.presets import resolve_preset
    from cutpilot.timeline.model import TimelineDocument

    doc = TimelineDocument.model_validate(state["document"])
    plan = compile_timeline(
        doc,
        {footage["id"]: SourceMedia(footage["id"], tmp_path / "talk.mp4", 14.0, 320, 180)},
        resolve_preset("preview"),
        tmp_path / "out.mp4",
        tmp_path / "work",
    )
    graph = plan.filter_script.read_text()
    assert "between(t," in graph and "concat=n=" in graph

    # Edit + validate + delete
    patched = await auth_client.patch(
        f"/api/style-profiles/{sid}", json={"name": "Mine", "profile": {"pacing": "slow"}}
    )
    assert patched.status_code == 200 and patched.json()["profile"]["pacing"] == "slow"
    bad = await auth_client.patch(
        f"/api/style-profiles/{sid}", json={"profile": {"pacing": "warp"}}
    )
    assert bad.status_code == 422
    assert (await auth_client.delete(f"/api/style-profiles/{sid}")).status_code == 200
    assert (await auth_client.get(f"/api/style-profiles/{sid}")).status_code == 404


async def test_style_profile_requires_owner_and_video(
    auth_client: AsyncClient, client: AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(monkeypatch)
    pid = (await auth_client.post("/api/projects", json={"name": "p"})).json()["id"]
    missing = await auth_client.post(
        f"/api/projects/{pid}/style-profiles",
        json={"asset_id": "00000000-0000-0000-0000-000000000000"},
    )
    assert missing.status_code == 404
    other = await client.post(
        "/api/auth/register",
        json={"email": "bob@example.com", "password": "password123", "display_name": "Bob"},
    )
    headers = {"authorization": f"Bearer {other.json()['access_token']}"}
    assert (await client.get("/api/style-profiles", headers=headers)).json() == []


def test_split_points_snap_to_word_gaps() -> None:
    from cutpilot.ai.style_apply import _split_points
    from cutpilot.timeline.model import Clip

    clip = Clip(kind="video", timeline_start=10.0, duration=12.0, source_in=0, source_out=12)
    gaps = [12.9, 14.1, 16.2, 17.8, 19.4]
    pts = _split_points(clip, 3.0, gaps)
    assert pts == [12.9, 16.2, 17.8, 19.4] or all(p in gaps for p in pts)
    assert len(pts) >= 3 and all(b - a >= 1.6 for a, b in itertools.pairwise(pts))
    assert _split_points(clip, 10.0, gaps) == []  # already shorter than 1.6x the target
    assert len(_split_points(clip, 3.0, [])) == 3  # no transcript: even spacing


def test_style_plan_splits_long_takes_and_survives_reapplication() -> None:
    """Splits/transitions are positional, so re-applying the plan to the base document (what
    Preview/Apply do) reproduces it exactly even though clip ids are regenerated."""
    from types import SimpleNamespace

    from cutpilot.ai.style import StyleProfileData
    from cutpilot.ai.style_apply import StyleApplyOptions, StyleInputs, build_style_plan
    from cutpilot.timeline.engine import add_source_clip, apply_operations
    from cutpilot.timeline.model import TimelineDocument

    doc = TimelineDocument.empty(timeline_id="t")
    add_source_clip(doc, asset_id="a1", name="talk", duration=40.0, has_video=True, has_audio=True)
    words = [{"start": i * 0.5, "end": i * 0.5 + 0.35, "text": f"w{i}"} for i in range(78)]
    ctx = SimpleNamespace(
        project=SimpleNamespace(id="p"),
        asset=SimpleNamespace(id="a1"),
        document=doc,
        silence=None,
        filler=None,
        content=None,
        scenes=[],
        transcript_segments=[],
        audio_stats=None,
    )
    profile = StyleProfileData(
        duration=60,
        average_shot_duration=3.0,
        jump_cut_frequency=0.2,
        punch_in_ratio=1.0,
        punch_in_scale=1.2,
        pacing="fast",
    )
    opts = StyleApplyOptions(
        pacing=False, captions=False, music=False, color=False, broll=False, intro_outro=False
    )
    plan = build_style_plan(None, ctx, profile, opts, StyleInputs(words=words), style_name="T")  # type: ignore[arg-type]
    splits = [op for op in plan.operations if op.type == "split"]
    assert len(splits) >= 10 and all(op.params.get("primary_only") for op in splits)
    assert not plan.rejected
    again = apply_operations(doc, plan.operations)
    assert not again.rejected
    v1 = again.document.primary_video_track().sorted_clips()
    a1 = again.document.primary_audio_track().sorted_clips()
    assert len(v1) == len(splits) + 1 == len(a1)  # linked audio is cut with the picture
    assert 2.0 <= plan.report["after"]["average_shot_duration"] <= 4.0
    punched = [c for c in v1 if any(fx.params.get("ease") == "hold" for fx in c.effects)]
    assert 1 <= len(punched) <= len(v1) // 2


def test_style_options_parsing() -> None:
    from cutpilot.ai.style_apply import StyleApplyOptions

    o = StyleApplyOptions.from_dict({"music": False, "intensity": 3})
    assert o.music is False and o.captions is True and o.intensity == 1.0
    assert StyleApplyOptions.from_dict({"intensity": 0.1}).intensity == 0.25


def test_hard_cut_reference_still_tightens_long_takes() -> None:
    from types import SimpleNamespace

    from cutpilot.ai.style import StyleProfileData
    from cutpilot.ai.style_apply import StyleApplyOptions, StyleInputs, build_style_plan
    from cutpilot.timeline.engine import add_source_clip
    from cutpilot.timeline.model import TimelineDocument

    doc = TimelineDocument.empty(timeline_id="t")
    add_source_clip(doc, asset_id="a1", name="talk", duration=30.0, has_video=True, has_audio=True)
    words = [{"start": i * 0.5, "end": i * 0.5 + 0.35, "text": f"w{i}"} for i in range(58)]
    ctx = SimpleNamespace(
        project=SimpleNamespace(id="p"),
        asset=SimpleNamespace(id="a1"),
        document=doc,
        silence=None,
        filler=None,
        content=None,
        scenes=[],
        transcript_segments=[],
        audio_stats=None,
    )
    reel = StyleProfileData(
        duration=13, average_shot_duration=1.4, jump_cut_frequency=0.0, pacing="very_fast"
    )
    opts = StyleApplyOptions(
        pacing=False, captions=False, music=False, color=False, broll=False, intro_outro=False
    )
    plan = build_style_plan(None, ctx, reel, opts, StyleInputs(words=words), style_name="Reel")  # type: ignore[arg-type]
    assert (
        plan.report["after"]["average_shot_duration"]
        < 3.0
        < plan.report["before"]["average_shot_duration"]
    )
    assert any(op.type == "zoom" and op.params.get("ease") == "hold" for op in plan.operations)


def test_zoom_split_by_a_cut_continues_without_restarting() -> None:
    from cutpilot.timeline.engine import split_clip
    from cutpilot.timeline.model import Clip, Effect

    clip = Clip(kind="video", asset_id="a", timeline_start=0, duration=6, source_in=0, source_out=6)
    clip.effects.append(Effect(type="zoom", start=1.0, duration=4.0, params={"scale": 1.2}))
    left, right = split_clip(clip, 3.0)  # type: ignore[misc]
    (lz,), (rz,) = left.effects, right.effects
    assert lz.params.get("cut_at_end") and rz.params.get("continues") and rz.start == 0.0
