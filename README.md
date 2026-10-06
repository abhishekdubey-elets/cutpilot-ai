---
title: CutPilot AI API
emoji: 🎬
colorFrom: purple
colorTo: indigo
sdk: docker
app_port: 7860
pinned: false
---

<!-- The YAML block above is Hugging Face Spaces metadata: pushing this repository to a Docker Space
builds the root `Dockerfile` (Redis + API + workers in one container). See docs/DEPLOYMENT.md. -->

<div align="center">

# CutPilot AI

**The repetitive half of video editing, done for you.**

Upload raw footage, describe the edit in plain language, review every proposed change on a real
multi-track timeline, adjust anything by hand, and export a finished video.

![Next.js 15](https://img.shields.io/badge/Next.js-15-000000?logo=nextdotjs)
![TypeScript](https://img.shields.io/badge/TypeScript-strict-3178C6?logo=typescript&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-Python%203.12-009688?logo=fastapi&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16-4169E1?logo=postgresql&logoColor=white)
![FFmpeg](https://img.shields.io/badge/FFmpeg-render%20engine-007808?logo=ffmpeg&logoColor=white)
![OpenAI | Anthropic](https://img.shields.io/badge/AI-OpenAI%20%7C%20Anthropic-412991)

<img src="docs/screenshots/editor-ai-proposal.jpg" alt="CutPilot editor: an AI edit proposal being previewed on the timeline" width="100%">

<sub>A one-sentence request became a reviewable proposal — 6 pauses and 5 filler words cut, 22 captions,
4 emphasis zooms, 49.1 s → 36.4 s. Hatched regions on the timeline are the proposed cuts.</sub>

</div>

---

## Contents

- [Why CutPilot](#why-cutpilot)
- [Features](#features)
  - [Edit by talking](#edit-by-talking)
  - [A real, non-destructive timeline](#a-real-non-destructive-timeline)
  - [Transcript-based editing and analysis](#transcript-based-editing-and-analysis)
  - [Edit Like This — learn a style from any video](#edit-like-this--learn-a-style-from-any-video)
  - [Thumbnail studio with background removal](#thumbnail-studio-with-background-removal)
  - [Shorts & Reels from long-form](#shorts--reels-from-long-form)
  - [Export anywhere](#export-anywhere)
- [How it works](#how-it-works)
- [Quick start](#quick-start)
- [Configuration](#configuration)
- [Development](#development)
- [Repository layout](#repository-layout)
- [Documentation](#documentation)
- [Known limitations](#known-limitations)

## Why CutPilot

Most of editing a talking-head, tutorial or documentary video is mechanical: finding the pauses,
cutting the "ums", adding captions, punching in on key lines, making a thumbnail, cutting vertical
clips. CutPilot automates that half — and keeps you in control of every decision.

- **The AI proposes, you approve.** Every AI edit arrives as a list of structured operations you can
  preview on the timeline, apply, or reject. Nothing changes until you say so.
- **The model never touches pixels.** The LLM produces validated JSON edit operations; FFmpeg,
  OpenCV, PySceneDetect and OpenTimelineIO do the deterministic work. Results are exact and repeatable.
- **Non-destructive by design.** Originals are immutable. Every edit — yours or the AI's — creates a
  new timeline version with undo, redo, restore and compare.
- **Works with your stack.** OpenAI and Anthropic behind one router with automatic fallback, local
  Whisper for offline transcription, local disk or any S3-compatible storage, Docker or bare metal.

## Features

### Edit by talking

Describe the edit the way you'd brief an editor — *"Make this a tight, fast-paced YouTube short.
Remove the long pauses and filler words, add bold captions and a subtle zoom on each animal fact."*

The editing planner reads the transcript, the audio and scene analysis and the current timeline, then
proposes concrete operations. Macro operations such as "remove all pauses" or "caption everything" are
expanded from measured analysis — word timestamps, silence detection — not guessed by the model, so
cuts land exactly between words.

- **Preview** shows the result read-only, with the removed ranges hatched on the timeline.
- **Apply** commits it as a new version; **Reject** discards it.
- The proposal reports what it will do and the *measured* change in duration.
- Follow-ups work in the same chat: *"keep the intro"*, *"only remove pauses longer than a second"*,
  *"make the captions karaoke-style"*.

### A real, non-destructive timeline

<img src="docs/screenshots/editor-timeline.jpg" alt="Multi-track timeline after applying the AI edit, with word-timed captions on the caption track" width="100%">

A multi-track editor with video, audio, overlay and caption tracks: trim handles, split (`S`), ripple
delete (`⌫`), drag to move, snapping, undo/redo (`⌘Z` / `⇧⌘Z`), markers and waveforms. Captions are
word-timed, so they follow the picture through every cut. A clip inspector exposes speed, gain, effects
and transitions; the browser preview plays the edit back instantly using lightweight proxies.

### Transcript-based editing and analysis

<img src="docs/screenshots/transcript.jpg" alt="Transcript panel with speakers, timestamps and highlighted filler words" width="100%">

One **Analyze** click runs transcription (OpenAI `whisper-1` or local faster-whisper / WhisperX),
silence and loudness measurement, filler-word detection, scene detection, and content analysis
(summary, chapters, key statements, hooks, weak sections, B-roll opportunities), with optional
frame-level vision analysis. Click a word to seek, select a range to cut it, and see filler words
highlighted in place.

### Edit Like This — learn a style from any video

Upload a video whose editing you like — a creator you admire, a past video of yours, an ad — and
CutPilot measures its style and saves it as a reusable profile:

<img src="docs/screenshots/edit-like-this.jpg" alt="Edit Like This: a learned style profile with pacing, shot length, captions, music and look" width="100%">

| Measured | How |
|---|---|
| Shot length, cuts per minute, pacing | colour-histogram and frame-difference shot boundaries |
| Jump cuts and punch-ins | feature matching across cuts (scale change between frames) |
| Zoom moves | median zoom rate over overlapping frame pairs |
| Captions | burned-in text detection: position, words per cue, word-by-word animation |
| B-roll share | face presence per shot |
| Music level | voice activity detection; bed level and tonality relative to the voice |
| Look | saturation, brightness, contrast, warmth |
| Intro / outro | cold open, title card, fades, end card |

Every number is measured from the video itself; the AI only names the style and describes the caption
typography. **Edit my footage like this** then restyles your project — tightening pauses, cutting long
takes to the reference's shot length with alternating punch-ins, matching captions, colour and the music
level — as a normal proposal with a side-by-side match report:

<p align="center">
  <img src="docs/screenshots/style-match.jpg" alt="Style match report comparing your video, the result and the reference" width="100%">
</p>

Each part (pacing, jump cuts, zooms, captions, B-roll, music, colour, transitions, intro/outro) can be
switched off, and an intensity slider lets you take a hint of the style instead of all of it.

### Thumbnail studio with background removal

<img src="docs/screenshots/thumbnails-gallery.jpg" alt="Four generated thumbnails: Bold, Split, Boxed and Minimal layouts" width="100%">

CutPilot scores every candidate frame (sharpness, exposure, face size, framing, room for text), writes
short click-worthy headlines from what the video actually says, pairs each headline with the moment
it's about, and designs several looks:

- **Four layouts** — Bold (outlined caps over a darkened side), Split (angled colour panel), Boxed
  (tilted labels), Minimal (clean title bar) — in YouTube 16:9, Shorts/Reels 9:16 or square.
- **Background removal** (ISNet segmentation, runs on CPU): the subject pops out over a blurred,
  dimmed, colour or gradient backdrop, with a white or accent outline, glow and drop shadow — or
  with the headline tucked *behind* the subject.
- **Live editing** — headline, highlighted word, layout, text position, accent colour, punch-in,
  subject size and source frame all re-render in about a second.
- Download as JPG, download the cut-out subject as a transparent PNG, or set it as the project
  thumbnail.

<img src="docs/screenshots/thumbnail-studio.jpg" alt="Thumbnail studio editor with cut-out controls" width="100%">

### Shorts & Reels from long-form

<p align="center">
  <img src="docs/screenshots/shorts.jpg" alt="Create Shorts & Reels dialog" width="100%">
</p>

Highlight detection scores every section on explicit factors — informative, surprising, funny,
emotional, hook strength, clarity, self-contained — then builds one vertical clip per highlight: hook
first, jump cuts, captions, smart zooms and face-tracked 9:16 reframing, rendered straight to the
YouTube Shorts, Instagram Reels or TikTok preset.

### Export anywhere

<img src="docs/screenshots/export.jpg" alt="Export panel with presets, caption files and professional NLE formats" width="100%">

- **Video presets:** YouTube 1080p and 4K, YouTube Shorts, Instagram Reels, TikTok, Podcast
  (audio-first 720p), fast preview, or custom (resolution, frame rate, bitrate, codec).
- **Captions:** SRT, WebVTT and styled ASS — or burned in.
- **Hand off to a pro NLE:** OpenTimelineIO, EDL (CMX 3600) and FCPXML, so an editor can finish in
  Premiere, Resolve or Final Cut.

### Projects

<img src="docs/screenshots/dashboard.jpg" alt="Projects dashboard with designed thumbnails" width="100%">

## How it works

```mermaid
flowchart LR
    A[Upload<br/>chunked · resumable] --> B[Media pipeline<br/>proxy · audio · waveform]
    B --> C[Analysis<br/>transcript · silence · fillers<br/>scenes · content · vision]
    C --> D[AI planner / chat<br/>tool calling]
    D --> E[Validated edit operations<br/>JSON EDL]
    E --> F[Timeline engine<br/>deterministic · versioned]
    F --> G[Preview in browser]
    F --> H[FFmpeg compiler<br/>render · captions · reframe]
    H --> I[MP4 · SRT · OTIO · EDL · FCPXML]
```

- **Async everywhere.** Heavy work runs in Celery workers on separate `media`, `ai` and `render`
  queues, with live progress streamed to the browser over Server-Sent Events.
- **Provider router.** Every AI call goes through one router: structured output with schema validation
  and a repair loop, automatic fallback between providers, retries through network blips, skipping a
  provider that is out of credit, and per-project cost tracking.
- **One source of truth.** The timeline is a JSON document of tracks and clips referencing immutable
  assets by source range. The same engine powers previews, applies, undo and the renderer.

| Layer | Stack |
|---|---|
| Web | Next.js 15 (App Router), TypeScript strict, Tailwind v4, Radix/shadcn-style UI, Zustand, TanStack Query |
| API | FastAPI, Pydantic v2, SQLAlchemy 2 (async), Alembic, PostgreSQL |
| Workers | Celery + Redis |
| Media | FFmpeg / FFprobe, PySceneDetect, OpenCV (YuNet faces), OpenTimelineIO, ISNet via onnxruntime |
| AI | OpenAI + Anthropic (router with fallback), optional WhisperX / faster-whisper / pyannote |
| Storage | Local filesystem or any S3-compatible store (AWS S3, Cloudflare R2, MinIO) |

## Quick start

Requirements: Docker Desktop (or Docker Engine + Compose) and an OpenAI **or** Anthropic API key.

```bash
cp .env.example .env          # add OPENAI_API_KEY and/or ANTHROPIC_API_KEY
docker compose up --build
```

| Service | URL |
|---|---|
| Web app | http://localhost:3000 |
| API docs (OpenAPI) | http://localhost:8000/api/docs |

Then: sign up → create a project → drop a video into the Media panel → **Analyze** → ask the AI for
an edit → **Preview** → **Apply** → **Export**.

## Configuration

All settings live in `.env` (see [`.env.example`](.env.example) for the full list). The ones you are
most likely to change:

| Variable | Purpose |
|---|---|
| `OPENAI_API_KEY`, `ANTHROPIC_API_KEY` | Either one is enough; with both, the router falls back automatically |
| `AI_PROVIDER`, `AI_FALLBACK_PROVIDER` | Preferred provider and fallback (`openai` / `anthropic` / empty) |
| `TRANSCRIPTION_PROVIDER` | `openai` (whisper-1), `faster_whisper` or `whisperx` (local, CPU/GPU) |
| `WHISPER_MODEL_SIZE` | Local Whisper model: `base`, `small`, `medium`… |
| `STORAGE_PROVIDER` | `local` or `s3` (plus the S3/R2/MinIO credentials) |
| `MAX_UPLOAD_SIZE`, `PROXY_HEIGHT` | Upload limit and preview proxy resolution |
| `WORKER_CONCURRENCY`, `FFMPEG_THREADS` | Throughput vs. memory on smaller machines |
| `NEXT_PUBLIC_APP_NAME` | Product name shown in the web app |

The product name on the API side lives in `apps/api/cutpilot/core/constants.py` (`PRODUCT_NAME`).

## Development

```bash
# Backend (local venv)
cd apps/api && uv venv --python 3.12 .venv && uv pip install --python .venv/bin/python -e ".[dev]"
.venv/bin/python -m pytest -q
.venv/bin/ruff check cutpilot tests

# Frontend
cd apps/web && npm install && npm run dev
npm run typecheck && npm run lint && npm test
```

```bash
make api-test        # pytest: timeline engine, uploads, analysis, planner/chat, rendering, creator features
make web-test        # vitest: client timeline engine
make api-lint web-lint web-typecheck
```

<details>
<summary><strong>Running the stack natively (without Docker)</strong></summary>

```bash
# 1. Postgres + Redis running locally, then in apps/api:
cp ../../.env.example .env   # set DATABASE_URL / REDIS_URL / LOCAL_STORAGE_ROOT / WORK_DIR to local paths
.venv/bin/alembic upgrade head
.venv/bin/uvicorn cutpilot.main:app --port 8000 --reload
# Optional: local transcription without cloud keys (CPU):
#   uv pip install --python .venv/bin/python -e ".[local-transcription]"
#   then set LOCAL_TRANSCRIPTION_ENABLED=true TRANSCRIPTION_PROVIDER=faster_whisper

# 2. Worker — on macOS use the threads pool (Celery's prefork pool crashes on macOS + Python 3.12):
.venv/bin/celery -A cutpilot.workers.celery_app:celery_app worker -Q media,ai,render -P threads --concurrency=4

# 3. Web:
cd ../web && INTERNAL_API_URL=http://localhost:8000 npm run dev
```

</details>

## Repository layout

```
apps/
  api/                 FastAPI app + Celery workers (Python package `cutpilot`)
    cutpilot/
      ai/              provider router, planner, chat tools, style profiles, thumbnail headlines, prompts/
      analysis/        filler words, audio sync, editing-style measurement
      api/             routes, dependencies, middleware
      db/              SQLAlchemy models and sessions
      media/           ffmpeg/ffprobe, proxies, scenes, silence, reframe, segmentation, thumbnail design
      render/          timeline → FFmpeg compiler, captions (ASS), presets
      services/        business logic
      timeline/        document model, operation schema, deterministic engine, OTIO/EDL/FCPXML export
      workers/         Celery app and tasks
    alembic/           database migrations
    tests/
  web/                 Next.js app (editor, timeline, dialogs, state)
infrastructure/        Dockerfiles and deployment manifests
docs/                  architecture, AI pipeline, timeline, rendering, deployment, API, screenshots
```

## Documentation

- [Architecture](docs/ARCHITECTURE.md) — services, data flow, storage, security, database
- [AI pipeline](docs/AI_PIPELINE.md) — providers, analysis, planner, chat tools, Edit Like This, thumbnails, cost control
- [Timeline](docs/TIMELINE.md) — document model, operations, engine, versioning, editor
- [Rendering](docs/RENDERING.md) — FFmpeg compiler, captions, presets, exports
- [Deployment](docs/DEPLOYMENT.md) — local, production topology, environment, operations
- [API reference](docs/API.md) — endpoints (interactive OpenAPI at `/api/docs`)

## Known limitations

- Analysis, the AI editor, highlights and thumbnail headlines need an OpenAI **or** Anthropic key.
  Transcription uses OpenAI `whisper-1` when `OPENAI_API_KEY` is set, otherwise faster-whisper on CPU
  (bundled in the Docker image; the `base` model downloads on first use, ~150 MB).
- Password-reset emails are not sent (no mail provider); the link is logged (and returned in development).
- Crossfades need media handles on both clips; otherwise they render as cuts, with a warning.
- Face tracking uses YuNet on sampled frames (2 fps) — fast, but not a full object tracker.
- Stock-footage B-roll providers are not included; the `BrollProvider` interface is ready for them.
- Speaker-based multicam switching is not implemented (waveform sync and angle placement are).
- Background removal is tuned for one clear subject; busy frames fall back to the plain layouts.

<sub>Screenshots show the bundled demo project "Wildlife in 60 Seconds", a 49-second narrated clip built
from macOS sample images, edited end to end inside CutPilot.</sub>
