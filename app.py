from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import threading
import time
import urllib.parse
import urllib.request
from typing import Callable, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import scanner as _scanner

ScannerConfig = _scanner.ScannerConfig
run_loop = _scanner.run_loop
scan_once = _scanner.scan_once

if hasattr(_scanner, "Bar5m"):
    Bar5m = _scanner.Bar5m
else:
    @dataclass
    class Bar5m:
        open: float
        high: float
        low: float
        close: float
        volume: float
        session_date: Optional[str] = None

try:
    from bottom_4h import BarOHLCV, format_4h_alert, scan_4h_bottoms
    _HAS_BOTTOM_4H = True
except Exception:
    _HAS_BOTTOM_4H = False

PORT = int(os.getenv("PORT", "10000"))
SCAN_INTERVAL_SEC = int(os.getenv("SCAN_INTERVAL_SEC", "180"))
SCAN_4H_INTERVAL_SEC = int(os.getenv("SCAN_4H_INTERVAL_SEC", "1800"))
MAX_UNIVERSE_SYMBOLS = int(os.getenv("MAX_UNIVERSE_SYMBOLS", "200"))
SNAPSHOT_BATCH_SIZE = int(os.getenv("SNAPSHOT_BATCH_SIZE", "100"))
BARS_BATCH_SIZE = int(os.getenv("BARS_BATCH_SIZE", "50"))
BARS_LIMIT = int(os.getenv("BARS_LIMIT", "40"))
INCLUDE_PREMARKET = os.getenv("INCLUDE_PREMARKET", "true").strip().lower() in ("1", "true", "yes")
ENFORCE_MARKET_HOURS = os.getenv("ENFORCE_MARKET_HOURS", "true").strip().lower() in ("1", "true", "yes")

_ASSET_CACHE: Dict[str, object] = {"symbols": [], "ts": 0.0}
_ASSET_CACHE_TTL_SEC = int(os.getenv("ASSET_CACHE_TTL_SEC", "3600"))
_SCAN_LOCK = threading.Lock()
_SCAN_RUNNING = False
_LAST_SCAN_SUMMARY = "No manual/background scan completed yet"
_LAST_4H_RUN_TS = 0.0
_SEEN_4H_ALERTS: Dict[str, float] = {}

_LAST_DEBUG: Dict[str, object] = {
    "has_key": False,
    "has_secret": False,
    "feed_used": "iex",
    "assets_count": 0,
    "candidates_count": 0,
    "bars_5m_keys": 0,
    "bars_1d_keys": 0,
    "bars_symbols_count": 0,
    "market_active": False,
    "bottom_4h_enabled": _HAS_BOTTOM_4H,
    "scan_running": False,
    "last_scan_summary": _LAST_SCAN_SUMMARY,
    "last_error": "",
    "last_scan_ts": 0.0,
}


def _is_us_session_active(include_premarket: bool = INCLUDE_PREMARKET) -> bool:
    now_et = datetime.now(ZoneInfo("America/New_York"))
    if now_et.weekday() >= 5:
        return False
    mins = now_et.hour * 60 + now_et.minute
    start = 4 * 60 if include_premarket else 9 * 60 + 30
    end = 20 * 60
    return start <= mins <= end


def _get_alpaca_creds() -> Tuple[str, str]:
    key = (
        os.getenv("APCA_API_KEY_ID")
        or os.getenv("ALPACA_API_KEY")
        or os.getenv("ALPACA_KEY_ID")
        or ""
    ).strip()
    secret = (
        os.getenv("APCA_API_SECRET_KEY")
        or os.getenv("ALPACA_SECRET_KEY")
        or os.getenv("ALPACA_API_SECRET")
        or ""
    ).strip()
    return key, secret


def _data_feed() -> str:
    feed = (os.getenv("ALPACA_DATA_FEED") or "iex").strip().lower()
    if feed not in ("iex", "sip", "otc"):
        feed = "iex"
    _LAST_DEBUG["feed_used"] = feed
    return feed


def _alpaca_headers() -> Dict[str, str]:
    api_key, api_secret = _get_alpaca_creds()
    return {
        "APCA-API-KEY-ID": api_key,
        "APCA-API-SECRET-KEY": api_secret,
    }


def _http_get_json(
    url: str,
    headers: Dict[str, str],
    timeout: int = 20,
    retries: int = 3,
) -> Optional[dict]:
    req = urllib.request.Request(url, headers=headers, method="GET")
    backoff = 1.5
    for attempt in range(retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", errors="ignore")
                return json.loads(raw) if raw else {}
        except Exception as exc:
            msg = f"GET error ({url.split('?')[0]}): {exc}"
            if "429" in str(exc) and attempt < retries:
                print(f"[app.http] 429 hit, sleeping {backoff:.1f}s (attempt {attempt + 1})")
                time.sleep(backoff)
                backoff *= 2.0
                continue
            _LAST_DEBUG["last_error"] = msg
            print(f"[app.http] {msg}")
            return None
    return None


def _iso_days_ago(days: int) -> str:
    dt = datetime.now(timezone.utc) - timedelta(days=days)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _fetch_active_us_equities() -> List[str]:
    headers = _alpaca_headers()
    if not headers["APCA-API-KEY-ID"] or not headers["APCA-API-SECRET-KEY"]:
        _LAST_DEBUG["last_error"] = "Missing Alpaca API key/secret in environment"
        return []

    now = time.time()
    cached_symbols: List[str] = _ASSET_CACHE["symbols"]  # type: ignore[assignment]
    cached_ts: float = _ASSET_CACHE["ts"]  # type: ignore[assignment]
    if cached_symbols and (now - cached_ts) < _ASSET_CACHE_TTL_SEC:
        _LAST_DEBUG["assets_count"] = len(cached_symbols)
        return cached_symbols

    trading_base = os.getenv("APCA_TRADING_BASE_
