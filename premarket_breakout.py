from dataclasses import dataclass
from datetime import datetime, time
from typing import Dict, Iterable, List
from zoneinfo import ZoneInfo

from scanner import Bar5m

ET = ZoneInfo("America/New_York")


@dataclass
class PremarketBreakoutSignal:
    symbol: str
    price: float
    premarket_high: float
    breakout_pct: float
    session_vwap: float
    volume_acceleration: float
    score: float


def _et(bar: Bar5m):
    if not bar.timestamp:
        return None
    try:
        return datetime.fromisoformat(bar.timestamp.replace("Z", "+00:00")).astimezone(ET)
    except ValueError:
        return None


def scan_premarket_breakouts(
    universe: Iterable[Dict],
    min_price: float = 0.15,
    max_price: float = 5.00,
    max_extension_pct: float = 5.0,
    min_volume_acceleration: float = 1.5,
    limit: int = 10,
) -> List[PremarketBreakoutSignal]:
    signals: List[PremarketBreakoutSignal] = []
    now_et = datetime.now(ET)
    if now_et.weekday() >= 5 or not (time(9, 30) <= now_et.time() <= time(16, 0)):
        return signals

    for item in universe:
        symbol = str(item.get("symbol", "")).upper()
        bars: List[Bar5m] = list(item.get("bars") or [])
        dated = [(dt, bar) for bar in bars if (dt := _et(bar)) and dt.date() == now_et.date()]
        premarket = [bar for dt, bar in dated if time(4, 0) <= dt.time() < time(9, 30)]
        regular = [bar for dt, bar in dated if time(9, 30) <= dt.time() <= time(16, 0)]
        if not symbol or len(premarket) < 3 or not regular:
            continue

        premarket_high = max(bar.high for bar in premarket)
        latest = regular[-1]
        price = latest.close
        if premarket_high <= 0 or not (min_price <= price <= max_price):
            continue
        breakout_pct = (price / premarket_high - 1.0) * 100.0
        if breakout_pct < 0.1 or breakout_pct > max_extension_pct:
            continue

        session_bars = premarket + regular
        total_volume = sum(max(bar.volume, 0.0) for bar in session_bars)
        if total_volume <= 0:
            continue
        session_vwap = sum(((bar.high + bar.low + bar.close) / 3.0) * max(bar.volume, 0.0) for bar in session_bars) / total_volume
        if price <= session_vwap:
            continue

        previous_volumes = [bar.volume for bar in session_bars[:-1][-10:] if bar.volume > 0]
        avg_volume = sum(previous_volumes) / len(previous_volumes) if previous_volumes else 0.0
        volume_acceleration = latest.volume / avg_volume if avg_volume > 0 else 0.0
        if volume_acceleration < min_volume_acceleration:
            continue

        score = 60.0
        score += min(breakout_pct * 4.0, 15.0)
        score += min(max(volume_acceleration - 1.0, 0.0) * 8.0, 20.0)
        score += 5.0 if price > session_vwap * 1.01 else 0.0
        signals.append(PremarketBreakoutSignal(
            symbol=symbol,
            price=price,
            premarket_high=premarket_high,
            breakout_pct=breakout_pct,
            session_vwap=session_vwap,
            volume_acceleration=volume_acceleration,
            score=min(score, 100.0),
        ))

    signals.sort(key=lambda sig: sig.score, reverse=True)
    return signals[:limit]


def format_premarket_breakout_alert(sig: PremarketBreakoutSignal) -> str:
    return (
        f"🚀 PREMARKET HIGH BREAKOUT: {sig.symbol}\n"
        f"Score: {sig.score:.0f}/100\n"
        f"Price: ${sig.price:.4f}\n"
        f"Premarket High: ${sig.premarket_high:.4f} (+{sig.breakout_pct:.2f}%)\n"
        f"Session VWAP: ${sig.session_vwap:.4f}\n"
        f"Volume Acceleration: {sig.volume_acceleration:.1f}x\n"
        "Confirm 5m close, delta and room before entry."
    )
