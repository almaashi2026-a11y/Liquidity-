import os
import time
import random
import logging
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
import requests

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")

ALPACA_KEY = os.getenv("ALPACA_API_KEY", "").strip()
ALPACA_SECRET = os.getenv("ALPACA_SECRET_KEY", "").strip()
ALPACA_DATA_URL = os.getenv("ALPACA_DATA_URL", "https://data.alpaca.markets").rstrip("/")
ALPACA_FEED = os.getenv("ALPACA_FEED", "iex").strip()

TG_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TG_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()

TZ_ET = ZoneInfo("America/New_York")
TZ_SA = ZoneInfo("Asia/Riyadh")

DEFAULT_PENNY_POOL = [
    "SNDL", "TLRY", "CLOV", "NKLA", "MULN", "FFIE", "PLUG", "SOUN", "BBAI", "KULR",
    "MVST", "GOEV", "WKHS", "OPEN", "BITF", "BTBT", "SPCE", "CHPT", "LCID", "NIO",
    "RGTI", "LUNR", "JOBY", "ACHR", "IONQ", "CIFR", "HUT", "CLSK", "IREN", "MARA",
]

PENNY_MIN_PRICE = float(os.getenv("PENNY_MIN_PRICE", "0.15"))
PENNY_MAX_PRICE = float(os.getenv("PENNY_MAX_PRICE", "5.00"))
PENNY_MIN_DAY_VOL = float(os.getenv("PENNY_MIN_DAY_VOL", "500000"))
PENNY_MIN_CHG_PCT = float(os.getenv("PENNY_MIN_CHG_PCT", "8.0"))
MAX_SCAN_SYMBOLS = int(os.getenv("MAX_SCAN_SYMBOLS", "40"))
RANDOM_SCAN_COUNT = int(os.getenv("RANDOM_SCAN_COUNT", "15"))
RANDOM_SHUFFLE = os.getenv("RANDOM_SHUFFLE", "true").lower() == "true"

MIN_LIQ_IN_USD = float(os.getenv("MIN_LIQ_IN_USD", "500000"))
MIN_NET_FLOW_USD = float(os.getenv("MIN_NET_FLOW_USD", "300000"))
MIN_RVOL = float(os.getenv("MIN_RVOL", "3.0"))
MIN_BUY_RATIO = float(os.getenv("MIN_BUY_RATIO", "0.70"))
MIN_JUMP_QUALITY = float(os.getenv("MIN_JUMP_QUALITY", "82.0"))
MIN_EXPLOSION_SCORE = float(os.getenv("MIN_EXPLOSION_SCORE", "75.0"))

# إعدادات رصد اللحظة وأول دخول للمضارب
MOMENT_SURGE_RATIO = float(os.getenv("MOMENT_SURGE_RATIO", "1.45"))
FIRST_INFLOW_MIN_RVOL = float(os.getenv("FIRST_INFLOW_MIN_RVOL", "2.2"))
FIRST_INFLOW_MIN_RATIO = float(os.getenv("FIRST_INFLOW_MIN_RATIO", "0.68"))
FIRST_INFLOW_MIN_USD = float(os.getenv("FIRST_INFLOW_MIN_USD", "150000"))

MAX_STRETCH_PCT = float(os.getenv("MAX_STRETCH_PCT", "35.0"))
REQUIRE_ABOVE_VWAP = os.getenv("REQUIRE_ABOVE_VWAP", "true").lower() == "true"
BLOCK_OVEREXTENDED = os.getenv("BLOCK_OVEREXTENDED", "true").lower() == "true"
BLOCK_WEAK_FLOW = os.getenv("BLOCK_WEAK_FLOW", "true").lower() == "true"
ALLOW_OFFHOURS_TEST = os.getenv("ALLOW_OFFHOURS_TEST", "false").lower() == "true"

