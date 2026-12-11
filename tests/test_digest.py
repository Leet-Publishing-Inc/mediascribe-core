"""Tests for deterministic chapter, quote, action-item, and Markdown digest extraction."""

from __future__ import annotations

from mediascribe.digest import extract_chapters_and_actions


def test_extract_chapters_and_actions_deterministic() -> None:
    segments = [
        {"start": 0.0, "end": 8.0, "text": "Today we benchmark faster-whisper int8 quantization on a single CPU core."},
        {"start": 8.5, "end": 18.0, "text": "The key takeaway is that base int8 runs at 14.69x realtime with under 1GB of memory."},
        {"start": 19.0, "end": 28.0, "text": "You should always pin resolved IP addresses before opening HTTP connections to podcast feeds."},
        {"start": 45.0, "end": 56.0, "text": "Moving on to pricing strategy and direct Stripe checkout delivery without marketplace fees."},
        {"start": 57.0, "end": 68.0, "text": "Make sure to verify paid Stripe checkout sessions server-side before streaming any ZIP download."},
        {"start": 70.0, "end": 82.0, "text": "In practice, keeping one-time digital kits simple with a plain 14-day refund converts better."},
    ]
    res1 = extract_chapters_and_actions(segments=segments, title="Episode 42", max_chapters=3)
    res2 = extract_chapters_and_actions(segments=segments, title="Episode 42", max_chapters=3)

    assert res1 == res2  # Strictly deterministic
    assert res1["title"] == "Episode 42"
    assert res1["durationSec"] == 82.0
    assert len(res1["chapters"]) >= 2
    assert len(res1["actionItems"]) >= 2
    assert len(res1["notableQuotes"]) >= 1
    assert "# Episode 42" in res1["markdown"]
    assert "## Chapters" in res1["markdown"]
    assert "## Action Items" in res1["markdown"]


def test_extract_from_plain_text_and_empty() -> None:
    empty = extract_chapters_and_actions(segments=[], text="", title="Empty")
    assert empty["wordCount"] == 0
    assert empty["chapters"] == []

    plain = extract_chapters_and_actions(
        text="Podcast feeds often include transcripts. You should check podcast:transcript tags first before running Whisper.",
        title="Plain Text",
    )
    assert plain["wordCount"] > 10
    assert len(plain["chapters"]) == 1
    assert len(plain["actionItems"]) == 1
