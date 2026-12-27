from dataclasses import dataclass
from datetime import datetime, time
from typing import Dict, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")


@dataclass
class FlowSignal:
    symbol: str
    session: str
    price: float
    change_pct: float
    rvol: float
    dollar_volume: float
    vwap_ref: float
    buy_ratio: float
    stop_loss: float
    tp1: float
    tp2: float
    tp3: float
    score: float
    reason: str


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


def _session_bars(bars: Sequence[object], session: str) -> List[object]:
    timed = [(dt, b) for b in bars if (dt := _bar_time(b)) is not None]
    if not timed:
        return list(bars)
    timed.sort(key=lambda x: x[0])
    last_dt = timed[-1][0]
    same_day = [(dt, b) for dt, b in timed if dt.date() == last_dt.date()]
    if session == "PREMARKET":
        selected = [b for dt, b in same_day if time(4, 0) <= dt.time() < time(9, 30)]
    elif session == "AFTERHOURS":
        selected = [b for dt, b in same_day if time(16, 0) <= dt.time() <= time(20, 0)]
    else:
        selected = [b for dt, b in same_day if time(9, 30) <= dt.time() <= time(16, 0)]
    return selected or [b for _, b in same_day]


def _previous_close(bars: Sequence[object]) -> float:
    timed = [(dt, b) for b in bars if (dt := _bar_time(b)) is not None]
    if not timed:
        return float(getattr(bars[0], "open", 0.0) or 0.0) if bars else 0.0
    timed.sort(key=lambda x: x[0])
    last_date = timed[-1][0].date()
    prior = [b for dt, b in timed if dt.date() < last_date]
    if prior:
        return float(getattr(prior[-1], "close", 0.0) or 0.0)
    return float(getattr(timed[0][1], "open", 0.0) or 0.0)


def _calc_vwap(bars: Sequence[object]) -> float:
    num = den = 0.0
    for b in bars:
        h = float(getattr(b, "high", 0.0) or 0.0)
        l = float(getattr(b, "low", 0.0) or 0.0)
        c = float(getattr(b, "close", 0.0) or 0.0)
        v = float(getattr(b, "volume", 0.0) or 0.0)
        if v > 0:
            num += ((h + l + c) / 3.0) * v
            den += v
    return num / den if den > 0 else 0.0


def _calc_rvol(session_bars: Sequence[object], all_bars: Sequence[object]) -> float:
    if len(session_bars) < 2:
        return 0.0
    last_v = float(getattr(session_bars[-1], "volume", 0.0) or 0.0)
    baseline = [float(getattr(b, "volume", 0.0) or 0.0) for b in session_bars[-21:-1]]
    baseline = [v for v in baseline if v > 0]
    if len(baseline) < 5:
        prior = [float(getattr(b, "volume", 0.0) or 0.0) for b in all_bars[-41:-1]]
        baseline = [v for v in prior if v > 0][-20:]
    return last_v / (sum(baseline) / len(baseline)) if baseline else 0.0


def _buy_ratio(bars: Sequence[object]) -> float:
    buy = total = 0.0
    for b in bars[-10:]:
        h = float(getattr(b, "high", 0.0) or 0.0)
        l = float(getattr(b, "low", 0.0) or 0.0)
        c = float(getattr(b, "close", 0.0) or 0.0)
        v = float(getattr(b, "volume", 0.0) or 0.0)
        if v <= 0:
            continue
        location = 0.5 if h <= l else max(0.0, min(1.0, (c - l) / (h - l)))
        buy += v * location
        total += v
    return buy / total if total > 0 else 0.0


def _levels(price: float, low_ref: float, high_ref: float, vwap: float, session: str) -> Tuple[float, float, float, float]:
    anchor = min(low_ref, vwap) if low_ref > 0 and vwap > 0 else (low_ref or price * 0.94)
    max_dist = price * (0.08 if session in ("PREMARKET", "AFTERHOURS") else 0.06)
    stop = max(anchor * 0.985, price - max_dist)
    if stop >= price:
        stop = price * 0.95
    risk = max(price - stop, price * 0.02)
    resistance = high_ref if high_ref > price * 1.015 else 0.0
    tp1 = resistance if resistance and resistance < price + risk * 2.0 else price + risk * 1.5
    tp2 = max(price + risk * 2.5, resistance if resistance > tp1 else 0.0)
    tp3 = price + risk * 4.0
    return round(stop, 4), round(tp1, 4), round(tp2, 4), round(tp3, 4)


