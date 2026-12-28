"""Explosive low-price momentum scan inspired by dormant-volume breakouts.

The scan looks for a quiet base followed by a sudden volume expansion,
price above session VWAP, a neckline break that is not too extended, and
positive weighted supporting delta. Float is not available from Alpaca
bars, so this module does not claim to measure it.
"""
from dataclasses import dataclass
from datetime import datetime, time
from typing import Dict, List, Optional, Sequence
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")


@dataclass
class ExplosiveSignal:
    symbol: str
    price: float
    change_pct: float
    volume_explosion: float
    support_delta: float
    neckline: float
    extension_pct: float
    vwap: float
    dollar_volume: float
    score: float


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
    if all(dt is not None for dt, _ in timed):
        return [b for _, b in sorted(timed, key=lambda x: x[0])]
    return list(bars)


def _session_bars(bars: Sequence[object]) -> List[object]:
    ordered = _ordered(bars)
    timed = [(_bar_time(b), b) for b in ordered]
    if not timed or timed[-1][0] is None:
        return ordered
    last_date = timed[-1][0].date()
    same_day = [(dt, b) for dt, b in timed if dt is not None and dt.date() == last_date]
    regular = [b for dt, b in same_day if time(4, 0) <= dt.time() <= time(20, 0)]
    return regular or [b for _, b in same_day] or ordered


def _previous_close(bars: Sequence[object]) -> float:
    ordered = _ordered(bars)
    timed = [(_bar_time(b), b) for b in ordered]
    if timed and timed[-1][0] is not None:
        last_date = timed[-1][0].date()
        prior = [b for dt, b in timed if dt is not None and dt.date() < last_date]
        if prior:
            return float(getattr(prior[-1], "close", 0.0) or 0.0)
    return float(getattr(ordered[0], "open", 0.0) or 0.0) if ordered else 0.0


def _weighted_delta_pct(bars: Sequence[object]) -> float:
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


def _support_delta(bars: Sequence[object]) -> float:
    if not bars:
        return 0.0
    delta10 = _weighted_delta_pct(bars[-10:])
    range_delta = _weighted_delta_pct(bars[-50:])
    macro_delta = _weighted_delta_pct(bars[-200:])
    current_delta = _weighted_delta_pct(bars[-1:])
    value = delta10 * 0.45 + range_delta * 0.30 + macro_delta * 0.15 + current_delta * 0.10
    return max(-100.0, min(100.0, value))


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


def evaluate_explosive_symbol(
    symbol: str,
    bars: Sequence[object],
    min_price: float = 0.15,
    max_price: float = 5.00,
    min_change_pct: float = 8.0,
    min_volume_explosion: float = 5.0,
    min_support_delta: float = 5.0,
    max_extension_pct: float = 15.0,
    min_dollar_volume: float = 150_000,
) -> Optional[ExplosiveSignal]:
    ordered = _ordered(bars)
    session = _session_bars(ordered)
    if len(ordered) < 60 or len(session) < 6:
        return None

    price = float(getattr(session[-1], "close", 0.0) or 0.0)
    if not (min_price <= price <= max_price):
        return None

    previous_close = _previous_close(ordered)
    change_pct = ((price - previous_close) / previous_close * 100.0) if previous_close > 0 else 0.0
    if change_pct < min_change_pct:
        return None

    recent = session[-6:]
    prior = ordered[-120:-6]
    if len(prior) < 40:
        return None
    recent_volume = sum(float(getattr(b, "volume", 0.0) or 0.0) for b in recent) / len(recent)
    prior_volumes = [float(getattr(b, "volume", 0.0) or 0.0) for b in prior]
    prior_volumes = [v for v in prior_volumes if v > 0]
    if not prior_volumes:
        return None
    dormant_volume = sorted(prior_volumes)[len(prior_volumes) // 2]
    volume_explosion = recent_volume / dormant_volume if dormant_volume > 0 else 0.0
    if volume_explosion < min_volume_explosion:
        return None

    neckline = max(float(getattr(b, "high", 0.0) or 0.0) for b in prior[-60:])
    if neckline <= 0 or price <= neckline:
        return None
    extension_pct = (price - neckline) / neckline * 100.0
    if extension_pct > max_extension_pct:
        return None

    vwap = _vwap(session)
    if vwap <= 0 or price <= vwap:
        return None

    support_delta = _support_delta(ordered)
    if support_delta < min_support_delta:
        return None

    dollar_volume = sum(
        float(getattr(b, "close", 0.0) or 0.0) * float(getattr(b, "volume", 0.0) or 0.0)
        for b in session
    )
    if dollar_volume < min_dollar_volume:
        return None

    score = min(
        100.0,
        min(change_pct, 40.0) * 0.8
        + min(volume_explosion, 20.0) * 2.0
        + min(support_delta, 30.0) * 0.8
        + max(0.0, 15.0 - extension_pct),
    )
    return ExplosiveSignal(
        symbol=symbol.upper(),
        price=round(price, 4),
        change_pct=round(change_pct, 2),
        volume_explosion=round(volume_explosion, 2),
        support_delta=round(support_delta, 2),
        neckline=round(neckline, 4),
        extension_pct=round(extension_pct, 2),
        vwap=round(vwap, 4),
        dollar_volume=round(dollar_volume, 0),
        score=round(score, 1),
    )


def scan_explosive_momentum(
    universe: List[Dict],
    min_price: float = 0.15,
    max_price: float = 5.00,
    min_change_pct: float = 8.0,
    min_volume_explosion: float = 5.0,
    min_support_delta: float = 5.0,
    max_extension_pct: float = 15.0,
    min_dollar_volume: float = 150_000,
    limit: int = 8,
) -> List[ExplosiveSignal]:
    hits: List[ExplosiveSignal] = []
    for item in universe:
        symbol = str(item.get("symbol", "")).strip().upper()
        bars = item.get("bars") or []
        if not symbol or not bars:
            continue
        signal = evaluate_explosive_symbol(
            symbol,
            bars,
            min_price=min_price,
            max_price=max_price,
            min_change_pct=min_change_pct,
            min_volume_explosion=min_volume_explosion,
            min_support_delta=min_support_delta,
            max_extension_pct=max_extension_pct,
            min_dollar_volume=min_dollar_volume,
        )
        if signal:
            hits.append(signal)
    hits.sort(key=lambda x: x.score, reverse=True)
    return hits[:limit]


def format_explosive_alert(sig: ExplosiveSignal) -> str:
    return (
        f"💥 انفجار حجم من قاع | {sig.symbol} (النتيجة: {sig.score})\n"
        f"السعر: {sig.price:.4f} | التغير: {sig.change_pct:+.2f}%\n"
        f"انفجار الحجم: {sig.volume_explosion:.2f}x | الدلتا الداعمة: {sig.support_delta:+.2f}%\n"
        f"خط الرقبة: {sig.neckline:.4f} | الابتعاد عنه: {sig.extension_pct:.2f}%\n"
        f"الفيواب: {sig.vwap:.4f} | سيولة الجلسة: ${sig.dollar_volume:,.0f}\n"
        "تنبيه مراقبة فقط: تأكد من إغلاق 5 دقائق فوق خط الرقبة والفيواب، "
        "والدلتا والحجم والنتيجة، قبل أي دخول."
    )
