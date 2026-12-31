from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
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

try:
    from explosive_momentum import format_explosive_alert, scan_explosive_momentum
    _HAS_EXPLOSIVE = True
except Exception:
    _HAS_EXPLOSIVE = False

try:
    from premarket_best import format_premarket_best_digest, scan_premarket_best
    _HAS_PREMARKET_BEST = True
except Exception:
    _HAS_PREMARKET_BEST = False

PORT = int(os.getenv("PORT", "10000"))
SCAN_INTERVAL_SEC = int(os.getenv("POLL_INTERVAL_SEC", os.getenv("SCAN_INTERVAL_SEC", "60")))
SCAN_4H_INTERVAL_SEC = int(os.getenv("BOTTOM_4H_INTERVAL_SEC", os.getenv("SCAN_4H_INTERVAL_SEC", "1800")))
BOTTOM_4H_MAX_SYMBOLS = int(os.getenv("BOTTOM_4H_MAX_SYMBOLS", "100"))
BOTTOM_4H_MIN_SCORE = float(os.getenv("BOTTOM_4H_MIN_SCORE", "65"))
BOTTOM_4H_OUTSIDE_MARKET = os.getenv("BOTTOM_4H_OUTSIDE_MARKET", "true").strip().lower() in ("1", "true", "yes")
BOTTOM_4H_OUTSIDE_INTERVAL_SEC = int(os.getenv("BOTTOM_4H_OUTSIDE_INTERVAL_SEC", "3600"))
BOTTOM_4H_OUTSIDE_COOLDOWN_SEC = int(os.getenv("BOTTOM_4H_OUTSIDE_COOLDOWN_SEC", "43200"))
PREMARKET_BREAKOUT_ENABLED = os.getenv("PREMARKET_BREAKOUT_ENABLED", "true").strip().lower() in ("1", "true", "yes")
PREMARKET_BREAKOUT_MAX_EXTENSION_PCT = float(os.getenv("PREMARKET_BREAKOUT_MAX_EXTENSION_PCT", "5.0"))
PREMARKET_BREAKOUT_MIN_VOLUME_ACCEL = float(os.getenv("PREMARKET_BREAKOUT_MIN_VOLUME_ACCEL", "1.5"))
EXPLOSIVE_ENABLED = os.getenv("EXPLOSIVE_ENABLED", "true").strip().lower() in ("1", "true", "yes")
EXPLOSIVE_MIN_VOLUME_EXPLOSION = float(os.getenv("EXPLOSIVE_MIN_VOLUME_EXPLOSION", "5.0"))
EXPLOSIVE_MIN_SUPPORT_DELTA = float(os.getenv("EXPLOSIVE_MIN_SUPPORT_DELTA", "5.0"))
EXPLOSIVE_MAX_EXTENSION_PCT = float(os.getenv("EXPLOSIVE_MAX_EXTENSION_PCT", "15.0"))
PREMARKET_BEST_ENABLED = os.getenv("PREMARKET_BEST_ENABLED", "true").strip().lower() in ("1", "true", "yes")
PREMARKET_BEST_INTERVAL_SEC = int(os.getenv("PREMARKET_BEST_INTERVAL_SEC", "300"))
PREMARKET_BEST_TOP_N = int(os.getenv("PREMARKET_BEST_TOP_N", "5"))
PREMARKET_BEST_MIN_SCORE = float(os.getenv("PREMARKET_BEST_MIN_SCORE", "55"))
APP_VERSION = "liquidity-v14-liquidity-speculator-entry"
MAX_UNIVERSE_SYMBOLS = int(os.getenv("MAX_UNIVERSE_SYMBOLS", "80"))
SNAPSHOT_BATCH_SIZE = int(os.getenv("SNAPSHOT_BATCH_SIZE", "500"))
BARS_BATCH_SIZE = int(os.getenv("BARS_BATCH_SIZE", "10"))
BARS_LIMIT = int(os.getenv("BARS_LIMIT", "5000"))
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
_SEEN_EXPLOSIVE_ALERTS: Dict[str, float] = {}
_SEEN_LIQUIDITY_BREAKOUTS: Dict[str, float] = {}
_SEEN_STRONG_INFLOW: Dict[str, float] = {}
_LAST_PREMARKET_BEST_TS = 0.0
_LAST_PREMARKET_BEST_SIGNATURE = ""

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
    "explosive_enabled": _HAS_EXPLOSIVE and EXPLOSIVE_ENABLED,
    "premarket_best_enabled": _HAS_PREMARKET_BEST and PREMARKET_BEST_ENABLED,
    "app_version": APP_VERSION,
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


