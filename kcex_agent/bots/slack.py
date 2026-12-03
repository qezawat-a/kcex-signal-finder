"""Slack: alerts via Incoming Webhook and/or chat via Socket Mode (xapp + xoxb tokens).
Socket Mode needs no public URL - works from a phone/PC behind NAT."""
from __future__ import annotations

import asyncio
import json
import logging
import re

from ..agent.commands import handle_command
from ..net import Http, SourceError

log = logging.getLogger("kcex.slack")


class SlackBot:
    def __init__(self, app, llm=None):
        self.app = app
        self.llm = llm
        self.s = app.s
        self.http = Http(timeout=20, name="slack")

    @property
    def enabled(self) -> bool:
        return bool(self.s.slack_webhook_url or (self.s.slack_bot_token and self.s.slack_app_token))

    async def post(self, text: str, channel: str | None = None) -> None:
        try:
            if self.s.slack_bot_token and (channel or self.s.slack_channel):
                await self.http.get_json("https://slack.com/api/chat.postMessage", method="POST",
                                         headers={"Authorization": f"Bearer {self.s.slack_bot_token}"},
                                         body={"channel": channel or self.s.slack_channel, "text": text})
            elif self.s.slack_webhook_url:
                await asyncio.to_thread(_post_raw, self.s.slack_webhook_url, {"text": text})
        except (SourceError, OSError) as e:
            log.warning("slack post failed: %s", e)

    async def sink(self, ev: dict) -> None:
        if ev.get("level") in ("alert", "warn", "info"):
            await self.post(f"*{ev['title']}*\n{ev['body']}")

    async def run(self) -> None:
        if not (self.s.slack_bot_token and self.s.slack_app_token):
            return
        try:
            import websockets
        except ImportError:
            log.warning("Slack Socket Mode needs `websockets`")
            return
        while True:
            try:
                r = await self.http.get_json("https://slack.com/api/apps.connections.open", method="POST",
                                             headers={"Authorization": f"Bearer {self.s.slack_app_token}"}, body={})
                if not r.get("ok"):
                    raise SourceError(str(r))
                async with websockets.connect(r["url"], proxy=None) as ws:
                    log.info("slack socket mode connected")
                    async for raw in ws:
                        msg = json.loads(raw)
                        if msg.get("envelope_id"):
                            await ws.send(json.dumps({"envelope_id": msg["envelope_id"]}))
                        if msg.get("type") == "events_api":
                            ev = msg["payload"].get("event", {})
                            if ev.get("type") in ("app_mention", "message") and not ev.get("bot_id") and ev.get("text"):
                                asyncio.create_task(self._reply(ev))
                        elif msg.get("type") == "slash_commands":
                            p = msg["payload"]
                            text = "/" + p.get("command", "/help").lstrip("/").replace("kcex", "").strip() + " " + p.get("text", "")
                            if p.get("command", "").strip("/") in ("kcex", "signal-finder"):
                                text = p.get("text", "") if p.get("text", "").startswith("/") else "/" + p.get("text", "help")
                            asyncio.create_task(self._reply({"text": text, "channel": p.get("channel_id")}))
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log.info("slack socket error %s; retry in 10s", e)
                await asyncio.sleep(10)

    async def _reply(self, ev: dict) -> None:
        text = re.sub(r"<@[A-Z0-9]+>", "", ev.get("text", "")).strip()
        reply = await handle_command(self.app, text, f"slack:{ev.get('channel')}", self.llm)
        await self.post(f"```{reply}```" if text.startswith("/") else reply, ev.get("channel"))


def _post_raw(url: str, body: dict) -> None:
    import urllib.request
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=15).read()
