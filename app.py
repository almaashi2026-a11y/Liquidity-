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

from scanner import Bar5m, ScannerConfig

try:
    from bottom_4h import BarOHLCV, format_4h_alert, scan_4h_bottoms
    _HAS_BOTTOM_4H = True
except Exception:
    _HAS_BOTTOM_4H = False

try:
    from penny_flow import format_flow_alert, scan_penny_flow
    _HAS_PENNY_FLOW = True
except Exception:
    _HAS_PENNY_FLOW = False

try:
    from hidden_accumulation import format_accumulation_alert, scan_hidden_accumulation
    _HAS_HIDDEN_ACC = True
except Exception:
    _HAS_HIDDEN_ACC = False

try:
    from bottom_accumulation_4h import format_bottom_accumulation_alert, scan_bottom_accumulation
    _HAS_BOTTOM_ACC_4H = True
except Exception:
    _HAS_BOTTOM_ACC_4H = False

try:
    from premarket_breakout import format_premarket_breakout_alert, scan_premarket_breakouts
    _HAS_PREMARKET_BREAKOUT = True
except Exception:
    _HAS_PREMARKET_BREAKOUT = False

PORT = int(os.getenv("PORT", "10000"))
SCAN_INTERVAL_SEC = int(os.getenv("POLL_INTERVAL_SEC", os.getenv("SCAN_INTERVAL_SEC", "60")))
SCAN_4H_INTERVAL_SEC = int(os.getenv("BOTTOM_4H_INTERVAL_SEC", os.getenv("SCAN_4H_INTERVAL_SEC", "1800")))
BOTTOM_4H_MAX_SYMBOLS = int(os.getenv("BOTTOM_4H_MAX_SYMBOLS", "300"))
BOTTOM_4H_MIN_SCORE = float(os.getenv("BOTTOM_4H_MIN_SCORE", "65"))
BOTTOM_4H_OUTSIDE_MARKET = os.getenv("BOTTOM_4H_OUTSIDE_MARKET", "true").strip().lower() in ("1", "true", "yes")
BOTTOM_4H_OUTSIDE_INTERVAL_SEC = int(os.getenv("BOTTOM_4H_OUTSIDE_INTERVAL_SEC", "3600"))
BOTTOM_4H_OUTSIDE_COOLDOWN_SEC = int(os.getenv("BOTTOM_4H_OUTSIDE_COOLDOWN_SEC", "43200"))
PREMARKET_BREAKOUT_ENABLED = os.getenv("PREMARKET_BREAKOUT_ENABLED", "true").strip().lower() in ("1", "true", "yes")
PREMARKET_BREAKOUT_MAX_EXTENSION_PCT = float(os.getenv("PREMARKET_BREAKOUT_MAX_EXTENSION_PCT", "5.0"))
PREMARKET_BREAKOUT_MIN_VOLUME_ACCEL = float(os.getenv("PREMARKET_BREAKOUT_MIN_VOLUME_ACCEL", "1.5"))
MAX_UNIVERSE_SYMBOLS = int(os.getenv("MAX_UNIVERSE_SYMBOLS", "200"))
SNAPSHOT_BATCH_SIZE = int(os.getenv("SNAPSHOT_BATCH_SIZE", "100"))
BARS_BATCH_SIZE = int(os.getenv("BARS_BATCH_SIZE", "25"))
BARS_LIMIT = int(os.getenv("BARS_LIMIT", "10000"))
INCLUDE_PREMARKET = os.getenv("INCLUDE_PREMARKET", "true").strip().lower() in ("1", "true", "yes")
ENFORCE_MARKET_HOURS = os.getenv("ENFORCE_MARKET_HOURS", "true").strip().lower() in ("1", "true", "yes")

_ASSET_CACHE: Dict[str, object] = {"symbols": [], "ts": 0.0}
_ASSET_CACHE_TTL_SEC = int(os.getenv("ASSET_CACHE_TTL_SEC", "3600"))
_SCAN_LOCK = threading.Lock()
_SCAN_RUNNING = False
_LAST_SCAN_SUMMARY = "No manual/background scan completed yet"
_LAST_4H_RUN_TS = 0.0
_SEEN_4H_ALERTS: Dict[str, float] = {}
_SEEN_FLOW_ALERTS: Dict[str, float] = {}
_SEEN_ACC_ALERTS: Dict[str, float] = {}
_SEEN_PREMARKET_BREAKOUTS: Dict[str, float] = {}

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
    "session_mode": "CLOSED",
    "bottom_4h_enabled": _HAS_BOTTOM_4H,
    "bottom_acc_4h_enabled": _HAS_BOTTOM_ACC_4H,
    "penny_flow_enabled": _HAS_PENNY_FLOW,
    "hidden_acc_enabled": _HAS_HIDDEN_ACC,
    "premarket_breakout_enabled": _HAS_PREMARKET_BREAKOUT,
    "scan_running": False,
    "last_scan_summary": _LAST_SCAN_SUMMARY,
    "last_error": "",
    "last_scan_ts": 0.0,
}


def _get_us_session_mode() -> Tuple[bool, str]:
    now_et = datetime.now(ZoneInfo("America/New_York"))
    if now_et.weekday() >= 5:
        return False, "CLOSED"
