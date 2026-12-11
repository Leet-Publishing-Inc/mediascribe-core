"""Local audio/video transcription via faster-whisper int8 (tiny/base ONLY) + <podcast:transcript> fast-path."""

from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from mediascribe.net import (
    DEFAULT_MAX_MEDIA_BYTES,
    DEFAULT_MAX_TRANSCRIPT_BYTES,
    RobotsCache,
    safe_fetch,
)
from mediascribe.transcripts import format_segments, parse_transcript_bytes

# Strictly allow tiny and base ONLY (small excluded per vetting.md row 24 1-core benchmark gate).
ALLOWED_MODELS = ("tiny", "base")
ALLOWED_FORMATS = ("json", "srt", "vtt", "txt")
ALLOWED_MEDIA_EXTENSIONS = (".mp3", ".m4a", ".wav", ".ogg", ".opus", ".flac", ".aac", ".mp4", ".m4v", ".webm", ".mkv")

_MODEL_CACHE: dict[tuple[str, int], Any] = {}


def validate_model_name(model: str) -> str:
    norm = (model or "base").strip().lower()
    if norm not in ALLOWED_MODELS:
        raise ValueError(
            f"Unsupported model {model!r}. MediaScribe v1 allows only {ALLOWED_MODELS} (int8, beam_size=1) "
            "to guarantee fast CPU throughput without runaway RAM/CPU."
        )
    return norm


def _get_whisper_model(model_name: str, cpu_threads: int) -> Any:
    key = (model_name, cpu_threads)
    cached = _MODEL_CACHE.get(key)
    if cached is not None:
        return cached
    from faster_whisper import WhisperModel

    download_root = os.environ.get("MEDIASCRIBE_MODEL_DIR") or None
    local_only = os.environ.get("MEDIASCRIBE_LOCAL_FILES_ONLY", "").strip().lower() in ("1", "true", "yes")
    instance = WhisperModel(
        model_name,
        device="cpu",
        compute_type="int8",
        cpu_threads=cpu_threads,
        download_root=download_root,
        local_files_only=local_only,
    )
    _MODEL_CACHE[key] = instance
    return instance


def _is_http_url(source: str) -> bool:
    parsed = urlparse(source)
    return parsed.scheme.lower() in ("http", "https")


def transcribe_from_transcript_url(
    transcript_url: str,
    *,
    source_label: str | None = None,
    output_format: str = "json",
    robots_cache: RobotsCache | None = None,
    allow_private: bool = False,
) -> dict[str, Any]:
    """Fast-path: fetch and parse a publisher-provided <podcast:transcript> URL in <1s without invoking Whisper."""
    t0 = time.monotonic()
    resp = safe_fetch(
        transcript_url,
        max_bytes=DEFAULT_MAX_TRANSCRIPT_BYTES,
        respect_robots=True,
        robots_cache=robots_cache,
        allow_private=allow_private,
    )
    if not (200 <= resp.status < 300):
        raise ValueError(f"Transcript fetch failed with HTTP {resp.status} for {transcript_url}")
    segments = parse_transcript_bytes(
        resp.body,
        content_type=resp.headers.get("content-type"),
        url=resp.final_url,
    )
    if not segments:
        raise ValueError(f"Transcript URL returned zero parseable segments: {transcript_url}")
    decode_sec = round(max(time.monotonic() - t0, 0.001), 3)
    duration_sec = round(max((seg["end"] for seg in segments), default=0.0), 3)
    full_text = " ".join(seg["text"].strip() for seg in segments if seg.get("text"))
    return {
        "source": source_label or transcript_url,
        "model": "podcast-transcript",
        "language": "unknown",
        "durationSec": duration_sec,
        "decodeSec": decode_sec,
        "realtimeFactor": round(duration_sec / decode_sec, 2) if decode_sec > 0 else 0.0,
        "transcriptSource": "podcast-transcript",
        "segmentCount": len(segments),
        "text": full_text,
        "segments": segments,
        "formatted": format_segments(segments, output_format),
    }