def _fetch_snapshots_filtered(symbols: List[str], cfg: ScannerConfig, min_change_pct=None, min_day_volume=None, min_liquidity_usd=None, require_above_vwap=None, max_symbols=None, max_price=None) -> List[Tuple[str, float]]:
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
        time.sleep(0.1)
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
            if not (cfg.min_price <= price <= (cfg.max_price if max_price is None else max_price)):
                continue
            if change_pct < (cfg.min_change_pct if min_change_pct is None else min_change_pct):
                continue
            if vol < (cfg.min_day_volume if min_day_volume is None else min_day_volume) or dollar_vol < (cfg.min_liquidity_usd if min_liquidity_usd is None else min_liquidity_usd):
                continue
            if (cfg.require_above_vwap if require_above_vwap is None else require_above_vwap) and session_vwap > 0 and price <= session_vwap:
                continue
            rank = min(change_pct, 50.0) * 2.0 + math.log10(max(dollar_vol, 1.0)) * 12.0 + min(vol / 1_000_000.0, 10.0)
            candidates.append((sym.upper(), rank))

    candidates.sort(key=lambda x: x[1], reverse=True)
    selected = candidates[:(MAX_UNIVERSE_SYMBOLS if max_symbols is None else max_symbols)]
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
        while pages < 5:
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
            time.sleep(0.1)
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
    bars_5m = _fetch_bars_timeframe(symbols=symbols, timeframe="5Min", limit=limit, start_iso=_iso_days_ago(2))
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
    try:
        from zoneinfo import ZoneInfo
        from datetime import datetime as _dt
        _et_now = _dt.now(ZoneInfo("America/New_York"))
        _is_premarket = _et_now.weekday() < 5 and 4 <= _et_now.hour < 10 and not (_et_now.hour == 9 and _et_now.minute >= 30)
    except Exception:
        _is_premarket = False
    if len(ranked_candidates) < 80:
        wide = _fetch_snapshots_filtered(active_symbols, cfg, min_change_pct=3.0, min_day_volume=100_000, min_liquidity_usd=50_000, require_above_vwap=False, max_symbols=80, max_price=6.0)
        seen = {sym for sym, _ in ranked_candidates}
        ranked_candidates.extend([(sym, rank) for sym, rank in wide if sym not in seen])
        _LAST_DEBUG["candidates_count"] = len(ranked_candidates)
        print(f"[app.universe] wide explosive fallback candidates={len(ranked_candidates)}")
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
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    for sig in signals:
        key = f"{sig.symbol}:{sig.pattern}"
        if now - _SEEN_4H_ALERTS.get(key, 0) < cfg.alert_cooldown_sec:
            continue
        _SEEN_4H_ALERTS[key] = now
        if send_telegram_fn(format_4h_alert(sig)):
            sent_count += 1
    return sent_count


def _fetch_bottom_candidates(cfg: ScannerConfig) -> List[str]:
    """Broad liquid penny-stock universe for bottom accumulation.

    Unlike the momentum universe, this does not require a large gain or
    price above VWAP, because accumulation happens before the move.
    """
    active_symbols = _fetch_active_us_equities()
    if not active_symbols:
        return []
    headers = _alpaca_headers()
    feed = _data_feed()
    candidates: List[Tuple[str, float]] = []
    for i in range(0, len(active_symbols), SNAPSHOT_BATCH_SIZE):
        batch = active_symbols[i:i + SNAPSHOT_BATCH_SIZE]
        query = urllib.parse.urlencode({"symbols": ",".join(batch), "feed": feed})
        payload = _http_get_json(
            f"https://data.alpaca.markets/v2/stocks/snapshots?{query}",
            headers,
            timeout=20,
        )
        time.sleep(0.1)
        if not isinstance(payload, dict):
            continue
        for sym, snap in payload.items():
            if not isinstance(snap, dict):
                continue
            daily = snap.get("dailyBar") or {}
            prev = snap.get("prevDailyBar") or {}
            trade = snap.get("latestTrade") or {}
            price = float(trade.get("p") or daily.get("c") or prev.get("c") or 0.0)
            volume = float(daily.get("v") or prev.get("v") or 0.0)
            dollar_volume = price * volume
            if not (cfg.min_price <= price <= cfg.max_price):
                continue
            if volume < 250_000 or dollar_volume < 100_000:
                continue
            candidates.append((sym.upper(), dollar_volume))
    candidates.sort(key=lambda x: x[1], reverse=True)
    selected = [sym for sym, _ in candidates[:BOTTOM_4H_MAX_SYMBOLS]]
    _LAST_DEBUG["bottom_4h_candidates"] = len(selected)
    return selected


