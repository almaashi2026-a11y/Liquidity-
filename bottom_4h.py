from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence


@dataclass
class BarOHLCV:
    open: float
    high: float
    low: float
    close: float
    volume: float
    timestamp: str = ""


@dataclass
class BottomSignal4H:
    symbol: str
    pattern: str          # "DOUBLE_BOTTOM" | "HIGHER_LOW"
    price: float
    support_low: float
    neckline: float
    tolerance_pct: float
    rvol_4h: float
    score: float          # 0 - 100
    status: str           # "CONFIRMED_BREAK" | "NEAR_NECKLINE" | "BASE_FORMING"


def _swing_low_indices(bars: Sequence[BarOHLCV], left: int = 2, right: int = 2) -> List[int]:
    idxs: List[int] = []
    n = len(bars)
    for i in range(left, n - right):
        low_i = bars[i].low
        if all(low_i <= bars[j].low for j in range(i - left, i + right + 1) if j != i):
            idxs.append(i)
    return idxs


def _classify_neckline_status(price: float, neckline: float) -> str:
    if neckline <= 0:
        return "BASE_FORMING"
    if price >= neckline * 1.005:
        return "CONFIRMED_BREAK"
    if price >= neckline * 0.96:
        return "NEAR_NECKLINE"
    return "BASE_FORMING"


def detect_4h_bottom(
    symbol: str,
    bars: Sequence[BarOHLCV],
    min_price: float = 0.08,
    max_price: float = 5.00,
    tol_pct: float = 0.035,
    min_rvol: float = 1.3,
) -> Optional[BottomSignal4H]:
    if len(bars) < 12:
        return None

    last = bars[-1]
    if not (min_price <= last.close <= max_price):
        return None

    vols = [b.volume for b in bars[:-1] if b.volume > 0]
    avg_vol = (sum(vols[-20:]) / len(vols[-20:])) if vols else 0.0
    rvol_4h = (last.volume / avg_vol) if avg_vol > 0 else 0.0
    if rvol_4h < min_rvol:
        return None

    pivots = _swing_low_indices(bars, left=2, right=2)
    if len(pivots) < 2:
        return None

    i1, i2 = pivots[-2], pivots[-1]
    b1, b2 = bars[i1], bars[i2]
    if b1.low <= 0 or b2.low <= 0:
        return None

    neckline = max(b.high for b in bars[i1 : i2 + 1])
    diff_ratio = (b2.low - b1.low) / b1.low
    status = _classify_neckline_status(last.close, neckline)

    # 1) قاع مزدوج متقارب (Double Bottom)
    if abs(diff_ratio) <= tol_pct and last.close >= min(b1.low, b2.low) * 1.01:
        proximity = max(0.0, 1.0 - (abs(neckline - last.close) / max(neckline, 1e-9)))
        break_bonus = 10.0 if status == "CONFIRMED_BREAK" else (5.0 if status == "NEAR_NECKLINE" else 0.0)
        score = min(100.0, 55.0 + min(rvol_4h, 4.0) * 8.0 + proximity * 15.0 + break_bonus)
        return BottomSignal4H(
            symbol=symbol,
            pattern="DOUBLE_BOTTOM",
            price=last.close,
            support_low=min(b1.low, b2.low),
            neckline=neckline,
            tolerance_pct=abs(diff_ratio) * 100.0,
            rvol_4h=rvol_4h,
            score=round(score, 1),
            status=status,
        )

    # 2) قاع أعلى (Higher Low) ضمن نطاق 1.5% إلى 12%
    if 0.015 <= diff_ratio <= 0.12 and last.close > b2.low:
        candle_bonus = 10.0 if last.close >= last.open else 0.0
        break_bonus = 6.0 if status == "CONFIRMED_BREAK" else 0.0
        score = min(100.0, 50.0 + min(rvol_4h, 4.0) * 8.0 + candle_bonus + break_bonus)
        return BottomSignal4H(
            symbol=symbol,
            pattern="HIGHER_LOW",
            price=last.close,
            support_low=b2.low,
            neckline=neckline,
            tolerance_pct=diff_ratio * 100.0,
            rvol_4h=rvol_4h,
            score=round(score, 1),
            status=status,
        )

    return None


def format_4h_alert(sig: BottomSignal4H) -> str:
    sl = sig.support_low * 0.97
    tp1 = sig.neckline if sig.neckline > sig.price else sig.price * 1.06
    tp2 = sig.price * 1.12
    return (
        f"🪨 4H BOTTOM | {sig.symbol} ({sig.pattern})\n"
        f"Status: {sig.status}\n"
        f"Price: {sig.price:.4f} | Support: {sig.support_low:.4f} | Neckline: {sig.neckline:.4f}\n"
        f"RVOL 4H: {sig.rvol_4h:.2f}x | Diff: {sig.tolerance_pct:.1f}% | Score: {sig.score}/100\n"
        f"SL: {sl:.4f} | TP1: {tp1:.4f} | TP2: {tp2:.4f}"
    )


def scan_4h_bottoms(
    bars_4h_map: Dict[str, List[BarOHLCV]],
    min_price: float = 0.08,
    max_price: float = 5.00,
    min_score: float = 65.0,
) -> List[BottomSignal4H]:
    hits: List[BottomSignal4H] = []
    for sym, bars in bars_4h_map.items():
        sig = detect_4h_bottom(
            symbol=sym,
            bars=bars,
            min_price=min_price,
            max_price=max_price,
        )
        if sig and sig.score >= min_score:
            hits.append(sig)
    hits.sort(key=lambda x: x.score, reverse=True)
    return hits[:10]
