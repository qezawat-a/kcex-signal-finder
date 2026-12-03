"""LLM chat agent (any OpenAI-compatible endpoint: OpenRouter, DeepSeek, OpenAI, local)."""
from __future__ import annotations

import asyncio
import json
import re
import logging
import time
from typing import Any

from ..net import Http, SourceError
from .tools import call_tool, tool_schemas

log = logging.getLogger("kcex.llm")

SYSTEM = """You are KCEX Signal Finder, a sharp crypto-futures market analyst for the KCEX exchange (USDT-M perpetuals only).
You are READ-ONLY: you never place, modify or suggest executing orders through any tool - there is no trading tool and no
account access. Signals you give are informational (entry/SL/TP/R:R suggestions), always remind briefly that it is not
financial advice when giving a trade idea.
Always use tools for live data - never invent prices. If a result's source is "FALLBACK:<venue>", say clearly the data
is from that venue, not KCEX. Be concise, use numbers, and answer in the user's language (Persian/فارسی if they write
Persian). When the user describes a strategy in words, translate it to the DSL and call save_strategy, then offer a
backtest. When the user asks for an alarm, call add_alert. Prefer one compact answer with the key levels.
Every time the user asks about prices, % change, gainers/losers, volume, funding or signals, call the tool AGAIN -
numbers from earlier messages in this chat are stale and must never be repeated as current. If a tool returns an
error, say so plainly and show the error; do not fall back to earlier numbers. change_pct is the rolling 24h change,
the same figure the KCEX app shows. Reply in plain text for a chat app: no Markdown (no **, no #, no tables with |);
use short lines like "<COIN> <price> <+x.x%> vol <y>M" filled ONLY from tool results.
STRICT RULES:
1. Do exactly what the user's LATEST message asks, nothing else. Earlier turns are context only.
2. Do NOT call watchlist, daily_summary or open_signals unless the user explicitly asks for them. "Find signals" or
   "scan the market" means the whole KCEX market (scan, or find_signals with no symbols), never the watchlist.
3. If the user names coins, timeframes or a strategy, use exactly those.
4. Never repeat a tool call with the same arguments. Use at most 4 tool calls, then answer with what you have.
5. If the request is unclear, ask one short question instead of calling tools.
6. Every price, %, volume and coin list you write must come from a tool result in THIS turn. Never write "Done" for a
   change (watchlist, alert, strategy) unless the tool for it returned success in this turn.
7. "Top gainers/losers" = top_tickers (category crypto unless the user says stocks/RWA/all). To put them in the
   watchlist call watchlist action=set from_top=gainers limit=N.
8. "Only scan X, Y" / "فقط اینا رو اسکن کن" = settings set {"scan_only": ["X","Y"]}; "scan everything again" =
   {"scan_only": "off"}. While scan_only is set, never scan or signal other coins unless the user names them."""


_DATA_RE = re.compile(r"[-+]?\d+(?:\.\d+)?\s?%|\b[A-Z0-9]{2,}_USDT\b|\b(?:done|updated|added|removed|set)\b",
                      re.IGNORECASE)


def _looks_like_data(text: str) -> bool:
    return len(_DATA_RE.findall(text)) >= 2


class LLMAgent:
    def __init__(self, app):
        self.app = app
        s = app.s
        self.enabled = bool(s.llm_api_key)
        self.http = Http(timeout=90, name="llm")
        self.url = s.llm_base_url.rstrip("/") + "/chat/completions"

    async def _complete(self, messages: list[dict], tools: bool = True) -> dict:
        body: dict[str, Any] = {"model": self.app.s.llm_model, "messages": messages,
                                "temperature": self.app.s.llm_temperature}
        if tools:
            body["tools"] = tool_schemas()
            body["tool_choice"] = "auto"
        headers = {"Authorization": f"Bearer {self.app.s.llm_api_key}",
                   "HTTP-Referer": "https://github.com/kcex-signal-finder", "X-Title": "KCEX Signal Finder"}
        r = await self.http.get_json(self.url, headers=headers, method="POST", body=body)
        if "choices" not in r:
            raise SourceError(f"LLM error: {str(r)[:300]}")
        return r["choices"][0]["message"]

    async def chat(self, text: str, chat_id: str = "default", max_steps: int = 6) -> str:
        if not self.enabled:
            return ("LLM not configured (set LLM_API_KEY, LLM_BASE_URL, LLM_MODEL). Commands still work - send /help.")
        store = self.app.store
        history = store.chat_get(chat_id, limit=8)
        now = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime())
        messages = [{"role": "system", "content": SYSTEM + f"\nCurrent time: {now}."}, *history,
                    {"role": "user", "content": text}]
        seen: dict[str, str] = {}
        nudged = False
        for _ in range(max_steps):
            try:
                msg = await self._complete(messages)
            except SourceError as e:
                return f"LLM request failed: {e}"
            calls = msg.get("tool_calls") or []
            if not calls and not seen and not nudged and _looks_like_data(msg.get("content") or ""):
                # The model answered with prices/% or claimed a change without calling any tool:
                # that is invented or stale data. Make it use the tools.
                nudged = True
                messages.append({"role": "assistant", "content": msg.get("content") or ""})
                messages.append({"role": "user", "content": "You did not call any tool, so those numbers/changes are not "
                                 "real. Call the right tool now and answer only from its result."})
                continue
            if not calls:
                answer = (msg.get("content") or "").strip() or "(no answer)"
                store.chat_add(chat_id, "user", text)
                store.chat_add(chat_id, "assistant", answer)
                return answer
            messages.append({"role": "assistant", "content": msg.get("content") or "", "tool_calls": calls})
            # Identical repeat calls (the model looping on e.g. watchlist) are not re-run; the model
            # is told to answer instead.
            keys = [self._key(c) for c in calls]
            todo = {}
            for c, k in zip(calls, keys):
                if k not in seen and k not in todo:
                    todo[k] = c
            results = await asyncio.gather(*(self._run(c) for c in todo.values()))
            repeated = {k for k in keys if k in seen}
            seen.update(zip(todo.keys(), results))
            for c, k in zip(calls, keys):
                res = seen[k] if k not in repeated else json.dumps(
                    {"note": "Already called with these arguments - do not call it again; answer the user's request now."})
                messages.append({"role": "tool", "tool_call_id": c.get("id", ""), "content": res})
        try:
            msg = await self._complete(messages + [{"role": "user", "content": "Answer now from the tool results above."}],
                                       tools=False)
            answer = (msg.get("content") or "").strip()
            if answer:
                store.chat_add(chat_id, "user", text)
                store.chat_add(chat_id, "assistant", answer)
                return answer
        except SourceError:
            pass
        return "I hit the tool-step limit; please narrow the question."

    @staticmethod
    def _key(call: dict) -> str:
        fn = call.get("function", {})
        try:
            args = json.dumps(json.loads(fn.get("arguments") or "{}"), sort_keys=True)
        except ValueError:
            args = fn.get("arguments") or ""
        return f"{fn.get('name', '')}:{args}"

    async def _run(self, call: dict) -> str:
        fn = call.get("function", {})
        name = fn.get("name", "")
        try:
            args = json.loads(fn.get("arguments") or "{}")
        except ValueError:
            args = {}
        try:
            res = await call_tool(self.app, name, args)
        except Exception as e:  # noqa: BLE001
            res = {"error": f"{type(e).__name__}: {e}"}
        s = json.dumps(res, default=str)
        return s[:12000]
