from dataclasses import dataclass
from typing import Dict, List, Optional


@dataclass
class AccumulationSignal:
    symbol: str
    price: float
    score: int
    vol_ratio: float
    ad_slope: float
    support: float
    stop_loss: float
    target_1: float
    target_2: float
    reason: str


def _safe_float(val, default: float = 0.0) -> float:
    try:
        return float(val)
    except Exception:
        return default


def _extract_ohlcv(bar) -> Optional[tuple]:
    if isinstance(bar, dict):
        o = _safe_float(bar.get("open", bar.get("o")))
        h = _safe_float(bar.get("high", bar.get("h")))
        l = _safe_float(bar.get("low", bar.get("l")))
        c = _safe_float(bar.get("close", bar.get("c")))
        v = _safe_float(bar.get("volume", bar.get("v")))
    else:
        o = _safe_float(getattr(bar, "open", 0.0))
        h = _safe_float(getattr(bar, "high", 0.0))
        l = _safe_float(getattr(bar, "low", 0.0))
        c = _safe_float(getattr(bar, "close", 0.0))
        v = _safe_float(getattr(bar, "volume", 0.0))
    if c <= 0 or h < l:
        return None
    return (o, h, l, c, v)


def scan_hidden_accumulation(
    universe: List[Dict],
    min_price: float = 0.08,
    max_price: float = 5.00,
    min_score: int = 65,
    limit: int = 6,
) -> List[AccumulationSignal]:
    signals: List[AccumulationSignal] = []

    for item in universe or []:
        symbol = str(item.get("symbol", "")).strip().upper()
        raw_bars = item.get("bars") or []
        if not symbol or len(raw_bars) < 12:
            continue

        bars = [t for b in raw_bars if (t := _extract_ohlcv(b)) is not None]
        if len(bars) < 12:
            continue

        recent = bars[-12:]
        closes = [b[3] for b in recent]
        lows = [b[2] for b in recent]
        highs = [b[1] for b in recent]
        vols = [b[4] for b in recent]

        last_price = closes[-1]
        if not (min_price <= last_price <= max_price):
            continue

        avg_vol = sum(vols[:-1]) / max(len(vols) - 1, 1)
        if avg_vol <= 0:
            continue
        vol_ratio = max(vols[-3:]) / avg_vol

        price_range_pct = ((max(highs) - min(lows)) / max(min(lows), 1e-9)) * 100.0
        net_move_pct = ((closes[-1] - closes[0]) / max(closes[0], 1e-9)) * 100.0

        # تراكم A/D مبسّط لقياس الامتصاص داخل الشموع
        ad_series: List[float] = []
        acc = 0.0
        for o, h, l, c, v in recent:
            rng = max(h - l, 1e-9)
            mfm = ((c - l) - (h - c)) / rng
            acc += mfm * v
            ad_series.append(acc)

        ad_slope = (ad_series[-1] - ad_series[0]) / max(abs(ad_series[0]) + avg_vol, 1.0)

        # ذيول سفلية متكررة في آخر 4 شموع
        wick_hits = 0
        for o, h, l, c, _ in recent[-4:]:
            body = abs(c - o)
            lower_wick = min(o, c) - l
            if lower_wick > body * 1.2 and lower_wick > 0:
                wick_hits += 1

        score = 0
        reasons: List[str] = []

        if vol_ratio >= 1.8:
            score += 30
            reasons.append(f"vol x{vol_ratio:.1f}")
        elif vol_ratio >= 1.35:
            score += 18
            reasons.append(f"vol x{vol_ratio:.1f}")

        if price_range_pct <= 14.0 and abs(net_move_pct) <= 9.0:
            score += 25
            reasons.append("tight range")

        if ad_series[-1] > ad_series[len(ad_series) // 2] and closes[-1] <= max(closes[:-1]) * 1.02:
            score += 25
            reasons.append("A/D absorption")

        if wick_hits >= 2:
            score += 20
            reasons.append(f"lower wicks ({wick_hits})")

        if score < min_score:
            continue

        support = min(lows[-6:])
        risk = max(last_price - support, last_price * 0.03)
        stop_loss = round(max(min_price * 0.5, last_price - risk), 4)
        target_1 = round(last_price + risk * 1.8, 4)
        target_2 = round(last_price + risk * 3.2, 4)

        signals.append(
            AccumulationSignal(
                symbol=symbol,
                price=round(last_price, 4),
                score=score,
                vol_ratio=round(vol_ratio, 2),
                ad_slope=round(ad_slope, 3),
                support=round(support, 4),
                stop_loss=stop_loss,
                target_1=target_1,
                target_2=target_2,
                reason=", ".join(reasons),
            )
        )

    signals.sort(key=lambda s: (s.score, s.vol_ratio), reverse=True)
    return signals[:limit]


def format_accumulation_alert(sig: AccumulationSignal) -> str:
    return (
        f"🕵️ HIDDEN ACCUMULATION | {sig.symbol}\n"
        f"Price: ${sig.price} | Score: {sig.score}/100 | Vol: x{sig.vol_ratio}\n"
        f"Support: ${sig.support} | SL: ${sig.stop_loss}\n"
        f"TP1: ${sig.target_1} | TP2: ${sig.target_2}\n"
        f"Signals: {sig.reason}"
    )