W_FLOW = float(os.getenv("W_FLOW", "40.0"))
W_DELTA = float(os.getenv("W_DELTA", "20.0"))
W_VWAP = float(os.getenv("W_VWAP", "15.0"))
W_RVOL = float(os.getenv("W_RVOL", "15.0"))
W_STRETCH = float(os.getenv("W_STRETCH", "10.0"))

ALERT_COOLDOWN_SEC = int(os.getenv("ALERT_COOLDOWN_SEC", "300"))
POLL_INTERVAL_SEC = int(os.getenv("POLL_INTERVAL_SEC", "20"))

_last_alerted: dict[str, float] = {}
_first_moment_log: dict[str, dict] = {}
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
    return list(dict.fromkeys(env_syms + DEFAULT_PENNY_POOL))


def _pick_random_sample(symbols: list[str]) -> list[str]:
    if not symbols:
        return []
    if not RANDOM_SHUFFLE:
        return symbols[:RANDOM_SCAN_COUNT]
    k = min(len(symbols), max(1, RANDOM_SCAN_COUNT))
    picked = random.sample(symbols, k=k)
    logging.info("Randomly selected %d penny symbols: %s", len(picked), ",".join(picked))
    return picked


def _format_bar_times(bar_ts: str) -> tuple[str, str, str]:
    if not bar_ts:
        now_et = datetime.now(TZ_ET)
        now_sa = now_et.astimezone(TZ_SA)
        return now_et.strftime("%H:%M:%S ET"), now_sa.strftime("%H:%M:%S KSA"), _session_label(now_et)
    try:
        dt_utc = datetime.fromisoformat(bar_ts.replace("Z", "+00:00")).astimezone(timezone.utc)
        dt_et = dt_utc.astimezone(TZ_ET)
        dt_sa = dt_utc.astimezone(TZ_SA)
        return dt_et.strftime("%H:%M ET"), dt_sa.strftime("%H:%M KSA"), _session_label(dt_et)
    except Exception:
        return bar_ts, bar_ts, "جلسة غير محددة"


def _session_label(dt_et: datetime) -> str:
    mins = dt_et.hour * 60 + dt_et.minute
    if mins < 9 * 60 + 30:
        return "ما قبل السوق (Pre-Market)"
    if mins < 10 * 60 + 15:
        return "لحظة افتتاح المضارب (Opening Drive)"
    if mins < 15 * 60 + 30:
        return "منتصف الجلسة (Momentum)"
    return "نهاية الجلسة / بعد الإغلاق"


def discover_penny_candidates() -> list[str]:
    pool = _get_pool_symbols()
    if not ALPACA_KEY or not ALPACA_SECRET:
        return _pick_random_sample(pool)

    url = f"{ALPACA_DATA_URL}/v2/stocks/snapshots"
    params = {"feed": ALPACA_FEED, "symbols": ",".join(pool[:200])}

    try:
        resp = requests.get(url, headers=_alpaca_headers(), params=params, timeout=20)
        if resp.status_code == 400:
            return _pick_random_sample(pool)
        resp.raise_for_status()
        snaps = resp.json() or {}
    except Exception as exc:
        logging.warning("Snapshots error (%s); using random penny fallback.", exc)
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

        scored.append((chg_pct * (day_vol / 1_000_000.0), sym.upper()))

    scored.sort(key=lambda x: x[0], reverse=True)
    candidates = [sym for _, sym in scored[:MAX_SCAN_SYMBOLS]]
    return _pick_random_sample(candidates if candidates else pool)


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
    return (resp.json() or {}).get("bars", {}) or {}


