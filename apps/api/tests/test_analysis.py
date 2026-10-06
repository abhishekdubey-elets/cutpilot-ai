"""Silence, filler, scene detection, transcription pipeline, content + vision analysis (fake providers)."""

from __future__ import annotations

from pathlib import Path

import pytest
from httpx import AsyncClient

from cutpilot.analysis.filler import detect_fillers, filler_cut_segments
from cutpilot.media.scenes import detect_scenes, sample_times_for_scenes
from cutpilot.media.silence import detect_silence, suggest_silence_cuts
from tests.fakes import FakeLLM, FakeTranscription
from tests.media_fixtures import make_speech_like_audio, make_test_video
from tests.test_media import _upload


def test_silence_detection_on_synthetic_audio(tmp_path: Path) -> None:
    wav = make_speech_like_audio(
        tmp_path / "s.wav",
        pattern=[(2.0, True), (1.5, False), (2.0, True), (0.3, False), (1.0, True)],
    )
    silences = detect_silence(wav, threshold_db=-35, min_duration=0.8, total_duration=6.8)
    assert len(silences) == 1
    assert silences[0]["start"] == pytest.approx(2.0, abs=0.1) and silences[0][
        "end"
    ] == pytest.approx(3.5, abs=0.1)
    cuts = suggest_silence_cuts(silences)
    assert cuts[0]["duration"] == pytest.approx(1.2, abs=0.1)


def test_filler_detection_multiword() -> None:
    words = [
        {"start": i * 0.5, "end": i * 0.5 + 0.4, "text": t}
        for i, t in enumerate("So um I think you know that basically works.".split())
    ]
    hits = detect_fillers(words)
    assert [h.text for h in hits] == ["um", "you know", "basically"]
    segs = filler_cut_segments(hits)
    assert len(segs) == 3 and segs[1]["start"] < segs[1]["end"]


def test_scene_detection_and_sampling(tmp_path: Path) -> None:
    video = make_test_video(tmp_path / "v.mp4", duration=3, with_audio=False)
    scenes = detect_scenes(video, duration=3.0)
    assert scenes and scenes[0]["start"] == 0.0
    times = sample_times_for_scenes(
        [{"start": 0, "end": 10}, {"start": 10, "end": 200}], max_frames=10
    )
    assert 2 <= len(times) <= 10 and all(0 < t < 200 for t in times)


@pytest.fixture
def fake_ai(monkeypatch: pytest.MonkeyPatch) -> FakeLLM:
    from cutpilot.ai import router, transcription

    llm = FakeLLM()
    monkeypatch.setattr(router, "available_providers", lambda: ["openai"])
    monkeypatch.setattr(router, "_provider", lambda name: llm)
    monkeypatch.setattr(transcription, "get_transcription_provider", lambda: FakeTranscription())
    from cutpilot.workers.tasks import analysis as tasks

    monkeypatch.setattr(tasks, "get_transcription_provider", lambda: FakeTranscription())
    return llm


async def test_full_analysis_pipeline(
    auth_client: AsyncClient, tmp_path: Path, fake_ai: FakeLLM
) -> None:
    pid = (await auth_client.post("/api/projects", json={"name": "analysis"})).json()["id"]
    video = make_test_video(tmp_path / "talk.mp4", duration=4)
    asset = (await _upload(auth_client, pid, video))["asset"]
    assert asset["status"] == "ready"

    res = await auth_client.post(
        f"/api/projects/{pid}/analyze",
        json={"steps": ["transcription", "audio", "scenes", "content", "vision"]},
    )
    assert res.status_code == 200, res.text
    jobs = res.json()["jobs"]
    assert {j["type"] for j in jobs} == {
        "TRANSCRIPTION",
        "AUDIO_ANALYSIS",
        "SCENE_DETECTION",
        "CONTENT_ANALYSIS",
        "VISION_ANALYSIS",
    }
    for j in jobs:
        state = (await auth_client.get(f"/api/jobs/{j['id']}")).json()
        assert state["status"] == "COMPLETED", (j["type"], state["error"])

    # Transcript with words, speakers, and filler flags
    t = (await auth_client.get(f"/api/projects/{pid}/transcript")).json()
    assert t["provider"] == "fake" and t["language"] == "en"
    assert len(t["segments"]) == 3 and t["speakers"][0]["display_name"] == "Speaker 1"
    words = [w for s in t["segments"] for w in s["words"]]
    fillers = [w["text"] for w in words if w["is_filler"]]
    assert fillers == ["um", "Basically", "like"]

    # Analysis results (silence, filler, scenes, content, vision, audio_stats)
    results = (await auth_client.get(f"/api/projects/{pid}/analysis")).json()
    kinds = {r["kind"] for r in results}
    assert {"silence", "filler", "scenes", "content", "vision", "audio_stats"} <= kinds
    content = next(r for r in results if r["kind"] == "content")["data"]
    assert content["summary"]["chapters"][-1]["end"] == pytest.approx(
        4.0, abs=0.2
    )  # normalised to media duration
    assert content["aggregate"]["removable_candidates"][0]["reason"] == "filler"
    vision = next(r for r in results if r["kind"] == "vision")["data"]
    assert len(vision["frames"]) == len(vision["sampled_times"]) >= 1
    assert fake_ai.calls[-1]["images"] >= 1

    # Scenes + thumbnail
    scenes = (await auth_client.get(f"/api/projects/{pid}/scenes")).json()
    assert scenes and scenes[0]["thumbnail_url"]
    assert (await auth_client.get(scenes[0]["thumbnail_url"])).headers[
        "content-type"
    ] == "image/jpeg"

    # AI usage logged
    from sqlalchemy import select

    from cutpilot.db.models import AIRequest
    from cutpilot.db.session import get_async_session_factory

    async with get_async_session_factory()() as s:
        rows = (await s.execute(select(AIRequest))).scalars().all()
    ops = {r.operation for r in rows}
    assert {"transcription", "transcript_analysis", "transcript_summary", "vision"} <= ops

    # Transcript editing
    seg = t["segments"][0]
    res = await auth_client.patch(
        f"/api/projects/{pid}/transcript/segments/{seg['id']}",
        json={"text": "Hello there world um this is a test."},
    )
    assert res.status_code == 200 and len(res.json()["words"]) == 7
    res = await auth_client.patch(
        f"/api/projects/{pid}/transcript/speakers/{t['speakers'][0]['id']}",
        json={"display_name": "Host"},
    )
    assert res.json()["display_name"] == "Host"
    word = t["segments"][1]["words"][0]
    res = await auth_client.patch(
        f"/api/projects/{pid}/transcript/words/{word['id']}", json={"is_filler": True}
    )
    assert res.json()["is_filler"] is True

    # Re-running is served from cache (no new transcription call, job completes)
    res = await auth_client.post(f"/api/projects/{pid}/transcribe", json={})
    job = (await auth_client.get(f"/api/jobs/{res.json()['jobs'][0]['id']}")).json()
    assert job["status"] == "COMPLETED" and job["result"]["cached"] is True


