"""
Additional strategies beyond the core 19 registry plus configurable thresholds:
- VWAP_STDDEV_FADE
- BEARISH_BREAKDOWN_SHORT
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True, slots=True)
class StrategyThresholds:
    kullamagi_rvol: Decimal = Decimal("1.8")
    raschke_adx: Decimal = Decimal("25.0")
    kotegawa_dev_pct: Decimal = Decimal("6.0")
    kotegawa_rsi_max: Decimal = Decimal("32.0")
    aziz_rsi_min: Decimal = Decimal("52.0")
    schwartz_breadth_min: Decimal = Decimal("1.6")
    alpha_score_min: Decimal = Decimal("85.0")
    block_rvol_min: Decimal = Decimal("1.6")
    vwap_fade_atr_mult: Decimal = Decimal("1.5")
    breakdown_rvol_min: Decimal = Decimal("1.5")


class VwapStdDevFadeStrategy:
    strategy_id = "VWAP_STDDEV_FADE"
    name = "VWAP + ATR Stretch Fade"
    default_bucket = "INTRADAY"

    def __init__(self, atr_mult: Decimal = Decimal("1.5")) -> None:
        self.atr_mult = atr_mult

    def evaluate(self, c) -> tuple[bool, str, str]:
        upper_band = c.vwap + (c.atr_14 * self.atr_mult)
        ok = (
            c.high_price >= upper_band
            and c.ltp < c.open_price
            and c.rsi_14 >= Decimal("68.0")
        )
        return ok, "SELL", f"Overextended above VWAP + {self.atr_mult} ATR fade"


class BearishBreakdownShortStrategy:
    strategy_id = "BEARISH_BREAKDOWN_SHORT"
    name = "Intraday Breakdown Short Below VWAP"
    default_bucket = "INTRADAY"

    def __init__(self, min_rvol: Decimal = Decimal("1.5")) -> None:
        self.min_rvol = min_rvol

    def evaluate(self, c) -> tuple[bool, str, str]:
        ok = (
            c.ltp < c.orb_15m_low
            and c.ltp < c.vwap
            and c.ltp < c.open_price
            and c.rvol >= self.min_rvol
        )
        return ok, "SELL", f"Breakdown below 15m ORB low & VWAP on >= {self.min_rvol}x RVOL"


EXTRA_STRATEGIES: dict[str, object] = {
    "VWAP_STDDEV_FADE": VwapStdDevFadeStrategy(),
    "BEARISH_BREAKDOWN_SHORT": BearishBreakdownShortStrategy(),
}


def scan_extended_strategies(ctx, extra: dict[str, object] | None = None) -> list[dict[str, str]]:
    pool = extra if extra is not None else EXTRA_STRATEGIES
    out: list[dict[str, str]] = []
    for strat in pool.values():
        ok, side, reason = strat.evaluate(ctx)
        if ok:
            out.append(
                {
                    "strategy_id": strat.strategy_id,
                    "name": strat.name,
                    "bucket": strat.default_bucket,
                    "side": side,
                    "reason": reason,
                }
            )
    return out
