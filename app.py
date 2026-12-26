import json
import os
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Dict, List

from scanner import Bar5m, ScannerConfig, run_loop, scan_once

PORT = int(os.getenv("PORT", "10000"))
SCAN_INTERVAL_SEC = int(os.getenv("SCAN_INTERVAL_SEC", "60"))

# قائمة افتراضية إذا لم تضبط SCAN_SYMBOLS في متغيرات البيئة
DEFAULT_SYMBOLS = [
    "NIO", "MULN", "HUT", "IREN", "CIFR", "CLSK", "JOBY",
    "LUNR", "LCID", "SPCE", "BBAI", "ACHR", "MARA", "SNDL", "SOUN",
]


def _get_symbols() -> List[str]:
    raw = os.getenv("SCAN_SYMBOLS", "").strip()
    if raw:
        return [s.strip().upper() for s in raw.split(",") if s.strip()]
    return DEFAULT_SYMBOLS


def _fetch_alpaca_bars_5m(symbols: List[str], limit: int = 40) -> Dict[str, List[Bar5m]]:
    api_key = os.getenv("APCA_API_KEY_ID", "").strip()
    api_secret = os.getenv("APCA_API_SECRET_KEY", "").strip()
    if not api_key or not api_secret or not symbols:
        return {}

    feed = os.getenv("ALPACA_DATA_FEED", "iex").strip() or "iex"
    params = urllib.parse.urlencode({
        "symbols": ",".join(symbols),
        "timeframe": "5Min",
        "limit": str(limit),
        "feed": feed,
    })
    url = f"https://data.alpaca.markets/v2/stocks/bars?{params}"
    req = urllib.request.Request(
        url,
        headers={
            "APCA-API-KEY-ID": api_key,
            "APCA-API-SECRET-KEY": api_secret,
        },
    )

    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        print(f"[app.alpaca] fetch error: {exc}")
        return {}

    bars_map = payload.get("bars") or {}
    out: Dict[str, List[Bar5m]] = {}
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
            out[sym] = parsed
    return out


def fetch_universe() -> List[Dict]:
    symbols = _get_symbols()
    bars_map = _fetch_alpaca_bars_5m(symbols, limit=40)
    universe: List[Dict] = []
    for sym in symbols:
        bars = bars_map.get(sym)
        if bars:
            universe.append({"symbol": sym, "bars": bars})
    print(f"[app.universe] loaded {len(universe)}/{len(symbols)} symbols with 5m bars")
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
        "text": "✅ Test alert from Auto Penny Inflow Bot (market closed mode active)",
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
        if self.path in ("/", "/health"):
            self._send_text(200, "OK - Auto Penny Inflow Bot")
        elif self.path == "/scan":
            universe = fetch_universe()
            sent = scan_once(universe=universe, cfg=ScannerConfig(), market_open=False)
            self._send_text(200, f"Auto scan done. Symbols: {len(universe)}, Alerts sent: {len(sent)}")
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
            "fetch_universe_fn": fetch_universe,
            "interval_sec": SCAN_INTERVAL_SEC,
            "cfg": cfg,
            "market_open": False,
        },
        daemon=True,
    )
    t.start()
    time.sleep(1)
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print(f"[app] HTTP server listening on 0.0.0.0:{PORT}")
    server.serve_forever()


if __name__ == "__main__":
    main()
