from dataclasses import dataclass
import json
import os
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

    # التهيئة المبكرة: تباعد الدلتا + كنس السيولة + الامتصاص
    pre_lookback_bars: int = 8
    min_pre_rvol: float = 1.2
    min_delta_divergence_gain: float = 0.25
    sweep_buffer_pct: float = 0.003        # كسر لحظي للقاع/المستوى بحد أدنى 0.3%
    min_lower_wick_ratio: float = 0.35
    pre_alert_cooldown_sec: int = 600

    # إدارة المخاطر والأهداف (R-Multiple + هيكلة)
    vwap_stop_buffer_pct: float = 0.008    # 0.8% أسفل VWAP كمرجع أمان
    max_stop_pct: float = 0.08             # سقف 8% لوقف البيني ستوك
    min_stop_pct: float = 0.015            # حد أدنى 1.5% لتفادي الضجيج
    tp1_r: float = 1.5
    tp2_r: float = 2.5
    tp3_r: float = 4.0

    # إرسال قائمة الأسهم تحت المراقبة (WATCHLIST)
    send_watchlist_digest: bool = True
    watchlist_digest_cooldown_sec: int = 900   # كل 15 دقيقة كحد أقصى
    max_watchlist_items: int = 12
    min_watchlist_rvol: float = 1.0
    watchlist_near_vwap_pct: float = 0.03      # ضمن 3% من VWAP أو فوقه

    # السماح بالرصد وإرسال التنبيهات في أي وقت (حتى لو السوق مغلق)
    allow_closed_market: bool = True
    closed_market_label: str = "🕒 سوق مغلق / آخر بيانات"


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


def lower_wick_ratio(bar: Bar5m) -> float:
    rng = bar.high - bar.low
    if rng <= 0:
        return 0.0
    body_bot = min(bar.open, bar.close)
    return (body_bot - bar.low) / rng


def body_strength_ratio(bar: Bar5m) -> float:
    rng = bar.high - bar.low
    if rng <= 0:
        return 0.0
    return abs(bar.close - bar.open) / rng


def detect_delta_divergence(bars: List[Bar5m], cfg: ScannerConfig) -> Optional[Dict]:
    n = cfg.pre_lookback_bars
    if len(bars) < n + 2:
        return None

    window = bars[-(n + 1):-1]
    last = bars[-1]
    deltas = [estimate_delta_ratio(b) for b in window]
    last_delta = estimate_delta_ratio(last)

    min_low_idx = min(range(len(window)), key=lambda i: window[i].low)
    ref_bar = window[min_low_idx]
    ref_delta = deltas[min_low_idx]

    price_lower_or_equal = last.low <= ref_bar.low * 1.005
    delta_gain = last_delta - ref_delta
    improving_from_negative = ref_delta <= -0.15 and delta_gain >= cfg.min_delta_divergence_gain
    closing_recovery = last.close >= last.open or lower_wick_ratio(last) >= cfg.min_lower_wick_ratio

    if price_lower_or_equal and improving_from_negative and closing_recovery:
        return {
            "ref_low": round(ref_bar.low, 4),
            "ref_delta": round(ref_delta, 2),
            "delta_gain": round(delta_gain, 2),
        }
    return None


def detect_liquidity_sweep(
    bars: List[Bar5m],
    cfg: ScannerConfig,
    conversion_level: Optional[float] = None,
) -> Optional[Dict]:
    n = cfg.pre_lookback_bars
    if len(bars) < n + 2:
        return None

    prev_low = min(b.low for b in bars[-(n + 1):-1])
    last = bars[-1]
    target_low = min(prev_low, conversion_level) if (conversion_level and conversion_level > 0) else prev_low

    swept = last.low <= target_low * (1.0 - cfg.sweep_buffer_pct)
    reclaimed = last.close > target_low and last.close >= last.open
    wick_ok = lower_wick_ratio(last) >= cfg.min_lower_wick_ratio

    if swept and reclaimed and wick_ok:
        return {
            "sweep_low": round(last.low, 4),
            "reclaimed_level": round(target_low, 4),
            "lower_wick": round(lower_wick_ratio(last), 2),
        }
    return None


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


