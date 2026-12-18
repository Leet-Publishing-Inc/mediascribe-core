# MediaScribe Core (MIT)

[![MediaScribe MCP server](https://glama.ai/mcp/servers/Leet-Publishing-Inc/mediascribe-core/badges/score.svg)](https://glama.ai/mcp/servers/Leet-Publishing-Inc/mediascribe-core)

Local audio & podcast transcription, public podcast RSS feed inspection, and deterministic chapter/action-item digest MCP server and CLI. Runs locally with `faster-whisper` (`int8`, `tiny` and `base` models only), with **zero external API keys and zero social scraping**.

**Following more than one show?** The [MediaScribe Pro Kit](https://mediascribe-site-production.up.railway.app) watches a list of podcast feeds, transcribes each new episode once, and posts the digest to Slack or Discord. From $29, one payment, 14-day refund.

## What's Included (MIT Core)

- **`inspect_podcast_feed`**: Parses public podcast RSS/Atom feeds via a hardened SSRF-safe pinned-IP client with fail-closed `robots.txt` compliance. Extracts audio enclosures and publisher-supplied Podcasting 2.0 `<podcast:transcript>` links when present.
- **`transcribe_media`**: Transcribes local audio/video files (`.mp3`, `.m4a`, `.wav`, `.ogg`, `.mp4`) or direct public media URLs using `faster-whisper` (`int8`, `beam_size=1`, `tiny` or `base` only; `small`/larger models are excluded). When a feed publishes its own `<podcast:transcript>` (SRT/VTT/JSON/TXT), MediaScribe can fetch and parse that publisher transcript directly; otherwise it transcribes the audio locally.
- **`extract_chapters_and_actions`**: Deterministic, zero-API-key analyzer that segments transcripts into timestamped chapters, key takeaways, notable quotes, action items, and Markdown show notes.
- **`feeds/sample-3.yaml`**: 3 public tech/AI/business podcast RSS feeds (`Talk Python To Me`, `Practical AI`, `Acquired`), verified 2026-12-11 (2/2 consecutive GitHub runner passes).

## Measured Runner Performance (`ubuntu-latest`, Runs `48802312953` & `48803088664`)

- **Local `faster-whisper base int8` (`cpu_threads=2`, clean-unzip install, runs `48802312953` & `48803088664`):** Decoded a real 8.96-minute NPR *The Indicator* episode (`537.5s`) at **12.9x to 25.25x real time on a 9-minute English podcast on 2 cores** (`21.3s to 41.7s`, `164` segments).
- **Publisher `<podcast:transcript>` fast-path (run `48803088664`):** Fetched, parsed, and extracted 8 chapters + 8 action items from a 62.75-minute *Talk Python To Me* episode (`3,765.1s`) in **`0.30s`**.

## Model Weights & Offline Usage

- **The release ZIP carries zero model weights** (source + tests only).
- On first non-Docker transcription run, `faster-whisper` downloads CTranslate2 `int8` weights (`base` ~150 MB or `tiny` ~75 MB) from **Hugging Face** (`Systran/faster-whisper-base` / `Systran/faster-whisper-tiny`). Network access is required once to populate the cache.
- For offline execution after caching weights in `MEDIASCRIBE_MODEL_DIR`, set `MEDIASCRIBE_LOCAL_FILES_ONLY=1`.

## Security Controls

- **SSRF & DNS-rebinding hardened:** Pinned-IP HTTP/HTTPS client with TLS SNI verification; blocks loopback, RFC1918, link-local, cloud metadata (`169.254.169.254`), IPv6 ULA, IPv4-mapped IPv6 (`::ffff:7f00:1`), NAT64, 6to4, and IANA special-use ranges on every redirect hop.
- **Fail-closed `robots.txt`:** Network, timeout, 429, and 5xx errors on `robots.txt` fail closed.
- **Bounded downloads & decompression:** 25 MB decompressed RSS cap (zip-bomb protected), 150 MB media cap, and hard DNS/connect/read deadlines.

## Quick Start (Install from Source)

Requires Python 3.10+.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install .
```

### Run via CLI

```bash
# Inspect a public podcast RSS feed
mediascribe inspect https://talkpython.fm/episodes/rss --limit 3

# Transcribe a local file (or direct public audio URL)
mediascribe transcribe ./sample.mp3 --model base --format srt --out ./sample.srt

# Generate deterministic chapters, quotes, and action items
mediascribe transcribe ./sample.mp3 --model base --format json > transcript.json
mediascribe digest transcript.json --title "Episode Notes" --markdown
```

### Run as an MCP Server (Claude Desktop / Cursor / Windsurf)

Add to your MCP client config:

```json
{
  "mcpServers": {
    "mediascribe": {
      "command": "/absolute/path/to/.venv/bin/mediascribe-mcp"
    }
  }
}
```

## Try It on Glama

MediaScribe Core is listed on [Glama's MCP Server Directory](https://glama.ai/mcp/servers/Leet-Publishing-Inc/mediascribe-core), where you can:

- Browse all three MCP tools (`inspect_podcast_feed`, `transcribe_media`, `extract_chapters_and_actions`) and check its quality score.
- Test the server online using Glama's [MCP Inspector](https://glama.ai/mcp/inspector) before installing it locally.

## MediaScribe Pro Kits (Optional Paid Add-On)

Full details & checkout: **[https://mediascribe-site-production.up.railway.app](https://mediascribe-site-production.up.railway.app)**, sold by **RealSpeak.ai (Leet Publishing, Inc.)** (statement descriptor `REALSPEAKAI`), with a plain **14-day no-questions-asked full refund**:

- **`run_feed_batch_digest`** MCP tool & `mediascribe batch` CLI with atomic per-feed GUID state (never double-transcribes), per-run episode budget cap (`--max-episodes-total`, default 5), and Slack/Discord webhook delivery
- **Indie Pro Kit ($29 one-time, 1 user):** 25 verified podcast feeds (`feeds/indie-25.yaml`, 8 with publisher `<podcast:transcript>`, verified 2026-12-11), `docker/Dockerfile` + `docker/docker-compose.yml` (bakes Hugging Face `base int8` weights into your local Docker image at build time), and daily GitHub Actions workflow
- **Team Pro Kit ($79 one-time, up to 10 seats):** 47 verified podcast feeds (`feeds/team-47.yaml`, 8 with publisher `<podcast:transcript>`, verified 2026-12-11), multi-category matrix GitHub Actions workflow, and container/Apify Actor Dockerfile template

## License

MIT. Copyright (c) 2026 Leet Publishing, Inc.
