"""Hardened SSRF-safe pinned-IP HTTP/HTTPS client, fail-closed robots.txt checker, and streaming download guard."""

from __future__ import annotations

import concurrent.futures
import http.client
import ipaddress
import json
import socket
import ssl
import time
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

USER_AGENT = "MediaScribeBot/1.0 (+https://github.com/Leet-Publishing-Inc/mediascribe-core)"
DEFAULT_MAX_FEED_BYTES = 25 * 1024 * 1024  # 25 MB (bounded post-decompression)
DEFAULT_MAX_MEDIA_BYTES = 150 * 1024 * 1024  # 150 MB
DEFAULT_MAX_TRANSCRIPT_BYTES = 20 * 1024 * 1024  # 20 MB
DEFAULT_DNS_TIMEOUT = 5.0
DEFAULT_CONNECT_TIMEOUT = 10.0
DEFAULT_READ_TIMEOUT = 60.0
DEFAULT_MAX_REDIRECTS = 10

# Extra IANA special-use IPv4 networks beyond stdlib is_private/is_loopback/is_link_local/is_reserved/is_multicast
_BLOCKED_IPV4_NETS = (
    ipaddress.ip_network("0.0.0.0/8"),  # "This host"
    ipaddress.ip_network("10.0.0.0/8"),  # RFC1918
    ipaddress.ip_network("100.64.0.0/10"),  # CGNAT RFC6598
    ipaddress.ip_network("127.0.0.0/8"),  # Loopback
    ipaddress.ip_network("169.254.0.0/16"),  # Link-local + Cloud metadata 169.254.169.254
    ipaddress.ip_network("172.16.0.0/12"),  # RFC1918
    ipaddress.ip_network("192.0.0.0/24"),  # IETF Protocol Assignments
    ipaddress.ip_network("192.0.2.0/24"),  # TEST-NET-1
    ipaddress.ip_network("192.88.99.0/24"),  # 6to4 Relay Anycast
    ipaddress.ip_network("192.168.0.0/16"),  # RFC1918
    ipaddress.ip_network("198.18.0.0/15"),  # Benchmarking
    ipaddress.ip_network("198.51.100.0/24"),  # TEST-NET-2
    ipaddress.ip_network("203.0.113.0/24"),  # TEST-NET-3
    ipaddress.ip_network("224.0.0.0/4"),  # Multicast
    ipaddress.ip_network("240.0.0.0/4"),  # Reserved / Future
    ipaddress.ip_network("255.255.255.255/32"),  # Limited broadcast
)

_BLOCKED_IPV6_NETS = (
    ipaddress.ip_network("::/128"),  # Unspecified
    ipaddress.ip_network("::1/128"),  # Loopback
    ipaddress.ip_network("::ffff:0:0/96"),  # IPv4-mapped (inspected via ipv4_mapped too, always blocked if non-public)
    ipaddress.ip_network("64:ff9b::/96"),  # NAT64 well-known prefix
    ipaddress.ip_network("64:ff9b:1::/48"),  # NAT64 local-use
    ipaddress.ip_network("100::/64"),  # Discard-Only
    ipaddress.ip_network("2001::/32"),  # Teredo
    ipaddress.ip_network("2001:2::/48"),  # Benchmarking
    ipaddress.ip_network("2001:db8::/32"),  # Documentation
    ipaddress.ip_network("2002::/16"),  # 6to4
    ipaddress.ip_network("fc00::/7"),  # ULA
    ipaddress.ip_network("fe80::/10"),  # Link-local
    ipaddress.ip_network("fec0::/10"),  # Site-local deprecated
    ipaddress.ip_network("ff00::/8"),  # Multicast
)


class SSRFError(ValueError):
    """Raised when a URL, hostname, or resolved IP violates SSRF policy."""


class RobotsDisallowedError(PermissionError):
    """Raised when robots.txt disallows access or fails closed on error."""


