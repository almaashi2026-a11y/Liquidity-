"""Rank the strongest premarket candidates by liquidity and overall quality."""
import math
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Dict, List, Optional, Sequence
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")


@dataclass
class PremarketBestSignal:
    symbol: str
    price: float
    change_pct: float
    dollar_volume: float
    share_volume: float
    rvol: float
    buy_ratio: float
    support_delta: float
    vwap: float
    premarket_high: float
    distance_to_high_pct: float
    score: float
    stop_loss: float
    breakout_level: float
    tp1: float
    tp2: float
    tp3: float
    reasons: List[str]


def _bar_time(bar: object) -> Optional[datetime]:
    raw = str(getattr(bar, "timestamp", "") or "")
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ZoneInfo("UTC"))
    return dt.astimezone(ET)


def _ordered(bars: Sequence[object]) -> List[object]:
    timed = [(_bar_time(b), b) for b in bars]
    if timed and all(dt is not None for dt, _ in timed):
        return [b for _, b in sorted(timed, key=lambda x: x[0])]
    return list(bars)


def _premarket_bars(bars: Sequence[object]) -> List[object]:
    ordered = _ordered(bars)
    timed = [(_bar_time(b), b) for b in ordered]
    if not timed or timed[-1][0] is None:
        return ordered
    last_date = timed[-1][0].date()
    today_et = datetime.now(ET).date()
    if last_date != today_et:
        return []
    return [
        b for dt, b in timed
        if dt is not None and dt.date() == today_et and time(4, 0) <= dt.time() < time(9, 30)
    ]


def _previous_close(bars: Sequence[object]) -> float:
    ordered = _ordered(bars)
    timed = [(_bar_time(b), b) for b in ordered]
    if timed and timed[-1][0] is not None:
        last_date = timed[-1][0].date()
        prior = [b for dt, b in timed if dt is not None and dt.date() < last_date and time(9, 30) <= dt.time() < time(16, 0)]
        if prior:
            return float(getattr(prior[-1], "close", 0.0) or 0.0)
    return float(getattr(ordered[0], "open", 0.0) or 0.0) if ordered else 0.0


def _vwap(bars: Sequence[object]) -> float:
    numerator = denominator = 0.0
    for b in bars:
        h = float(getattr(b, "high", 0.0) or 0.0)
        l = float(getattr(b, "low", 0.0) or 0.0)
        c = float(getattr(b, "close", 0.0) or 0.0)
        v = float(getattr(b, "volume", 0.0) or 0.0)
        if v > 0:
            numerator += ((h + l + c) / 3.0) * v
            denominator += v
    return numerator / denominator if denominator > 0 else 0.0


def _delta_pct(bars: Sequence[object]) -> float:
    delta = volume = 0.0
    for b in bars:
        o = float(getattr(b, "open", 0.0) or 0.0)
        h = float(getattr(b, "high", 0.0) or 0.0)
        l = float(getattr(b, "low", 0.0) or 0.0)
        c = float(getattr(b, "close", 0.0) or 0.0)
        v = float(getattr(b, "volume", 0.0) or 0.0)
        if v <= 0:
            continue
        rng = max(h - l, 1e-9)
        close_location = ((c - l) / rng) * 2.0 - 1.0
        body = max(-1.0, min(1.0, (c - o) / rng))
        weight = max(-1.0, min(1.0, close_location * 0.65 + body * 0.35))
        delta += weight * v
        volume += v
    return delta / volume * 100.0 if volume > 0 else 0.0


def _ema(values: Sequence[float], length: int) -> float:
    if not values:
        return 0.0
    alpha = 2.0 / (length + 1.0)
    result = values[0]
    for value in values[1:]:
        result = value * alpha + result * (1.0 - alpha)
    return result


