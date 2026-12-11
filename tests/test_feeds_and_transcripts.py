"""Tests for podcast RSS/Atom parsing, XXE/DTD rejection, and <podcast:transcript> parsers/formatters."""

from __future__ import annotations

import json

import pytest

from mediascribe.feeds import parse_duration_seconds, parse_podcast_xml
from mediascribe.transcripts import format_segments, parse_transcript_bytes

SAMPLE_RSS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"
     xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd"
     xmlns:podcast="https://podcastindex.org/namespace/1.0">
  <channel>
    <title>Builder Audio Weekly</title>
    <item>
      <title>Episode 12: Local Whisper on 1 vCPU</title>
      <guid>ep-12-guid</guid>
      <pubDate>Thu, 10 Dec 2026 12:00:00 GMT</pubDate>
      <itunes:duration>12:34</itunes:duration>
      <enclosure url="https://cdn.example.com/ep12.mp3" type="audio/mpeg" length="1234567" />
      <podcast:transcript url="https://cdn.example.com/ep12.srt" type="application/srt" />
      <podcast:transcript url="https://cdn.example.com/ep12.json" type="application/json" />
      <description><![CDATA[<p>Benchmarks for faster-whisper int8.</p>]]></description>
    </item>
    <item>
      <title>Episode 11: RSS State Management</title>
      <guid>ep-11-guid</guid>
      <itunes:duration>1:02:05</itunes:duration>
      <enclosure url="https://cdn.example.com/ep11.mp3" type="audio/mpeg" />
    </item>
  </channel>
</rss>
"""


def test_parse_podcast_rss_prefers_json_transcript() -> None:
    parsed = parse_podcast_xml(SAMPLE_RSS, feed_url="https://example.com/rss.xml", limit=10)
    assert parsed["feedTitle"] == "Builder Audio Weekly"
    assert parsed["episodeCount"] == 2
    ep0 = parsed["episodes"][0]
    assert ep0["guid"] == "ep-12-guid"
    assert ep0["durationSec"] == 754
    assert ep0["audioUrl"] == "https://cdn.example.com/ep12.mp3"
    assert ep0["transcriptUrl"] == "https://cdn.example.com/ep12.json"
    assert ep0["transcriptType"] == "application/json"
    assert "faster-whisper int8" in ep0["summary"]
    assert parsed["episodes"][1]["durationSec"] == 3725
    assert parsed["episodes"][1]["transcriptUrl"] is None


def test_rejects_xxe_dtd_xml() -> None:
    malicious = b'<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><rss><channel><title>&xxe;</title></channel></rss>'
    with pytest.raises(ValueError, match="DTD/ENTITY"):
        parse_podcast_xml(malicious, feed_url="https://example.com/bad.xml")


def test_parse_duration_variants() -> None:
    assert parse_duration_seconds("95") == 95
    assert parse_duration_seconds("05:10") == 310
    assert parse_duration_seconds("1:01:02") == 3662
    assert parse_duration_seconds("bad") is None


def test_transcript_parsers_and_formatters() -> None:
    srt_bytes = b"1\n00:00:01,500 --> 00:00:04,250\nHello world.\n\n2\n00:00:05,000 --> 00:00:08,000\nSecond line.\n"
    segs = parse_transcript_bytes(srt_bytes, content_type="application/srt")
    assert len(segs) == 2
    assert segs[0] == {"start": 1.5, "end": 4.25, "text": "Hello world."}

    vtt_bytes = b"WEBVTT\n\n00:01.000 --> 00:03.500\n<b>Clean</b> caption\n"
    vtt_segs = parse_transcript_bytes(vtt_bytes, content_type="text/vtt")
    assert vtt_segs == [{"start": 1.0, "end": 3.5, "text": "Clean caption"}]

    json_bytes = json.dumps(
        {"segments": [{"startTime": 2.0, "endTime": 6.5, "speaker": "Host", "body": "Welcome back."}]}
    ).encode()
    json_segs = parse_transcript_bytes(json_bytes, content_type="application/json")
    assert json_segs == [{"start": 2.0, "end": 6.5, "text": "Host: Welcome back."}]

    assert "00:00:01,500 --> 00:00:04,250" in format_segments(segs, "srt")
    assert format_segments(segs, "vtt").startswith("WEBVTT")
    assert format_segments(segs, "txt") == "Hello world.\nSecond line."
    assert json.loads(format_segments(segs, "json")) == segs