class DownloadTooLargeError(ValueError):
    """Raised when response body exceeds max_bytes."""


class NetworkTimeoutError(TimeoutError):
    """Raised when DNS, connect, or total body read exceeds deadline."""


def is_ip_blocked(ip_str: str) -> bool:
    """Return True if an IP address (IPv4 or IPv6, including hex/dotted IPv4-mapped) is non-public/blocked."""
    try:
        # Strip IPv6 zone ID (e.g. fe80::1%en0)
        clean = ip_str.split("%", 1)[0].strip("[]")
        ip_obj = ipaddress.ip_address(clean)
    except ValueError:
        return True

    if isinstance(ip_obj, ipaddress.IPv4Address):
        if not ip_obj.is_global:
            return True
        return any(ip_obj in net for net in _BLOCKED_IPV4_NETS)

    # IPv6 handling: unwrap IPv4-mapped, 6to4, Teredo, NAT64
    if ip_obj.ipv4_mapped is not None:
        return True  # Block all IPv4-mapped IPv6 literals/answers outright (strictest SSRF posture)
    if ip_obj.sixtofour is not None:
        return True
    if ip_obj.teredo is not None:
        return True
    if not ip_obj.is_global:
        return True
    return any(ip_obj in net for net in _BLOCKED_IPV6_NETS)


def validate_url_syntax(url: str) -> tuple[str, str, int, str]:
    """Validate URL scheme and host; returns (scheme, hostname, port, path_and_query)."""
    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise SSRFError(f"Unsupported URL scheme: {scheme!r} (only http/https allowed)")
    if parsed.username or parsed.password:
        raise SSRFError("URLs with embedded credentials are not allowed")
    hostname = parsed.hostname
    if not hostname:
        raise SSRFError("URL is missing a hostname")
    host_lower = hostname.lower().rstrip(".")
    if host_lower in ("localhost", "localhost.localdomain") or host_lower.endswith(".localhost") or host_lower.endswith(".internal"):
        raise SSRFError(f"Blocked local hostname: {hostname!r}")
    port = parsed.port or (443 if scheme == "https" else 80)
    if not (1 <= port <= 65535):
        raise SSRFError(f"Invalid port: {port}")
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"
    return scheme, hostname, port, path


def resolve_and_validate_host(
    hostname: str,
    port: int,
    *,
    dns_timeout: float = DEFAULT_DNS_TIMEOUT,
    allow_private: bool = False,
) -> tuple[str, int]:
    """Resolve hostname with a hard timeout, validate EVERY IP against SSRF rules, and return (pinned_ip, address_family)."""
    # Check literal IP directly first
    try:
        ip_literal = ipaddress.ip_address(hostname.split("%", 1)[0].strip("[]"))
        if not allow_private and is_ip_blocked(str(ip_literal)):
            raise SSRFError(f"Blocked non-public IP literal: {hostname}")
        family = socket.AF_INET6 if isinstance(ip_literal, ipaddress.IPv6Address) else socket.AF_INET
        return str(ip_literal), family
    except ValueError:
        pass

    def _lookup() -> list[tuple[Any, ...]]:
        return socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(_lookup)
        try:
            infos = future.result(timeout=dns_timeout)
        except concurrent.futures.TimeoutError as exc:
            raise NetworkTimeoutError(f"DNS lookup timed out after {dns_timeout}s for {hostname}") from exc
        except socket.gaierror as exc:
            raise SSRFError(f"DNS resolution failed for {hostname}: {exc}") from exc

    if not infos:
        raise SSRFError(f"DNS resolution returned no addresses for {hostname}")

    validated: list[tuple[str, int]] = []
    for family, _socktype, _proto, _canonname, sockaddr in infos:
        ip_str = str(sockaddr[0])
        if not allow_private and is_ip_blocked(ip_str):
            raise SSRFError(f"Hostname {hostname!r} resolved to blocked IP {ip_str}")
        validated.append((ip_str, family))

    # Prefer IPv4 when both IPv4 and IPv6 exist for widest compatibility
    for ip_str, family in validated:
        if family == socket.AF_INET:
            return ip_str, family
    return validated[0]


