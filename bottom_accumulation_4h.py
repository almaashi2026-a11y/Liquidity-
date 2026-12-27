from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence

from bottom_4h import BarOHLCV


@dataclass
class BottomAccumulationSignal:
    symbol: str
    pattern: str
    status: str
    price: float
    support: float
    neckline: float
    distance_to_neckline_pct: float
    volume_ratio: float
    buy_ratio: float
    ad_trend: float
    score: float
    stop_loss: float
    target_1: float
    target_2: float
    reason: str


def _swing_lows(bars: Sequence[BarOHLCV], left: int = 2, right: int = 2) -> List[int]:
    out: List[int] = []
    for i in range(left, len(bars) - right):
        if all(bars[i].low <= bars[j].low for j in range(i - left, i + right + 1) if j != i):
            out.append(i)
    return out


def _ema(values: Sequence[float], length: int) -> float:
    if not values:
        return 0.0
    alpha = 2.0 / (length + 1.0)
    result = values[0]
    for value in values[1:]:
        result = value * alpha + result * (1.0 - alpha)
    return result


def _buy_ratio(bars: Sequence[BarOHLCV]) -> float:
    buy = total = 0.0
    for b in bars:
        if b.volume <= 0:
            continue
        location = 0.5 if b.high <= b.low else max(0.0, min(1.0, (b.close - b.low) / (b.high - b.low)))
        buy += b.volume * location
        total += b.volume
    return buy / total if total > 0 else 0.0


def _ad_trend(bars: Sequence[BarOHLCV]) -> float:
    values: List[float] = []
    acc = 0.0
    for b in bars:
        rng = max(b.high - b.low, 1e-9)
        money_flow = ((b.close - b.low) - (b.high - b.close)) / rng
        acc += money_flow * b.volume
        values.append(acc)
    if len(values) < 4:
        return 0.0
    scale = max(sum(b.volume for b in bars), 1.0)
    return (values[-1] - values[0]) / scale


