"""Container healthcheck: GET /health on the configured PORT."""
import sys
import urllib.request

from .config import Settings

if __name__ == "__main__":
    s = Settings.from_env(None)
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{s.port}/health", timeout=5)
    except Exception:  # noqa: BLE001
        sys.exit(1)
