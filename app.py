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

PORT = int(os.getenv("PORT", "10000"))
SCAN_INTERVAL_SEC = int(os.getenv("POLL_INTERVAL_SEC", os.getenv("SCAN_INTERVAL_SEC", "60")))
SCAN_4H_INTERVAL_SEC = int(os.getenv("BOTTOM_4H_INTERVAL_SEC", os.getenv("SCAN_4H_INTERVAL_SEC", "1800")))
BOTTOM_4H_MAX_SYMBOLS = int(os.getenv("BOTTOM_4H_MAX_SYMBOLS", "300"))
BOTTOM_4H_MIN_SCORE = float(os.getenv("BOTTOM_4H_MIN_SCORE", "65"))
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
    "scan_running": False,
    "last_scan_summary": _LAST_SCAN_SUMMARY,
    "last_error": "",
    "last_scan_ts": 0.0,
}


def _get_us_session_mode() -> Tuple[bool, str]:
    now_et = datetime.now(ZoneInfo("America/New_York"))
    if now_et.weekday() >= 5:
        return False, "CLOSED"
    mins = now_et.hour * 60 + now_et.minute
    if 4 * 60 <= mins < 9 * 60 + 30:
        return INCLUDE_PREMARKET, "PREMARKET" if INCLUDE_PREMARKET else "CLOSED"
    if 9 * 60 + 30 <= mins <= 16 * 60:
        return True, "INTRADAY"
    if 16 * 60 < mins <= 20 * 60:
        return INCLUDE_PREMARKET, "AFTERHOURS" if INCLUDE_PREMARKET else "CLOSED"
    return False, "CLOSED"


def _is_us_session_active(include_premarket: bool = INCLUDE_PREMARKET) -> bool:
    active, _ = _get_us_session_mode()
    return active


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
    feed = (os.getenv("ALPACA_FEED") or os.getenv("ALPACA_DATA_FEED") or "iex").strip().lower()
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

    trading_base = os.getenv("APCA_TRADING_BASE_URL", "https://paper-api.alpaca.markets").rstrip("/")
    query = urllib.parse.urlencode({
        "status": "active",
        "asset_class": "us_equity",
    })
    data = _http_get_json(f"{trading_base}/v2/assets?{query}", headers, timeout=30)
    if not isinstance(data, list):
        _LAST_DEBUG["assets_count"] = len(cached_symbols)
        return cached_symbols

    symbols: List[str] = []
    for asset in data:
        if not asset.get("tradable", False):
            continue
        sym = str(asset.get("symbol", "")).strip().upper()
        if not sym or "." in sym or "/" in sym or "-" in sym:
            continue
        symbols.append(sym)

    _ASSET_CACHE["symbols"] = symbols
    _ASSET_CACHE["ts"] = now
    _LAST_DEBUG["assets_count"] = len(symbols)
    print(f"[app.assets] loaded {len(symbols)} tradable US equities")
    return symbols