def compute_risk_plan(
    entry_price: float,
    bars_5m: List[Bar5m],
    vwap: float,
    breakout_level: float,
    cfg: ScannerConfig,
    conversion_level: Optional[float] = None,
    sweep_low: Optional[float] = None,
) -> Dict:
    prev_low = min(b.low for b in bars_5m[-3:]) if len(bars_5m) >= 3 else bars_5m[-1].low
    candidates = [prev_low]
    if sweep_low and sweep_low > 0:
        candidates.append(sweep_low * 0.997)
    if conversion_level and conversion_level > 0 and conversion_level < entry_price:
        candidates.append(conversion_level * 0.995)
    if vwap > 0 and vwap < entry_price:
        candidates.append(vwap * (1.0 - cfg.vwap_stop_buffer_pct))

    raw_stop = max(min(candidates), entry_price * (1.0 - cfg.max_stop_pct))
    max_allowed_stop = entry_price * (1.0 - cfg.min_stop_pct)
    stop_loss = min(raw_stop, max_allowed_stop)
    if stop_loss >= entry_price:
        stop_loss = entry_price * (1.0 - cfg.min_stop_pct)

    risk_per_share = max(entry_price - stop_loss, 1e-6)
    risk_pct = (risk_per_share / entry_price) * 100.0

    be_price = entry_price * (1.0 + cfg.breakeven_trigger_pct)
    tp1 = entry_price + risk_per_share * cfg.tp1_r
    tp2 = entry_price + risk_per_share * cfg.tp2_r
    tp3 = entry_price + risk_per_share * cfg.tp3_r

    if breakout_level > entry_price * 1.01 and breakout_level < tp2:
        tp1 = max(tp1, breakout_level * 0.995)

    return {
        "stop_loss": round(stop_loss, 4),
        "risk_pct": round(risk_pct, 2),
        "breakeven": round(be_price, 4),
        "tp1": round(tp1, 4),
        "tp2": round(tp2, 4),
        "tp3": round(tp3, 4),
        "rr_tp1": round((tp1 - entry_price) / risk_per_share, 2),
        "rr_tp2": round((tp2 - entry_price) / risk_per_share, 2),
    }


def _signal_rank(sig: str) -> int:
    return {
        "WATCH": 1,
        "PRE_BREAKOUT": 2,
        "TRIGGER": 3,
        "ENTRY_BUY": 4,
    }.get(sig, 0)


def evaluate_watchlist_item(
    symbol: str,
    bars_5m: List[Bar5m],
    float_shares: Optional[float],
    premarket_high: float,
    cfg: ScannerConfig,
    conversion_level: Optional[float] = None,
) -> Optional[Dict]:
    min_bars = max(cfg.lookback_high_bars + 1, cfg.pre_lookback_bars + 2, 6)
    if len(bars_5m) < min_bars:
        return None

    last = bars_5m[-1]
    if not (cfg.min_price <= last.close <= cfg.max_price):
        return None
    if float_shares is not None and float_shares > cfg.max_float_shares:
        return None

    session_slice = _session_bars(bars_5m)
    vwap = compute_vwap(session_slice)
    rvol = compute_rvol(bars_5m)
    delta_ratio = estimate_delta_ratio(last)
    dollar_vol = last.close * last.volume

    prev_high = max(b.high for b in bars_5m[-(cfg.lookback_high_bars + 1):-1])
    breakout_level = max(prev_high, premarket_high) if premarket_high > 0 else prev_high

    near_vwap = vwap > 0 and last.close >= vwap * (1.0 - cfg.watchlist_near_vwap_pct)
    near_breakout = breakout_level > 0 and last.close >= breakout_level * 0.96
    has_div = detect_delta_divergence(bars_5m, cfg) is not None
    has_sweep = detect_liquidity_sweep(bars_5m, cfg, conversion_level=conversion_level) is not None

    if rvol < cfg.min_watchlist_rvol or dollar_vol < cfg.min_dollar_volume * 0.25:
        return None
    if not (near_vwap or near_breakout or has_div or has_sweep):
        return None

    tags: List[str] = []
    if vwap > 0 and last.close >= vwap:
        tags.append("VWAP+")
    if near_breakout:
        tags.append("NEAR_LVL")
    if has_div:
        tags.append("DIV")
    if has_sweep:
        tags.append("SWEEP")

    score = rvol + max(delta_ratio, 0.0) + (1.5 if has_div and has_sweep else 0.0)

    return {
        "symbol": symbol,
        "price": round(last.close, 4),
        "vwap": round(vwap, 4),
        "level": round(breakout_level, 4),
        "rvol": round(rvol, 2),
        "delta": round(delta_ratio, 2),
        "float_m": round(float_shares / 1_000_000, 2) if float_shares else None,
        "tags": tags,
        "score": round(score, 2),
    }


