"""Public podcast RSS/Atom feed parser with DTD/XXE protection and Podcasting 2.0 <podcast:transcript> support."""

from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from typing import Any

from mediascribe.net import DEFAULT_MAX_FEED_BYTES, RobotsCache, safe_fetch

_DANGEROUS_XML_RE = re.compile(rb"<!\s*(DOCTYPE|ENTITY)\b", re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WHITESPACE_RE = re.compile(r"\s+")

_PODCAST_NS = "https://podcastindex.org/namespace/1.0"
_ITUNES_NS = "http://www.itunes.com/dtds/podcast-1.0.dtd"
_ATOM_NS = "http://www.w3.org/2005/Atom"

_PREFERRED_TRANSCRIPT_TYPES = (
    "application/json",
    "application/srt",
    "text/vtt",
    "text/srt",
    "application/x-subrip",
    "text/plain",
)


def parse_duration_seconds(raw: str | None) -> int | None:
    """Parse itunes:duration strings like '3600', '45:12', or '1:02:03' into integer seconds."""
    if not raw:
        return None
    text = raw.strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)
    parts = text.split(":")
    try:
        nums = [int(float(p)) for p in parts]
    except ValueError:
        return None
    if len(nums) == 2:
        return nums[0] * 60 + nums[1]
    if len(nums) == 3:
        return nums[0] * 3600 + nums[1] * 60 + nums[2]
    return None


def _clean_text(value: str | None, max_len: int = 400) -> str:
    if not value:
        return ""
    stripped = _HTML_TAG_RE.sub(" ", value)
    unescaped = html.unescape(stripped)
    collapsed = _WHITESPACE_RE.sub(" ", unescaped).strip()
    if len(collapsed) > max_len:
        return collapsed[: max_len - 1].rstrip() + "…"
    return collapsed


