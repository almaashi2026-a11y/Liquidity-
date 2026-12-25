from dataclasses import dataclass
import json
import time
from typing import Dict, List, Optional, Tuple
import urllib.parse
import urllib.request


@dataclass
class ScannerConfig:
    min_price: float = 0.08
    max_price: float = 5.00
    max_float_shares: float = 10_000_000.0
    min_rvol_watch: float = 2.5
    min_rvol_trigger: float = 4.0
    min_delta_ratio: float = 0.15
    max_upper_wick_ratio: float = 0.45
    min_dollar_volume: float = 500_000.0
    lookback_high_bars: int = 12
    alert_cooldown_sec: int = 300

    # رصد الشراء القوي فوق VWAP لحظة الدخول
    min_entry_delta_ratio: float = 0.35
    min_entry_rvol: float = 3.5
    min_body_ratio: float = 0.60
    min_vwap_buffer_pct: float = 0.005     # 0.5% فوق VWAP
    min_impulse_pct: float = 0.015         # 1.5% قفزة مقارنة بإغلاق الشمعة السابقة
    min_vol_surge_ratio: float = 1.15      # فوليوم الشمعة الحالية مقارنة بالسابقة
    breakeven_trigger_pct: float = 0.025   # مرجع تحريك الوقف للتعادل (+2.5%)


@dataclass
class Bar5m:
    open: float
    high: float
    low: float
    close: float
    volume: float
    session_date: Optional[str] = None     # مثال: "2026-12-25" لعزل جلسة اليوم
    buy_volume: Optional[float] = None
    sell_volume: Optional[float] = None


def _session_bars(bars: List[Bar5m]) -> List[Bar5m]:
    if not bars:
        return []
    last_date = bars[-1].session_date
    if not last_date:
        return bars
    filtered = [b for b in bars if b.session_date == last_date]
    return filtered if filtered else bars


def compute_vwap(bars: List[Bar5m]) -> float:
    session = _session_bars(bars)
    cum_pv = 0.0
    cum_v = 0.0
    for b in session:
        typical = (b.high + b.low + b.close) / 3.0
        cum_pv += typical * b.volume
        cum_v += b.volume
    return (cum_pv / cum_v) if cum_v > 0 else 0.0


def compute_rvol(bars: List[Bar5m], lookback: int = 20) -> float:
    if len(bars) < 2:
        return 0.0
    hist = bars[-(lookback + 1):-1] if len(bars) > lookback else bars[:-1]
    avg_vol = sum(b.volume for b in hist) / max(len(hist), 1)
    return (bars[-1].volume / avg_vol) if avg_vol > 0 else 0.0


def estimate_delta_ratio(bar: Bar5m) -> float:
    if bar.buy_volume is not None and bar.sell_volume is not None:
        total = bar.buy_volume + bar.sell_volume
        return ((bar.buy_volume - bar.sell_volume) / total) if total > 0 else 0.0

    rng = bar.high - bar.low
    if rng <= 0:
        return 0.0
    close_pos = (bar.close - bar.low) / rng
    return (close_pos * 2.0) - 1.0


def upper_wick_ratio(bar: Bar5m) -> float:
    rng = bar.high - bar.low
    if rng <= 0:
        return 1.0
    body_top = max(bar.open, bar.close)
    return (bar.high - body_top) / rng


def body_strength_ratio(bar: Bar5m) -> float:
    rng = bar.high - bar.low
    if rng <= 0:
        return 0.0
    return abs(bar.close - bar.open) / rng


def detect_strong_vwap_entry(
    bars_5m: List[Bar5m],
    vwap: float,
    rvol: float,
    delta_ratio: float,
    wick_ratio: float,
    dollar_vol: float,
    cfg: ScannerConfig,
) -> Optional[Dict]:
    if len(bars_5m) < 3 or vwap <= 0:
        return None

    prev = bars_5m[-2]
    last = bars_5m[-1]

    # دخول مباشر فوق VWAP أو استعادة قوية من أسفله
    is_reclaim = prev.close < vwap and last.close >= vwap * (1.0 + cfg.min_vwap_buffer_pct)
    is_continuation = (
        prev.close >= vwap * 0.995
        and last.close >= vwap * (1.0 + cfg.min_vwap_buffer_pct)
    )
    if not (is_reclaim or is_continuation):
        return None

    if last.close <= last.open:
        return None

    body_ratio = body_strength_ratio(last)
    impulse_pct = (last.close - prev.close) / prev.close if prev.close > 0 else 0.0
    vol_surge = (last.volume / prev.volume) if prev.volume > 0 else 0.0

    clean_candle = wick_ratio <= cfg.max_upper_wick_ratio and body_ratio >= cfg.min_body_ratio
    if not (
        clean_candle
        and impulse_pct >= cfg.min_impulse_pct
        and vol_surge >= cfg.min_vol_surge_ratio
        and rvol >= cfg.min_entry_rvol
        and delta_ratio >= cfg.min_entry_delta_ratio
        and dollar_vol >= cfg.min_dollar_volume
    ):
        return None

    stop_ref = max(min(prev.low, last.low), vwap * 0.992)
    be_ref = round(last.close * (1.0 + cfg.breakeven_trigger_pct), 4)

    return {
        "mode": "VWAP_RECLAIM" if is_reclaim else "VWAP_IMPULSE",
        "impulse_pct": round(impulse_pct * 100, 2),
        "vol_surge": round(vol_surge, 2),
        "body_ratio": round(body_ratio, 2),
        "stop_ref": round(stop_ref, 4),
        "be_ref": be_ref,
    }


