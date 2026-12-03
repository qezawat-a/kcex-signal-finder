"""Telegram bot via raw Bot API long polling (no extra dependency)."""
from __future__ import annotations

import asyncio
import logging
import re

from ..agent.commands import handle_command
from ..net import Http, SourceError

log = logging.getLogger("kcex.telegram")


class TelegramBot:
    def __init__(self, app, llm=None):
        self.app = app
        self.llm = llm
        self.token = app.s.telegram_token
        self.base = f"https://api.telegram.org/bot{self.token}"
        self.proxy = app.s.telegram_proxy or app.s.kcex_proxy
        self.http = Http(proxy=self.proxy, timeout=40, name="telegram")
        self._proxy_warned = False
        self.allowed = {a.lstrip("@").lower() for a in app.s.telegram_allowed}
        self.offset = 0
        self.push_chat = app.s.telegram_chat_id or app.store.get("telegram_chat_id", "")

    @property
    def enabled(self) -> bool:
        return bool(self.token)

    def _ok(self, chat_id: int, username: str | None) -> bool:
        if not self.allowed:
            return True
        return str(chat_id) in self.allowed or (username or "").lower() in self.allowed

    async def api(self, method: str, **params):
        try:
            return await self.http.get_json(f"{self.base}/{method}", method="POST", body=params)
        except SourceError as e:
            msg = str(e)
            if "Tunnel connection failed" in msg or "Proxy" in msg or "proxy" in msg:
                if not self._proxy_warned:
                    self._proxy_warned = True
                    src = "TELEGRAM_PROXY" if self.app.s.telegram_proxy else ("KCEX_PROXY" if self.app.s.kcex_proxy else "HTTPS_PROXY/HTTP_PROXY env")
                    log.warning("telegram: the proxy from %s (%s) rejected the connection (%s). It is not a working "
                                "HTTP/SOCKS proxy for api.telegram.org. Fix: set TELEGRAM_PROXY to a working proxy "
                                "(e.g. socks5://127.0.0.1:10808 from v2rayNG + `pip install PySocks`, or http://127.0.0.1:10809), "
                                "or set TELEGRAM_PROXY=direct to skip it. Trying a direct connection now.",
                                src, self.proxy or "env", msg.split("error")[-1].strip())
                if self.proxy != "direct":
                    self.proxy = "direct"
                    self.http = Http(proxy="direct", timeout=40, name="telegram")
                    return await self.http.get_json(f"{self.base}/{method}", method="POST", body=params)
            raise

    async def send(self, chat_id: str | int, text: str) -> None:
        # messages go out as plain text, so Markdown from the LLM showed up as literal ** and ##
        text = re.sub(r"\*\*(.+?)\*\*", r"\1", text or "", flags=re.S)
        text = re.sub(r"(?m)^#{1,6}\s*", "", text)
        for i in range(0, len(text), 3900):
            try:
                await self.api("sendMessage", chat_id=chat_id, text=text[i:i + 3900], disable_web_page_preview=True)
            except SourceError as e:
                log.warning("telegram send failed: %s", e)

    async def sink(self, ev: dict) -> None:
        if self.push_chat and ev.get("level") in ("alert", "warn", "info") and ev.get("kind") != "chat":
            await self.send(self.push_chat, f"{ev['title']}\n{ev['body']}")

    async def run(self) -> None:
        if not self.enabled:
            return
        try:
            me = await self.api("getMe")
            log.info("telegram bot @%s ready", me.get("result", {}).get("username"))
            await self.api("setMyCommands", commands=[
                {"command": c, "description": d} for c, d in [
                    ("price", "price BTC ETH"), ("scan", "scanner preset"), ("signal", "signal BTC ema_cross 1h"),
                    ("conf", "multi-timeframe confluence"), ("bt", "backtest"), ("alert", "create alarm"),
                    ("alerts", "list alarms"), ("watch", "watchlist"), ("summary", "daily summary"),
                    ("status", "data source status"), ("help", "all commands")]])
        except SourceError as e:
            log.warning("telegram init failed: %s", e)
        while True:
            try:
                r = await self.api("getUpdates", offset=self.offset, timeout=30, allowed_updates=["message"])
                for u in r.get("result", []):
                    self.offset = u["update_id"] + 1
                    asyncio.create_task(self._handle(u))
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log.info("telegram poll error %s", e)
                await asyncio.sleep(5)

    async def _handle(self, u: dict) -> None:
        m = u.get("message") or {}
        chat = m.get("chat", {})
        cid, user = chat.get("id"), (m.get("from") or {}).get("username")
        text = m.get("text") or ""
        if not cid or not text:
            return
        if not self._ok(cid, user):
            await self.send(cid, "⛔ not allowed (set TELEGRAM_ALLOWED)")
            return
        if not self.push_chat:
            self.push_chat = str(cid)
            self.app.store.set("telegram_chat_id", self.push_chat)
        try:
            await self.api("sendChatAction", chat_id=cid, action="typing")
        except SourceError:
            pass
        reply = await handle_command(self.app, text, f"tg:{cid}", self.llm)
        await self.send(cid, reply)