def _local_name(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[1]
    return tag


def _pick_transcript_url(item: ET.Element) -> tuple[str | None, str | None]:
    """Select the best <podcast:transcript> URL and MIME type from an RSS item."""
    candidates: list[tuple[int, str, str]] = []
    for child in item:
        if _local_name(child.tag).lower() != "transcript":
            continue
        url = (child.attrib.get("url") or "").strip()
        if not url:
            continue
        mime = (child.attrib.get("type") or "").strip().lower()
        try:
            rank = _PREFERRED_TRANSCRIPT_TYPES.index(mime)
        except ValueError:
            rank = len(_PREFERRED_TRANSCRIPT_TYPES)
        candidates.append((rank, url, mime or "text/plain"))
    if not candidates:
        return None, None
    candidates.sort(key=lambda entry: entry[0])
    _, best_url, best_type = candidates[0]
    return best_url, best_type


def _find_child_text(elem: ET.Element, *names: str) -> str | None:
    lower_names = {n.lower() for n in names}
    for child in elem:
        if _local_name(child.tag).lower() in lower_names and child.text:
            text = child.text.strip()
            if text:
                return text
    return None


def parse_podcast_xml(xml_bytes: bytes, *, feed_url: str, final_url: str | None = None, limit: int = 20) -> dict[str, Any]:
    """Parse RSS 2.0 or Atom podcast XML bytes safely (rejects DTD/ENTITY declarations)."""
    if _DANGEROUS_XML_RE.search(xml_bytes):
        raise ValueError("Rejected XML feed containing DTD/ENTITY declaration")

    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        raise ValueError(f"Invalid XML podcast feed: {exc}") from exc

    max_items = max(1, min(int(limit), 200))
    episodes: list[dict[str, Any]] = []
    feed_title = ""

    root_name = _local_name(root.tag).lower()
    if root_name == "rss" or root.find("channel") is not None:
        channel = root.find("channel")
        if channel is None:
            raise ValueError("RSS feed missing <channel> element")
        feed_title = _clean_text(_find_child_text(channel, "title"), max_len=200)
        for item in channel.findall("item"):
            if len(episodes) >= max_items:
                break
            enclosure = item.find("enclosure")
            audio_url = (enclosure.attrib.get("url") or "").strip() if enclosure is not None else ""
            audio_type = (enclosure.attrib.get("type") or "").strip() if enclosure is not None else ""
            # Fallback: media:content with audio/video type
            if not audio_url:
                for child in item:
                    if _local_name(child.tag).lower() == "content":
                        m_url = (child.attrib.get("url") or "").strip()
                        m_type = (child.attrib.get("type") or "").strip()
                        if m_url and (m_type.startswith(("audio/", "video/")) or m_url.lower().endswith((".mp3", ".m4a", ".wav", ".ogg", ".mp4"))):
                            audio_url = m_url
                            audio_type = m_type
                            break

            title = _clean_text(_find_child_text(item, "title"), max_len=300)
            guid = _find_child_text(item, "guid") or audio_url or title
            pub_date = _find_child_text(item, "pubDate", "published", "updated")
            link = _find_child_text(item, "link")
            duration_raw = _find_child_text(item, "duration")
            summary = _clean_text(_find_child_text(item, "description", "summary"), max_len=500)
            transcript_url, transcript_type = _pick_transcript_url(item)

            if not audio_url and not transcript_url:
                continue

            episodes.append(
                {
                    "guid": guid,
                    "title": title or "Untitled Episode",
                    "publishedAt": pub_date,
                    "durationSec": parse_duration_seconds(duration_raw),
                    "audioUrl": audio_url or None,
                    "audioType": audio_type or None,
                    "transcriptUrl": transcript_url,
                    "transcriptType": transcript_type,
                    "link": link,
                    "summary": summary,
                }
            )
    elif root_name == "feed":
        feed_title = _clean_text(_find_child_text(root, "title"), max_len=200)
        for entry in root:
            if _local_name(entry.tag).lower() != "entry":
                continue
            if len(episodes) >= max_items:
                break
            audio_url = ""
            audio_type = ""
            link = None
            for child in entry:
                if _local_name(child.tag).lower() == "link":
                    rel = (child.attrib.get("rel") or "alternate").lower()
                    href = (child.attrib.get("href") or "").strip()
                    ltype = (child.attrib.get("type") or "").strip()
                    if rel == "enclosure" and href:
                        audio_url = href
                        audio_type = ltype
                    elif rel == "alternate" and href and link is None:
                        link = href
            title = _clean_text(_find_child_text(entry, "title"), max_len=300)
            guid = _find_child_text(entry, "id") or audio_url or title
            pub_date = _find_child_text(entry, "published", "updated")
            summary = _clean_text(_find_child_text(entry, "summary", "content"), max_len=500)
            transcript_url, transcript_type = _pick_transcript_url(entry)
            if not audio_url and not transcript_url:
                continue
            episodes.append(
                {
                    "guid": guid,
                    "title": title or "Untitled Episode",
                    "publishedAt": pub_date,
                    "durationSec": None,
                    "audioUrl": audio_url or None,
                    "audioType": audio_type or None,
                    "transcriptUrl": transcript_url,
                    "transcriptType": transcript_type,
                    "link": link,
                    "summary": summary,
                }
            )
    else:
        raise ValueError(f"Unsupported feed root element: <{root.tag}>")

    return {
        "feedTitle": feed_title or feed_url,
        "feedUrl": feed_url,
        "finalUrl": final_url or feed_url,
        "robotsAllowed": True,
        "fetchedAt": datetime.now(timezone.utc).isoformat(),
        "episodeCount": len(episodes),
        "episodes": episodes,
    }


def inspect_podcast_feed(
    rss_url: str,
    *,
    limit: int = 10,
    robots_cache: RobotsCache | None = None,
    allow_private: bool = False,
) -> dict[str, Any]:
    """Fetch and parse a public podcast RSS/Atom feed via the hardened SSRF-safe client."""
    resp = safe_fetch(
        rss_url,
        max_bytes=DEFAULT_MAX_FEED_BYTES,
        respect_robots=True,
        robots_cache=robots_cache,
        headers={"Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml;q=0.9, */*;q=0.1"},
        allow_private=allow_private,
    )
    if not (200 <= resp.status < 300):
        raise ValueError(f"Feed request failed with HTTP {resp.status} for {rss_url}")
    return parse_podcast_xml(resp.body, feed_url=rss_url, final_url=resp.final_url, limit=limit)
