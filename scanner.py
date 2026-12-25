from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple
import math
import time
import urllib.request
import urllib.parse
import json


@dataclass
class ScannerConfig:
    # فلاتر الأسهم ذات القابلية للانفجار (مثل نطاق FOFO)
    min_price: float = 0.08
    max_price: float = 5.00
    max_float_shares: float = 10_000_000.0   # أسهم حرة منخفضة
    min_rvol_watch: float = 2.5             # رادار أولي
    min_rvol_trigger: float = 4.0           # تأكيد اختراق
    min_delta_ratio: float = 0.15           # نسبة دلتا موجبة (شراء أغلب من البيع)
    max_upper_wick_ratio: float = 0.45      # رفض الشموع ذات الذيل العلوي الضخم (تصريف)
    min_dollar_volume: float = 500_000.0    # سيولة مقبولة لتفادي الوهم
    alert_cooldown_sec: int = 300           # منع تكرار الإشعار لنفس السهم


@dataclass
class Bar5m:
    open: float
    high: float
    low: float
    close: float
    volume: float
    buy_volume: Optional[float] = None
    sell_volume: Optional[float] = None


def compute_vwap(bars: List[Bar5m]) -> float:
    cum_pv = 0.0
    cum_v = 0.0
    for b in bars:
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
    """
    إذا توفرت بيانات Order-Flow حقيقية (buy_volume / sell_volume) نستخدمها مباشرة،
    وإلا نستخدم تقريباً مبنياً على موقع الإغلاق داخل مدى الشمعة (لبيانات Alpaca القياسية).
    """
    if bar.buy_volume is not None and bar.sell_volume is not None:
        total = bar.buy_volume + bar.sell_volume
        return ((bar.buy_volume - bar.sell_volume) / total) if total > 0 else 0.0

    rng = bar.high - bar.low
    if rng <= 0:
        return 0.0
    close_pos = (bar.close - bar.low) / rng  # 0 قاع، 1 قمة
    return (close_pos * 2.0) - 1.0          # من -1 إلى +1


def upper_wick_ratio(bar: Bar5m) -> float:
    rng = bar.high - bar.low
    if rng <= 0:
        return 1.0
    body_top = max(bar.open, bar.close)
    return (bar.high - body_top) / rng


def evaluate_momentum_candidate(
    symbol: str,
    bars_5m: List[Bar5m],
    float_shares: Optional[float],
    premarket_high: float,
    cfg: ScannerConfig,
    last_alerts: Dict[str, Tuple[str, float]],
) -> Optional[Dict]:
    if len(bars_5m) < 6:
        return None

    last = bars_5m[-1]
    prev_high = max(b.high for b in bars_5m[-6:-1])
    breakout_level = max(prev_high, premarket_high) if premarket_high > 0 else prev_high

    if not (cfg.min_price <= last.close <= cfg.max_price):
        return None

    if float_shares is not None and float_shares > cfg.max_float_shares:
        return None

    vwap = compute_vwap(bars_5m)
    rvol = compute_rvol(bars_5m)
    delta_ratio = estimate_delta_ratio(last)
    wick_ratio = upper_wick_ratio(last)
    dollar_vol = last.close * last.volume

    # فلتر مضاد لمصائد التصريف (ذيل علوي عملاق + دلتا سلبية)
    is_distribution_trap = (wick_ratio > cfg.max_upper_wick_ratio and delta_ratio < -0.25)
    if is_distribution_trap:
        return None

    above_vwap = last.close >= vwap
    near_breakout = last.close >= breakout_level * 0.985
    confirmed_breakout = last.close > breakout_level and last.close > last.open

    signal: Optional[str] = None
    if (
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
        if prev_sig == signal and (now - prev_ts) < cfg.alert_cooldown_sec:
            return None

    last_alerts[symbol] = (signal, now)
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
    }


def send_telegram_alert(bot_token: str, chat_id: str, payload: Dict) -> None:
    tag = "🚀 TRIGGER" if payload["signal"] == "TRIGGER" else "👀 WATCH"
    float_txt = f"{payload['float_m']}M" if payload["float_m"] is not None else "N/A"
    msg = (
        f"{tag} | <b>{payload['symbol']}</b>\n"
        f"Price: <code>{payload['price']}</code> | VWAP: <code>{payload['vwap']}</code>\n"
        f"Level: <code>{payload['breakout_level']}</code> | RVOL: <b>{payload['rvol']}x</b>\n"
        f"DeltaEst: <b>{payload['delta_ratio']}</b> | Wick: <b>{payload['wick_ratio']}</b>\n"
        f"Float: <b>{float_txt}</b>"
    )
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    data = urllib.parse.urlencode({
        "chat_id": chat_id,
        "text": msg,
        "parse_mode": "HTML",
        "disable_web_page_preview": "true",
    }).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST")
    with urllib.request.urlopen(req, timeout=10):
        pass
