"""Parsers for <podcast:transcript> formats (SRT, VTT, Podcasting 2.0 JSON, TXT) and output formatters."""

from __future__ import annotations

import json
import re
from typing import Any

_TIMECODE_RE = re.compile(
    r"(?:(\d{1,2}):)?(\d{2}):(\d{2})[.,](\d{1,3})\s*-->\s*(?:(\d{1,2}):)?(\d{2}):(\d{2})[.,](\d{1,3})"
)
_TAG_RE = re.compile(r"<[^>]+>")


def _to_seconds(hours: str | None, minutes: str, seconds: str, millis: str) -> float:
    h = int(hours) if hours else 0
    m = int(minutes)
    s = int(seconds)
    ms = int(millis.ljust(3, "0")[:3])
    return round(h * 3600 + m * 60 + s + ms / 1000.0, 3)


def format_timestamp(seconds: float, *, vtt: bool = False) -> str:
    """Format seconds as HH:MM:SS,mmm (SRT) or HH:MM:SS.mmm (VTT)."""
    clamped = max(0.0, float(seconds))
    total_ms = int(round(clamped * 1000))
    ms = total_ms % 1000
    total_sec = total_ms // 1000
    s = total_sec % 60
    total_min = total_sec // 60
    m = total_min % 60
    h = total_min // 60
    sep = "." if vtt else ","
    return f"{h:02d}:{m:02d}:{s:02d}{sep}{ms:03d}"


def format_mmss(seconds: float) -> str:
    """Format seconds as MM:SS or HH:MM:SS for human-readable chapters and quotes."""
    total_sec = max(0, int(round(seconds)))
    h = total_sec // 3600
    m = (total_sec % 3600) // 60
    s = total_sec % 60
    if h > 0:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def parse_srt_or_vtt(content: str) -> list[dict[str, Any]]:
    """Parse SRT or WebVTT transcript text into normalized segments."""
    segments: list[dict[str, Any]] = []
    blocks = re.split(r"\r?\n\r?\n+", content.strip())
    for block in blocks:
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        if not lines:
            continue
        if lines[0].upper().startswith(("WEBVTT", "NOTE", "STYLE", "REGION")):
            continue
        match_idx = -1
        match_obj = None
        for idx, line in enumerate(lines[:3]):
            m = _TIMECODE_RE.search(line)
            if m:
                match_idx = idx
                match_obj = m
                break
        if match_obj is None:
            continue
        start = _to_seconds(*match_obj.groups()[:4])
        end = _to_seconds(*match_obj.groups()[4:])
        text_lines = lines[match_idx + 1 :]
        text = _TAG_RE.sub("", " ".join(text_lines)).strip()
        if text:
            segments.append({"start": start, "end": max(end, start), "text": text})
    return segments


def parse_podcast_json_transcript(content: str) -> list[dict[str, Any]]:
    """Parse Podcasting 2.0 JSON transcript ({segments: [{startTime, endTime, body, speaker}]})."""
    data = json.loads(content)
    raw_segments = data.get("segments") if isinstance(data, dict) else data
    if not isinstance(raw_segments, list):
        return []
    segments: list[dict[str, Any]] = []
    for seg in raw_segments:
        if not isinstance(seg, dict):
            continue
        start = float(seg.get("startTime", seg.get("start", 0.0)) or 0.0)
        end = float(seg.get("endTime", seg.get("end", start)) or start)
        body = str(seg.get("body", seg.get("text", "")) or "").strip()
        speaker = str(seg.get("speaker", "") or "").strip()
        if not body:
            continue
        text = f"{speaker}: {body}" if speaker else body
        segments.append({"start": round(start, 3), "end": round(max(end, start), 3), "text": text})
    return segments


def parse_transcript_bytes(raw: bytes, content_type: str | None = None, url: str | None = None) -> list[dict[str, Any]]:
    """Auto-detect and parse SRT, VTT, Podcasting 2.0 JSON, or plain TXT transcript."""
    text = raw.decode("utf-8", errors="replace").lstrip("\ufeff")
    ct = (content_type or "").lower()
    lower_url = (url or "").lower().split("?", 1)[0]

    if "json" in ct or lower_url.endswith(".json") or text.lstrip().startswith(("{", "[")):
        try:
            segs = parse_podcast_json_transcript(text)
            if segs:
                return segs
        except json.JSONDecodeError:
            pass

    if "vtt" in ct or "srt" in ct or "subrip" in ct or lower_url.endswith((".srt", ".vtt")) or _TIMECODE_RE.search(text[:2000]):
        segs = parse_srt_or_vtt(text)
        if segs:
            return segs

    # Plain text fallback: split into paragraph chunks with synthetic spacing
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    segments: list[dict[str, Any]] = []
    cursor = 0.0
    for line in lines:
        word_count = max(1, len(line.split()))
        dur = round(word_count / 2.5, 2)  # ~150 wpm speaking estimate
        segments.append({"start": round(cursor, 2), "end": round(cursor + dur, 2), "text": line})
        cursor += dur
    return segments


def format_segments(segments: list[dict[str, Any]], fmt: str = "json") -> str:
    """Render normalized segments into 'srt', 'vtt', 'txt', or 'json'."""
    norm_fmt = fmt.strip().lower()
    if norm_fmt == "txt":
        return "\n".join(seg["text"].strip() for seg in segments if seg.get("text"))
    if norm_fmt == "srt":
        blocks = []
        for idx, seg in enumerate(segments, start=1):
            start_ts = format_timestamp(seg["start"], vtt=False)
            end_ts = format_timestamp(seg["end"], vtt=False)
            blocks.append(f"{idx}\n{start_ts} --> {end_ts}\n{seg['text'].strip()}")
        return "\n\n".join(blocks)
    if norm_fmt == "vtt":
        blocks = ["WEBVTT"]
        for seg in segments:
            start_ts = format_timestamp(seg["start"], vtt=True)
            end_ts = format_timestamp(seg["end"], vtt=True)
            blocks.append(f"{start_ts} --> {end_ts}\n{seg['text'].strip()}")
        return "\n\n".join(blocks)
    if norm_fmt == "json":
        return json.dumps(segments, ensure_ascii=False, indent=2)
    raise ValueError(f"Unsupported transcript format: {fmt!r} (choose json, srt, vtt, or txt)")