def _fetch_snapshots_filtered(symbols: List[str], cfg: ScannerConfig) -> List[Tuple[str, float]]:
    headers = _alpaca_headers()
    if not symbols:
        return []

    feed = _data_feed()
    candidates: List[Tuple[str, float]] = []

    for i in range(0, len(symbols), SNAPSHOT_BATCH_SIZE):
        batch = symbols[i : i + SNAPSHOT_BATCH_SIZE]
        query = urllib.parse.urlencode({
            "symbols": ",".join(batch),
            "feed": feed,
        })
        payload = _http_get_json(
            f"https://data.alpaca.markets/v2/stocks/snapshots?{query}",
            headers,
            timeout=20,
        )
        time.sleep(0.35)
        if not isinstance(payload, dict):
            continue

        for sym, snap in payload.items():
            if not isinstance(snap, dict):
                continue
            daily_bar = snap.get("dailyBar") or {}
            prev_bar = snap.get("prevDailyBar") or {}
            trade = snap.get("latestTrade") or {}
            price = float(trade.get("p") or daily_bar.get("c") or 0.0)
            vol = float(daily_bar.get("v") or 0.0)
            dollar_vol = price * vol
            prev_close = float(prev_bar.get("c") or 0.0)
            change_pct = ((price - prev_close) / prev_close * 100.0) if prev_close > 0 else 0.0
            session_vwap = float(daily_bar.get("vw") or 0.0)
            if not (cfg.min_price <= price <= cfg.max_price):
                continue
            if change_pct < cfg.min_change_pct:
                continue
            if vol < cfg.min_day_volume or dollar_vol < cfg.min_liquidity_usd:
                continue
            if cfg.require_above_vwap and session_vwap > 0 and price <= session_vwap:
                continue
            rank = min(change_pct, 100.0) * 1_000_000 + min(dollar_vol, 50_000_000)
            candidates.append((sym.upper(), rank))

    candidates.sort(key=lambda x: x[1], reverse=True)
    selected = candidates[:MAX_UNIVERSE_SYMBOLS]
    _LAST_DEBUG["candidates_count"] = len(selected)
    return selected


def _fetch_bars_timeframe(
    symbols: List[str],
    timeframe: str,
    limit: int,
    start_iso: str,
) -> Dict[str, List[Bar5m]]:
    headers = _alpaca_headers()
    if not symbols:
        return {}
    feed = _data_feed()
    out: Dict[str, List[Bar5m]] = {}
    for i in range(0, len(symbols), BARS_BATCH_SIZE):
        batch = symbols[i : i + BARS_BATCH_SIZE]
        page_token = None
        pages = 0
        while pages < 20:
            params_dict = {
                "symbols": ",".join(batch),
                "timeframe": timeframe,
                "start": start_iso,
                "limit": str(limit),
                "adjustment": "raw",
                "feed": feed,
                "sort": "desc",
            }
            if page_token:
                params_dict["page_token"] = page_token
            payload = _http_get_json(
                f"https://data.alpaca.markets/v2/stocks/bars?{urllib.parse.urlencode(params_dict)}",
                headers,
                timeout=25,
            )
            time.sleep(0.35)
            if not isinstance(payload, dict):
                break
            for sym, rows in (payload.get("bars") or {}).items():
                parsed = out.setdefault(sym.upper(), [])
                for r in rows or []:
                    ts = str(r.get("t", ""))
                    parsed.append(Bar5m(
                        open=float(r.get("o", 0.0)), high=float(r.get("h", 0.0)),
                        low=float(r.get("l", 0.0)), close=float(r.get("c", 0.0)),
                        volume=float(r.get("v", 0.0)), timestamp=ts,
                        session_date=ts[:10] if len(ts) >= 10 else None,
                    ))
            page_token = payload.get("next_page_token")
            pages += 1
            if not page_token:
                break
    for sym, bars in out.items():
        bars.sort(key=lambda b: b.timestamp)
        out[sym] = bars[-400:]
    return out

def _fetch_alpaca_bars_5m(symbols: List[str], limit: int = BARS_LIMIT) -> Dict[str, List[Bar5m]]:
    bars_5m = _fetch_bars_timeframe(symbols=symbols, timeframe="5Min", limit=limit, start_iso=_iso_days_ago(4))
    _LAST_DEBUG["bars_5m_keys"] = len(bars_5m)
    _LAST_DEBUG["bars_1d_keys"] = 0
    print(f"[app.bars] loaded latest 5Min bars for {len(bars_5m)} symbols")
    return bars_5m

