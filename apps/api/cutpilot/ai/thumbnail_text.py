"""Thumbnail headlines: 2-5 punchy words that make people click, grounded in what the video says."""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, Field

from cutpilot.core.logging import get_logger

log = get_logger(__name__)

MAX_WORDS = 5
MAX_CHARS = 34


class ThumbnailHeadline(BaseModel):
    text: str
    highlight: str = ""  # the one word to colour


class ThumbnailHeadlines(BaseModel):
    headlines: list[ThumbnailHeadline] = Field(default_factory=list)


PROMPT = """You write YouTube thumbnail text. Thumbnail text is NOT the title: it is 2-5 words, huge,
readable at phone size, creating curiosity or stating the payoff. Use numbers when the video has them.
No hashtags, no emojis, no quotes, no trailing punctuation except ? or !. Never invent claims that are not
supported by the video.

Video: {title}
Summary: {summary}
Proposed titles: {titles}
Strongest hooks / key statements:
{hooks}

Return JSON: {{"headlines": [{{"text": "2-5 words", "highlight": "one word from text to colour"}}]}} with {count}
distinct options in different angles (curiosity, payoff, number, contrarian, how-to)."""

_STOP = {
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
    "is",
    "are",
    "be",
    "that",
    "this",
    "it",
    "so",
    "um",
    "uh",
    "like",
}


def clean_headline(text: str) -> str:
    """Up to 6 words if they fit the character budget, else trimmed back to a clean phrase end
    (never ending on a dangling stop word or number)."""
    text = re.sub(r"[\"“”#*_`]", "", text).strip()
    text = re.sub(r"[.,;:]+$", "", text)
    words = text.split()
    if len(words) > MAX_WORDS + 1 or len(" ".join(words)) > MAX_CHARS:
        words = words[: MAX_WORDS + 1]
        while len(words) > 2 and (len(" ".join(words)) > MAX_CHARS or len(words) > MAX_WORDS):
            words.pop()
        while len(words) > 2 and (words[-1].lower() in _STOP or words[-1].isdigit()):
            words.pop()
    return " ".join(words)


def fallback_headlines(
    project_name: str, content: dict[str, Any] | None, count: int
) -> list[dict[str, str]]:
    """Deterministic options from the content analysis (titles, hooks), else the project name."""
    summary = (content or {}).get("summary", {})
    pool: list[str] = []
    pool += summary.get("title_suggestions", [])
    pool += [h.get("text", "") for h in summary.get("best_hooks", [])]
    pool += [
        k.get("text", "")
        for k in (content or {}).get("aggregate", {}).get("key_statements", [])[:6]
    ]
    pool.append(project_name)
    seen: set[str] = set()
    out: list[dict[str, str]] = []
    for raw in pool:
        text = clean_headline(str(raw))
        if len(text.split()) < 2 or text.lower() in seen:
            continue
        seen.add(text.lower())
        out.append({"text": text, "highlight": ""})
        if len(out) >= count:
            break
    return out or [{"text": clean_headline(project_name) or "Watch This", "highlight": ""}]


def generate_headlines(
    router: Any | None,
    *,
    project_name: str,
    content: dict[str, Any] | None,
    transcript_excerpt: str = "",
    count: int = 4,
) -> tuple[list[dict[str, str]], str]:
    """Returns (headlines, source) where source is "ai" or "fallback"."""
    if router is not None:
        from cutpilot.ai.providers.base import Message

        summary = (content or {}).get("summary", {})
        hooks = [h.get("text", "") for h in summary.get("best_hooks", [])][:5]
        hooks += [
            k.get("text", "")
            for k in (content or {}).get("aggregate", {}).get("key_statements", [])[:5]
        ]
        prompt = PROMPT.format(
            title=project_name,
            summary=(summary.get("summary") or transcript_excerpt[:1200] or "(no summary)"),
            titles="; ".join(summary.get("title_suggestions", [])[:5]) or "(none)",
            hooks="\n".join(f"- {h}" for h in hooks if h) or transcript_excerpt[:800] or "(none)",
            count=count,
        )
        try:
            parsed, _ = router.complete_structured(
                ThumbnailHeadlines,
                operation="thumbnail_text",
                messages=[Message(role="user", content=prompt)],
                max_tokens=1500,
                meta={"count": count},
            )
            out: list[dict[str, str]] = []
            for h in parsed.headlines:
                text = clean_headline(h.text)
                if len(text.split()) >= 1 and text.lower() not in {o["text"].lower() for o in out}:
                    hl = h.highlight if h.highlight and h.highlight.lower() in text.lower() else ""
                    out.append({"text": text, "highlight": hl})
            if out:
                return out[:count], "ai"
        except Exception as exc:  # the designer still works without an AI provider
            log.warning("thumbnail_headlines_failed", error=str(exc)[:300])
    return fallback_headlines(project_name, content, count), "fallback"