async def test_structured_output_repair_loop(fake_ai: FakeLLM) -> None:
    from cutpilot.ai.providers.base import Message
    from cutpilot.ai.router import AIRouter
    from cutpilot.ai.transcript_analyzer import ProjectSummary

    fake_ai.invalid_first = True
    router = AIRouter(None)
    parsed, _ = router.complete_structured(
        ProjectSummary, operation="test", messages=[Message(role="user", content="x")]
    )
    assert parsed.topics == ["testing"]
    assert len(fake_ai.calls) == 2 and fake_ai.calls[1]["messages"] == 3  # repair turn appended


async def test_analysis_requires_footage(auth_client: AsyncClient, fake_ai: FakeLLM) -> None:
    pid = (await auth_client.post("/api/projects", json={"name": "empty"})).json()["id"]
    res = await auth_client.post(f"/api/projects/{pid}/analyze", json={"steps": ["transcription"]})
    assert res.status_code == 422


def test_router_reports_missing_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    from cutpilot.ai import router
    from cutpilot.ai.providers.base import Message
    from cutpilot.core.errors import AIConfigurationError

    monkeypatch.setattr(router, "available_providers", lambda: [])
    with pytest.raises(AIConfigurationError):
        router.AIRouter(None).complete(operation="x", messages=[Message(role="user", content="hi")])


def test_faster_whisper_subprocess_roundtrip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The provider drives a child process and parses its JSON; here the child is a stand-in
    script so the test doesn't need the faster-whisper wheel or a model download."""
    import json
    import sys

    from cutpilot.ai import transcription
    from cutpilot.core import config

    monkeypatch.setattr(config.get_settings(), "whisper_subprocess", True)
    monkeypatch.setattr(config.get_settings(), "whisper_cpu_threads", 1)
    monkeypatch.setattr(transcription, "_audio_duration", lambda _p: 4.0)
    provider = transcription.FasterWhisperTranscription.__new__(
        transcription.FasterWhisperTranscription
    )
    provider.model, provider.device, provider.compute, provider.threads = "tiny", "cpu", "int8", 1
    provider._model = None
    real_cmd = provider.command(
        tmp_path / "a.wav", tmp_path / "o.json", language="en", duration=4.0
    )
    assert real_cmd[1:3] == ["-m", "cutpilot.ai.whisper_cli"] and "--language" in real_cmd

    payload = {
        "language": "en",
        "segments": [
            {
                "start": 0.0,
                "end": 1.5,
                "text": "Hello there",
                "confidence": 0.9,
                "words": [
                    {"start": 0.0, "end": 0.5, "text": "Hello", "confidence": 0.95},
                    {"start": 0.6, "end": 1.5, "text": "there", "confidence": 0.9},
                ],
            },
            {"start": 2.0, "end": 3.9, "text": "General Kenobi", "confidence": 0.8, "words": []},
        ],
    }
    fake = tmp_path / "fake_whisper.py"
    fake.write_text(
        "import json,sys\nout=sys.argv[sys.argv.index('--out')+1]\n"
        "print('progress 0.375', flush=True)\nprint('progress 0.975', flush=True)\n"
        f"open(out,'w').write(json.dumps({json.dumps(payload)}))\n"
    )
    monkeypatch.setattr(
        provider,
        "command",
        lambda audio, out, *, language, duration: [sys.executable, str(fake), "--out", str(out)],
    )
    seen: list[float] = []
    result = provider.transcribe(tmp_path / "a.wav", language="en", on_progress=seen.append)
    assert result.provider == "faster_whisper" and result.language == "en"
    assert [s.text for s in result.segments] == ["Hello there", "General Kenobi"]
    assert result.segments[0].words[1].text == "there" and result.segments[0].confidence == 0.9
    assert seen == [0.375, 0.975]

    # a killed child (OOM) surfaces as a provider error with a hint, not a silent empty transcript
    fake.write_text("import os,signal\nos.kill(os.getpid(), signal.SIGKILL)\n")
    from cutpilot.core.errors import AIProviderError

    with pytest.raises(AIProviderError, match="out of memory"):
        provider.transcribe(tmp_path / "a.wav")