class _PinnedHTTPConnection(http.client.HTTPConnection):
    """HTTPConnection that dials a pre-validated pinned IP instead of re-resolving DNS."""

    def __init__(self, pinned_ip: str, original_host: str, port: int, timeout: float) -> None:
        super().__init__(original_host, port=port, timeout=timeout)
        self._pinned_ip = pinned_ip

    def connect(self) -> None:
        self.sock = socket.create_connection((self._pinned_ip, self.port), self.timeout)


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPSConnection that dials a pre-validated pinned IP while enforcing TLS SNI + cert hostname check."""

    def __init__(
        self,
        pinned_ip: str,
        original_host: str,
        port: int,
        timeout: float,
        ssl_context: ssl.SSLContext,
    ) -> None:
        super().__init__(original_host, port=port, timeout=timeout, context=ssl_context)
        self._pinned_ip = pinned_ip
        self._original_host = original_host
        self._ssl_context = ssl_context

    def connect(self) -> None:
        raw_sock = socket.create_connection((self._pinned_ip, self.port), self.timeout)
        try:
            self.sock = self._ssl_context.wrap_socket(raw_sock, server_hostname=self._original_host)
        except Exception:
            raw_sock.close()
            raise


def _make_ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    ctx.check_hostname = True
    ctx.verify_mode = ssl.CERT_REQUIRED
    return ctx


@dataclass
class FetchResponse:
    url: str
    final_url: str
    status: int
    headers: dict[str, str]
    body: bytes
    pinned_ip: str


def _single_pinned_request(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body_bytes: bytes | None = None,
    max_bytes: int = DEFAULT_MAX_FEED_BYTES,
    dns_timeout: float = DEFAULT_DNS_TIMEOUT,
    connect_timeout: float = DEFAULT_CONNECT_TIMEOUT,
    read_timeout: float = DEFAULT_READ_TIMEOUT,
    allow_private: bool = False,
    dest_path: Path | None = None,
) -> tuple[FetchResponse, str | None]:
    """Execute one pinned-IP HTTP/HTTPS hop. Returns (FetchResponse, redirect_location_or_None)."""
    scheme, hostname, port, path = validate_url_syntax(url)
    pinned_ip, _family = resolve_and_validate_host(
        hostname,
        port,
        dns_timeout=dns_timeout,
        allow_private=allow_private,
    )

    req_headers = {
        "User-Agent": USER_AGENT,
        "Accept": "*/*",
        "Accept-Encoding": "identity" if dest_path is not None else "gzip, identity",
        "Connection": "close",
    }
    if headers:
        req_headers.update(headers)
    if body_bytes is not None and "Content-Length" not in req_headers:
        req_headers["Content-Length"] = str(len(body_bytes))

    if scheme == "https":
        conn: http.client.HTTPConnection = _PinnedHTTPSConnection(
            pinned_ip, hostname, port, connect_timeout, _make_ssl_context()
        )
    else:
        conn = _PinnedHTTPConnection(pinned_ip, hostname, port, connect_timeout)

    deadline = time.monotonic() + read_timeout
    try:
        conn.request(method, path, body=body_bytes, headers=req_headers)
        resp = conn.getresponse()
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        status = resp.status

        if status in (301, 302, 303, 307, 308) and "location" in resp_headers:
            location = urljoin(url, resp_headers["location"])
            return (
                FetchResponse(
                    url=url,
                    final_url=url,
                    status=status,
                    headers=resp_headers,
                    body=b"",
                    pinned_ip=pinned_ip,
                ),
                location,
            )

        content_len_hdr = resp_headers.get("content-length")
        if content_len_hdr is not None:
            try:
                declared = int(content_len_hdr)
                if declared > max_bytes:
                    raise DownloadTooLargeError(
                        f"Declared Content-Length {declared} exceeds limit {max_bytes} bytes"
                    )
            except ValueError:
                pass

        total = 0
        raw_total = 0
        is_gzip = resp_headers.get("content-encoding", "").strip().lower() == "gzip" and dest_path is None
        decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS) if is_gzip else None
        chunks: list[bytes] = []
        file_handle = dest_path.open("wb") if dest_path is not None else None
        try:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise NetworkTimeoutError(f"Body read exceeded {read_timeout}s deadline for {url}")
                if conn.sock is not None:
                    conn.sock.settimeout(min(connect_timeout, remaining))
                chunk = resp.read(65536)
                if not chunk:
                    break
                raw_total += len(chunk)
                if raw_total > max_bytes:
                    raise DownloadTooLargeError(
                        f"Response body exceeded limit {max_bytes} bytes for {url}"
                    )
                if decompressor is not None:
                    out = decompressor.decompress(chunk, max_bytes - total + 1)
                    total += len(out)
                    if total > max_bytes or decompressor.unconsumed_tail:
                        raise DownloadTooLargeError(
                            f"Decompressed response body exceeded limit {max_bytes} bytes for {url}"
                        )
                    if out:
                        chunks.append(out)
                else:
                    total += len(chunk)
                    if total > max_bytes:
                        raise DownloadTooLargeError(
                            f"Response body exceeded limit {max_bytes} bytes for {url}"
                        )
                    if file_handle is not None:
                        file_handle.write(chunk)
                    else:
                        chunks.append(chunk)
            if decompressor is not None:
                tail = decompressor.flush(max_bytes - total + 1)
                total += len(tail)
                if total > max_bytes:
                    raise DownloadTooLargeError(
                        f"Decompressed response body exceeded limit {max_bytes} bytes for {url}"
                    )
                if tail:
                    chunks.append(tail)
        except Exception:
            if file_handle is not None:
                file_handle.close()
                if dest_path is not None and dest_path.exists():
                    dest_path.unlink(missing_ok=True)
            raise
        finally:
            if file_handle is not None and not file_handle.closed:
                file_handle.close()

        return (
            FetchResponse(
                url=url,
                final_url=url,
                status=status,
                headers=resp_headers,
                body=b"" if dest_path is not None else b"".join(chunks),
                pinned_ip=pinned_ip,
            ),
            None,
        )
    except (socket.timeout, TimeoutError) as exc:
        raise NetworkTimeoutError(f"Network timeout accessing {url}: {exc}") from exc
    finally:
        conn.close()


class RobotsCache:
    """In-memory per-origin fail-closed robots.txt cache."""

    def __init__(self) -> None:
        self._parsers: dict[str, RobotFileParser | bool] = {}

    def check_allowed(
        self,
        url: str,
        *,
        dns_timeout: float = DEFAULT_DNS_TIMEOUT,
        connect_timeout: float = DEFAULT_CONNECT_TIMEOUT,
        read_timeout: float = 10.0,
        allow_private: bool = False,
    ) -> bool:
        """Fail-closed robots.txt check.

        - HTTP 200..299: parsed with urllib.robotparser.RobotFileParser.
        - HTTP 404 or 410 (or other 4xx except 429): allow per RFC 9309.
        - HTTP 429, 5xx, timeout, SSL/network error, SSRF error: FAIL CLOSED (return False).
        """
        scheme, hostname, port, _path = validate_url_syntax(url)
        default_port = 443 if scheme == "https" else 80
        origin = f"{scheme}://{hostname}" if port == default_port else f"{scheme}://{hostname}:{port}"

        cached = self._parsers.get(origin)
        if cached is not None:
            if isinstance(cached, bool):
                return cached
            return cached.can_fetch(USER_AGENT, url)

        robots_url = f"{origin}/robots.txt"
        try:
            current = robots_url
            resp: FetchResponse | None = None
            for _ in range(DEFAULT_MAX_REDIRECTS + 1):
                resp, loc = _single_pinned_request(
                    current,
                    method="GET",
                    max_bytes=512 * 1024,
                    dns_timeout=dns_timeout,
                    connect_timeout=connect_timeout,
                    read_timeout=read_timeout,
                    allow_private=allow_private,
                )
                if loc is None:
                    break
                current = loc
            else:
                # Too many redirects on robots.txt -> fail closed
                self._parsers[origin] = False
                return False
        except Exception:
            # Fail closed on network, timeout, TLS, or SSRF errors
            self._parsers[origin] = False
            return False

        assert resp is not None
        if 200 <= resp.status < 300:
            rp = RobotFileParser()
            rp.set_url(robots_url)
            rp.parse(resp.body.decode("utf-8", errors="replace").splitlines())
            self._parsers[origin] = rp
            return rp.can_fetch(USER_AGENT, url)

        if 400 <= resp.status < 500 and resp.status != 429:
            self._parsers[origin] = True
            return True

        # 429, 5xx, or unexpected status -> fail closed
        self._parsers[origin] = False
        return False


_DEFAULT_ROBOTS_CACHE = RobotsCache()


def safe_fetch(
    url: str,
    *,
    max_bytes: int = DEFAULT_MAX_FEED_BYTES,
    respect_robots: bool = True,
    robots_cache: RobotsCache | None = None,
    headers: dict[str, str] | None = None,
    dns_timeout: float = DEFAULT_DNS_TIMEOUT,
    connect_timeout: float = DEFAULT_CONNECT_TIMEOUT,
    read_timeout: float = DEFAULT_READ_TIMEOUT,
    max_redirects: int = DEFAULT_MAX_REDIRECTS,
    allow_private: bool = False,
    dest_path: Path | None = None,
) -> FetchResponse:
    """Fetch a public URL with SSRF protection, pinned-IP TLS, fail-closed robots.txt on every hop, and byte cap."""
    cache = robots_cache or _DEFAULT_ROBOTS_CACHE
    current_url = url

    for _hop in range(max_redirects + 1):
        validate_url_syntax(current_url)
        if respect_robots:
            allowed = cache.check_allowed(
                current_url,
                dns_timeout=dns_timeout,
                connect_timeout=connect_timeout,
                allow_private=allow_private,
            )
            if not allowed:
                raise RobotsDisallowedError(f"robots.txt disallows (or failed closed for) {current_url}")

        resp, redirect_target = _single_pinned_request(
            current_url,
            method="GET",
            headers=headers,
            max_bytes=max_bytes,
            dns_timeout=dns_timeout,
            connect_timeout=connect_timeout,
            read_timeout=read_timeout,
            allow_private=allow_private,
            dest_path=dest_path,
        )
        if redirect_target is None:
            resp.url = url
            resp.final_url = current_url
            return resp
        current_url = redirect_target

    raise SSRFError(f"Exceeded max redirects ({max_redirects}) for {url}")


def safe_post_json(
    url: str,
    payload: dict[str, Any],
    *,
    dns_timeout: float = DEFAULT_DNS_TIMEOUT,
    connect_timeout: float = DEFAULT_CONNECT_TIMEOUT,
    read_timeout: float = 15.0,
    allow_private: bool = False,
) -> FetchResponse:
    """SSRF-safe pinned-IP JSON POST for webhooks (Slack/Discord/generic). Does not follow redirects."""
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    resp, redirect_target = _single_pinned_request(
        url,
        method="POST",
        headers={"Content-Type": "application/json"},
        body_bytes=body,
        max_bytes=1024 * 1024,
        dns_timeout=dns_timeout,
        connect_timeout=connect_timeout,
        read_timeout=read_timeout,
        allow_private=allow_private,
    )
    if redirect_target is not None:
        raise SSRFError("Webhook POST refused to follow redirect")
    return resp
