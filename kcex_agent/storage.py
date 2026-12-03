"""SQLite storage (stdlib sqlite3). Thread-safe via a lock; one file at DB_PATH."""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS watchlist (name TEXT, symbol TEXT, added REAL, PRIMARY KEY(name, symbol));
CREATE TABLE IF NOT EXISTS alerts (
  id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, symbol TEXT, params TEXT, note TEXT,
  active INTEGER DEFAULT 1, once INTEGER DEFAULT 1, cooldown INTEGER DEFAULT 1800,
  created REAL, last_fired REAL DEFAULT 0, fire_count INTEGER DEFAULT 0, owner TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, kind TEXT, symbol TEXT, title TEXT, body TEXT,
  level TEXT DEFAULT 'info', dedup TEXT, source TEXT, data TEXT);
CREATE INDEX IF NOT EXISTS ix_events_dedup ON events(dedup, ts);
CREATE INDEX IF NOT EXISTS ix_events_ts ON events(ts);
CREATE TABLE IF NOT EXISTS signals (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, symbol TEXT, side TEXT, timeframe TEXT, strategy TEXT,
  score REAL, entry REAL, sl REAL, tp1 REAL, tp2 REAL, rr REAL, source TEXT, status TEXT DEFAULT 'open',
  hit_tp1 INTEGER DEFAULT 0, closed_ts REAL, exit_price REAL, result_r REAL, mfe REAL DEFAULT 0, mae REAL DEFAULT 0,
  expires REAL, meta TEXT);
