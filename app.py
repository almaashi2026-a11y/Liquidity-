import json
import os
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Dict, List, Optional, Tuple

from scanner import Bar5m, ScannerConfig, run_loop, scan_once

PORT = int(os.getenv("PORT", "10000"))
SCAN_INTERVAL_SEC = int(os.getenv("SCAN_INTERVAL_SEC", "60"))
MAX_UNIVERSE_SYMBOLS = int(os.getenv("MAX_UNIVERSE_SYMBOLS", "600"))
SNAPSHOT_BATCH_SIZE = int(os.getenv("SNAPSHOT_BATCH_SIZE", "200"))
BARS_BATCH_SIZE = int(os.getenv("BARS_BATCH_SIZE", "50"))
BARS_LIMIT = int(os.getenv("BARS_LIMIT", "40"))

_ASSET_CACHE: Dict[str, object] = {"symbols": [], "ts": 0.0}
_ASSET_CACHE_TTL_SEC = int(os.getenv("ASSET_CACHE_TTL_SEC", "3600"))
_LAST_DEBUG: Dict[str, object] = {
    "has_key": False,
    "has_secret": False,
    "assets_count": 0,
    "candidates_count": 0,
    "bars_symbols_count": 0,
    "last_error": "",
    "last_scan_ts": 0.0,
}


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


def _alpaca_headers() -> Dict[str, str]:
    api_key, api_secret = _get_alpaca_creds()
    return {
        "APCA-API-KEY-ID": api_key,
        "APCA-API-SECRET-KEY": api_secret,
    }


def _http_get_json(url: str, headers: Dict[str, str], timeout: int = 20) -> Optional[dict]:
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="ignore")
            return json.loads(raw) if raw else {}
    except Exception as exc:
        msg = f"GET error ({url.split('?')[0]}): {exc}"
        _LAST_DEBUG["last_error"] = msg
        print(f"[app.http] {msg}")
        return None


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

    feed = os.getenv("ALPACA_DATA_FEED", "iex").strip() or "iex"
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
        if not isinstance(payload, dict):
            continue

        for sym, snap in payload.items():
            if not isinstance(snap, dict):
                continue
            daily_bar = snap.get("dailyBar") or snap.get("prevDailyBar") or {}
            trade = snap.get("latestTrade") or {}
            price = float(trade.get("p") or daily_bar.get("c") or 0.0)
            vol = float(daily_bar.get("v") or 0.0)
            dollar_vol = price * vol
            if cfg.min_price <= price <= cfg.max_price:
                candidates.append((sym.upper(), dollar_vol))

    candidates.sort(key=lambda x: x[1], reverse=True)
    selected = candidates[:MAX_UNIVERSE_SYMBOLS]
    _LAST_DEBUG["candidates_count"] = len(selected)
    return selected