def build_watchlist_digest(items: List[Dict], cfg: ScannerConfig) -> List[Dict]:
    ranked = sorted(items, key=lambda x: x.get("score", 0.0), reverse=True)
    return ranked[: cfg.max_watchlist_items]


def evaluate_momentum_candidate(
    symbol: str,
    bars_5m: List[Bar5m],
    float_shares: Optional[float],
    premarket_high: float,
    cfg: ScannerConfig,
    last_alerts: Dict[str, Tuple[str, float]],
    conversion_level: Optional[float] = None,
) -> Optional[Dict]:
    min_bars = max(cfg.lookback_high_bars + 1, cfg.pre_lookback_bars + 2, 6)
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

    div_info = detect_delta_divergence(bars_5m, cfg)
    sweep_info = detect_liquidity_sweep(bars_5m, cfg, conversion_level=conversion_level)
    pre_setup = (
        div_info is not None
        and sweep_info is not None
        and rvol >= cfg.min_pre_rvol
        and dollar_vol >= cfg.min_dollar_volume * 0.5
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
    elif pre_setup:
        signal = "PRE_BREAKOUT"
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
        cooldown = cfg.pre_alert_cooldown_sec if prev_sig == "PRE_BREAKOUT" else cfg.alert_cooldown_sec
        if elapsed < cooldown:
            if prev_sig == signal:
                return None
            if _signal_rank(signal) <= _signal_rank(prev_sig):
                return None

    sweep_low = sweep_info["sweep_low"] if sweep_info else None
    risk_plan = compute_risk_plan(
        entry_price=last.close,
        bars_5m=bars_5m,
        vwap=vwap,
        breakout_level=breakout_level,
        cfg=cfg,
        conversion_level=conversion_level,
        sweep_low=sweep_low,
    )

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
        "pre_setup": {
            "divergence": div_info,
            "sweep": sweep_info,
        } if pre_setup else None,
        "risk": risk_plan,
        "_ts": now,
    }


def _post_telegram(bot_token: str, chat_id: str, text: str) -> bool:
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    data = urllib.parse.urlencode({
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": "true",
    }).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST")

    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read().decode("utf-8", errors="ignore")
            parsed = json.loads(raw) if raw else {}
            return (200 <= resp.status < 300) and parsed.get("ok", True)
    except Exception:
        return False


