"""Official MCP stdio server for MediaScribe (Core MIT: 3 tools; Pro Kit: + run_feed_batch_digest)."""

from __future__ import annotations

import json
from typing import Any

from mcp.server.fastmcp import FastMCP

from mediascribe import __version__
from mediascribe.digest import extract_chapters_and_actions
from mediascribe.edition import get_edition, is_pro_enabled
from mediascribe.feeds import inspect_podcast_feed
from mediascribe.transcribe import transcribe_media


def create_server() -> FastMCP:
    edition = get_edition()
    mcp = FastMCP(
        name="mediascribe-mcp",
        instructions=(
            f"MediaScribe v{__version__} ({edition} edition): local audio & podcast transcription "
            "(faster-whisper int8 tiny/base), public podcast RSS inspection, and deterministic "
            "chapter/action-item digest with zero external API keys."
        ),
    )

    @mcp.tool(name="inspect_podcast_feed")
    def tool_inspect_podcast_feed(rss_url: str, limit: int = 10) -> str:
        """Inspect a public podcast RSS/Atom feed and list episodes with audio enclosure and podcast:transcript URLs."""
        result = inspect_podcast_feed(rss_url, limit=limit)
        return json.dumps(result, ensure_ascii=False, indent=2)

    @mcp.tool(name="transcribe_media")
    def tool_transcribe_media(
        source: str,
        model: str = "base",
        language: str | None = None,
        format: str = "json",
        transcript_url: str | None = None,
        prefer_feed_transcript: bool = True,
    ) -> str:
        """Transcribe a local audio/video file or direct public media URL using faster-whisper int8 (tiny or base only)."""
        result = transcribe_media(
            source,
            model=model,
            language=language,
            output_format=format,
            transcript_url=transcript_url,
            prefer_feed_transcript=prefer_feed_transcript,
        )
        return json.dumps(result, ensure_ascii=False, indent=2)

    @mcp.tool(name="extract_chapters_and_actions")
    def tool_extract_chapters_and_actions(
        segments: list[dict[str, Any]] | None = None,
        text: str | None = None,
        title: str = "Transcript Digest",
        max_chapters: int = 8,
    ) -> str:
        """Deterministically segment a transcript into chapters, key takeaways, timestamped quotes, action items, and Markdown show notes."""
        result = extract_chapters_and_actions(
            segments=segments,
            text=text,
            title=title,
            max_chapters=max_chapters,
        )
        return json.dumps(result, ensure_ascii=False, indent=2)

    if is_pro_enabled():
        from mediascribe.batch import run_feed_batch_digest

        @mcp.tool(name="run_feed_batch_digest")
        def tool_run_feed_batch_digest(
            feeds_path: str,
            output_dir: str = "./digests",
            max_episodes_per_feed: int = 1,
            max_episodes_total: int = 5,
            model: str = "base",
            category_filter: str | None = None,
            webhook_url: str | None = None,
        ) -> str:
            """[Pro Kit] Batch-process a YAML/JSON podcast feed pack with idempotent GUID state, per-run episode cap, show-notes archive, and optional webhook digest."""
            result = run_feed_batch_digest(
                feeds_path,
                output_dir=output_dir,
                max_episodes_per_feed=max_episodes_per_feed,
                max_episodes_total=max_episodes_total,
                model=model,
                category_filter=category_filter,
                webhook_url=webhook_url,
            )
            return json.dumps(result, ensure_ascii=False, indent=2)

    return mcp


def main() -> None:
    server = create_server()
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
