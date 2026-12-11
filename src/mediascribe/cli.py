"""CLI entrypoint for MediaScribe (`mediascribe inspect|transcribe|digest|batch|mcp|version`)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from mediascribe import __version__
from mediascribe.digest import extract_chapters_and_actions
from mediascribe.edition import get_edition, is_pro_enabled
from mediascribe.feeds import inspect_podcast_feed
from mediascribe.transcribe import ALLOWED_FORMATS, ALLOWED_MODELS, transcribe_media


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mediascribe",
        description="Local audio & podcast transcription, RSS inspector, and chapter/action-item digest CLI + MCP server.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("version", help="Print version and active edition")
    sub.add_parser("mcp", help="Run the MediaScribe MCP stdio server")

    p_inspect = sub.add_parser("inspect", help="Inspect a public podcast RSS/Atom feed")
    p_inspect.add_argument("rss_url", help="Public podcast RSS or Atom feed URL")
    p_inspect.add_argument("--limit", type=int, default=10, help="Max episodes to return (default: 10)")

    p_tx = sub.add_parser("transcribe", help="Transcribe a local media file or public audio/video URL")
    p_tx.add_argument("source", help="Local audio/video path or public http(s) media URL")
    p_tx.add_argument("--model", choices=ALLOWED_MODELS, default="base", help="Whisper int8 model (tiny or base only)")
    p_tx.add_argument("--language", default=None, help="Optional ISO-639-1 language code (e.g. en)")
    p_tx.add_argument("--format", choices=ALLOWED_FORMATS, default="json", help="Output format")
    p_tx.add_argument("--transcript-url", default=None, help="Optional <podcast:transcript> fast-path URL")
    p_tx.add_argument("--no-feed-transcript", action="store_true", help="Force local Whisper even if transcript-url is passed")
    p_tx.add_argument("--cpu-threads", type=int, default=1, help="CPU threads for faster-whisper (default: 1)")
    p_tx.add_argument("--out", default=None, help="Write formatted transcript to file instead of stdout JSON")

    p_digest = sub.add_parser("digest", help="Extract chapters, quotes, action items, and Markdown from a transcript JSON/TXT file")
    p_digest.add_argument("input_path", help="Path to JSON output from `mediascribe transcribe` or plain text file")
    p_digest.add_argument("--title", default="Transcript Digest", help="Title for show notes")
    p_digest.add_argument("--max-chapters", type=int, default=8, help="Max topic chapters (default: 8)")
    p_digest.add_argument("--markdown", action="store_true", help="Print Markdown instead of JSON")

    p_batch = sub.add_parser("batch", help="[Pro Kit] Run scheduled batch digest over a YAML/JSON podcast feed pack")
    p_batch.add_argument("feeds_path", help="Path to YAML/JSON feed pack (e.g. feeds/indie-25.yaml)")
    p_batch.add_argument("--output-dir", default="./digests", help="Output directory (default: ./digests)")
    p_batch.add_argument("--state-dir", default=".mediascribe/state", help="Per-feed GUID state dir")
    p_batch.add_argument("--max-episodes", type=int, default=1, help="Max new episodes per feed (default: 1)")
    p_batch.add_argument("--max-episodes-total", type=int, default=5, help="Hard cap on total new episodes per run to bound CPU/CI minutes (default: 5)")
    p_batch.add_argument("--model", choices=ALLOWED_MODELS, default="base", help="Whisper int8 model")
    p_batch.add_argument("--category", default=None, help="Filter feeds by category")
    p_batch.add_argument("--webhook-url", default=None, help="Optional Slack/Discord webhook URL")
    p_batch.add_argument("--cpu-threads", type=int, default=1, help="CPU threads for faster-whisper")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command == "version":
        print(json.dumps({"version": __version__, "edition": get_edition()}, indent=2))
        return 0

    if args.command == "mcp":
        from mediascribe.server import main as run_mcp

        run_mcp()
        return 0

    if args.command == "inspect":
        result = inspect_podcast_feed(args.rss_url, limit=args.limit)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    if args.command == "transcribe":
        result = transcribe_media(
            args.source,
            model=args.model,
            language=args.language,
            output_format=args.format,
            transcript_url=args.transcript_url,
            prefer_feed_transcript=not args.no_feed_transcript,
            cpu_threads=args.cpu_threads,
        )
        if args.out:
            Path(args.out).write_text(result["formatted"], encoding="utf-8")
            summary = {k: v for k, v in result.items() if k not in ("segments", "formatted", "text")}
            summary["out"] = args.out
            print(json.dumps(summary, ensure_ascii=False, indent=2))
        else:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    if args.command == "digest":
        raw = Path(args.input_path).read_text(encoding="utf-8")
        segments = None
        text = None
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict) and isinstance(parsed.get("segments"), list):
                segments = parsed["segments"]
                text = parsed.get("text")
            elif isinstance(parsed, list):
                segments = parsed
            else:
                text = raw
        except json.JSONDecodeError:
            text = raw
        result = extract_chapters_and_actions(
            segments=segments,
            text=text,
            title=args.title,
            max_chapters=args.max_chapters,
        )
        if args.markdown:
            print(result["markdown"])
        else:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    if args.command == "batch":
        if not is_pro_enabled():
            print(
                "Error: `mediascribe batch` requires the MediaScribe Pro Kit "
                "(pro-kit.json + MEDIASCRIBE_EDITION=pro).",
                file=sys.stderr,
            )
            return 2
        from mediascribe.batch import run_feed_batch_digest

        result = run_feed_batch_digest(
            args.feeds_path,
            output_dir=args.output_dir,
            state_dir=args.state_dir,
            max_episodes_per_feed=args.max_episodes,
            max_episodes_total=args.max_episodes_total,
            model=args.model,
            category_filter=args.category,
            webhook_url=args.webhook_url,
            cpu_threads=args.cpu_threads,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
