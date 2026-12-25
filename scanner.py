import os
import time
import logging
from datetime import datetime, timezone, timedelta
import requests

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")

ALPACA_KEY = os.getenv("ALPACA_API_KEY", "").strip()
ALPACA_SECRET = os.getenv("ALPACA_SECRET_KEY", "").strip()
ALPACA_DATA_URL = os.getenv("ALPACA_DATA_URL", "https://data.alpaca.markets").rstrip("/")
ALPACA_FEED = os.getenv("ALPACA_FEED", "iex").strip()

TG_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TG_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()

# إعدادات الفحص التلقائي لأسهم البني ستوك
PENNY_MIN_PRICE = float(os.getenv("PENNY_MIN_PRICE", "0.15"))
PENNY_MAX_PRICE = float(os.getenv("PENNY_MAX_PRICE", "5.00"))
PENNY_MIN_DAY_VOL = float(os.getenv("PENNY_MIN_DAY_VOL", "500000"))
PENNY_MIN_CHG_PCT = float(os.getenv("PENNY_MIN_CHG_PCT", "8.0"))
MAX_SCAN_SYMBOLS = int(os.getenv("MAX_SCAN_SYMBOLS", "40"))

# شروط السيولة القوية الداخلة
MIN_LIQ_IN_USD = float(os.getenv("MIN_LIQ_IN_USD", "150000"))
MIN_RVOL = float(os.getenv("MIN_RVOL", "2.0"))
MIN_BUY_RATIO = float(os.getenv("MIN_BUY_RATIO", "0.62"))
REQUIRE_ABOVE_VWAP = os.getenv("REQUIRE_ABOVE_VWAP", "true").lower() == "true"

ALERT_COOLDOWN_SEC = int(os.getenv("ALERT_COOLDOWN_SEC", "900"))
POLL_INTERVAL_SEC = int(os.getenv("POLL_INTERVAL_SEC", "60"))

_last_alerted: dict[str, float] = {}


def _alpaca_headers() -> dict[str, str]:
    return {
        "APCA-API-KEY-ID": ALPACA_KEY,
        "APCA-API-SECRET-KEY": ALPACA_SECRET,
    }


def discover_penny_candidates() -> list[str]:
    """يستخرج تلقائياً أنشط أسهم البني الصاعدة من لقطات السوق في Alpaca."""
    if not ALPACA_KEY or not ALPACA_SECRET:
        return []
    url = f"{ALPACA_DATA_URL}/v2/stocks/snapshots"
    params = {"feed": ALPACA_FEED, "limit": 1000}
    resp = requests.get(url, headers=_alpaca_headers(), params=params, timeout=20)
    resp.raise_for_status()
    snaps = resp.json() or {}

    scored: list[tuple[float, str]] = []
    for sym, snap in snaps.items():
        if not isinstance(snap, dict):
            continue
        daily = snap.get("dailyBar") or {}
        prev_daily = snap.get("prevDailyBar") or {}
        latest_trade = snap.get("latestTrade") or {}

        price = float(latest_trade.get("p") or daily.get("c") or 0.0)
        prev_close = float(prev_daily.get("c") or 0.0)
        day_vol = float(daily.get("v") or 0.0)

        if not (PENNY_MIN_PRICE <= price <= PENNY_MAX_PRICE):
            continue
        if day_vol < PENNY_MIN_DAY_VOL or prev_close <= 0:
            continue

        chg_pct = ((price / prev_close) - 1.0) * 100.0
        if chg_pct < PENNY_MIN_CHG_PCT:
            continue

        # ترتيب حسب زخم الدولار (التغير × حجم اليوم)
        rank_score = chg_pct * (day_vol / 1_000_000.0)
        scored.append((rank_score, sym.upper()))

    scored.sort(key=lambda x: x[0], reverse=True)
    return [sym for _, sym in scored[:MAX_SCAN_SYMBOLS]]


def fetch_bars_5m(symbols: list[str]) -> dict[str, list[dict]]:
    if not symbols or not ALPACA_KEY or not ALPACA_SECRET:
        return {}
    start_dt = (datetime.now(timezone.utc) - timedelta(hours=4)).strftime("%Y-%m-%dT%H:%M:%SZ")
    url = f"{ALPACA_DATA_URL}/v2/stocks/bars"
    params = {
        "symbols": ",".join(symbols),
        "timeframe": "5Min",
        "start": start_dt,
        "limit": 1000,
        "feed": ALPACA_FEED,
        "adjustment": "raw",
    }
    resp = requests.get(url, headers=_alpaca_headers(), params=params, timeout=20)
    resp.raise_for_status()
    data = resp.json()
    return data.get("bars", {}) or {}


