"""SSRF, pinned-IP, fail-closed robots.txt, and download-limit tests for mediascribe.net."""

from __future__ import annotations

import gzip
import http.server
import threading
from pathlib import Path

import pytest

from mediascribe.net import (
    DownloadTooLargeError,
    RobotsCache,
    RobotsDisallowedError,
    SSRFError,
    is_ip_blocked,
    safe_fetch,
    safe_post_json,
    validate_url_syntax,
)


@pytest.mark.parametrize(
    "ip_str",
    [
        "127.0.0.1",
        "127.255.255.254",
        "0.0.0.0",
        "10.0.0.1",
        "172.16.0.1",
        "192.168.1.1",
        "169.254.169.254",
        "100.64.0.1",
        "192.0.2.1",
        "198.18.0.1",
        "224.0.0.1",
        "240.0.0.1",
        "255.255.255.255",
        "::1",
        "::",
        "fc00::1",
        "fd12:3456:789a::1",
        "fe80::1",
        "fe80::1%en0",
        "::ffff:127.0.0.1",
        "::ffff:7f00:1",
        "::ffff:169.254.169.254",
        "::ffff:a9fe:a9fe",
        "64:ff9b::127.0.0.1",
        "2002:7f00:0001::",
        "2001:db8::1",
        "ff02::1",
        "not-an-ip",
    ],
)
def test_blocks_non_public_ips(ip_str: str) -> None:
    assert is_ip_blocked(ip_str) is True


@pytest.mark.parametrize("ip_str", ["1.1.1.1", "8.8.8.8", "93.184.216.34", "2606:4700:4700::1111"])
def test_allows_public_ips(ip_str: str) -> None:
    assert is_ip_blocked(ip_str) is False


@pytest.mark.parametrize(
    "bad_url",
    [
        "file:///etc/passwd",
        "ftp://example.com/file.mp3",
        "http://user:pass@example.com/feed.xml",
        "http://localhost/admin",
        "http://sub.localhost/feed",
        "http://metadata.google.internal/computeMetadata/v1/",
        "http://127.0.0.1/secret",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]/secret",
        "http://[::ffff:7f00:1]/secret",
    ],
)
def test_safe_fetch_rejects_ssrf_urls(bad_url: str) -> None:
    with pytest.raises(SSRFError):
        safe_fetch(bad_url, respect_robots=False)


def test_validate_url_syntax_parses_valid_https() -> None:
    scheme, host, port, path = validate_url_syntax("https://example.com/podcast/feed?x=1")
    assert (scheme, host, port, path) == ("https", "example.com", 443, "/podcast/feed?x=1")


def _start_test_server(handler_cls: type[http.server.BaseHTTPRequestHandler]) -> tuple[http.server.ThreadingHTTPServer, int]:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port


def test_pinned_http_robots_fail_closed_and_max_bytes(tmp_path: Path) -> None:
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def do_GET(self) -> None:
            if self.path == "/robots.txt":
                body = b"User-agent: *\nDisallow: /blocked\n"
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path == "/ok":
                body = b"hello-mediascribe"
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path == "/large":
                body = b"A" * 4096
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            payload = self.rfile.read(length)
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    srv, port = _start_test_server(Handler)
    try:
        cache = RobotsCache()
        # Allowed path succeeds when allow_private=True (test harness only)
        resp = safe_fetch(f"http://127.0.0.1:{port}/ok", robots_cache=cache, allow_private=True)
        assert resp.status == 200
        assert resp.body == b"hello-mediascribe"
        assert resp.pinned_ip == "127.0.0.1"

        # Disallowed path raises RobotsDisallowedError
        with pytest.raises(RobotsDisallowedError):
            safe_fetch(f"http://127.0.0.1:{port}/blocked", robots_cache=cache, allow_private=True)

        # Streaming max_bytes guard rejects oversized body and cleans up partial file
        dest = tmp_path / "too_big.bin"
        with pytest.raises(DownloadTooLargeError):
            safe_fetch(
                f"http://127.0.0.1:{port}/large",
                max_bytes=512,
                robots_cache=cache,
                allow_private=True,
                dest_path=dest,
            )
        assert not dest.exists()

        # Default allow_private=False MUST block 127.0.0.1 for both GET and webhook POST
        with pytest.raises(SSRFError):
            safe_fetch(f"http://127.0.0.1:{port}/ok", respect_robots=False)
        with pytest.raises(SSRFError):
            safe_post_json(f"http://127.0.0.1:{port}/hook", {"text": "blocked"})

        # Webhook POST succeeds when allow_private=True
        post_resp = safe_post_json(f"http://127.0.0.1:{port}/hook", {"text": "ok"}, allow_private=True)
        assert post_resp.status == 200
    finally:
        srv.shutdown()
        srv.server_close()


def test_robots_500_fails_closed() -> None:
    class FailingRobotsHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def do_GET(self) -> None:
            self.send_response(503)
            self.end_headers()

    srv, port = _start_test_server(FailingRobotsHandler)
    try:
        cache = RobotsCache()
        with pytest.raises(RobotsDisallowedError):
            safe_fetch(f"http://127.0.0.1:{port}/feed.xml", robots_cache=cache, allow_private=True)
    finally:
        srv.shutdown()
        srv.server_close()


def test_gzip_decompression_and_zip_bomb_cap() -> None:
    small_gz = gzip.compress(b"compressed-feed-ok")
    bomb_gz = gzip.compress(b"Z" * 16384)  # Compresses to <100 bytes, expands to 16KB

    class GzipHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def do_GET(self) -> None:
            if self.path == "/robots.txt":
                self.send_response(404)
                self.end_headers()
                return
            payload = small_gz if self.path == "/ok.xml" else bomb_gz
            self.send_response(200)
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    srv, port = _start_test_server(GzipHandler)
    try:
        cache = RobotsCache()
        ok = safe_fetch(f"http://127.0.0.1:{port}/ok.xml", max_bytes=1024, robots_cache=cache, allow_private=True)
        assert ok.body == b"compressed-feed-ok"
        with pytest.raises(DownloadTooLargeError):
            safe_fetch(f"http://127.0.0.1:{port}/bomb.xml", max_bytes=1024, robots_cache=cache, allow_private=True)
    finally:
        srv.shutdown()
        srv.server_close()