def evaluate_premarket_best(
    symbol: str,
    bars: Sequence[object],
    min_price: float = 0.15,
    max_price: float = 5.00,
    min_change_pct: float = 5.0,
    min_dollar_volume: float = 250_000,
    min_share_volume: float = 250_000,
    min_support_delta: float = 5.0,
    min_buy_ratio: float = 0.55,
    require_above_vwap: bool = True,
) -> Optional[PremarketBestSignal]:
    ordered = _ordered(bars)
    pm = _premarket_bars(ordered)
    if len(pm) < 6:
        return None
    price = float(getattr(pm[-1], "close", 0.0) or 0.0)
    if not (min_price <= price <= max_price):
        return None
    previous_close = _previous_close(ordered)
    change_pct = ((price - previous_close) / previous_close * 100.0) if previous_close > 0 else 0.0
    if change_pct < min_change_pct:
        return None

    share_volume = sum(float(getattr(b, "volume", 0.0) or 0.0) for b in pm)
    dollar_volume = sum(
        float(getattr(b, "close", 0.0) or 0.0) * float(getattr(b, "volume", 0.0) or 0.0)
        for b in pm
    )
    if share_volume < min_share_volume or dollar_volume < min_dollar_volume:
        return None

    vwap = _vwap(pm)
    if vwap <= 0 or (require_above_vwap and price <= vwap):
        return None
    vwap_distance_pct = (price - vwap) / vwap * 100.0
    if vwap_distance_pct > 18.0:
        return None

    recent_volumes = [float(getattr(b, "volume", 0.0) or 0.0) for b in pm[-6:]]
    baseline_volumes = [float(getattr(b, "volume", 0.0) or 0.0) for b in ordered[-80:-6]]
    baseline_volumes = [v for v in baseline_volumes if v > 0]
    baseline = sorted(baseline_volumes)[len(baseline_volumes) // 2] if baseline_volumes else 0.0
    rvol = (sum(recent_volumes) / len(recent_volumes) / baseline) if baseline > 0 else 0.0

    delta10 = _delta_pct(pm[-10:])
    range_delta = _delta_pct(ordered[-50:])
    macro_delta = _delta_pct(ordered[-200:])
    current_delta = _delta_pct(pm[-1:])
    support_delta = max(-100.0, min(100.0,
        delta10 * 0.45 + range_delta * 0.30 + macro_delta * 0.15 + current_delta * 0.10
    ))
    buy_ratio = max(0.0, min(1.0, 0.5 + delta10 / 200.0))
    if support_delta < min_support_delta or buy_ratio < min_buy_ratio:
        return None

    closes = [float(getattr(b, "close", 0.0) or 0.0) for b in pm]
    ema9 = _ema(closes, 9)
    ema21 = _ema(closes, 21)
    premarket_high = max(float(getattr(b, "high", 0.0) or 0.0) for b in pm)
    distance_to_high_pct = ((premarket_high - price) / price * 100.0) if price > 0 else 999.0
    recent_low = min(float(getattr(b, "low", price) or price) for b in pm[-12:])
    anchor = min(recent_low, vwap)
    stop = max(anchor * 0.985, price * 0.92)
    if stop >= price:
        stop = price * 0.95
    risk = max(price - stop, price * 0.02)
    breakout_level = max(premarket_high, price)
    tp1 = max(price + risk * 1.5, breakout_level * 1.01)
    tp2 = price + risk * 2.5
    tp3 = price + risk * 4.0
    if tp2 <= tp1:
        tp2 = tp1 + risk
    if tp3 <= tp2:
        tp3 = tp2 + risk * 1.5

    liquidity_score = min(25.0, max(0.0, (math.log10(max(dollar_volume, 1.0)) - 5.0) * 12.5))
    momentum_score = min(15.0, max(0.0, change_pct) * 0.45)
    if change_pct > 60.0:
        momentum_score -= min(7.0, (change_pct - 60.0) * 0.08)
    volume_score = min(15.0, rvol * 3.0)
    flow_score = min(15.0, max(0.0, support_delta) * 0.45 + max(0.0, buy_ratio - 0.5) * 20.0)
    structure_score = 0.0
    if ema9 > ema21:
        structure_score += 6.0
    if price > ema9:
        structure_score += 4.0
    if 0.5 <= vwap_distance_pct <= 10.0:
        structure_score += 5.0
    elif vwap_distance_pct <= 15.0:
        structure_score += 2.5
    proximity_score = 15.0 if distance_to_high_pct <= 2.0 else 11.0 if distance_to_high_pct <= 5.0 else 7.0 if distance_to_high_pct <= 10.0 else 3.0
    score = max(0.0, min(100.0,
        liquidity_score + momentum_score + volume_score + flow_score + structure_score + proximity_score
    ))

    reasons = []
    if dollar_volume >= 1_000_000:
        reasons.append("سيولة دولارية عالية")
    if rvol >= 3.0:
        reasons.append("حجم نسبي قوي")
    if support_delta >= 15.0:
        reasons.append("دلتا داعمة قوية")
    if ema9 > ema21 and price > ema9:
        reasons.append("بنية صاعدة فوق المتوسطات")
    if distance_to_high_pct <= 3.0:
        reasons.append("قريب من قمة البري ماركت")
    if not reasons:
        reasons.append("توازن جيد بين السيولة والزخم والدلتا")

    return PremarketBestSignal(
        symbol=symbol.upper(),
        price=round(price, 4),
        change_pct=round(change_pct, 2),
        dollar_volume=round(dollar_volume, 0),
        share_volume=round(share_volume, 0),
        rvol=round(rvol, 2),
        buy_ratio=round(buy_ratio, 3),
        support_delta=round(support_delta, 2),
        vwap=round(vwap, 4),
        premarket_high=round(premarket_high, 4),
        distance_to_high_pct=round(distance_to_high_pct, 2),
        score=round(score, 1),
        stop_loss=round(stop, 4),
        breakout_level=round(breakout_level, 4),
        tp1=round(tp1, 4),
        tp2=round(tp2, 4),
        tp3=round(tp3, 4),
        reasons=reasons,
    )


def scan_premarket_best(
    universe: List[Dict],
    min_price: float = 0.15,
    max_price: float = 5.00,
    min_score: float = 55.0,
    limit: int = 5,
) -> List[PremarketBestSignal]:
    def collect(score_floor=None, **kwargs):
        found = []
        for item in universe:
            symbol = str(item.get("symbol", "")).strip().upper()
            bars = item.get("bars") or []
            if not symbol or not bars:
                continue
            signal = evaluate_premarket_best(symbol, bars, min_price=min_price, max_price=max_price, **kwargs)
            if signal and signal.score >= (min_score if score_floor is None else score_floor):
                found.append(signal)
        found.sort(key=lambda x: (x.score, x.dollar_volume), reverse=True)
        return found[:limit]
    hits = collect()
    if hits:
        return hits
    # Fallback: still rank the best available premarket liquidity instead of sending nothing.
    return collect(score_floor=40.0, min_change_pct=3.0, min_dollar_volume=50_000, min_share_volume=100_000, min_support_delta=0.0, min_buy_ratio=0.50, require_above_vwap=False)


def format_premarket_best_digest(signals: List[PremarketBestSignal]) -> str:
    lines = ["🏆 أفضل أسهم البري ماركت الآن"]
    medals = ["🥇", "🥈", "🥉", "4️⃣", "5️⃣"]
    for index, sig in enumerate(signals):
        medal = medals[index] if index < len(medals) else "•"
        lines.append(
            f"\n{medal} {sig.symbol} | النتيجة {sig.score}/100\n"
            f"السعر {sig.price:.4f} ({sig.change_pct:+.2f}%) | السيولة ${sig.dollar_volume:,.0f}\n"
            f"الحجم {sig.share_volume:,.0f} | الحجم النسبي {sig.rvol:.2f}x | الدلتا الداعمة {sig.support_delta:+.2f}%\n"
            f"الفيواب {sig.vwap:.4f} | قمة البري ماركت {sig.premarket_high:.4f} | البعد عنها {sig.distance_to_high_pct:.2f}%\n"
            f"الاختراق فوق {sig.breakout_level:.4f} | الوقف {sig.stop_loss:.4f}\n"
            f"الأهداف: {sig.tp1:.4f} ثم {sig.tp2:.4f} ثم {sig.tp3:.4f}\n"
            f"السبب: {'، '.join(sig.reasons)}"
        )
    lines.append("\nتنبيه مراقبة فقط: لا دخول إلا بعد إغلاق 5 دقائق فوق قمة البري ماركت والفيواب وتأكيد المؤشر.")
    return "\n".join(lines)
