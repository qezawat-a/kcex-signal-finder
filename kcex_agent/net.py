"""Tiny dependency-free HTTP JSON client (urllib) with proxy support and
region-block detection. Runs in a thread so it can be awaited from asyncio."""
from __future__ import annotations

import asyncio
import gzip
import json
import socket
import urllib.error
import urllib.parse
import urllib.request
import zlib
from typing import Any

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")


class SourceError(Exception):
    """Generic data source failure (network, bad payload, API error)."""


class RateLimited(SourceError):
    """Venue says slow down (KCEX/MEXC code 510, HTTP 429)."""


class RegionBlocked(SourceError):
    """The venue refused us because of our IP/region (HTTP 403/451 + HTML/geo message)."""


BLOCK_MARKERS = (
    "temporarily unavailable for maintenance",  # KCEX geo-block page (served with HTTP 403)
    "front/maintenance",
    "restricted location",
    "block access from your country",
    "not available in your region",
    "unavailable in your country",
    "access denied",
    "forbidden",
)


def detect_block(status: int, body: bytes, content_type: str = "") -> str | None:
    """Return a human readable reason if this response looks like a geo/bot block."""
    text = body[:20000].decode("utf-8", "ignore").lower()
    if status in (403, 451) or ("text/html" in (content_type or "") and status != 200):
        for m in BLOCK_MARKERS:
            if m in text:
                return f"HTTP {status}: '{m}'"
        if status in (403, 451):
            return f"HTTP {status}"
    if status == 200 and "text/html" in (content_type or "") and "maintenance" in text:
        return "HTML maintenance page instead of JSON"
    return None


def _build_opener(proxy: str = "") -> urllib.request.OpenerDirector:
    handlers: list[Any] = []
    if proxy and proxy.strip().lower() in ("direct", "none", "off", "0"):
        # explicit: no proxy at all, ignore HTTPS_PROXY env too
        return urllib.request.build_opener(urllib.request.ProxyHandler({}))
    if proxy:
        p = urllib.parse.urlparse(proxy)
        if p.scheme.startswith("socks"):
            try:
                import socks  # PySocks (pure python, optional)
                from sockshandler import SocksiPyHandler  # type: ignore
            except Exception as e:  # pragma: no cover - optional
                raise SourceError("SOCKS proxy needs `pip install PySocks`") from e
            ptype = socks.SOCKS5 if "5" in p.scheme else socks.SOCKS4
            handlers.append(SocksiPyHandler(ptype, p.hostname, p.port or 1080, True,
                                            p.username, p.password))
        else:
            handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    else:
        # honour system env proxies (HTTPS_PROXY) only if no explicit proxy given
        handlers.append(urllib.request.ProxyHandler())
    return urllib.request.build_opener(*handlers)


class Http:
    def __init__(self, proxy: str = "", timeout: float = 12.0, name: str = "http"):
        self.proxy = proxy
        self.timeout = timeout
        self.name = name
        self._opener = _build_opener(proxy)

    def get_json_sync(self, url: str, params: dict | None = None, headers: dict | None = None,
                      method: str = "GET", body: Any = None) -> Any:
        if params:
            q = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
            url = f"{url}{'&' if '?' in url else '?'}{q}"
        data = None
        h = {"User-Agent": UA, "Accept": "application/json, text/plain, */*",
             "Accept-Encoding": "gzip, deflate", "Accept-Language": "en-US,en;q=0.9"}
        if body is not None:
            data = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
        if headers:
            h.update(headers)
        req = urllib.request.Request(url, data=data, headers=h, method=method)
        try:
            with self._opener.open(req, timeout=self.timeout) as r:
                raw = r.read()
                status, ctype, enc = r.status, r.headers.get("Content-Type", ""), r.headers.get("Content-Encoding", "")
        except urllib.error.HTTPError as e:
            raw = e.read() or b""
            enc = e.headers.get("Content-Encoding", "") if e.headers else ""
            raw = _decode(raw, enc)
            reason = detect_block(e.code, raw, e.headers.get("Content-Type", "") if e.headers else "")
            if reason:
                raise RegionBlocked(f"{self.name}: blocked ({reason}) url={url.split('?')[0]}") from None
            if e.code == 429:
                raise RateLimited(f"{self.name}: HTTP 429 rate limited") from None
            raise SourceError(f"{self.name}: HTTP {e.code} {raw[:200]!r}") from None
        except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError, OSError) as e:
            raise SourceError(f"{self.name}: network error {e}") from None
        raw = _decode(raw, enc)
        reason = detect_block(status, raw, ctype)
        if reason and not raw.lstrip().startswith((b"{", b"[")):
            raise RegionBlocked(f"{self.name}: blocked ({reason})")
        try:
            return json.loads(raw)
        except ValueError:
            raise SourceError(f"{self.name}: non-JSON response ({ctype}) {raw[:120]!r}") from None

    async def get_json(self, url: str, params: dict | None = None, headers: dict | None = None,
                       method: str = "GET", body: Any = None) -> Any:
        return await asyncio.to_thread(self.get_json_sync, url, params, headers, method, body)


def _decode(raw: bytes, enc: str) -> bytes:
    enc = (enc or "").lower()
    try:
        if "gzip" in enc or raw[:2] == b"\x1f\x8b":
            return gzip.decompress(raw)
        if "deflate" in enc:
            return zlib.decompress(raw)
    except Exception:
        return raw
    return raw


def post_json_sync(url: str, body: Any, headers: dict | None = None, timeout: float = 30.0,
                   proxy: str = "") -> Any:
    """POST helper for Telegram/Slack/LLM."""
    h = Http(proxy=proxy, timeout=timeout, name=urllib.parse.urlparse(url).hostname or "post")
    return h.get_json_sync(url, headers=headers, method="POST", body=body)