def _detect_first_inflow_bar(bars: list[dict], vwap_default: float) -> tuple[bool, str, float]:
    rolling_vols: list[float] = []
    for b in bars:
        high = float(b.get("h", 0.0))
        low = float(b.get("l", 0.0))
        open_px = float(b.get("o", 0.0))
        close_px = float(b.get("c", 0.0))
        vol = float(b.get("v", 0.0))
        vwap = float(b.get("vw", vwap_default) or vwap_default)
        ts = str(b.get("t", ""))

        avg_v = (sum(rolling_vols[-15:]) / len(rolling_vols[-15:])) if rolling_vols else vol
        rvol_b = (vol / avg_v) if avg_v > 0 else 0.0
        rng = high - low
        ratio_b = (close_px - low) / rng if rng > 0 else 0.5
        liq_b = vol * ratio_b * close_px

        rolling_vols.append(vol)

        if (
            close_px >= vwap
            and close_px >= open_px
            and rvol_b >= FIRST_INFLOW_MIN_RVOL
            and ratio_b >= FIRST_INFLOW_MIN_RATIO
            and liq_b >= FIRST_INFLOW_MIN_USD
        ):
            et_s, sa_s, _ = _format_bar_times(ts)
            return True, f"{et_s} | {sa_s}", close_px

    return False, "غير محدد", 0.0


def calc_inflow_metrics(symbol: str, bars: list[dict]) -> dict | None:
    if len(bars) < 2:
        return None
    last = bars[-1]
    prev = bars[-2]
    prev_bars = bars[-21:-1] if len(bars) > 21 else bars[:-1]

    high = float(last.get("h", 0.0))
    low = float(last.get("l", 0.0))
    open_px = float(last.get("o", 0.0))
    close_px = float(last.get("c", 0.0))
    vol = float(last.get("v", 0.0))
    vwap = float(last.get("vw", close_px) or close_px)

    if close_px <= 0 or vol <= 0:
        return None
    if not (PENNY_MIN_PRICE <= close_px <= PENNY_MAX_PRICE):
        return None

    prev_vol = max(1.0, float(prev.get("v", 1.0)))
    prev_close = max(1e-6, float(prev.get("c", close_px)))
    surge_ratio = vol / prev_vol
    price_jump_pct = ((close_px - prev_close) / prev_close) * 100.0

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

    flow_ratio = min(1.0, liq_in_usd / max(MIN_LIQ_IN_USD * 1.5, 1.0))
    net_bonus = 0.25 if net_flow_usd >= MIN_NET_FLOW_USD else 0.0
    c_flow = min(100.0, (flow_ratio * 0.75 + net_bonus) * 100.0)

    c_vwap = 100.0 if above_vwap else 20.0
    c_delta = min(100.0, max(0.0, (adj_ratio - 0.50) / 0.45) * 100.0)
    c_rvol = min(100.0, (rvol / max(MIN_RVOL * 1.5, 0.1)) * 100.0)

    if stretch_pct <= 0:
        c_stretch = 65.0
    elif stretch_pct <= MAX_STRETCH_PCT:
        c_stretch = 100.0 - (stretch_pct / MAX_STRETCH_PCT) * 35.0
    else:
        c_stretch = max(0.0, 35.0 - (stretch_pct - MAX_STRETCH_PCT) * 2.0)

    w_sum = max(1.0, W_FLOW + W_DELTA + W_VWAP + W_RVOL + W_STRETCH)
    jump_quality = (
        c_flow * W_FLOW
        + c_delta * W_DELTA
        + c_vwap * W_VWAP
        + c_rvol * W_RVOL
        + c_stretch * W_STRETCH
    ) / w_sum

    components = {
        "تدفق": c_flow,
        "دلتا": c_delta,
        "VWAP": c_vwap,
        "RVOL": c_rvol,
        "تمدد": c_stretch,
    }
    weakest = min(components, key=components.get)

    breakout_pos = 1.0 if (above_vwap and close_px >= open_px) else 0.4
    range_exp = min(1.0, (rng / max(close_px * 0.04, 1e-6)))
    explosion_score = min(
        100.0,
        c_rvol * 0.35 + c_delta * 0.25 + c_flow * 0.20 + breakout_pos * 10.0 + range_exp * 10.0,
    )
    explosive_ready = (
        explosion_score >= MIN_EXPLOSION_SCORE
        and above_vwap
        and not overextended
        and adj_ratio >= MIN_BUY_RATIO
    )

    first_inflow_hit, first_inflow_time, first_inflow_px = _detect_first_inflow_bar(bars, vwap)

    # رصد اللحظة: تسارع مفاجئ مقارنة بالشمعة السابقة فوق VWAP
    live_moment_hit = (
        above_vwap
        and close_px >= open_px
        and surge_ratio >= MOMENT_SURGE_RATIO
        and adj_ratio >= FIRST_INFLOW_MIN_RATIO
        and liq_in_usd >= FIRST_INFLOW_MIN_USD
    )

    bar_ts = str(last.get("t", ""))
    et_str, sa_str, session_name = _format_bar_times(bar_ts)
    moment_time = f"{et_str} | {sa_str}"

    stop_px = round(min(vwap, low) * 0.985, 4)
    target_px = round(close_px * 1.06, 4)

    if jump_quality >= 88:
        grade = "انفجارية 🔥"
    elif jump_quality >= 82:
        grade = "قوية جداً ✅"
    else:
        grade = "متابعة ⚡"

    return {
        "symbol": symbol,
        "close": close_px,
        "vwap": vwap,
        "above_vwap": above_vwap,
        "stretch_pct": stretch_pct,
        "overextended": overextended,
        "vol": vol,
        "surge_ratio": surge_ratio,
        "price_jump_pct": price_jump_pct,
        "buy_ratio": adj_ratio,
        "delta": delta,
        "liq_in_usd": liq_in_usd,
        "net_flow_usd": net_flow_usd,
        "rvol": rvol,
        "jump_quality": jump_quality,
        "explosion_score": explosion_score,
        "explosive_ready": explosive_ready,
        "first_inflow_hit": first_inflow_hit,
        "first_inflow_time": first_inflow_time,
        "first_inflow_px": first_inflow_px,
        "live_moment_hit": live_moment_hit,
        "moment_time": moment_time,
        "stop_px": stop_px,
        "target_px": target_px,
        "session_name": session_name,
        "grade": grade,
        "weakest": weakest,
        "bar_ts": bar_ts,
    }