def detect_bottom_accumulation(
    symbol: str,
    bars: Sequence[BarOHLCV],
    min_price: float = 0.15,
    max_price: float = 5.00,
    min_score: float = 65.0,
    min_avg_dollar_volume: float = 100_000,
) -> Optional[BottomAccumulationSignal]:
    if len(bars) < 30:
        return None
    bars = list(bars[-120:])
    last = bars[-1]
    price = last.close
    if not (min_price <= price <= max_price):
        return None

    recent_liquidity = bars[-20:]
    avg_dollar_volume = sum(b.close * b.volume for b in recent_liquidity) / len(recent_liquidity)
    if avg_dollar_volume < min_avg_dollar_volume:
        return None

    pivots = _swing_lows(bars)
    if len(pivots) < 2:
        return None
    i1, i2 = pivots[-2], pivots[-1]
    if i2 < len(bars) - 18:
        return None
    b1, b2 = bars[i1], bars[i2]
    if b1.low <= 0 or b2.low <= 0:
        return None

    support = min(b1.low, b2.low)
    neckline = max(b.high for b in bars[i1:i2 + 1])
    if neckline <= support or price < support * 0.985:
        return None

    diff_ratio = (b2.low - b1.low) / b1.low
    if abs(diff_ratio) <= 0.04:
        pattern = "DOUBLE_BOTTOM"
    elif 0.015 <= diff_ratio <= 0.12:
        pattern = "HIGHER_LOW"
    else:
        return None

    base = bars[i1:]
    base_range_pct = (max(b.high for b in base) - min(b.low for b in base)) / max(support, 1e-9) * 100.0
    if base_range_pct > 45.0:
        return None

    recent_vol = bars[-6:]
    prior_vol = bars[-18:-6]
    avg_recent_vol = sum(b.volume for b in recent_vol) / max(len(recent_vol), 1)
    avg_prior_vol = sum(b.volume for b in prior_vol) / max(len(prior_vol), 1)
    volume_ratio = avg_recent_vol / avg_prior_vol if avg_prior_vol > 0 else 0.0
    buy_ratio = _buy_ratio(bars[-12:])
    ad_trend = _ad_trend(bars[-18:])
    ema9 = _ema([b.close for b in bars[-30:]], 9)
    distance_pct = (neckline - price) / neckline * 100.0 if neckline > 0 else 0.0

    if price >= neckline * 1.005:
        status = "BREAKOUT_CONFIRMED"
    elif price >= neckline * 0.96:
        status = "NEAR_NECKLINE"
    else:
        status = "WATCH_ACCUMULATION"

    score = 35.0
    reasons: List[str] = [pattern.replace("_", " ").title()]
    if pattern == "HIGHER_LOW":
        score += 8
        reasons.append("higher low")
    if volume_ratio >= 1.5:
        score += 18
        reasons.append(f"volume rising x{volume_ratio:.2f}")
    elif volume_ratio >= 1.15:
        score += 10
        reasons.append(f"volume improving x{volume_ratio:.2f}")
    if buy_ratio >= 0.62:
        score += 14
        reasons.append(f"buy ratio {buy_ratio:.0%}")
    elif buy_ratio >= 0.55:
        score += 7
        reasons.append(f"buy ratio {buy_ratio:.0%}")
    if ad_trend > 0.08:
        score += 12
        reasons.append("A/D accumulation")
    elif ad_trend > 0:
        score += 6
        reasons.append("A/D improving")
    if price > ema9:
        score += 6
        reasons.append("above 4H EMA9")
    if status == "BREAKOUT_CONFIRMED":
        score += 10
        reasons.append("neckline breakout")
    elif status == "NEAR_NECKLINE":
        score += 6
        reasons.append("near neckline")
    if base_range_pct <= 25:
        score += 5
        reasons.append("tight base")

    score = min(score, 100.0)
    if score < min_score:
        return None

    measured_move = neckline + (neckline - support)
    stop = support * 0.97
    target_1 = neckline if neckline > price else measured_move
    target_2 = max(measured_move, price * 1.12)
    return BottomAccumulationSignal(
        symbol=symbol.upper(), pattern=pattern, status=status,
        price=round(price, 4), support=round(support, 4),
        neckline=round(neckline, 4),
        distance_to_neckline_pct=round(distance_pct, 2),
        volume_ratio=round(volume_ratio, 2), buy_ratio=round(buy_ratio, 3),
        ad_trend=round(ad_trend, 3), score=round(score, 1),
        stop_loss=round(stop, 4), target_1=round(target_1, 4),
        target_2=round(target_2, 4), reason=", ".join(reasons),
    )


def scan_bottom_accumulation(
    bars_map: Dict[str, List[BarOHLCV]],
    min_price: float = 0.15,
    max_price: float = 5.00,
    min_score: float = 65.0,
    limit: int = 10,
) -> List[BottomAccumulationSignal]:
    hits: List[BottomAccumulationSignal] = []
    for symbol, bars in bars_map.items():
        sig = detect_bottom_accumulation(symbol, bars, min_price, max_price, min_score)
        if sig:
            hits.append(sig)
    hits.sort(key=lambda s: (s.status == "BREAKOUT_CONFIRMED", s.score), reverse=True)
    return hits[:limit]


def format_bottom_accumulation_alert(sig: BottomAccumulationSignal) -> str:
    icon = "🚀" if sig.status == "BREAKOUT_CONFIRMED" else "🪨"
    return (
        f"{icon} 4H BOTTOM ACCUMULATION | {sig.symbol}\n"
        f"Status: {sig.status} | Pattern: {sig.pattern} | Score: {sig.score}/100\n"
        f"Price: {sig.price:.4f} | Support: {sig.support:.4f} | Neckline: {sig.neckline:.4f} ({sig.distance_to_neckline_pct:+.2f}%)\n"
        f"Volume trend: x{sig.volume_ratio:.2f} | Buy ratio~: {sig.buy_ratio:.0%} | A/D: {sig.ad_trend:+.3f}\n"
        f"SL: {sig.stop_loss:.4f} | TP1: {sig.target_1:.4f} | TP2: {sig.target_2:.4f}\n"
        f"Signals: {sig.reason}. Confirm above VWAP on 5m before entry."
    )
