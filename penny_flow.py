from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple


@dataclass
class FlowSignal:
    symbol: str
    session: str          # "PREMARKET" | "INTRADAY_INFLOW"
    price: float
    change_pct: float
    rvol: float
    dollar_volume: float
    vwap_ref: float
    stop_loss: float
    tp1: float
    tp2: float
    tp3: float
    score: float
    reason: str


def _calc_vwap_approx(bars: Sequence[object]) -> float:
    num = 0.0
    den = 0.0
    for b in bars:
        h = float(getattr(b, "high", 0.0) or 0.0)
        l = float(getattr(b, "low", 0.0) or 0.0)
        c = float(getattr(b, "close", 0.0) or 0.0)
        v = float(getattr(b, "volume", 0.0) or 0.0)
        if v <= 0:
            continue
        tp = (h + l + c) / 3.0
        num += tp * v
        den += v
    if den > 0:
        return num / den
    return float(getattr(bars[-1], "close", 0.0) or 0.0) if bars else 0.0


def _calc_rvol(bars: Sequence[object]) -> float:
    if len(bars) < 6:
        return 0.0
    last_v = float(getattr(bars[-1], "volume", 0.0) or 0.0)
    prev_vols = [
        float(getattr(b, "volume", 0.0) or 0.0)
        for b in bars[-21:-1]
        if float(getattr(b, "volume", 0.0) or 0.0) > 0
    ]
    if not prev_vols:
        return 0.0
    avg_v = sum(prev_vols) / len(prev_vols)
    return (last_v / avg_v) if avg_v > 0 else 0.0


def _levels_for_penny(
    price: float,
    low_ref: float,
    high_ref: float,
    vwap_ref: float,
    session: str,
) -> Tuple[float, float, float, float]:
    # وقف محسوب أسفل القاع المرجعي أو VWAP مع حد أقصى منطقي لتفادي الذبذبات العنيفة
    anchor_low = min(low_ref, vwap_ref) if (low_ref > 0 and vwap_ref > 0) else (low_ref or price * 0.94)
    raw_sl = anchor_low * 0.985
    max_sl_dist = price * (0.08 if session == "PREMARKET" else 0.06)
    stop_loss = max(raw_sl, price - max_sl_dist)
    if stop_loss >= price:
        stop_loss = price * 0.95

    risk = max(price - stop_loss, price * 0.02)
    stretch_high = high_ref if high_ref > price * 1.015 else 0.0

    if session == "PREMARKET":
        tp1 = stretch_high if stretch_high > 0 else price + risk * 1.5
        tp2 = price + risk * 2.8
        tp3 = price + risk * 4.5
    else:
        tp1 = price + risk * 1.5
        tp2 = stretch_high if stretch_high > tp1 * 1.02 else price + risk * 2.5
        tp3 = price + risk * 4.0

    return round(stop_loss, 4), round(tp1, 4), round(tp2, 4), round(tp3, 4)


def evaluate_penny_symbol(
    symbol: str,
    bars: Sequence[object],
    session: str,
    min_price: float = 0.08,
    max_price: float = 5.00,
) -> Optional[FlowSignal]:
    if not bars or len(bars) < 6:
        return None

    last = bars[-1]
    price = float(getattr(last, "close", 0.0) or 0.0)
    if not (min_price <= price <= max_price):
        return None

    # مرجع افتتاحي/سابق لحساب التغير
    first_open = float(getattr(bars[0], "open", 0.0) or getattr(bars[0], "close", 0.0) or price)
    prev_close = float(getattr(bars[-2], "close", 0.0) or first_open or price)
    base_ref = first_open if session == "PREMARKET" else (prev_close or first_open)
    change_pct = ((price - base_ref) / base_ref * 100.0) if base_ref > 0 else 0.0

    rvol = _calc_rvol(bars)
    vwap_ref = _calc_vwap_approx(bars)

    last_vol = float(getattr(last, "volume", 0.0) or 0.0)
    dollar_volume = price * last_vol

    recent_slice = bars[-min(len(bars), 24):]
    low_ref = min(float(getattr(b, "low", price) or price) for b in recent_slice)
    high_ref = max(float(getattr(b, "high", price) or price) for b in recent_slice)

    # فلاتر السيولة والإيجابية حسب الجلسة
    if session == "PREMARKET":
        if change_pct < 4.0 or rvol < 1.5 or price < vwap_ref * 0.985:
            return None
        reason = "Premarket gap + RVOL + VWAP support"
    else:
        last_open = float(getattr(last, "open", price) or price)
        if change_pct < 2.5 or rvol < 1.8 or price < vwap_ref * 0.99 or price < last_open:
            return None
        reason = "Intraday positive inflow above VWAP"

    stop_loss, tp1, tp2, tp3 = _levels_for_penny(price, low_ref, high_ref, vwap_ref, session)

    score = (
        min(change_pct, 35.0) * 1.2
        + min(rvol, 6.0) * 8.0
        + (12.0 if price >= vwap_ref else 0.0)
        + min(dollar_volume / 250000.0, 15.0)
    )

    return FlowSignal(
        symbol=symbol.upper(),
        session=session,
        price=round(price, 4),
        change_pct=round(change_pct, 2),
        rvol=round(rvol, 2),
        dollar_volume=round(dollar_volume, 0),
        vwap_ref=round(vwap_ref, 4),
        stop_loss=stop_loss,
        tp1=tp1,
        tp2=tp2,
        tp3=tp3,
        score=round(score, 1),
        reason=reason,
    )


def scan_penny_flow(
    universe: List[Dict],
    session: str,
    min_price: float = 0.08,
    max_price: float = 5.00,
    limit: int = 8,
) -> List[FlowSignal]:
    hits: List[FlowSignal] = []
    for item in universe:
        sym = str(item.get("symbol", "")).strip().upper()
        bars = item.get("bars") or []
        if not sym or not bars:
            continue
        sig = evaluate_penny_symbol(
            symbol=sym,
            bars=bars,
            session=session,
            min_price=min_price,
            max_price=max_price,
        )
        if sig:
            hits.append(sig)
    hits.sort(key=lambda x: x.score, reverse=True)
    return hits[:limit]


def format_flow_alert(sig: FlowSignal) -> str:
    tag = "🌅 PREMARKET PENNY" if sig.session == "PREMARKET" else "🚀 INFLOW PENNY"
    return (
        f"{tag} | {sig.symbol} (Score: {sig.score})\n"
        f"Price: {sig.price:.4f} ({sig.change_pct:+.2f}%) | VWAP~: {sig.vwap_ref:.4f}\n"
        f"RVOL: {sig.rvol:.2f}x | $Vol Bar: ${sig.dollar_volume:,.0f}\n"
        f"SL: {sig.stop_loss:.4f} | TP1: {sig.tp1:.4f} | TP2: {sig.tp2:.4f} | TP3: {sig.tp3:.4f}\n"
        f"Note: {sig.reason}"
    )
