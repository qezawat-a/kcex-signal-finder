"""Minimal dependency-free asyncio HTTP/1.1 + WebSocket (RFC 6455) server.
Small on purpose so it runs everywhere (Termux, Railway, a Raspberry Pi)."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import struct
import urllib.parse
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

log = logging.getLogger("kcex.http")
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_BODY = 2 * 1024 * 1024


@dataclass
class Request:
    method: str
    path: str
    query: dict[str, str]
    headers: dict[str, str]
    body: bytes = b""
    client: str = ""
    params: dict[str, str] = field(default_factory=dict)

    def json(self) -> Any:
        if not self.body:
            return {}
        try:
            return json.loads(self.body)
        except ValueError:
            return {}


@dataclass
class Response:
    status: int = 200
    body: Any = None
    headers: dict[str, str] = field(default_factory=dict)
    content_type: str = "application/json"

    def encode(self) -> bytes:
        if isinstance(self.body, (bytes, bytearray)):
            return bytes(self.body)
        if isinstance(self.body, str) and self.content_type != "application/json":
            return self.body.encode()
        return json.dumps(self.body, default=str, ensure_ascii=False).encode()


REASONS = {200: "OK", 201: "Created", 204: "No Content", 400: "Bad Request", 401: "Unauthorized", 403: "Forbidden",
           404: "Not Found", 405: "Method Not Allowed", 413: "Payload Too Large", 500: "Internal Server Error",
           502: "Bad Gateway", 101: "Switching Protocols"}


class WebSocket:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self.r, self.w = reader, writer
        self.closed = False
        self._lock = asyncio.Lock()

    async def send(self, data: str | bytes | dict) -> None:
        if self.closed:
            return
        if isinstance(data, dict):
            data = json.dumps(data, default=str, ensure_ascii=False)
        payload = data.encode() if isinstance(data, str) else data
        op = 0x1 if isinstance(data, str) else 0x2
        await self._send_frame(op, payload)

    async def _send_frame(self, op: int, payload: bytes) -> None:
        n = len(payload)
        hdr = bytes([0x80 | op])
        if n < 126:
            hdr += bytes([n])
        elif n < 65536:
            hdr += bytes([126]) + struct.pack("!H", n)
        else:
            hdr += bytes([127]) + struct.pack("!Q", n)
        async with self._lock:
            try:
                self.w.write(hdr + payload)
                await self.w.drain()
            except (ConnectionError, RuntimeError):
                self.closed = True

    async def recv(self) -> str | None:
        """Return next text message, or None when the connection closes."""
        buf = b""
        while True:
            try:
                h = await self.r.readexactly(2)
            except (asyncio.IncompleteReadError, ConnectionError):
                self.closed = True
                return None
            fin, op = h[0] & 0x80, h[0] & 0x0F
            masked, n = h[1] & 0x80, h[1] & 0x7F
            if n == 126:
                n = struct.unpack("!H", await self.r.readexactly(2))[0]
            elif n == 127:
                n = struct.unpack("!Q", await self.r.readexactly(8))[0]
            if n > MAX_BODY:
                self.closed = True
                return None
            mask = await self.r.readexactly(4) if masked else b""
            data = await self.r.readexactly(n) if n else b""
            if masked:
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
            if op == 0x8:
                await self._send_frame(0x8, b"")
                self.closed = True
                return None
            if op == 0x9:
                await self._send_frame(0xA, data)
                continue
            if op == 0xA:
                continue
            buf += data
            if fin:
                return buf.decode("utf-8", "ignore")

    async def close(self) -> None:
        if not self.closed:
            await self._send_frame(0x8, b"")
        self.closed = True
        try:
            self.w.close()
        except Exception:  # noqa: BLE001
            pass


Handler = Callable[[Request], Awaitable[Response]]
WsHandler = Callable[[Request, WebSocket], Awaitable[None]]


class HttpServer:
    def __init__(self, cors: str = "*"):
        self.routes: list[tuple[str, list[str], Handler]] = []
        self.ws_routes: dict[str, WsHandler] = {}
        self.cors = cors
        self.server: asyncio.base_events.Server | None = None

    def route(self, method: str, path: str):
        parts = path.strip("/").split("/")

        def deco(fn: Handler):
            self.routes.append((method.upper(), parts, fn))
            return fn
        return deco

    def ws(self, path: str):
        def deco(fn: WsHandler):
            self.ws_routes[path] = fn
            return fn
        return deco

    def match(self, method: str, path: str) -> tuple[Handler | None, dict[str, str], bool]:
        segs = path.strip("/").split("/")
        path_found = False
        for m, parts, fn in self.routes:
            if len(parts) != len(segs):
                continue
            params = {}
            ok = True
            for p, s in zip(parts, segs):
                if p.startswith("{") and p.endswith("}"):
                    params[p[1:-1]] = urllib.parse.unquote(s)
                elif p != s:
                    ok = False
                    break
            if ok:
                path_found = True
                if m == method or (m == "GET" and method == "HEAD"):
                    return fn, params, True
        return None, {}, path_found

    async def handle_request(self, req: Request) -> Response:
        """Dispatch without sockets (used by tests too)."""
        if req.method == "OPTIONS":
            return Response(204, b"")
        fn, params, found = self.match(req.method, req.path)
        if fn is None:
            return Response(405 if found else 404, {"error": "method not allowed" if found else "not found", "path": req.path})
        req.params = params
        try:
            return await fn(req)
        except PermissionError as e:
            return Response(401, {"error": str(e) or "unauthorized"})
        except (ValueError, KeyError, TypeError) as e:
            return Response(400, {"error": f"{type(e).__name__}: {e}"})
        except Exception as e:  # noqa: BLE001
            log.exception("handler error")
            return Response(500, {"error": f"{type(e).__name__}: {e}"})

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername")
        try:
            line = await asyncio.wait_for(reader.readline(), 30)
            if not line:
                return
            try:
                method, target, _ = line.decode("latin-1").split(" ", 2)
            except ValueError:
                return
            headers: dict[str, str] = {}
            while True:
                h = await asyncio.wait_for(reader.readline(), 30)
                if h in (b"\r\n", b"\n", b""):
                    break
                k, _, v = h.decode("latin-1").partition(":")
                headers[k.strip().lower()] = v.strip()
            u = urllib.parse.urlsplit(target)
            query = {k: v[-1] for k, v in urllib.parse.parse_qs(u.query).items()}
            n = int(headers.get("content-length") or 0)
            if n > MAX_BODY:
                await self._write(writer, Response(413, {"error": "body too large"}))
                return
            body = await reader.readexactly(n) if n else b""
            req = Request(method.upper(), u.path or "/", query, headers, body, str(peer[0]) if peer else "")
            if headers.get("upgrade", "").lower() == "websocket" and u.path in self.ws_routes:
                key = headers.get("sec-websocket-key", "")
                acc = base64.b64encode(hashlib.sha1((key + WS_GUID).encode()).digest()).decode()
                writer.write(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                              f"Sec-WebSocket-Accept: {acc}\r\n\r\n").encode())
                await writer.drain()
                ws = WebSocket(reader, writer)
                try:
                    await self.ws_routes[u.path](req, ws)
                finally:
                    await ws.close()
                return
            resp = await self.handle_request(req)
            await self._write(writer, resp, head=req.method == "HEAD")
        except (asyncio.TimeoutError, asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            try:
                writer.close()
            except Exception:  # noqa: BLE001
                pass

    async def _write(self, writer: asyncio.StreamWriter, resp: Response, head: bool = False) -> None:
        body = resp.encode()
        hdrs = {"Content-Type": f"{resp.content_type}; charset=utf-8", "Content-Length": str(len(body)),
                "Connection": "close", "Access-Control-Allow-Origin": self.cors,
                "Access-Control-Allow-Headers": "Authorization, Content-Type",
                "Access-Control-Allow-Methods": "GET, POST, DELETE, OPTIONS", "Cache-Control": "no-store"}
        hdrs.update(resp.headers)
        head_txt = f"HTTP/1.1 {resp.status} {REASONS.get(resp.status, 'OK')}\r\n" + "".join(f"{k}: {v}\r\n" for k, v in hdrs.items()) + "\r\n"
        writer.write(head_txt.encode() + (b"" if head else body))
        await writer.drain()

    async def start(self, host: str, port: int) -> None:
        self.server = await asyncio.start_server(self._client, host, port)
        log.info("HTTP/WS API listening on %s:%s", host, port)

    async def stop(self) -> None:
        if self.server:
            self.server.close()
            await self.server.wait_closed()