def evaluate_penny_symbol(
    symbol: str,
    bars: Sequence[object],
    session: str,
    min_price: float = 0.15,
    max_price: float = 5.00,
    min_change_pct: float = 8.0,
    min_rvol: float = 2.0,
    min_liquidity_usd: float = 150_000,
    min_day_volume: float = 500_000,
    min_buy_ratio: float = 0.62,
    require_above_vwap: bool = True,
) -> Optional[FlowSignal]:
    if not bars or len(bars) < 6:
        return None
    session_bars = _session_bars(bars, session)
    if len(session_bars) < 3:
        return None
    last = session_bars[-1]
    price = float(getattr(last, "close", 0.0) or 0.0)
    if not (min_price <= price <= max_price):
        return None

    prev_close = _previous_close(bars)
    change_pct = ((price - prev_close) / prev_close * 100.0) if prev_close > 0 else 0.0
    vwap = _calc_vwap(session_bars)
    rvol = _calc_rvol(session_bars, bars)
    session_volume = sum(float(getattr(b, "volume", 0.0) or 0.0) for b in session_bars)
    dollar_volume = sum(
        float(getattr(b, "close", 0.0) or 0.0) * float(getattr(b, "volume", 0.0) or 0.0)
        for b in session_bars
    )
    buy_ratio = _buy_ratio(session_bars)

    if change_pct < min_change_pct or rvol < min_rvol:
        return None
    if dollar_volume < min_liquidity_usd or session_volume < min_day_volume:
        return None
    if buy_ratio < min_buy_ratio:
        return None
    if require_above_vwap and price <= vwap:
        return None
    if session == "INTRADAY_INFLOW" and price < float(getattr(last, "open", price) or price):
        return None

    recent = session_bars[-24:]
    low_ref = min(float(getattr(b, "low", price) or price) for b in recent)
    high_ref = max(float(getattr(b, "high", price) or price) for b in recent)
    stop, tp1, tp2, tp3 = _levels(price, low_ref, high_ref, vwap, session)
    vwap_distance_pct = ((price - vwap) / vwap * 100.0) if vwap > 0 else 0.0
    score = min(100.0,
        min(change_pct, 35.0) * 1.1
        + min(rvol, 6.0) * 7.0
        + min(max(vwap_distance_pct, 0.0), 10.0) * 1.5
        + buy_ratio * 15.0
        + min(dollar_volume / 500_000.0, 10.0)
    )
    reason = {
        "PREMARKET": "Premarket momentum above session VWAP",
        "AFTERHOURS": "After-hours momentum above session VWAP",
    }.get(session, "Intraday momentum above session VWAP")
    return FlowSignal(
        symbol=symbol.upper(), session=session, price=round(price, 4),
        change_pct=round(change_pct, 2), rvol=round(rvol, 2),
        dollar_volume=round(dollar_volume, 0), vwap_ref=round(vwap, 4),
        buy_ratio=round(buy_ratio, 3), stop_loss=stop, tp1=tp1, tp2=tp2,
        tp3=tp3, score=round(score, 1), reason=reason,
    )


def scan_penny_flow(universe: List[Dict], session: str, cfg=None, limit: int = 8, **kwargs) -> List[FlowSignal]:
    hits: List[FlowSignal] = []
    for item in universe:
        sym = str(item.get("symbol", "")).strip().upper()
        bars = item.get("bars") or []
        if not sym or not bars:
            continue
        if cfg is not None:
            sig = evaluate_penny_symbol(
                sym, bars, session,
                min_price=cfg.min_price, max_price=cfg.max_price,
                min_change_pct=cfg.min_change_pct, min_rvol=cfg.min_rvol,
                min_liquidity_usd=cfg.min_liquidity_usd,
                min_day_volume=cfg.min_day_volume,
                min_buy_ratio=cfg.min_buy_ratio,
                require_above_vwap=cfg.require_above_vwap,
            )
        else:
            sig = evaluate_penny_symbol(sym, bars, session, **kwargs)
        if sig:
            hits.append(sig)
    hits.sort(key=lambda x: x.score, reverse=True)
    return hits[:limit]


def format_flow_alert(sig: FlowSignal) -> str:
    tag = {"PREMARKET": "🌅 PREMARKET PENNY", "AFTERHOURS": "🌙 AFTER-HOURS PENNY"}.get(sig.session, "🚀 INFLOW PENNY")
    return (
        f"{tag} | {sig.symbol} (Score: {sig.score})\n"
        f"Price: {sig.price:.4f} ({sig.change_pct:+.2f}%) | Session VWAP: {sig.vwap_ref:.4f}\n"
        f"RVOL: {sig.rvol:.2f}x | Buy ratio~: {sig.buy_ratio:.0%} | Session $Vol: ${sig.dollar_volume:,.0f}\n"
        f"SL: {sig.stop_loss:.4f} | TP1: {sig.tp1:.4f} | TP2: {sig.tp2:.4f} | TP3: {sig.tp3:.4f}\n"
        f"Note: {sig.reason}. Confirm on 5m chart before entry."
    )