def fmt_usd(val: float) -> str:
    sign = "+" if val > 0 else ""
    abs_v = abs(val)
    if abs_v >= 1_000_000:
        return f"{sign}{val / 1_000_000:.2f}M$"
    if abs_v >= 1_000:
        return f"{sign}{val / 1_000:.1f}K$"
    return f"{sign}{val:.0f}$"


def send_telegram(text: str, chat_id: str | None = None) -> None:
    target_chat = (chat_id or TG_CHAT_ID).strip()
    if not TG_TOKEN or not target_chat:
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
    resp = requests.get(url, params={"offset": _tg_offset, "timeout": 1}, timeout=10)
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
                send_telegram("⏳ لا توجد نتائج بني ستوك مصنفة بعد.", chat_id=chat_id)
                continue
            lines = ["🏆 <b>أفضل بني ستوك (رصد اللحظة + انفجار)</b>"]
            for idx, item in enumerate(_latest_ranked[:5], start=1):
                lines.append(
                    f"{idx}. <code>{item['symbol']}</code> | <b>{item['close']:.4f}$</b> "
                    f"| تسارع: <b>{item['surge_ratio']:.2f}x</b> | لحظة: <code>{item['moment_time']}</code>"
                )
            send_telegram("\n".join(lines), chat_id=chat_id)