def calc_inflow_metrics(bars: list[dict]) -> dict | None:
    if len(bars) < 6:
        return None
    last = bars[-1]
    prev_bars = bars[-21:-1] if len(bars) > 21 else bars[:-1]

    high = float(last.get("h", 0.0))
    low = float(last.get("l", 0.0))
    open_px = float(last.get("o", 0.0))
    close_px = float(last.get("c", 0.0))
    vol = float(last.get("v", 0.0))
    vwap = float(last.get("vw", close_px) or close_px)

    if close_px <= 0 or vol <= 0:
        return None

    rng = high - low
    buy_ratio = (close_px - low) / rng if rng > 0 else 0.5
    low_wick = max(0.0, min(open_px, close_px) - low)
    high_wick = max(0.0, high - max(open_px, close_px))
    wick_bias = ((low_wick - high_wick) / rng) * 0.25 if rng > 0 else 0.0
    adj_ratio = max(0.0, min(1.0, buy_ratio + wick_bias))

    buy_vol = vol * adj_ratio
    sell_vol = vol - buy_vol
    delta = buy_vol - sell_vol
    liq_in_usd = buy_vol * close_px
    liq_out_usd = sell_vol * close_px
    net_flow_usd = liq_in_usd - liq_out_usd

    avg_vol = sum(float(b.get("v", 0.0)) for b in prev_bars) / max(1, len(prev_bars))
    rvol = vol / avg_vol if avg_vol > 0 else 0.0

    return {
        "close": close_px,
        "vwap": vwap,
        "above_vwap": close_px >= vwap,
        "vol": vol,
        "buy_ratio": adj_ratio,
        "delta": delta,
        "liq_in_usd": liq_in_usd,
        "liq_out_usd": liq_out_usd,
        "net_flow_usd": net_flow_usd,
        "rvol": rvol,
        "bar_ts": last.get("t", ""),
    }


def send_telegram(text: str) -> None:
    if not TG_TOKEN or not TG_CHAT_ID:
        logging.warning("Telegram credentials missing; skipping alert.")
        return
    url = f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage"
    payload = {
        "chat_id": TG_CHAT_ID,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    resp = requests.post(url, json=payload, timeout=10)
    resp.raise_for_status()


def fmt_usd(val: float) -> str:
    sign = "+" if val > 0 else ""
    abs_v = abs(val)
    if abs_v >= 1_000_000:
        return f"{sign}{val / 1_000_000:.2f}M$"
    if abs_v >= 1_000:
        return f"{sign}{val / 1_000:.1f}K$"
    return f"{sign}{val:.0f}$"


def scan_once() -> int:
    candidates = discover_penny_candidates()
    if not candidates:
        logging.info("No penny candidates matched discovery filters.")
        return 0

    bars_map = fetch_bars_5m(candidates)
    sent = 0
    now = time.time()

    for sym in candidates:
        m = calc_inflow_metrics(bars_map.get(sym, []))
        if not m:
            continue

        vwap_ok = (not REQUIRE_ABOVE_VWAP) or m["above_vwap"]
        triggered = (
            m["liq_in_usd"] >= MIN_LIQ_IN_USD
            and m["rvol"] >= MIN_RVOL
            and m["buy_ratio"] >= MIN_BUY_RATIO
            and m["net_flow_usd"] > 0
            and vwap_ok
        )
        if not triggered:
            continue

        last_t = _last_alerted.get(sym, 0.0)
        if now - last_t < ALERT_COOLDOWN_SEC:
            continue

        vwap_tag = "فوق VWAP ✅" if m["above_vwap"] else "تحت VWAP ⚠️"
        msg = (
            f"🚀 <b>سيولة قوية داخلة (بني تلقائي)</b> | <code>{sym}</code>\n"
            f"• السعر: <b>{m['close']:.4f}$</b> ({vwap_tag})\n"
            f"• السيولة الداخلة: <b>{fmt_usd(m['liq_in_usd'])}</b>\n"
            f"• صافي التدفق: <b>{fmt_usd(m['net_flow_usd'])}</b>\n"
            f"• نسبة الشراء: <b>{m['buy_ratio'] * 100:.1f}%</b> | RVOL: <b>{m['rvol']:.2f}x</b>\n"
            f"• الدلتا: <b>{fmt_usd(m['delta'])}</b>\n"
            f"• الشمعة: <code>{m['bar_ts']}</code>"
        )
        send_telegram(msg)
        _last_alerted[sym] = now
        sent += 1
        logging.info("Penny alert sent for %s (liq_in=%.0f)", sym, m["liq_in_usd"])

    return sent


def run_loop() -> None:
    logging.info("Auto penny inflow scanner started.")
    while True:
        try:
            scan_once()
        except Exception as exc:
            logging.exception("Scan cycle error: %s", exc)
        time.sleep(POLL_INTERVAL_SEC)