def _run_bottom_accumulation_4h_scan(
    cfg: ScannerConfig,
    send_telegram_fn: Callable[[str], bool],
    outside_market: bool = False,
) -> int:
    global _LAST_4H_RUN_TS
    if not _HAS_BOTTOM_ACC_4H:
        return 0
    if outside_market and not BOTTOM_4H_OUTSIDE_MARKET:
        return 0
    now = time.time()
    interval = BOTTOM_4H_OUTSIDE_INTERVAL_SEC if outside_market else SCAN_4H_INTERVAL_SEC
    if now - _LAST_4H_RUN_TS < interval:
        return 0
    _LAST_4H_RUN_TS = now
    symbols = _fetch_bottom_candidates(cfg)
    if not symbols:
        return 0
    bars_4h = _fetch_4h_bars(symbols, limit=120)
    signals = scan_bottom_accumulation(
        bars_4h,
        min_price=cfg.min_price,
        max_price=cfg.max_price,
        min_score=BOTTOM_4H_MIN_SCORE,
        limit=10,
    )
    sent_count = 0
    for sig in signals:
        key = f"BOTTOM4H:{sig.symbol}:{sig.status}"
        cooldown = BOTTOM_4H_OUTSIDE_COOLDOWN_SEC if outside_market else max(cfg.alert_cooldown_sec, SCAN_4H_INTERVAL_SEC)
        if now - _SEEN_4H_ALERTS.get(key, 0) < cooldown:
            continue
        _SEEN_4H_ALERTS[key] = now
        if send_telegram_fn(format_bottom_accumulation_alert(sig)):
            sent_count += 1
    return sent_count


def _run_premarket_breakout_scan(
    universe: List[Dict],
    cfg: ScannerConfig,
    session_mode: str,
    send_telegram_fn: Callable[[str], bool],
) -> int:
    if not PREMARKET_BREAKOUT_ENABLED or not _HAS_PREMARKET_BREAKOUT:
        return 0
    if session_mode != "INTRADAY" or not universe:
        return 0
    signals = scan_premarket_breakouts(
        universe=universe,
        min_price=cfg.min_price,
        max_price=cfg.max_price,
        max_extension_pct=PREMARKET_BREAKOUT_MAX_EXTENSION_PCT,
        min_volume_acceleration=PREMARKET_BREAKOUT_MIN_VOLUME_ACCEL,
        limit=10,
    )
    _LAST_DEBUG["pm_breakout_symbols"] = [sig.symbol for sig in signals]
    sent_count = 0
    now = time.time()
    today = datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
    for sig in signals:
        key = f"PMBREAK:{today}:{sig.symbol}"
        if key in _SEEN_PREMARKET_BREAKOUTS:
            continue
        _SEEN_PREMARKET_BREAKOUTS[key] = now
        if send_telegram_fn(format_premarket_breakout_alert(sig)):
            sent_count += 1
    return sent_count


def _run_explosive_scan(
    universe: List[Dict],
    cfg: ScannerConfig,
    send_telegram_fn: Callable[[str], bool],
) -> int:
    if not EXPLOSIVE_ENABLED or not _HAS_EXPLOSIVE or not universe:
        return 0
    signals = scan_explosive_momentum(
        universe=universe,
        min_price=cfg.min_price,
        max_price=cfg.max_price,
        min_change_pct=cfg.min_change_pct,
        min_volume_explosion=EXPLOSIVE_MIN_VOLUME_EXPLOSION,
        min_support_delta=EXPLOSIVE_MIN_SUPPORT_DELTA,
        max_extension_pct=EXPLOSIVE_MAX_EXTENSION_PCT,
        min_dollar_volume=cfg.min_liquidity_usd,
        limit=8,
    )
    sent_count = 0
    now = time.time()
    today = datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
    for sig in signals:
        key = f"EXPLOSIVE:{today}:{sig.symbol}"
        if now - _SEEN_EXPLOSIVE_ALERTS.get(key, 0) < max(cfg.alert_cooldown_sec, 3600):
            continue
        _SEEN_EXPLOSIVE_ALERTS[key] = now
        if send_telegram_fn(format_explosive_alert(sig)):
            sent_count += 1
    return sent_count