def send_telegram_alert(
    bot_token: str,
    chat_id: str,
    payload: Dict,
    last_alerts: Optional[Dict[str, Tuple[str, float]]] = None,
    market_open: bool = True,
    cfg: Optional[ScannerConfig] = None,
) -> bool:
    sig = payload["signal"]
    if sig == "ENTRY_BUY":
        tag = "⚡ ENTRY_BUY (فوق VWAP)"
    elif sig == "TRIGGER":
        tag = "🚀 TRIGGER (انفجار)"
    elif sig == "PRE_BREAKOUT":
        tag = "🧲 PRE_BREAKOUT (امتصاص + كنس)"
    else:
        tag = "👀 WATCH"

    if not market_open:
        label = cfg.closed_market_label if cfg else "🕒 سوق مغلق / آخر بيانات"
        tag = f"{tag} | {label}"

    float_txt = f"{payload['float_m']}M" if payload["float_m"] is not None else "N/A"
    extra_lines = ""

    if payload.get("entry"):
        e = payload["entry"]
        extra_lines += (
            f"\nMode: <b>{e['mode']}</b> | Impulse: <b>+{e['impulse_pct']}%</b>"
            f" | Volx: <b>{e['vol_surge']}x</b> | Body: <b>{e['body_ratio']}</b>"
        )

    if payload.get("pre_setup"):
        ps = payload["pre_setup"]
        div = ps.get("divergence") or {}
        swp = ps.get("sweep") or {}
        extra_lines += (
            f"\nDivGain: <b>+{div.get('delta_gain', 0)}</b> (RefLow: <code>{div.get('ref_low')}</code>)"
            f" | SweepLow: <code>{swp.get('sweep_low')}</code> -> <code>{swp.get('reclaimed_level')}</code>"
        )

    rp = payload.get("risk") or {}
    if rp:
        extra_lines += (
            f"\nSL: <code>{rp['stop_loss']}</code> (-{rp['risk_pct']}%) | BE: <code>{rp['breakeven']}</code>"
            f"\nTP1: <code>{rp['tp1']}</code> ({rp['rr_tp1']}R) | TP2: <code>{rp['tp2']}</code> ({rp['rr_tp2']}R) | TP3: <code>{rp['tp3']}</code>"
        )

    msg = (
        f"{tag} | <b>{payload['symbol']}</b>\n"
        f"Price: <code>{payload['price']}</code> | VWAP: <code>{payload['vwap']}</code>\n"
        f"Level: <code>{payload['breakout_level']}</code> | RVOL: <b>{payload['rvol']}x</b>\n"
        f"DeltaEst: <b>{payload['delta_ratio']}</b> | Wick: <b>{payload['wick_ratio']}</b>\n"
        f"Float: <b>{float_txt}</b>{extra_lines}"
    )

    ok = _post_telegram(bot_token, chat_id, msg)
    if ok and last_alerts is not None:
        last_alerts[payload["symbol"]] = (sig, payload.get("_ts", time.time()))
    return ok


def send_watchlist_digest(
    bot_token: str,
    chat_id: str,
    items: List[Dict],
    cfg: ScannerConfig,
    state: Dict[str, float],
    market_open: bool = True,
) -> bool:
    if not cfg.send_watchlist_digest or not items:
        return False

    now = time.time()
    last_sent = state.get("last_watchlist_digest_ts", 0.0)
    if now - last_sent < cfg.watchlist_digest_cooldown_sec:
        return False

    header_suffix = "" if market_open else f" | {cfg.closed_market_label}"
    lines = [f"📋 <b>WATCHLIST (تحت المراقبة - {len(items)}){header_suffix}</b>"]
    for it in items:
        tags_txt = ",".join(it.get("tags") or [])
        flt_txt = f"{it['float_m']}M" if it.get("float_m") is not None else "N/A"
        lines.append(
            f"• <b>{it['symbol']}</b> <code>{it['price']}</code> | RVOL <b>{it['rvol']}x</b>"
            f" | Δ <b>{it['delta']}</b> | F:{flt_txt}"
            + (f" [{tags_txt}]" if tags_txt else "")
        )

    ok = _post_telegram(bot_token, chat_id, "\n".join(lines))
    if ok:
        state["last_watchlist_digest_ts"] = now
    return ok


def save_alerts_state(path: str, last_alerts: Dict[str, Tuple[str, float]], state: Dict[str, float]) -> None:
    tmp_path = f"{path}.tmp"
    payload = {
        "last_alerts": {k: [v[0], v[1]] for k, v in last_alerts.items()},
        "state": state,
    }
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(payload, f)
    os.replace(tmp_path, path)