def test_whisper_cli_parses_arguments_before_importing_model() -> None:
    from cutpilot.ai import whisper_cli

    with pytest.raises(SystemExit):
        whisper_cli.main(["--model", "tiny"])  # --audio/--out are required


def test_router_retries_when_every_provider_is_unreachable(monkeypatch: pytest.MonkeyPatch) -> None:
    """A network blip (all providers unreachable) is retried; a real error is not."""
    from cutpilot.ai import router
    from cutpilot.ai.providers.base import LLMResponse, Message
    from cutpilot.core import config
    from cutpilot.core.errors import AIProviderError

    monkeypatch.setattr(config.get_settings(), "ai_network_retry_wait_seconds", 0.0)
    calls: list[str] = []

    class Flaky:
        def __init__(self, name: str, fail_times: int, network: bool = True) -> None:
            self.name, self.fail_times, self.network = name, fail_times, network

        def default_model(self, purpose):  # type: ignore[no-untyped-def]
            return "m"

        def complete(self, **kw):  # type: ignore[no-untyped-def]
            calls.append(self.name)
            if self.fail_times > 0:
                self.fail_times -= 1
                raise AIProviderError(f"{self.name} down", network=self.network)
            return LLMResponse(provider=self.name, model="m", text="ok")

    providers = {"openai": Flaky("openai", 1), "anthropic": Flaky("anthropic", 5)}
    monkeypatch.setattr(router, "available_providers", lambda: ["openai", "anthropic"])
    monkeypatch.setattr(router, "_provider", lambda name: providers[name])
    r = router.AIRouter(None, project_id=None).complete(  # type: ignore[arg-type]
        operation="t", messages=[Message(role="user", content="hi")]
    )
    assert r.text == "ok" and calls == ["openai", "anthropic", "openai"]

    calls.clear()
    providers.update(
        {
            "openai": Flaky("openai", 9, network=False),
            "anthropic": Flaky("anthropic", 9, network=False),
        }
    )
    with pytest.raises(
        AIProviderError, match="All AI providers failed — openai down · anthropic down"
    ):
        router.AIRouter(None, project_id=None).complete(
            operation="t", messages=[Message(role="user", content="hi")]
        )  # type: ignore[arg-type]
    assert calls == ["openai", "anthropic"]  # non-network failures are not retried


def test_router_skips_out_of_credit_provider_and_retries_network_blip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenAI drops a connection while Anthropic is out of credit: retry OpenAI, stop calling Anthropic."""
    from cutpilot.ai import router
    from cutpilot.ai.providers.base import LLMResponse, Message
    from cutpilot.core import config
    from cutpilot.core.errors import AIProviderError

    monkeypatch.setattr(config.get_settings(), "ai_network_retry_wait_seconds", 0.0)
    monkeypatch.setattr(router, "_ACCOUNT_DISABLED", {})
    calls: list[str] = []
    state = {"openai_fail": 1}

    class P:
        def __init__(self, name: str) -> None:
            self.name = name

        def default_model(self, purpose):  # type: ignore[no-untyped-def]
            return "m"

        def complete(self, **kw):  # type: ignore[no-untyped-def]
            calls.append(self.name)
            if self.name == "anthropic":
                raise AIProviderError(
                    "Anthropic request failed (400): Your credit balance is too low"
                )
            if state["openai_fail"]:
                state["openai_fail"] -= 1
                raise AIProviderError("OpenAI request failed: Connection error.", network=True)
            return LLMResponse(provider="openai", model="m", text="ok")

    monkeypatch.setattr(router, "available_providers", lambda: ["openai", "anthropic"])
    monkeypatch.setattr(router, "_provider", lambda name: P(name))
    msg = [Message(role="user", content="hi")]
    assert router.AIRouter(None, project_id=None).complete(operation="t", messages=msg).text == "ok"  # type: ignore[arg-type]
    assert calls == ["openai", "anthropic", "openai"]
    calls.clear()
    state["openai_fail"] = 1
    assert router.AIRouter(None, project_id=None).complete(operation="t", messages=msg).text == "ok"  # type: ignore[arg-type]
    assert calls == ["openai", "openai"]  # anthropic is skipped while it has no credit
