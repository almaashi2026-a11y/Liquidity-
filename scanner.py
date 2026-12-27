from dataclasses import dataclass
import os
from typing import Optional


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def _env_int(name: str, default: int) -> int:
    try:
        return int(float(os.getenv(name, str(default))))
    except (TypeError, ValueError):
        return default


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


@dataclass
class ScannerConfig:
    min_price: float = 0.15
    max_price: float = 5.00
    min_day_volume: float = 500_000
    min_change_pct: float = 8.0
    min_liquidity_usd: float = 150_000
    min_rvol: float = 2.0
    min_buy_ratio: float = 0.62
    require_above_vwap: bool = True
    alert_cooldown_sec: int = 900

    @classmethod
    def from_env(cls) -> "ScannerConfig":
        return cls(
            min_price=_env_float("PENNY_MIN_PRICE", cls.min_price),
            max_price=_env_float("PENNY_MAX_PRICE", cls.max_price),
            min_day_volume=_env_float("PENNY_MIN_DAY_VOL", cls.min_day_volume),
            min_change_pct=_env_float("PENNY_MIN_CHG_PCT", cls.min_change_pct),
            min_liquidity_usd=_env_float("MIN_LIQ_IN_USD", cls.min_liquidity_usd),
            min_rvol=_env_float("MIN_RVOL", cls.min_rvol),
            min_buy_ratio=_env_float("MIN_BUY_RATIO", cls.min_buy_ratio),
            require_above_vwap=_env_bool("REQUIRE_ABOVE_VWAP", cls.require_above_vwap),
            alert_cooldown_sec=_env_int("ALERT_COOLDOWN_SEC", cls.alert_cooldown_sec),
        )


@dataclass
class Bar5m:
    open: float
    high: float
    low: float
    close: float
    volume: float
    timestamp: str = ""
    session_date: Optional[str] = None
