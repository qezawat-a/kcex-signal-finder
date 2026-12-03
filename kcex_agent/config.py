"""Settings loaded from environment variables (and an optional .env file)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def load_dotenv(path: str | os.PathLike = ".env") -> None:
    """Minimal .env loader (no dependency). Existing env vars win."""
    p = Path(path)
    if not p.is_file():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        os.environ.setdefault(k, v)


def _b(name: str, default: bool) -> bool:
    v = os.environ.get(name)
    if v is None or v == "":
        return default
    return v.strip().lower() in ("1", "true", "yes", "on", "y")


def _i(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "") or default)
    except ValueError:
        return default


def _f(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except ValueError:
        return default


def _l(name: str, default: str) -> list[str]:
    return [x.strip() for x in (os.environ.get(name) or default).split(",") if x.strip()]


@dataclass
class Settings:
    # --- data source ---
    kcex_rest_base: str = "https://www.kcex.com/fapi/v1/contract"
    kcex_ws_url: str = "wss://www.kcex.com/fapi/edge"
    kcex_proxy: str = ""            # http://host:port or socks5://host:port (socks needs PySocks)
    kcex_ws_enabled: bool = True
    # order of fallback sources tried when KCEX is blocked/unavailable
    fallback_sources: list[str] = field(default_factory=lambda: ["mexc", "gate", "okx", "binance", "bybit"])
    tradingview_overlay: bool = True   # use TradingView KCEX:*.P quotes when KCEX REST is blocked
    fallback_proxy: str = ""           # proxy for fallback sources (default: none)
    http_timeout: float = 12.0
    block_recheck_seconds: int = 300   # re-try KCEX every N s after a block was detected

    # --- engine ---
    scan_interval: int = 60            # seconds, min 15
    alert_interval: int = 15           # seconds, min 5
    scan_timeframe: str = "15m"
    scan_top_n: int = 60               # how many symbols (by volume) get kline-based checks
    min_volume_usdt: float = 2_000_000
    confluence_timeframes: list[str] = field(default_factory=lambda: ["15m", "1h", "4h"])
    alert_cooldown: int = 1800         # seconds between identical alerts
    quiet_mode: bool = True            # only alerts you explicitly created / strong signals
    min_signal_score: float = 70.0     # 0..100, auto-signals below this are not pushed
    whale_usdt: float = 250_000        # WS deal notional considered a whale trade
    auto_scan: bool = False            # run the scanner loop automatically and push strong signals
    daily_summary_hour: int = 9        # local hour (TZ) for daily summary, -1 disables
    tz: str = "Asia/Tehran"

    # --- storage ---
    db_path: str = "data/kcex_agent.db"

    # --- API ---
    host: str = "0.0.0.0"
    port: int = 8080
    api_token: str = ""                # required for API / widget calls (Bearer or ?token=)
    cors_origin: str = "*"

    # --- LLM (OpenAI compatible) ---
    llm_base_url: str = "https://openrouter.ai/api/v1"
    llm_api_key: str = ""
    llm_model: str = "deepseek/deepseek-chat"
    llm_temperature: float = 0.3

    # --- Telegram ---
    telegram_token: str = ""
    telegram_allowed: list[str] = field(default_factory=list)  # chat ids / usernames
    telegram_chat_id: str = ""         # where alerts are pushed
    telegram_proxy: str = ""           # proxy for api.telegram.org (default: KCEX_PROXY)

    # --- Slack ---
    slack_webhook_url: str = ""
    slack_bot_token: str = ""          # xoxb-... (optional, for chat)
    slack_app_token: str = ""          # xapp-... (Socket Mode)
    slack_channel: str = ""

    @classmethod
    def from_env(cls, dotenv: str | None = ".env") -> "Settings":
        if dotenv:
            load_dotenv(dotenv)
        e = os.environ.get
        db = e("DB_PATH") or ("/app/data/kcex_agent.db" if Path("/app").is_dir() and e("RAILWAY_ENVIRONMENT") else "data/kcex_agent.db")
        return cls(
            kcex_rest_base=e("KCEX_REST_BASE", cls.kcex_rest_base),
            kcex_ws_url=e("KCEX_WS_URL", cls.kcex_ws_url),
            kcex_proxy=e("KCEX_PROXY", ""),
            kcex_ws_enabled=_b("KCEX_WS_ENABLED", True),
            fallback_sources=_l("FALLBACK_SOURCES", "mexc,gate,okx,binance,bybit"),
            tradingview_overlay=_b("TRADINGVIEW_OVERLAY", True),
            fallback_proxy=e("FALLBACK_PROXY", ""),
            http_timeout=_f("HTTP_TIMEOUT", 12.0),
            block_recheck_seconds=_i("BLOCK_RECHECK_SECONDS", 300),
            scan_interval=max(15, _i("SCAN_INTERVAL", 60)),
            alert_interval=max(5, _i("ALERT_INTERVAL", 15)),
            scan_timeframe=e("SCAN_TIMEFRAME", "15m"),
            scan_top_n=_i("SCAN_TOP_N", 60),
            min_volume_usdt=_f("MIN_VOLUME_USDT", 2_000_000),
            confluence_timeframes=_l("CONFLUENCE_TIMEFRAMES", "15m,1h,4h"),
            alert_cooldown=_i("ALERT_COOLDOWN", 1800),
            quiet_mode=_b("QUIET_MODE", True),
            min_signal_score=_f("MIN_SIGNAL_SCORE", 70.0),
            whale_usdt=_f("WHALE_USDT", 250_000),
            auto_scan=_b("AUTO_SCAN", False),
            daily_summary_hour=_i("DAILY_SUMMARY_HOUR", 9),
            tz=e("TZ_NAME", "Asia/Tehran"),
            db_path=db,
            host=e("HOST", "0.0.0.0"),
            port=_i("PORT", 8080),
            api_token=e("API_TOKEN", ""),
            cors_origin=e("CORS_ORIGIN", "*"),
            llm_base_url=e("LLM_BASE_URL", cls.llm_base_url),
            llm_api_key=e("LLM_API_KEY", ""),
            llm_model=e("LLM_MODEL", cls.llm_model),
            llm_temperature=_f("LLM_TEMPERATURE", 0.3),
            telegram_token=e("TELEGRAM_BOT_TOKEN", ""),
            telegram_allowed=_l("TELEGRAM_ALLOWED", ""),
            telegram_chat_id=e("TELEGRAM_CHAT_ID", ""),
            telegram_proxy=e("TELEGRAM_PROXY", ""),
            slack_webhook_url=e("SLACK_WEBHOOK_URL", ""),
            slack_bot_token=e("SLACK_BOT_TOKEN", ""),
            slack_app_token=e("SLACK_APP_TOKEN", ""),
            slack_channel=e("SLACK_CHANNEL", ""),
        )