CREATE INDEX IF NOT EXISTS ix_signals_status ON signals(status);
CREATE TABLE IF NOT EXISTS strategies (name TEXT PRIMARY KEY, rule TEXT, description TEXT, created REAL);
CREATE TABLE IF NOT EXISTS oi (ts REAL, symbol TEXT, oi_usdt REAL, price REAL, volume_usdt REAL);
CREATE INDEX IF NOT EXISTS ix_oi ON oi(symbol, ts);
CREATE TABLE IF NOT EXISTS seen_symbols (symbol TEXT PRIMARY KEY, first_seen REAL);
CREATE TABLE IF NOT EXISTS widgets (id TEXT PRIMARY KEY, type TEXT, config TEXT, created REAL);
CREATE TABLE IF NOT EXISTS chat_history (chat TEXT, ts REAL, role TEXT, content TEXT);
"""


class Store:
    def __init__(self, path: str = ":memory:"):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.lock:
            if path != ":memory:":
                self.db.execute("PRAGMA journal_mode=WAL")
            self.db.executescript(SCHEMA)

    # ---- low level
    def q(self, sql: str, args: tuple | list = ()) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    def x(self, sql: str, args: tuple | list = ()) -> int:
        with self.lock:
            cur = self.db.execute(sql, args)
            return cur.lastrowid or cur.rowcount

    # ---- kv
    def get(self, k: str, default: Any = None) -> Any:
        r = self.q("SELECT v FROM kv WHERE k=?", (k,))
        return json.loads(r[0]["v"]) if r else default

    def set(self, k: str, v: Any) -> None:
        self.x("INSERT OR REPLACE INTO kv(k,v) VALUES(?,?)", (k, json.dumps(v)))

    # ---- watchlists
    def watch_add(self, symbols: list[str], name: str = "default") -> None:
        for s in symbols:
            self.x("INSERT OR IGNORE INTO watchlist VALUES(?,?,?)", (name, s, time.time()))

    def watch_remove(self, symbols: list[str], name: str = "default") -> None:
        for s in symbols:
            self.x("DELETE FROM watchlist WHERE name=? AND symbol=?", (name, s))

    def watchlist(self, name: str = "default") -> list[str]:
        return [r["symbol"] for r in self.q("SELECT symbol FROM watchlist WHERE name=? ORDER BY added", (name,))]

    def watchlists(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for r in self.q("SELECT name, symbol FROM watchlist ORDER BY name, added"):
            out.setdefault(r["name"], []).append(r["symbol"])
        return out

    # ---- alerts
    def alert_add(self, kind: str, symbol: str, params: dict, note: str = "", once: bool = True,
                  cooldown: int = 1800, owner: str = "") -> int:
        return self.x("INSERT INTO alerts(kind,symbol,params,note,once,cooldown,created,owner) VALUES(?,?,?,?,?,?,?,?)",
                      (kind, symbol, json.dumps(params), note, int(once), cooldown, time.time(), owner))

    def alerts(self, active_only: bool = True) -> list[dict]:
        rows = self.q("SELECT * FROM alerts" + (" WHERE active=1" if active_only else "") + " ORDER BY id")
        for r in rows:
            r["params"] = json.loads(r["params"] or "{}")
        return rows

    def alert_delete(self, alert_id: int) -> bool:
        return self.x("DELETE FROM alerts WHERE id=?", (alert_id,)) > 0

    def alert_fired(self, alert_id: int, deactivate: bool) -> None:
        self.x("UPDATE alerts SET last_fired=?, fire_count=fire_count+1, active=? WHERE id=?",
               (time.time(), 0 if deactivate else 1, alert_id))

    # ---- events / notifications
    def event_add(self, kind: str, symbol: str, title: str, body: str, level: str = "info", dedup: str = "",
                  source: str = "", data: dict | None = None) -> int:
        return self.x("INSERT INTO events(ts,kind,symbol,title,body,level,dedup,source,data) VALUES(?,?,?,?,?,?,?,?,?)",
                      (time.time(), kind, symbol, title, body, level, dedup, source, json.dumps(data or {})))

    def last_event_ts(self, dedup: str) -> float:
        r = self.q("SELECT MAX(ts) AS t FROM events WHERE dedup=?", (dedup,))
        return float(r[0]["t"] or 0) if r else 0.0

    def events(self, since_id: int = 0, limit: int = 50, kind: str | None = None) -> list[dict]:
        sql, args = "SELECT * FROM events WHERE id>?", [since_id]
        if kind:
            sql += " AND kind=?"
            args.append(kind)
        rows = self.q(sql + " ORDER BY id DESC LIMIT ?", args + [limit])
        for r in rows:
            r["data"] = json.loads(r["data"] or "{}")
        return rows

    # ---- signals
    def signal_add(self, sig: dict) -> int:
        cols = ["ts", "symbol", "side", "timeframe", "strategy", "score", "entry", "sl", "tp1", "tp2", "rr", "source",
                "expires", "meta"]
        vals = [sig.get(c) if c != "meta" else json.dumps(sig.get("meta") or {}) for c in cols]
        return self.x(f"INSERT INTO signals({','.join(cols)}) VALUES({','.join('?' * len(cols))})", vals)

    def signals(self, status: str | None = None, limit: int = 50, symbol: str | None = None) -> list[dict]:
        sql, args = "SELECT * FROM signals WHERE 1=1", []
        if status:
            sql += " AND status=?"
            args.append(status)
        if symbol:
            sql += " AND symbol=?"
            args.append(symbol)
        rows = self.q(sql + " ORDER BY id DESC LIMIT ?", args + [limit])
        for r in rows:
            r["meta"] = json.loads(r["meta"] or "{}")
        return rows

    def signal_update(self, sid: int, **fields) -> None:
        if not fields:
            return
        sets = ",".join(f"{k}=?" for k in fields)
        self.x(f"UPDATE signals SET {sets} WHERE id=?", [*fields.values(), sid])

    def recent_signal(self, symbol: str, side: str, strategy: str, within: float) -> bool:
        r = self.q("SELECT 1 FROM signals WHERE symbol=? AND side=? AND strategy=? AND ts>? LIMIT 1",
                   (symbol, side, strategy, time.time() - within))
        return bool(r)

    # ---- strategies
    def strategy_save(self, name: str, rule: dict, description: str = "") -> None:
        self.x("INSERT OR REPLACE INTO strategies VALUES(?,?,?,?)", (name, json.dumps(rule), description, time.time()))

    def strategy_get(self, name: str) -> dict | None:
        r = self.q("SELECT * FROM strategies WHERE name=?", (name,))
        if not r:
            return None
        r[0]["rule"] = json.loads(r[0]["rule"])
        return r[0]

    def strategies(self) -> list[dict]:
        rows = self.q("SELECT * FROM strategies ORDER BY name")
        for r in rows:
            r["rule"] = json.loads(r["rule"])
        return rows

    def strategy_delete(self, name: str) -> bool:
        return self.x("DELETE FROM strategies WHERE name=?", (name,)) > 0

    # ---- OI snapshots / listings
    def oi_add_many(self, rows: list[tuple[str, float, float, float]]) -> None:
        now = time.time()
        with self.lock:
            self.db.execute("BEGIN")
            self.db.executemany("INSERT INTO oi VALUES(?,?,?,?,?)", [(now, *r) for r in rows])
            self.db.execute("DELETE FROM oi WHERE ts<?", (now - 3 * 86400,))
            self.db.execute("COMMIT")

    def oi_change(self, symbol: str, seconds: float) -> float | None:
        """% change in OI (USDT) versus the snapshot closest to `seconds` ago."""
        now = self.q("SELECT oi_usdt FROM oi WHERE symbol=? ORDER BY ts DESC LIMIT 1", (symbol,))
        then = self.q("SELECT oi_usdt FROM oi WHERE symbol=? AND ts<=? ORDER BY ts DESC LIMIT 1",
                      (symbol, time.time() - seconds))
        if not now or not then or not then[0]["oi_usdt"]:
            return None
        return (now[0]["oi_usdt"] - then[0]["oi_usdt"]) / then[0]["oi_usdt"] * 100

    def mark_seen(self, symbols: list[str]) -> list[str]:
        """Record symbols; return the ones never seen before (empty on first run)."""
        known = {r["symbol"] for r in self.q("SELECT symbol FROM seen_symbols")}
        new = [s for s in symbols if s not in known]
        now = time.time()
        with self.lock:
            self.db.executemany("INSERT OR IGNORE INTO seen_symbols VALUES(?,?)", [(s, now) for s in new])
        return new if known else []

    # ---- widgets
    def widget_save(self, wid: str, wtype: str, config: dict) -> None:
        self.x("INSERT OR REPLACE INTO widgets VALUES(?,?,?,?)", (wid, wtype, json.dumps(config), time.time()))

    def widgets(self) -> list[dict]:
        rows = self.q("SELECT * FROM widgets ORDER BY created")
        for r in rows:
            r["config"] = json.loads(r["config"])
        return rows

    def widget_delete(self, wid: str) -> bool:
        return self.x("DELETE FROM widgets WHERE id=?", (wid,)) > 0

    # ---- chat
    def chat_add(self, chat: str, role: str, content: str) -> None:
        self.x("INSERT INTO chat_history VALUES(?,?,?,?)", (chat, time.time(), role, content))
        self.x("DELETE FROM chat_history WHERE chat=? AND ts < (SELECT MIN(ts) FROM (SELECT ts FROM chat_history WHERE chat=? ORDER BY ts DESC LIMIT 30))", (chat, chat))

    def chat_get(self, chat: str, limit: int = 16) -> list[dict]:
        rows = self.q("SELECT role, content FROM chat_history WHERE chat=? ORDER BY ts DESC LIMIT ?", (chat, limit))
        return list(reversed(rows))

    def chat_clear(self, chat: str) -> None:
        self.x("DELETE FROM chat_history WHERE chat=?", (chat,))