def scan_once() -> int:
    global _latest_ranked
    candidates = discover_penny_candidates()
    if not candidates:
        return 0

    bars_map = fetch_bars_5m(candidates)
    metrics_list: list[dict] = []
    for sym in candidates:
        m = calc_inflow_metrics(sym, bars_map.get(sym, []))
        if m:
            metrics_list.append(m)

    metrics_list.sort(key=lambda x: (x["live_moment_hit"], x["explosion_score"], x["jump_quality"]), reverse=True)
    _latest_ranked = metrics_list

    sent = 0
    now = time.time()

    for m in metrics_list:
        if BLOCK_WEAK_FLOW and m["weakest"] == "تدفق":
            continue
        if REQUIRE_ABOVE_VWAP and not m["above_vwap"]:
            continue
        if BLOCK_OVEREXTENDED and m["overextended"]:
            continue

        strong_liquidity = (
            m["liq_in_usd"] >= MIN_LIQ_IN_USD
            and m["net_flow_usd"] >= MIN_NET_FLOW_USD
            and m["rvol"] >= MIN_RVOL
            and m["buy_ratio"] >= MIN_BUY_RATIO
            and m["jump_quality"] >= MIN_JUMP_QUALITY
        )
        first_inflow_signal = m["first_inflow_hit"] and m["liq_in_usd"] >= FIRST_INFLOW_MIN_USD

        if not (m["live_moment_hit"] or m["explosive_ready"] or strong_liquidity or first_inflow_signal):
            continue

        sym = m["symbol"]
        if now - _last_alerted.get(sym, 0.0) < ALERT_COOLDOWN_SEC:
            continue

        if sym not in _first_moment_log:
            _first_moment_log[sym] = {
                "time": m["moment_time"],
                "price": m["close"],
            }
        first_rec = _first_moment_log[sym]

        if m["live_moment_hit"] and m["explosive_ready"]:
            tag = "🧨 <b>انفجار لحظي الآن (أول دخول مضارب)</b>"
        elif m["live_moment_hit"]:
            tag = "🎯 <b>رصد اللحظة | دخول مضارب الآن</b>"
        elif m["explosive_ready"]:
            tag = "🚀 <b>بني ستوك قابل للانفجار</b>"
        else:
            tag = "💎 <b>سيولة عالية (أول دخول)</b>"

        msg = (
            f"{tag} | <code>{sym}</code>\n"
            f"• لحظة الرصد الأولى: <code>{first_rec['time']}</code> عند <b>{first_rec['price']:.4f}$</b>\n"
            f"• السعر الآن: <b>{m['close']:.4f}$</b> ({m['price_jump_pct']:+.2f}% عن الشمعة السابقة)\n"
            f"• تسارع اللحظة: <b>{m['surge_ratio']:.2f}x</b> | RVOL: <b>{m['rvol']:.2f}x</b>\n"
            f"• دخول/وقف/هدف: <code>{m['close']:.4f}$</code> / <code>{m['stop_px']:.4f}$</code> / <code>{m['target_px']:.4f}$</code>\n"
            f"• الجودة: <b>{m['jump_quality']:.1f}/100</b> | انفجار: <b>{m['explosion_score']:.1f}/100</b>\n"
            f"• السيولة الداخلة: <b>{fmt_usd(m['liq_in_usd'])}</b> | شراء: <b>{m['buy_ratio'] * 100:.1f}%</b>\n"
            f"• الجلسة: {m['session_name']}"
        )
        send_telegram(msg)
        _last_alerted[sym] = now
        sent += 1

    if sent == 0 and ALLOW_OFFHOURS_TEST and metrics_list:
        top = metrics_list[0]
        if now - _last_alerted.get("__offhours__", 0.0) >= ALERT_COOLDOWN_SEC:
            msg = (
                f"🧪 <b>اختبار رصد اللحظة (خارج السوق)</b> | <code>{top['symbol']}</code>\n"
                f"• لحظة الرصد: <code>{top['moment_time']}</code> عند <b>{top['close']:.4f}$</b>\n"
                f"• تسارع: <b>{top['surge_ratio']:.2f}x</b> | انفجار: <b>{top['explosion_score']:.1f}/100</b>\n"
                f"• وقف: <code>{top['stop_px']:.4f}$</code> | هدف: <code>{top['target_px']:.4f}$</code>"
            )
            send_telegram(msg)
            _last_alerted["__offhours__"] = now
            sent = 1

    return sent


def run_loop() -> None:
    logging.info("Live moment penny scalper scanner started.")
    while True:
        try:
            scan_once()
            poll_telegram_commands()
        except Exception as exc:
            logging.exception("Scan cycle error: %s", exc)
        time.sleep(POLL_INTERVAL_SEC)