def fetch_universe(cfg: Optional[ScannerConfig] = None) -> List[Dict]:
    cfg = cfg or ScannerConfig.from_env()
    key, secret = _get_alpaca_creds()
    _LAST_DEBUG["has_key"] = bool(key)
    _LAST_DEBUG["has_secret"] = bool(secret)
    _LAST_DEBUG["last_scan_ts"] = time.time()
    _LAST_DEBUG["last_error"] = ""

    active_symbols = _fetch_active_us_equities()
    if not active_symbols:
        print("[app.universe] missing Alpaca keys or empty assets list")
        _LAST_DEBUG["bars_symbols_count"] = 0
        return []

    ranked_candidates = _fetch_snapshots_filtered(active_symbols, cfg)
    selected_symbols = [sym for sym, _ in ranked_candidates]
    if not selected_symbols:
        print("[app.universe] 0 penny candidates matched snapshot filters")
        _LAST_DEBUG["bars_symbols_count"] = 0
        return []

    bars_map = _fetch_alpaca_bars_5m(selected_symbols, limit=BARS_LIMIT)
    universe: List[Dict] = []
    for sym in selected_symbols:
        bars = bars_map.get(sym)
        if bars:
            universe.append({"symbol": sym, "bars": bars})

    _LAST_DEBUG["bars_symbols_count"] = len(universe)
    print(
        f"[app.universe] auto penny scan loaded {len(universe)}/{len(selected_symbols)} "
        f"symbols (from {len(active_symbols)} active)"
    )
    return universe


def _send_telegram_text(text: str) -> bool:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        print("[app.telegram] missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID")
        return False

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    data = urllib.parse.urlencode({
        "chat_id": chat_id,
        "text": text,
    }).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return 200 <= resp.status < 300
    except Exception as exc:
        print(f"[app.telegram] send error: {exc}")
        return False


def _fetch_4h_bars(symbols: List[str], limit: int = 120) -> Dict[str, List["BarOHLCV"]]:
    if not _HAS_BOTTOM_4H or not symbols:
        return {}
    headers = _alpaca_headers()
    if not headers["APCA-API-KEY-ID"] or not headers["APCA-API-SECRET-KEY"]:
        return {}

    feed = _data_feed()
    out: Dict[str, List[BarOHLCV]] = {}
    start_iso = _iso_days_ago(60)

    for i in range(0, len(symbols), 50):
        batch = symbols[i : i + 50]
        params = urllib.parse.urlencode({
            "symbols": ",".join(batch),
            "timeframe": "4Hour",
            "start": start_iso,
            "limit": "10000",
            "adjustment": "raw",
            "feed": feed,
            "sort": "desc",
        })
        payload = _http_get_json(
            f"https://data.alpaca.markets/v2/stocks/bars?{params}",
            headers,
            timeout=25,
        )
        time.sleep(0.5)
        if not isinstance(payload, dict):
            continue
        for sym, rows in (payload.get("bars") or {}).items():
            parsed = [
                BarOHLCV(
                    open=float(r.get("o", 0.0)),
                    high=float(r.get("h", 0.0)),
                    low=float(r.get("l", 0.0)),
                    close=float(r.get("c", 0.0)),
                    volume=float(r.get("v", 0.0)),
                    timestamp=str(r.get("t", "")),
                )
                for r in (rows or [])
            ]
            if parsed:
                parsed.sort(key=lambda b: b.timestamp)
                out[sym.upper()] = parsed[-limit:]
    return out


def _run_4h_bottom_scan(
    symbols: List[str],
    cfg: ScannerConfig,
    send_telegram_fn: Callable[[str], bool],
) -> int:
    global _LAST_4H_RUN_TS
    if not _HAS_BOTTOM_4H or not symbols:
        return 0
    now = time.time()
    if now - _LAST_4H_RUN_TS < SCAN_4H_INTERVAL_SEC:
        return 0
    _LAST_4H_RUN_TS = now

    bars_4h = _fetch_4h_bars(symbols[:150])
    signals = scan_4h_bottoms(bars_4h, min_price=cfg.min_price, max_price=cfg.max_price)
    sent_count = 0
    today = datetime.now(timezone.utc).strftime("%Y-%