def load_alerts_state(path: str) -> Tuple[Dict[str, Tuple[str, float]], Dict[str, float]]:
    if not os.path.exists(path):
        return {}, {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        raw_alerts = data.get("last_alerts", {})
        alerts = {k: (v[0], float(v[1])) for k, v in raw_alerts.items() if isinstance(v, list) and len(v) == 2}
        state = {k: float(v) for k, v in data.get("state", {}).items()}
        return alerts, state
    except Exception:
        return {}, {}


def _extract_symbol_data(item):
    """يدعم تمرير كائن أو dict من app.py بمرونة."""
    if isinstance(item, dict):
        symbol = item.get("symbol") or item.get("ticker", "")
        bars = item.get("bars") or item.get("bars_5m") or []
        float_shares = item.get("float_shares")
        premarket_high = float(item.get("premarket_high") or 0.0)
        conversion_level = item.get("conversion_level")
        return symbol, bars, float_shares, premarket_high, conversion_level

    symbol = getattr(item, "symbol", "") or getattr(item, "ticker", "")
    bars = getattr(item, "bars", None) or getattr(item, "bars_5m", None) or []
    float_shares = getattr(item, "float_shares", None)
    premarket_high = float(getattr(item, "premarket_high", 0.0) or 0.0)
    conversion_level = getattr(item, "conversion_level", None)
    return symbol, bars, float_shares, premarket_high, conversion_level


def scan_once(
    universe=None,
    cfg: Optional[ScannerConfig] = None,
    bot_token: Optional[str] = None,
    chat_id: Optional[str] = None,
    state_path: str = "/tmp/scanner_state.json",
    last_alerts: Optional[Dict[str, Tuple[str, float]]] = None,
    meta_state: Optional[Dict[str, float]] = None,
    market_open: bool = True,
) -> List[Dict]:
    cfg = cfg or ScannerConfig()
    if not market_open and not cfg.allow_closed_market:
        return []

    bot_token = bot_token or os.getenv("TELEGRAM_BOT_TOKEN", "")
    chat_id = chat_id or os.getenv("TELEGRAM_CHAT_ID", "")

    if last_alerts is None or meta_state is None:
        loaded_alerts, loaded_state = load_alerts_state(state_path)
        if last_alerts is None:
            last_alerts = loaded_alerts
        if meta_state is None:
            meta_state = loaded_state

    alerts_sent: List[Dict] = []
    watchlist_raw: List[Dict] = []

    for entry in (universe or []):
        symbol, bars, float_shares, pm_high, conv_lvl = _extract_symbol_data(entry)
        if not symbol or not bars:
            continue

        alert = evaluate_momentum_candidate(
            symbol=symbol,
            bars_5m=bars,
            float_shares=float_shares,
            premarket_high=pm_high,
            cfg=cfg,
            last_alerts=last_alerts,
            conversion_level=conv_lvl,
        )
        if alert:
            if bot_token and chat_id:
                send_telegram_alert(
                    bot_token,
                    chat_id,
                    alert,
                    last_alerts,
                    market_open=market_open,
                    cfg=cfg,
                )
            alerts_sent.append(alert)

        w_item = evaluate_watchlist_item(
            symbol=symbol,
            bars_5m=bars,
            float_shares=float_shares,
            premarket_high=pm_high,
            cfg=cfg,
            conversion_level=conv_lvl,
        )
        if w_item:
            watchlist_raw.append(w_item)

    if bot_token and chat_id and watchlist_raw:
        digest = build_watchlist_digest(watchlist_raw, cfg)
        send_watchlist_digest(bot_token, chat_id, digest, cfg, meta_state, market_open=market_open)

    try:
        save_alerts_state(state_path, last_alerts, meta_state)
    except Exception:
        pass

    return alerts_sent


def run_loop(
    fetch_universe_fn=None,
    interval_sec: int = 60,
    cfg: Optional[ScannerConfig] = None,
    bot_token: Optional[str] = None,
    chat_id: Optional[str] = None,
    state_path: str = "/tmp/scanner_state.json",
    market_open: bool = True,
) -> None:
    cfg = cfg or ScannerConfig()
    last_alerts, meta_state = load_alerts_state(state_path)

    while True:
        try:
            universe = fetch_universe_fn() if callable(fetch_universe_fn) else []
            scan_once(
                universe=universe,
                cfg=cfg,
                bot_token=bot_token,
                chat_id=chat_id,
                state_path=state_path,
                last_alerts=last_alerts,
                meta_state=meta_state,
                market_open=market_open,
            )
        except Exception as exc:
            print(f"[scanner.run_loop] error: {exc}")
        time.sleep(max(interval_sec, 5))
