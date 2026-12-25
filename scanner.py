import os
import time
import random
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

# بنك احتياطي لأسهم البني ستوك النشطة عند تعذر snapshots أو خلو WATCH_SYMBOLS
DEFAULT_PENNY_POOL = [
    "SOFI", "MARA", "RIOT", "PLTR", "NIO", "LCID", "PLUG", "SNDL", "TLRY", "CLOV",
    "NKLA", "MULN", "FFIE", "SIRI", "SNAP", "HOOD", "RIVN", "CHPT", "SPCE", "BBAI",
    "SOUN", "LUNR", "JOBY", "ACHR", "IONQ", "RGTI", "KULR", "MVST", "GOEV", "WKHS",
    "OPEN", "UPST", "AFRM", "RUN", "CIFR", "HUT", "BITF", "CLSK", "BTBT", "IREN",
]

# إعدادات الفحص التلقائي والعشوائي
PENNY_MIN_PRICE = float(os.getenv("PENNY_MIN_PRICE", "0.15"))
PENNY_MAX_PRICE = float(os.getenv("PENNY_MAX_PRICE", "5.00"))
PENNY_MIN_DAY_VOL = float(os.getenv("PENNY_MIN_DAY_VOL", "500000"))
PENNY_MIN_CHG_PCT = float(os.getenv("PENNY_MIN_CHG_PCT", "8.0"))
MAX_SCAN_SYMBOLS = int(os.getenv("MAX_SCAN_SYMBOLS", "40"))
RANDOM_SCAN_COUNT = int(os.getenv("RANDOM_SCAN_COUNT", "15"))
RANDOM_SEED_PER_CYCLE = os.getenv("RANDOM_SHUFFLE", "true").lower() == "true"

# شروط السيولة وجودة القفزة
MIN_LIQ_IN_USD = float(os.getenv("MIN_LIQ_IN_USD", "150000"))
MIN_RVOL = float(os.getenv("MIN_RVOL", "2.0"))
MIN_BUY_RATIO = float(os.getenv("MIN_BUY_RATIO", "0.62"))
MIN_JUMP_QUALITY = float(os.getenv("MIN_JUMP_QUALITY", "70.0"))
MAX_STRETCH_PCT = float(os.getenv("MAX_STRETCH_PCT", "35.0"))
REQUIRE_ABOVE_VWAP = os.getenv("REQUIRE_ABOVE_VWAP", "true").lower() == "true"
BLOCK_OVEREXTENDED = os.getenv("BLOCK_OVEREXTENDED", "true").lower() == "true"
ALLOW_OFFHOURS_TEST = os.getenv("ALLOW_OFFHOURS_TEST", "false").lower() == "true"

# أوزان جودة القفزة (مجموعها 100)
W_FLOW = float(os.getenv("W_FLOW", "30.0"))
W_VWAP = float(os.getenv("W_VWAP", "20.0"))
W_DELTA = float(os.getenv("W_DELTA", "20.0"))
W_RVOL = float(os.getenv("W_RVOL", "15.0"))
W_STRETCH = float(os.getenv("W_STRETCH", "15.0"))

ALERT_COOLDOWN_SEC = int(os.getenv("ALERT_COOLDOWN_SEC", "900"))
POLL_INTERVAL_SEC = int(os.getenv("POLL_INTERVAL_SEC", "60"))

_last_alerted: dict[str, float] = {}
_latest_ranked: list[dict] = []
_tg_offset: int = 0


def _alpaca_headers() -> dict[str, str]:
    return {
        "APCA-API-KEY-ID": ALPACA_KEY,
        "APCA-API-SECRET-KEY": ALPACA_SECRET,
    }


def _get_pool_symbols() -> list[str]:
    env_syms = [
        s.strip().upper()
        for s in os.getenv("WATCH_SYMBOLS", "").split(",")
        if s.strip()
    ]
    merged = list(dict.fromkeys(env_syms + DEFAULT_PENNY_POOL))
    return merged


def discover_penny_candidates() -> list[str]:
    """يستخرج المرشحين تلقائياً ثم يختار عينة عشوائية في كل دورة."""
    pool = _get_pool_symbols()
    if not ALPACA_KEY or not ALPACA_SECRET:
        return _pick_random_sample(pool)

    url = f"{ALPACA_DATA_URL}/v2/stocks/snapshots"
    params = {"feed": ALPACA_FEED, "symbols": ",".join(pool[:200])}

    try:
        resp = requests.get(url, headers=_alpaca_headers(), params=params, timeout=20)
        if resp.status_code == 400:
            logging.warning("Alpaca snapshots returned 400; using random pool fallback (%d).", len(pool))
            return _pick_random_sample(pool)
        resp.raise_for_status()
        snaps = resp.json() or {}
    except Exception as exc:
        logging.warning("Snapshots request failed (%s); using random pool fallback.", exc)
        return _pick_random_sample(pool)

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

        rank_score = chg_pct * (day_vol / 1_000_000.0)
        scored.append((rank_score, sym.upper()))

    scored.sort(key=lambda x: x[0], reverse=True)
    candidates = [sym for _, sym in scored[:MAX_SCAN_SYMBOLS]]

    if not candidates:
        return _pick_random_sample(pool)

    return _pick_random_sample(candidates)


