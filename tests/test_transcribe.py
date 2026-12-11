"""Tests for model allowlist enforcement (tiny/base only, small rejected), transcript fast-path, and local audio."""

from __future__ import annotations

import http.server
import math
import struct
import threading
import wave
from pathlib import Path

import pytest

from mediascribe.transcribe import transcribe_media, validate_model_name


def test_model_allowlist_blocks_small_and_large() -> None:
    assert validate_model_name("tiny") == "tiny"
    assert validate_model_name("base") == "base"
    for forbidden in ("small", "medium", "large", "large-v3", "turbo"):
        with pytest.raises(ValueError, match="allows only"):
            validate_model_name(forbidden)


def test_podcast_transcript_fast_path_skips_whisper() -> None:
    srt_body = b"1\n00:00:00,000 --> 00:00:03,000\nFast path transcript works.\n"

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def do_GET(self) -> None:
            if self.path == "/robots.txt":
                self.send_response(404)
                self.end_headers()
                return
            if self.path == "/ep.srt":
                self.send_response(200)
                self.send_header("Content-Type", "application/srt")
                self.send_header("Content-Length", str(len(srt_body)))
                self.end_headers()
                self.wfile.write(srt_body)
                return
            self.send_response(404)
            self.end_headers()

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        res = transcribe_media(
            f"http://127.0.0.1:{port}/missing-audio.mp3",
            model="base",
            output_format="txt",
            transcript_url=f"http://127.0.0.1:{port}/ep.srt",
            prefer_feed_transcript=True,
            allow_private=True,
        )
        assert res["transcriptSource"] == "podcast-transcript"
        assert res["text"] == "Fast path transcript works."
        assert res["formatted"] == "Fast path transcript works."
    finally:
        srv.shutdown()
        srv.server_close()


def test_transcribe_local_wav_with_mocked_whisper(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    wav_path = tmp_path / "tone.wav"
    with wave.open(str(wav_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        frames = bytearray()
        for i in range(16000):
            sample = int(8000 * math.sin(2 * math.pi * 440 * i / 16000))
            frames.extend(struct.pack("<h", sample))
        wf.writeframes(bytes(frames))

    class FakeSeg:
        def __init__(self, start: float, end: float, text: str) -> None:
            self.start = start
            self.end = end
            self.text = text

    class FakeInfo:
        duration = 1.0
        language = "en"

    class FakeWhisper:
        def transcribe(self, audio: object, **kwargs: object) -> tuple[list[FakeSeg], FakeInfo]:
            assert getattr(audio, "ndim", None) == 1
            assert len(audio) == 16000  # 1.0s at 16kHz decoded via PyAV
            assert kwargs.get("beam_size") == 1
            return [FakeSeg(0.0, 1.0, "Local audio test.")], FakeInfo()

    monkeypatch.setattr("mediascribe.transcribe._get_whisper_model", lambda model, threads: FakeWhisper())
    res = transcribe_media(str(wav_path), model="tiny", output_format="srt")
    assert res["transcriptSource"] == "whisper"
    assert res["model"] == "tiny"
    assert res["text"] == "Local audio test."
    assert "00:00:00,000 --> 00:00:01,000" in res["formatted"]