def evaluate_momentum_candidate(
    symbol: str,
    bars_5m: List[Bar5m],
    float_shares: Optional[float],
    premarket_high: float,
    cfg: ScannerConfig,
    last_alerts: Dict[str, Tuple[str, float]],
) -> Optional[Dict]:
    min_bars = max(cfg.lookback_high_bars + 1, 6)
    if len(bars_5m) < min_bars:
        return None

    last = bars_5m[-1]
    session_slice = _session_bars(bars_5m)
    prev_high = max(b.high for b in bars_5m[-(cfg.lookback_high_bars + 1):-1])
    breakout_level = max(prev_high, premarket_high) if premarket_high > 0 else prev_high

    if not (cfg.min_price <= last.close <= cfg.max_price):
        return None

    if float_shares is not None and float_shares > cfg.max_float_shares:
        return None

    vwap = compute_vwap(session_slice)
    rvol = compute_rvol(bars_5m)
    delta_ratio = estimate_delta_ratio(last)
    wick_ratio = upper_wick_ratio(last)
    dollar_vol = last.close * last.volume

    # رفض شموع التصريف العلوية القاسية
    if wick_ratio > cfg.max_upper_wick_ratio and delta_ratio < -0.25:
        return None

    entry_info = detect_strong_vwap_entry(
        bars_5m=session_slice,
        vwap=vwap,
        rvol=rvol,
        delta_ratio=delta_ratio,
        wick_ratio=wick_ratio,
        dollar_vol=dollar_vol,
        cfg=cfg,
    )

    above_vwap = vwap > 0 and last.close >= vwap
    near_breakout = last.close >= breakout_level * 0.985
    confirmed_breakout = last.close > breakout_level and last.close > last.open

    signal: Optional[str] = None
    if entry_info is not None:
        signal = "ENTRY_BUY"
    elif (
        confirmed_breakout
        and above_vwap
        and rvol >= cfg.min_rvol_trigger
        and delta_ratio >= cfg.min_delta_ratio
        and dollar_vol >= cfg.min_dollar_volume
    ):
        signal = "TRIGGER"
    elif (
        near_breakout
        and above_vwap
        and rvol >= cfg.min_rvol_watch
        and delta_ratio > 0.0
    ):
        signal = "WATCH"

    if signal is None:
        return None

    now = time.time()
    prev = last_alerts.get(symbol)
    if prev:
        prev_sig, prev_ts = prev
        elapsed = now - prev_ts
        if elapsed < cfg.alert_cooldown_sec:
            if prev_sig == signal:
                return None
            if prev_sig == "ENTRY_BUY" and signal == "WATCH":
                return None

    return {
        "symbol": symbol,
        "signal": signal,
        "price": round(last.close, 4),
        "vwap": round(vwap, 4),
        "breakout_level": round(breakout_level, 4),
        "rvol": round(rvol, 2),
        "delta_ratio": round(delta_ratio, 2),
        "wick_ratio": round(wick_ratio, 2),
        "float_m": round(float_shares / 1_000_000, 2) if float_shares else None,
        "entry": entry_info,
        "_ts": now,
    }


def send_telegram_alert(
    bot_token: str,
    chat_id: str,
    payload: Dict,
    last_alerts: Optional[Dict[str, Tuple[str, float]]] = None,
) -> bool:
    sig = payload["signal"]
    if sig == "ENTRY_BUY":
        tag = "⚡ ENTRY_BUY (فوق VWAP)"
    elif sig == "TRIGGER":
        tag = "🚀 TRIGGER"
    else:
        tag = "👀 WATCH"

    float_txt = f"{payload['float_m']}M" if payload["float_m"] is not None else "N/A"
    entry_line = ""
    if payload.get("entry"):
        e = payload["entry"]
        entry_line = (
            f"\nMode: <b>{e['mode']}</b> | Impulse: <b>+{e['impulse_pct']}%</b>"
            f" | Volx: <b>{e['vol_surge']}x</b> | Body: <b>{e['body_ratio']}</b>"
            f"\nStopRef: <code>{e['stop_ref']}</code> | BE@: <code>{e['be_ref']}</code>"
        )

    msg = (
        f"{tag} | <b>{payload['symbol']}</b>\n"
        f"Price: <code>{payload['price']}</code> | VWAP: <code>{payload['vwap']}</code>\n"
        f"Level: <code>{payload['breakout_level']}</code> | RVOL: <b>{payload['rvol']}x</b>\n"
        f"DeltaEst: <b>{payload['delta_ratio']}</b> | Wick: <b>{payload['wick_ratio']}</b>\n"
        f"Float: <b>{float_txt}</b>{entry_line}"
    )

    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    data = urllib.parse.urlencode({
        "chat_id": chat_id,
        "text": msg,
        "parse_mode": "HTML",
        "disable_web_page_preview": "true",
    }).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST")

    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read().decode("utf-8", errors="ignore")
            parsed = json.loads(raw) if raw else {}
            ok = (200 <= resp.status < 300) and parsed.get("ok", True)
    except Exception:
        return False

    if ok and last_alerts is not None:
        last_alerts[payload["symbol"]] = (sig, payload.get("_ts", time.time()))
    return ok