def _pick_random_sample(symbols: list[str]) -> list[str]:
    if not symbols:
        return []
    if not RANDOM_SEED_PER_CYCLE:
        return symbols[:RANDOM_SCAN_COUNT]
    k = min(len(symbols), max(1, RANDOM_SCAN_COUNT))
    picked = random.sample(symbols, k=k)
    logging.info("Randomly selected %d symbols: %s", len(picked), ",".join(picked))
    return picked


def fetch_bars_5m(symbols: list[str]) -> dict[str, list[dict]]:
    if not symbols or not ALPACA_KEY or not ALPACA_SECRET:
        return {}
    start_dt = (datetime.now(timezone.utc) - timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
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


def calc_inflow_metrics(symbol: str, bars: list[dict]) -> dict | None:
    if len(bars) < 2:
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

    above_vwap = close_px >= vwap
    stretch_pct = ((close_px - vwap) / vwap * 100.0) if vwap > 0 else 0.0
    overextended = stretch_pct > MAX_STRETCH_PCT

    flow_ratio = min(1.0, liq_in_usd / max(MIN_LIQ_IN_USD * 2.0, 1.0))
    net_bonus = 0.25 if net_flow_usd > 0 else 0.0
    c_flow = min(100.0, (flow_ratio * 0.75 + net_bonus) * 100.0)

    c_vwap = 100.0 if above_vwap else 20.0
    c_delta = min(100.0, max(0.0, (adj_ratio - 0.45) / 0.50) * 100.0)
    c_rvol = min(100.0, (rvol / max(MIN_RVOL * 1.5, 0.1)) * 100.0)

    if stretch_pct <= 0:
        c_stretch = 65.0
    elif stretch_pct <= MAX_STRETCH_PCT:
        c_stretch = 100.0 - (stretch_pct / MAX_STRETCH_PCT) * 35.0
    else:
        c_stretch = max(0.0, 35.0 - (stretch_pct - MAX_STRETCH_PCT) * 2.0)

    w_sum = max(1.0, W_FLOW + W_VWAP + W_DELTA + W_RVOL + W_STRETCH)
    jump_quality = (
        c_flow * W_FLOW
        + c_vwap * W_VWAP
        + c_delta * W_DELTA
        + c_rvol * W_RVOL
        + c_stretch * W_STRETCH
    ) / w_sum

    components = {
        "تدفق": c_flow,
        "VWAP": c_vwap,
        "دلتا": c_delta,
        "RVOL": c_rvol,
        "تمدد": c_stretch,
    }
    weakest = min(components, key=components.get)

    if jump_quality >= 85:
        grade = "ممتازة 🔥"
    elif jump_quality >= 75:
        grade = "جيدة ✅"
    else:
        grade = "مقبولة ⚡"

    return {
        "symbol": symbol,
        "close": close_px,
        "vwap": vwap,
        "above_vwap": above_vwap,
        "stretch_pct": stretch_pct,
        "overextended": overextended,
        "vol": vol,
        "buy_ratio": adj_ratio,
        "delta": delta,
        "liq_in_usd": liq_in_usd,
        "liq_out_usd": liq_out_usd,
        "net_flow_usd": net_flow_usd,
        "rvol": rvol,
        "jump_quality": jump_quality,
        "grade": grade,
        "weakest": weakest,
        "bar_ts": last.get("t", ""),
    }


def send_telegram(text: str, chat_id: str | None = None) -> None:
    target_chat = (chat_id or TG_CHAT_ID).strip()
    if not TG_TOKEN or not target_chat:
        logging.warning("Telegram credentials missing; skipping alert.")
        return
    url = f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage"
    payload = {
        "chat_id": target_chat,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    resp = requests.post(url, json=payload, timeout=10)
    resp.raise_for_status()


def poll_telegram_commands() -> None:
    global _tg_offset
    if not TG_TOKEN:
        return
    url = f"https://api.telegram.org/bot{TG_TOKEN}/getUpdates"
    params = {"offset": _tg_offset, "timeout": 1}
    resp = requests.get(url, params=params, timeout=10)
    resp.raise_for_status()
    updates = (resp.json() or {}).get("result", []) or []

    for upd in updates:
        _tg_offset = int(upd["update_id"]) + 1
        msg = upd.get("message") or {}
        text = (msg.get("text") or "").strip().lower()
        chat_id = str((msg.get("chat") or {}).get("id") or "")
        if not chat_id:
            continue

        if text.startswith("/top"):
            if not _latest_ranked:
                send_telegram("⏳ لا توجد نتائج مصنفة بعد، انتظر دورة الفحص القادمة.", chat_id=chat_id)
                continue
            lines = ["🏆 <b>أفضل أسهم البني حسب جودة القفزة (عينة عشوائية)</b>"]
            for idx, item in enumerate(_latest_ranked[:5], start=1):
                lines.append(
                    f"{idx}. <code>{item['symbol']}</code> | جودة: <b>{item['jump_quality']:.1f}/100</b> "
                    f"| سيولة: <b>{fmt_usd(item['liq_in_usd'])}</b> | RVOL: <b>{item['rvol']:.2f}x</b>"
                )
            send_telegram("\n".join(lines), chat_id=chat_id)


def fmt_usd(val: float) -> str:
    sign = "+" if val > 0 else ""
    abs_v = abs(val)
    if abs_v >= 1_000_000:
        return f"{sign}{val / 1_000_000:.2f}M$"
    if abs_v >= 1_000:
        return f"{sign}{val / 1_000:.1f}K$"
    return f"{sign}{val:.0f}$"


def scan_once() -> int:
    global _latest_ranked
    candidates = discover_penny_candidates()
    if not candidates:
        logging.info("No candidates available for random scan.")
        return 0

    bars_map = fetch_bars_5m(candidates)
    metrics_list: list[dict] = []
    for sym in candidates:
        m = calc_inflow_metrics(sym, bars_map.get(sym, []))
        if m:
            metrics_list.append(m)

    metrics_list.sort(key=lambda x: x["jump_quality"], reverse=True)
    _latest_ranked = metrics_list

    sent = 0
    now = time.time()

    for m in metrics_list:
        vwap_ok = (not REQUIRE_ABOVE_VWAP) or m["above_vwap"]
        stretch_ok = (not BLOCK_OVEREXTENDED) or (not m["overextended"])

        triggered = (
            m["liq_in_usd"] >= MIN_LIQ_IN_USD
            and m["rvol"] >= MIN_RVOL
            and m["buy_ratio"] >= MIN_BUY_RATIO
            and m["net_flow_usd"] > 0
            and vwap_ok
            and stretch_ok
            and m["jump_quality"] >= MIN_JUMP_QUALITY
        )
        if not triggered:
            continue

        sym = m["symbol"]
        last_t = _last_alerted.get(sym, 0.0)
        if now - last_t < ALERT_COOLDOWN_SEC:
            continue

        vwap_tag = "فوق VWAP ✅" if m["above_vwap"] else "تحت VWAP ⚠️"
        msg = (
            f"🎲 <b>فحص تلقائي عشوائي | سيولة عالية الجودة</b> | <code>{sym}</code>\n"
            f"• الجودة: <b>{m['jump_quality']:.1f}/100</b> ({m['grade']})\n"
            f"• السعر: <b>{m['close']:.4f}$</b> ({vwap_tag} | تمدد {m['stretch_pct']:+.1f}%)\n"
            f"• السيولة الداخلة: <b>{fmt_usd(m['liq_in_usd'])}</b>\n"
            f"• صافي التدفق: <b>{fmt_usd(m['net_flow_usd'])}</b>\n"
            f"• نسبة الشراء: <b>{m['buy_ratio'] * 100:.1f}%</b> | RVOL: <b>{m['rvol']:.2f}x</b>\n"
            f"• الدلتا: <b>{fmt_usd(m['delta'])}</b> | أضعف عامل: <b>{m['weakest']}</b>\n"
            f"• الشمعة: <code>{m['bar_ts']}</code>"
        )
        send_telegram(msg)
        _last_alerted[sym] = now
        sent += 1
        logging.info("Random alert sent for %s (quality=%.1f)", sym, m["jump_quality"])

    if sent == 0 and ALLOW_OFFHOURS_TEST and metrics_list:
        top = metrics_list[0]
        sym = top["symbol"]
        if now - _last_alerted.get("__offhours__", 0.0) >= ALERT_COOLDOWN_SEC:
            msg = (
                f"🧪 <b>اختبار خارج السوق (عشوائي)</b> | <code>{sym}</code>\n"
                f"• الجودة: <b>{top['jump_quality']:.1f}/100</b> ({top['grade']})\n"
                f"• السعر: <b>{top['close']:.4f}$</b> | السيولة: <b>{fmt_usd(top['liq_in_usd'])}</b>\n"
                f"• RVOL: <b>{top['rvol']:.2f}x</b> | نسبة الشراء: <b>{top['buy_ratio'] * 100:.1f}%</b>"
            )
            send_telegram(msg)
            _last_alerted["__offhours__"] = now
            sent = 1

    return sent


def run_loop() -> None:
    logging.info("Random auto penny inflow scanner started.")
    while True:
        try:
            scan_once()
            poll_telegram_commands()
        except Exception as exc:
            logging.exception("Scan cycle error: %s", exc)
        time.sleep(POLL_INTERVAL_SEC)