def _run_premarket_best_scan(
    universe: List[Dict],
    cfg: ScannerConfig,
    session_mode: str,
    send_telegram_fn: Callable[[str], bool],
) -> int:
    global _LAST_PREMARKET_BEST_TS, _LAST_PREMARKET_BEST_SIGNATURE
    if not PREMARKET_BEST_ENABLED or not _HAS_PREMARKET_BEST or session_mode != "PREMARKET" or not universe:
        return 0
    now = time.time()
    if now - _LAST_PREMARKET_BEST_TS < PREMARKET_BEST_INTERVAL_SEC:
        return 0
    signals = scan_premarket_best(
        universe=universe,
        min_price=cfg.min_price,
        max_price=cfg.max_price,
        min_score=PREMARKET_BEST_MIN_SCORE,
        limit=max(1, min(PREMARKET_BEST_TOP_N, 5)),
    )
    _LAST_DEBUG["premarket_best_count"] = len(signals)
    _LAST_DEBUG["premarket_best_symbols"] = [sig.symbol for sig in signals]
    if not signals:
        _LAST_PREMARKET_BEST_TS = now - max(0, PREMARKET_BEST_INTERVAL_SEC - 300)
        return 0
    signature = ",".join(f"{sig.symbol}:{round(sig.score)}" for sig in signals)
    if signature == _LAST_PREMARKET_BEST_SIGNATURE and now - _LAST_PREMARKET_BEST_TS < PREMARKET_BEST_INTERVAL_SEC * 2:
        return 0
    if send_telegram_fn(format_premarket_best_digest(signals)):
        _LAST_PREMARKET_BEST_TS = now
        _LAST_PREMARKET_BEST_SIGNATURE = signature
        return 1
    return 0


def _run_penny_flow_scan(
    universe: List[Dict],
    cfg: ScannerConfig,
    session_mode: str,
    send_telegram_fn: Callable[[str], bool],
) -> int:
    if not _HAS_PENNY_FLOW or not universe:
        return 0
    flow_session = session_mode if session_mode in ("PREMARKET", "AFTERHOURS") else "INTRADAY_INFLOW"
    signals = scan_penny_flow(universe=universe, session=flow_session, cfg=cfg, limit=6)
    sent_count = 0
    now = time.time()
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    for sig in signals:
        key = f"{sig.session}:{sig.symbol}"
        if now - _SEEN_FLOW_ALERTS.get(key, 0) < cfg.alert_cooldown_sec:
            continue
        _SEEN_FLOW_ALERTS[key] = now
        if send_telegram_fn(format_flow_alert(sig)):
            sent_count += 1
    return sent_count


def _run_hidden_acc_scan(
    universe: List[Dict],
    cfg: ScannerConfig,
    send_telegram_fn: Callable[[str], bool],
) -> int:
    if not _HAS_HIDDEN_ACC or not universe:
        return 0
    signals = scan_hidden_accumulation(
        universe=universe,
        min_price=cfg.min_price,
        max_price=cfg.max_price,
        limit=6,
    )
    sent_count = 0
    now = time.time()
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    for sig in signals:
        key = f"ACC:{sig.symbol}"
        if now - _SEEN_ACC_ALERTS.get(key, 0) < cfg.alert_cooldown_sec:
            continue
        _SEEN_ACC_ALERTS[key] = now
        if send_telegram_fn(format_accumulation_alert(sig)):
            sent_count += 1
    return sent_count