def _fetch_alpaca_bars_5m(symbols: List[str], limit: int = BARS_LIMIT) -> Dict[str, List[Bar5m]]:
    headers = _alpaca_headers()
    if not symbols:
        return {}

    feed = os.getenv("ALPACA_DATA_FEED", "iex").strip() or "iex"
    out: Dict[str, List[Bar5m]] = {}

    for i in range(0, len(symbols), BARS_BATCH_SIZE):
        batch = symbols[i : i + BARS_BATCH_SIZE]
        params = urllib.parse.urlencode({
            "symbols": ",".join(batch),
            "timeframe": "5Min",
            "limit": str(limit),
            "adjustment": "raw",
            "feed": feed,
        })
        payload = _http_get_json(
            f"https://data.alpaca.markets/v2/stocks/bars?{params}",
            headers,
            timeout=25,
        )
        if not isinstance(payload, dict):
            continue

        bars_map = payload.get("bars") or {}
        for sym, rows in bars_map.items():
            parsed: List[Bar5m] = []
            for r in rows or []:
                ts = str(r.get("t", ""))
                session_date = ts[:10] if len(ts) >= 10 else None
                parsed.append(
                    Bar5m(
                        open=float(r.get("o", 0.0)),
                        high=float(r.get("h", 0.0)),
                        low=float(r.get("l", 0.0)),
                        close=float(r.get("c", 0.0)),
                        volume=float(r.get("v", 0.0)),
                        session_date=session_date,
                    )
                )
            if parsed:
                out[sym.upper()] = parsed

    if not out:
        print("[app.bars] 5Min empty; trying 1Day fallback for closed market")
        for i in range(0, len(symbols), BARS_BATCH_SIZE):
            batch = symbols[i : i + BARS_BATCH_SIZE]
            params = urllib.parse.urlencode({
                "symbols": ",".join(batch),
                "timeframe": "1Day",
                "limit": str(max(limit, 25)),
                "adjustment": "raw",
                "feed": feed,
            })
            payload = _http_get_json(
                f"https://data.alpaca.markets/v2/stocks/bars?{params}",
                headers,
                timeout=25,
            )
            if not isinstance(payload, dict):
                continue

            bars_map = payload.get("bars") or {}
            for sym, rows in bars_map.items():
                parsed: List[Bar5m] = []
                for r in rows or []:
                    ts = str(r.get("t", ""))
                    session_date = ts[:10] if len(ts) >= 10 else None
                    parsed.append(
                        Bar5m(
                            open=float(r.get("o", 0.0)),
                            high=float(r.get("h", 0.0)),
                            low=float(r.get("l", 0.0)),
                            close=float(r.get("c", 0.0)),
                            volume=float(r.get("v", 0.0)),
                            session_date=session_date,
                        )
                    )
                if parsed:
                    out[sym.upper()] = parsed

    print(f"[app.bars] loaded bars for {len(out)} symbols")
    return out


def fetch_universe(cfg: Optional[ScannerConfig] = None) -> List[Dict]:
    cfg = cfg or ScannerConfig()
    key, secret = _get_alpaca_creds()
    _LAST_DEBUG["has_key"] = bool(key)
    _LAST_DEBUG["has_secret"] = bool(secret)
    _LAST_DEBUG["last_scan_ts"] = time.time()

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


def _send_test_telegram() -> bool:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        print("[app.telegram] missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID")
        return False

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    data = urllib.parse.urlencode({
        "chat_id": chat_id,
        "text": "✅ Test alert from Auto Penny Inflow Bot (auto market-wide mode)",
    }).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return 200 <= resp.status < 300
    except Exception as exc:
        print(f"[app.telegram] test error: {exc}")
        return False


class Handler(BaseHTTPRequestHandler):
    def _send_text(self, status: int, text: str) -> None:
        body = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        cfg = ScannerConfig()
        if self.path in ("/", "/health"):
            self._send_text(200, "OK - Auto Penny Inflow Bot (Market-Wide)")
        elif self.path == "/scan":
            universe = fetch_universe(cfg)
            sent = scan_once(universe=universe, cfg=cfg, market_open=False)
            self._send_text(200, f"Auto scan done. Symbols: {len(universe)}, Alerts sent: {len(sent)}")
        elif self.path == "/debug":
            key, secret = _get_alpaca_creds()
            _LAST_DEBUG["has_key"] = bool(key)
            _LAST_DEBUG["has_secret"] = bool(secret)
            self._send_text(200, json.dumps(_LAST_DEBUG, ensure_ascii=False, indent=2))
        elif self.path == "/test-telegram":
            ok = _send_test_telegram()
            self._send_text(200 if ok else 500, f"Telegram test ok={ok}")
        else:
            self._send_text(404, "Not Found")

    def log_message(self, format, *args):
        print(f"[http] {self.address_string()} - {format % args}")


def main():
    cfg = ScannerConfig()
    t = threading.Thread(
        target=run_loop,
        kwargs={
            "fetch_universe_fn": lambda: fetch_universe(cfg),
            "interval_sec": SCAN_INTERVAL_SEC,
            "cfg": cfg,
            "market_open": False,
        },
        daemon=True,
    )
    t.start()
    time.sleep(1)
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print(f"[app] HTTP server listening on 0.0.0.0:{PORT} (auto penny mode)")
    server.serve_forever()


if __name__ == "__main__":
    main()