def decode_audio_16k_mono(local_path: Path, sample_rate: int = 16000) -> Any:
    """Decode any audio/video file to 16kHz mono float32 numpy array via PyAV (compatible with PyAV 11..19+)."""
    import av
    import numpy as np

    resampler = av.AudioResampler(format="s16", layout="mono", rate=sample_rate)
    chunks: list[Any] = []
    with av.open(str(local_path), mode="r") as container:
        audio_streams = [s for s in container.streams if s.type == "audio"]
        if not audio_streams:
            raise ValueError(f"No audio stream found in media file: {local_path}")
        stream = audio_streams[0]
        for frame in container.decode(stream):
            for resampled in resampler.resample(frame):
                chunks.append(resampled.to_ndarray().reshape(-1))
        for resampled in resampler.resample(None):
            chunks.append(resampled.to_ndarray().reshape(-1))
    if not chunks:
        return np.zeros(0, dtype=np.float32)
    pcm16 = np.concatenate(chunks)
    return pcm16.astype(np.float32) / 32768.0


def transcribe_media(
    source: str,
    *,
    model: str = "base",
    language: str | None = None,
    output_format: str = "json",
    transcript_url: str | None = None,
    prefer_feed_transcript: bool = True,
    max_bytes: int = DEFAULT_MAX_MEDIA_BYTES,
    cpu_threads: int = 1,
    robots_cache: RobotsCache | None = None,
    allow_private: bool = False,
) -> dict[str, Any]:
    """Transcribe a local audio/video file or direct public media URL locally using faster-whisper int8.

    If `transcript_url` is provided and `prefer_feed_transcript` is True, fetches the <podcast:transcript>
    fast-path first and falls back to local Whisper only if the feed transcript fails.
    """
    model_name = validate_model_name(model)
    norm_fmt = (output_format or "json").strip().lower()
    if norm_fmt not in ALLOWED_FORMATS:
        raise ValueError(f"Unsupported format {output_format!r}. Choose from {ALLOWED_FORMATS}.")

    if transcript_url and prefer_feed_transcript:
        try:
            return transcribe_from_transcript_url(
                transcript_url,
                source_label=source,
                output_format=norm_fmt,
                robots_cache=robots_cache,
                allow_private=allow_private,
            )
        except Exception:
            # Fall back cleanly to local Whisper audio transcription
            pass

    temp_file: Path | None = None
    try:
        if _is_http_url(source):
            parsed = urlparse(source)
            suffix = Path(parsed.path).suffix.lower()
            if suffix not in ALLOWED_MEDIA_EXTENSIONS:
                suffix = ".mp3"
            fd, tmp_name = tempfile.mkstemp(prefix="mediascribe_", suffix=suffix)
            os.close(fd)
            temp_file = Path(tmp_name)
            resp = safe_fetch(
                source,
                max_bytes=max_bytes,
                respect_robots=True,
                robots_cache=robots_cache,
                read_timeout=180.0,
                allow_private=allow_private,
                dest_path=temp_file,
            )
            if not (200 <= resp.status < 300):
                raise ValueError(f"Media download failed with HTTP {resp.status} for {source}")
            local_path = temp_file
        else:
            local_path = Path(source).expanduser().resolve()
            if not local_path.is_file():
                raise FileNotFoundError(f"Local media file not found: {source}")
            if local_path.stat().st_size > max_bytes:
                raise ValueError(f"Local media file exceeds max_bytes limit ({max_bytes} bytes)")

        whisper = _get_whisper_model(model_name, max(1, int(cpu_threads)))
        audio_input = decode_audio_16k_mono(local_path)
        t0 = time.monotonic()
        seg_iter, info = whisper.transcribe(
            audio_input,
            language=language or None,
            beam_size=1,
            vad_filter=True,
            condition_on_previous_text=False,
        )
        segments: list[dict[str, Any]] = []
        for seg in seg_iter:
            text = (seg.text or "").strip()
            if not text:
                continue
            segments.append(
                {
                    "start": round(float(seg.start), 3),
                    "end": round(float(seg.end), 3),
                    "text": text,
                }
            )
        decode_sec = round(max(time.monotonic() - t0, 0.001), 3)
        duration_sec = round(float(getattr(info, "duration", 0.0) or 0.0), 3)
        detected_lang = str(getattr(info, "language", language or "unknown") or "unknown")
        full_text = " ".join(seg["text"] for seg in segments)
        return {
            "source": source,
            "model": model_name,
            "language": detected_lang,
            "durationSec": duration_sec,
            "decodeSec": decode_sec,
            "realtimeFactor": round(duration_sec / decode_sec, 2) if decode_sec > 0 else 0.0,
            "transcriptSource": "whisper",
            "segmentCount": len(segments),
            "text": full_text,
            "segments": segments,
            "formatted": format_segments(segments, norm_fmt),
        }
    finally:
        if temp_file is not None:
            temp_file.unlink(missing_ok=True)