def _run_liquidity_breakout_scan(universe, cfg, send_telegram_fn) -> int:
    """Strong-liquidity breakout: close above prior 20-bar high, volume surge, dollar liquidity."""
    sent = 0
    now = time.time()
    hits = []
    for item in universe or []:
        bars = item.get("bars") or []
        if len(bars) < 30:
            continue
        last = bars[-1]
        price = float(getattr(last, "close", 0.0) or 0.0)
        if not (cfg.min_price <= price <= max(cfg.max_price, 20.0)):
            continue
        prior_high = max(float(getattr(b, "high", 0.0) or 0.0) for b in bars[-21:-1])
        if prior_high <= 0 or price <= prior_high:
            continue
        recent_vol = sum(float(getattr(b, "volume", 0.0) or 0.0) for b in bars[-3:]) / 3.0
        base_vols = sorted(float(getattr(b, "volume", 0.0) or 0.0) for b in bars[-60:-3] if float(getattr(b, "volume", 0.0) or 0.0) > 0)
        baseline = base_vols[len(base_vols)//2] if base_vols else 0.0
        accel = recent_vol / baseline if baseline > 0 else 0.0
        dollar_vol = sum(float(getattr(b, "close", 0.0) or 0.0) * float(getattr(b, "volume", 0.0) or 0.0) for b in bars[-12:])
        if accel < 2.0 or dollar_vol < 500_000:
            continue
        hits.append((item.get("symbol", ""), price, prior_high, accel, dollar_vol))
    hits.sort(key=lambda x: x[4], reverse=True)
    _LAST_DEBUG["liquidity_breakout_symbols"] = [h[0] for h in hits[:5]]
    for sym, price, prior_high, accel, dollar_vol in hits[:5]:
        if now - _SEEN_LIQUIDITY_BREAKOUTS.get(sym, 0) < 1800:
            continue
        _SEEN_LIQUIDITY_BREAKOUTS[sym] = now
        text = (f"🚀 اختراق سيولة قوية | {sym}\nالسعر {price:.4f} فوق قمة سابقة {prior_high:.4f}\n"
                f"تسارع الحجم {accel:.2f}x | سيولة آخر ساعة ${dollar_vol:,.0f}\n"
                "مراقبة فقط: تأكد إغلاق 5 دقائق فوق المستوى ومتوسط السعر ودلتا داعمة فوق +5% قبل أي دخول.")
        if send_telegram_fn(text):
            sent += 1
    return sent


def _run_strong_inflow_scan(universe, cfg, send_telegram_fn) -> int:
    """Strong liquidity inflow alert with breakout, stop and three targets."""
    sent = 0
    now = time.time()
    hits = []
    for item in universe or []:
        bars = item.get("bars") or []
        if len(bars) < 40:
            continue
        last = bars[-1]
        price = float(getattr(last, "close", 0.0) or 0.0)
        if not (cfg.min_price <= price <= 6.0):
            continue
        session = bars[-78:]
        dollar_vol = sum(float(getattr(b, "close", 0.0) or 0.0) * float(getattr(b, "volume", 0.0) or 0.0) for b in session)
        recent_vol = sum(float(getattr(b, "volume", 0.0) or 0.0) for b in bars[-3:]) / 3.0
        base_vols = sorted(float(getattr(b, "volume", 0.0) or 0.0) for b in bars[-60:-3] if float(getattr(b, "volume", 0.0) or 0.0) > 0)
        baseline = base_vols[len(base_vols)//2] if base_vols else 0.0
        accel = recent_vol / baseline if baseline > 0 else 0.0
        delta_num = delta_den = 0.0
        for b in bars[-10:]:
            h = float(getattr(b, "high", 0.0) or 0.0); l = float(getattr(b, "low", 0.0) or 0.0)
            c = float(getattr(b, "close", 0.0) or 0.0); v = float(getattr(b, "volume", 0.0) or 0.0)
            weight = ((c - l) / (h - l) * 2.0 - 1.0) if h > l else 0.0
            delta_num += weight * v; delta_den += v
        delta_pct = delta_num / delta_den * 100.0 if delta_den > 0 else 0.0
        vwap_num = sum(((float(getattr(b,"high",0.0) or 0.0)+float(getattr(b,"low",0.0) or 0.0)+float(getattr(b,"close",0.0) or 0.0))/3.0) * float(getattr(b,"volume",0.0) or 0.0) for b in session)
        vwap_den = sum(float(getattr(b,"volume",0.0) or 0.0) for b in session)
        vwap = vwap_num / vwap_den if vwap_den > 0 else 0.0
        prior_high = max(float(getattr(b, "high", 0.0) or 0.0) for b in bars[-21:-1])
        recent_move_pct = (price / float(getattr(bars[-13], "close", price) or price) - 1.0) * 100.0 if len(bars) >= 13 else 0.0
        if dollar_vol < 1_000_000 or accel < 3.0 or delta_pct < 10.0 or price <= vwap or recent_move_pct < 5.0:
            continue
        recent_low = min(float(getattr(b, "low", price) or price) for b in bars[-12:])
        stop = max(min(recent_low, vwap) * 0.985, price * 0.92)
        if stop >= price:
            stop = price * 0.95
        risk = max(price - stop, price * 0.02)
        breakout = max(prior_high, price)
        tp1 = max(price + risk * 1.5, breakout * 1.01)
        tp2 = price + risk * 2.5
        tp3 = price + risk * 4.0
        inflow_est = dollar_vol * max(0.0, min(1.0, 0.5 + delta_pct / 200.0))
        outflow_est = max(0.0, dollar_vol - inflow_est)
        spec_score = min(100.0, min(accel, 10.0) * 4.0 + max(0.0, delta_pct) * 1.2 + min(recent_move_pct, 30.0) * 1.0 + min(dollar_vol / 500_000.0, 20.0))
        hits.append((item.get("symbol", ""), price, dollar_vol, accel, delta_pct, vwap, breakout, stop, tp1, tp2, tp3, inflow_est, outflow_est, spec_score, recent_move_pct))
    hits.sort(key=lambda x: x[2], reverse=True)
    _LAST_DEBUG["strong_inflow_symbols"] = [h[0] for h in hits[:5]]
    for sym, price, dollar_vol, accel, delta_pct, vwap, breakout, stop, tp1, tp2, tp3, inflow_est, outflow_est, spec_score, recent_move_pct in hits[:5]:
        if now - _SEEN_STRONG_INFLOW.get(sym, 0) < 1800:
            continue
        _SEEN_STRONG_INFLOW[sym] = now
        label = "🔥 سيولة + دخول مضارب" if spec_score >= 70 else "💧 دخول سيولة قوية"
        text = (f"{label} | {sym}\nالسعر {price:.4f} | سيولة الجلسة ${dollar_vol:,.0f}\n"
                f"داخلة تقديرية ${inflow_est:,.0f} | خارجة ${outflow_est:,.0f} | صافي ${inflow_est-outflow_est:,.0f}\n"
                f"قوة المضارب {spec_score:.0f}/100 | تسارع الحجم {accel:.2f}x | دلتا {delta_pct:+.2f}% | حركة ساعة {recent_move_pct:+.2f}% | متوسط السعر {vwap:.4f}\n"
                f"الاختراق فوق {breakout:.4f} | وقف الخسارة {stop:.4f}\n"
                f"الأهداف: {tp1:.4f} ثم {tp2:.4f} ثم {tp3:.4f}\n"
                "مراقبة فقط: لا دخول إلا إغلاق 5 دقائق فوق الاختراق ومتوسط السعر ودلتا داعمة فوق +5%.")
        if send_telegram_fn(text):
            sent += 1
    return sent


def _execute_scan_job(cfg: ScannerConfig, force_alerts: bool = False) -> None:
    global _SCAN_RUNNING, _LAST_SCAN_SUMMARY
    with _SCAN_LOCK:
        _SCAN_RUNNING = True
        _LAST_DEBUG["scan_running"] = True
        _LAST_DEBUG["scan_started_ts"] = time.time()
    try:
        market_active, session_mode = _get_us_session_mode()
        _LAST_DEBUG["market_active"] = market_active
        _LAST_DEBUG["session_mode"] = session_mode
        effective_market_open = True if force_alerts else (market_active if ENFORCE_MARKET_HOURS else True)
        effective_session = session_mode if session_mode != "CLOSED" else "INTRADAY"

        _LAST_DEBUG["scan_stage"] = "fetching liquidity universe"
        universe = fetch_universe(cfg) if effective_market_open else []
        _LAST_DEBUG["scan_stage"] = "scanning liquidity"
        sent_count = 0

        sent_flow = 0
        sent_4h = 0
        sent_acc = 0
        sent_pm_breakout = 0
        sent_explosive = 0
        sent_premarket_best = 0
        sent_liquidity_breakout = 0
        sent_strong_inflow = 0
        if effective_market_open and universe:
            sent_premarket_best = _run_premarket_best_scan(universe, cfg, effective_session, _send_telegram_text)
            sent_pm_breakout = _run_premarket_breakout_scan(universe, cfg, effective_session, _send_telegram_text)
            sent_flow = _run_penny_flow_scan(universe, cfg, effective_session, _send_telegram_text)
            sent_explosive = _run_explosive_scan(universe, cfg, _send_telegram_text)
            sent_acc = _run_hidden_acc_scan(universe, cfg, _send_telegram_text)
            sent_liquidity_breakout = _run_liquidity_breakout_scan(universe, cfg, _send_telegram_text)
            sent_strong_inflow = _run_strong_inflow_scan(universe, cfg, _send_telegram_text)
        _LAST_DEBUG["scan_stage"] = "bottom accumulation"
        sent_4h = _run_bottom_accumulation_4h_scan(
            cfg,
            _send_telegram_text,
            outside_market=not effective_market_open,
        )

        _LAST_SCAN_SUMMARY = (
            f"Done. Symbols: {len(universe)}, "
            f"Flow: {sent_flow}, Acc: {sent_acc}, 4H Bottom Acc: {sent_4h}, PM Breakout: {sent_pm_breakout}, Explosive: {sent_explosive}, Premarket Best: {sent_premarket_best}, Liquidity Breakout: {sent_liquidity_breakout}, Strong Inflow: {sent_strong_inflow}, session={session_mode}, version={APP_VERSION}"
        )
        print(f"[app.scan] {_LAST_SCAN_SUMMARY}")
    except Exception as exc:
        _LAST_SCAN_SUMMARY = f"Error: {exc}"
        _LAST_DEBUG["last_error"] = str(exc)
        print(f"[app.scan] {_LAST_SCAN_SUMMARY}")
    finally:
        _LAST_DEBUG["last_scan_summary"] = _LAST_SCAN_SUMMARY
        _LAST_DEBUG["scan_completed_ts"] = time.time()
        with _SCAN_LOCK:
            _SCAN_RUNNING = False
            _LAST_DEBUG["scan_running"] = False


def trigger_async_scan(cfg: Optional[ScannerConfig] = None, force_alerts: bool = False) -> Tuple[bool, str]:
    global _SCAN_RUNNING
    cfg = cfg or ScannerConfig.from_env()
    with _SCAN_LOCK:
        if _SCAN_RUNNING:
            return False, "Scan is already running in background. Check /debug in a moment."
        _SCAN_RUNNING = True
        _LAST_DEBUG["scan_running"] = True

    t = threading.Thread(target=_execute_scan_job, args=(cfg, force_alerts), daemon=True)
    t.start()
    return True, "Scan started in background. Check /debug in ~15-30s."


def _send_test_telegram() -> bool:
    return _send_telegram_text("✅ Test alert from Auto Penny Inflow Bot (free Alpaca feed mode)")


def _is_authorized(handler: BaseHTTPRequestHandler) -> bool:
    expected = os.getenv("ADMIN_TOKEN", "").strip()
    if not expected:
        return False
    supplied = handler.headers.get("X-Admin-Token", "").strip()
    query = urllib.parse.parse_qs(urllib.parse.urlparse(handler.path).query)
    supplied = supplied or (query.get("token") or [""])[0]
    return supplied == expected


class Handler(BaseHTTPRequestHandler):
    def _send_text(self, status: int, text: str) -> None:
        body = text.encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        cfg = ScannerConfig.from_env()
        path = self.path.split("?", 1)[0]
        if path not in ("/", "/health", "/status") and not _is_authorized(self):
            self._send_text(403, "Forbidden: set ADMIN_TOKEN and pass X-Admin-Token header")
        elif path in ("/", "/health"):
            self._send_text(200, "OK - Auto Penny Inflow Bot (Free Feed Mode)")
        elif path == "/status":
            active, mode = _get_us_session_mode()
            status = {
                "service": "running",
                "market_active": active,
                "session_mode": mode,
                "scan_running": _SCAN_RUNNING,
                "scan_started_ts": _LAST_DEBUG.get("scan_started_ts", 0.0),
                "scan_completed_ts": _LAST_DEBUG.get("scan_completed_ts", 0.0),
                "last_scan_summary": _LAST_SCAN_SUMMARY,
                "candidates_count": _LAST_DEBUG.get("candidates_count", 0),
                "bottom_4h_candidates": _LAST_DEBUG.get("bottom_4h_candidates", 0),
                "bottom_accumulation_4h": _HAS_BOTTOM_ACC_4H,
                "premarket_breakout": _HAS_PREMARKET_BREAKOUT,
                "explosive_momentum": _HAS_EXPLOSIVE and EXPLOSIVE_ENABLED,
                "premarket_best": _HAS_PREMARKET_BEST and PREMARKET_BEST_ENABLED,
                "premarket_best_symbols": _LAST_DEBUG.get("premarket_best_symbols", []),
                "liquidity_symbols": _LAST_DEBUG.get("premarket_best_symbols", []),
                "liquidity_breakout_symbols": _LAST_DEBUG.get("liquidity_breakout_symbols", []),
                "strong_inflow_symbols": _LAST_DEBUG.get("strong_inflow_symbols", []),
                "pm_breakout_symbols": _LAST_DEBUG.get("pm_breakout_symbols", []),
                "scan_stage": _LAST_DEBUG.get("scan_stage", ""),
                "app_version": APP_VERSION,
                "penny_flow": _HAS_PENNY_FLOW,
                "hidden_accumulation": _HAS_HIDDEN_ACC,
            }
            self._send_text(200, json.dumps(status, ensure_ascii=False, indent=2))
        elif path == "/scan":
            started, msg = trigger_async_scan(cfg, force_alerts=False)
            self._send_text(202 if started else 200, msg)
        elif path == "/debug":
            key, secret = _get_alpaca_creds()
            active, mode = _get_us_session_mode()
            _LAST_DEBUG["has_key"] = bool(key)
            _LAST_DEBUG["has_secret"] = bool(secret)
            _LAST_DEBUG["market_active"] = active
            _LAST_DEBUG["session_mode"] = mode
            _LAST_DEBUG["bottom_4h_enabled"] = _HAS_BOTTOM_4H
            _LAST_DEBUG["bottom_acc_4h_enabled"] = _HAS_BOTTOM_ACC_4H
            _LAST_DEBUG["penny_flow_enabled"] = _HAS_PENNY_FLOW
            _LAST_DEBUG["hidden_acc_enabled"] = _HAS_HIDDEN_ACC
            _LAST_DEBUG["premarket_breakout_enabled"] = _HAS_PREMARKET_BREAKOUT
            _LAST_DEBUG["explosive_enabled"] = _HAS_EXPLOSIVE and EXPLOSIVE_ENABLED
            _LAST_DEBUG["premarket_best_enabled"] = _HAS_PREMARKET_BEST and PREMARKET_BEST_ENABLED
            _LAST_DEBUG["app_version"] = APP_VERSION
            _LAST_DEBUG["scan_running"] = _SCAN_RUNNING
            _LAST_DEBUG["last_scan_summary"] = _LAST_SCAN_SUMMARY
            _data_feed()
            self._send_text(200, json.dumps(_LAST_DEBUG, ensure_ascii=False, indent=2))
        elif path == "/test-telegram":
            ok = _send_test_telegram()
            self._send_text(200 if ok else 500, f"Telegram test ok={ok}")
        else:
            self._send_text(404, "Not Found")

    def log_message(self, format, *args):
        print(f"[http] {self.address_string()} - {format % args}")


def _keepalive_loop() -> None:
    url = os.getenv("RENDER_EXTERNAL_URL", "https://liquidity-ofhz.onrender.com").rstrip("/") + "/health"
    while True:
        try:
            urllib.request.urlopen(url, timeout=15).read()
            print("[app.keepalive] ping ok always")
        except Exception as exc:
            print(f"[app.keepalive] {exc}")
        time.sleep(240)


def _background_loop(cfg: ScannerConfig) -> None:
    while True:
        try:
            _execute_scan_job(cfg, force_alerts=False)
        except Exception as exc:
            print(f"[app.loop] error: {exc}")
        time.sleep(SCAN_INTERVAL_SEC)


def main():
    cfg = ScannerConfig.from_env()
    t = threading.Thread(target=_background_loop, args=(cfg,), daemon=True)
    t.start()
    threading.Thread(target=_keepalive_loop, daemon=True).start()
    time.sleep(1)
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print(f"[app] HTTP server listening on 0.0.0.0:{PORT} (async scan + flow + acc + 4H bottoms)")
    server.serve_forever()


if __name__ == "__main__":
    main()
