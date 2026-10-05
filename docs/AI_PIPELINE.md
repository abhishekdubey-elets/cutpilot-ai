# AI pipeline

## Provider abstraction

`cutpilot/ai/providers/base.py` defines `LLMProvider.complete(messages, system, json_schema, tools, …)`
returning text, parsed JSON and tool calls. Implementations: `OpenAIProvider` (chat completions,
`json_object` mode, function tools, `image_url` inputs) and `AnthropicProvider` (messages API, forced tool
call for structured output, tool use, base64 images).

`cutpilot/ai/router.py`:
- `available_providers()` — preferred (`AI_PROVIDER`) → fallback (`AI_FALLBACK_PROVIDER`) → any configured.
- `AIRouter.complete()` — tries providers in order, logs usage (tokens, latency, estimated cost) to
  `ai_requests`, falls back on provider errors.
- `AIRouter.complete_structured(Model)` — validate with Pydantic → on failure feed the errors back for a
  repair turn (configurable attempts) → raise `AIProviderError` if still invalid. **No unvalidated JSON
  reaches the timeline.**

Models are configured only via environment variables (`OPENAI_PLANNER_MODEL`, `ANTHROPIC_VISION_MODEL`, …).
Prompts live in `cutpilot/ai/prompts/*.md` (one per task) and are rendered with `{{var}}` substitution.

## Media understanding

| Step | Implementation | Cache key |
|---|---|---|
| Transcription | OpenAI `whisper-1` (verbose JSON, word timestamps, auto-chunked), or local `faster-whisper` / WhisperX | transcript by `content_hash` + provider, reused across the owner's projects |
| Diarization | pyannote 3.1 when `LOCAL_DIARIZATION_ENABLED` + `HF_TOKEN`; else single speaker | — |
| Silence | ffmpeg `silencedetect` (threshold/min duration from project settings) + EBU R128 loudness | `(content_hash, params)` |
| Filler words | word-level match of a configurable phrase list (multi-word) | `(transcript, list)` |
| Scenes | PySceneDetect `ContentDetector` on the proxy + per-scene thumbnails | `(content_hash, params)` |
| Content | hierarchical: transcript → ~700-word sections → `SectionAnalysis` → `ProjectSummary` (chapters normalised to media duration) | `(transcript hash, context)` |
| Vision | 1–3 representative frames per scene (+ periodic in long scenes), batches of 8 low-detail images → `VisionBatch` | `(content_hash, params)` |

## Planner

`cutpilot/ai/planner.py` — `EditingPlannerProvider` (+ `OpenAIEditingPlanner`, `AnthropicEditingPlanner`,
auto). Input context (`ai/context.py`) is token-budgeted: timeline summary, analysis digest, and the
transcript verbatim up to ~6000 words, otherwise section summaries plus keyword-retrieved segments.
Output: `EditDecisionList` (`timeline/operations.py`). After validation the planner:
1. tags every op `source: ai`, defaults `asset_id` to the primary asset;
2. **expands macros** (`ai/expansion.py`): `silence_removal auto` / `filler_word_removal auto` from stored
   analysis, `caption auto` into word-timed cues from the transcript;
3. **dry-runs** the operations on the current document — anything the engine rejects is reported, never applied.

## Chat editor

`cutpilot/ai/chat.py` runs a bounded tool loop (≤ 8 rounds) with the tools in `ai/tools.py`
(`get_transcript`, `get_timeline`, `get_audio_analysis`, `get_scene_metadata`, `get_content_analysis`,
`plan_edit`, `remove_segment`, `remove_silences`, `remove_filler_words`, `create_cut`, `add_caption`,
`add_zoom`, `add_broll`, `reframe_clip`, `adjust_audio`, `create_short`, `render_video`). Tools read data
or **stage** operations; side effects (Shorts, render) only start when the user applies. The turn runs as
an `EDIT_PLANNING` job and the assistant message carries a `proposal` (`pending → proposed → applied|rejected`).

## Creator features

- Highlights: `ai/highlight_analyzer.py` — factors are explicit (informative, surprising, funny, emotional,
  hook strength, clarity, self-contained); the composite is a documented weighted sum.
- Shorts: `workers/tasks/ai.py::generate_shorts_task` — hook-first ordering (phrase located in the
  transcript), jump cuts from analysis, zooms at key statements, captions, 9:16 with subject tracking.
- B-roll: `services/broll_service.py` — `BrollProvider` interface; library matching by filename + vision
  descriptions. Stock providers plug in here.

## Thumbnail studio

`media/thumbnails.py` scores candidate frames (sharpness, exposure, contrast, face visibility/size,
framing, text-safe area) and stores the best as full-resolution JPEGs. `media/thumbnail_design.py`
(Pillow, deterministic) designs from a frame + headline:

1. Face-aware crop to 16:9 / 9:16 / 1:1 with the subject on the third opposite the text; small faces are
   punched in automatically (thumbnails are seen tiny).
2. Enhancement: auto-levels, +saturation, +contrast, unsharp mask, vignette.
3. Templates — **bold** (outlined caps over a darkening gradient), **split** (angled colour panel),
   **boxed** (tilted labels, highlighted line in the accent), **minimal** (clean title bar).
4. Headline set in Inter Display Black, binary-searched to the largest size that fits; a number phrase
   ("30 DAYS") or the strongest word gets the accent colour.

**Background removal / subject cut-out** — `media/segmentation.py` runs ISNet (DIS, Apache-2.0,
~178 MB ONNX, ~1 s per 1024² frame on CPU) through onnxruntime; masks are refined (soft edges kept,
stray islands removed), scored for usability (subject share, main-component share) and cached per candidate
frame as PNG. With a usable mask the designer can put the cut-out subject over a blurred / dimmed /
accent-colour / gradient background, scale it up from its base, add a white or accent outline, an accent
glow and a drop shadow, and set the headline behind the subject (automatically brought back in front if
the subject would hide more than 45 % of it). Frames without a detected face are framed on the subject's
upper part. `GET …/thumbnail-designs/{id}/cutout` returns the subject as a transparent PNG.

`ai/thumbnail_text.py` asks the LLM for 2-5 word headlines grounded in the content analysis (titles,
hooks, key statements) and trims them to clean phrase ends; without a provider it falls back to the
analysis' title suggestions / hooks / project name. Each design gets an explainable score (frame,
subject size, text size, brevity, colour pop, clarity). Edits re-render synchronously in the API
(`PATCH …/thumbnail-designs/{id}`), so the editor feels instant. The chat tool `design_thumbnail` stages
a generation job that starts on Apply.

## Edit Like This (style transfer)

Upload a reference video (asset kind `reference`, never placed on the timeline) and CutPilot learns its
editing style into a reusable, per-user **style profile**, then restyles any project's footage as a normal
chat proposal (preview / apply / reject).

**Measured, not guessed** — `analysis/style.py` samples the proxy at 8 fps:

| Signal | How it is measured |
|---|---|
| Shot boundaries | colour-histogram distance (hard cuts), small-image difference spikes with similar colours (jump cuts), runs of moderate steps (dissolves), black runs (dips) |
| Punch-ins / zooms | ORB features + RANSAC similarity scale across jump cuts (median of 3x3 frame pairs) and inside shots (median zoom rate over overlapping 4-frame pairs) |
| B-roll | YuNet face presence per shot; shots without the on-camera speaker in a talking-head video |
| Captions | bright-glyph/dark-outline stroke rows forming a compact centred block per band; change rate from the glyph patch |
| Look | median saturation, brightness, Lab contrast and warmth (b*) |
| Pauses / music | Silero VAD (bundled with faster-whisper) for speech; bed level and tonality (spectral flatness) in non-speech audio, relative to the voice |
| Intro / outro | first-shot length, cuts in the first 5 s, title card, fade-in/out, static end card |

Calibrated on synthetic references with known edits (see `tests/test_style.py`): cuts within one sample,
punch-in scale ±0.04, zoom scale ±0.06, caption change rate ±0.5/s, music bed level ±2.5 dB.

`ai/style.py` turns the measurements into `StyleProfileData` (the JSON shown in the UI — frequencies are
events per second). An LLM only names the style and describes caption typography from a few frames; if
no provider is available the profile is still complete.

**Applying** — `ai/style_apply.py` is deterministic: tighten pauses to the reference's typical pause and
drop fillers → split long takes at word gaps to the reference shot length (positional `split` with
`params.primary_only`) → alternate held punch-ins (`zoom` with `ease: "hold"`) at the reference's punch-in
rate → emphasis zooms on key statements → captions with the matched preset/position/words-per-cue → B-roll
at the reference's density (library match, else suggestion markers) → music bed at the same level under
the voice → colour match (`color_adjustment` with `warmth` → `colorbalance`) → transitions only at real
scene changes → fades. Each component can be toggled and scaled by an intensity (25–100 %). The proposal
carries a `style_report` comparing reference / before / after (shot length, cuts/min, zooms/min, captions,
music). In chat, the `list_style_profiles` and `apply_style` tools do the same.

## Cost control

- Vision only on sampled frames (`max_frames` default 48), low-detail images.
- Long transcripts reduced by retrieval before planning.
- All analysis cached by content hash; transcripts reused across projects.
- `GET /api/projects/{id}/ai-usage` and `GET /api/me/ai-usage` aggregate `ai_requests`.
