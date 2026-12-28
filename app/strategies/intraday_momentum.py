"""5 Intraday momentum and band-screener strategies."""
from __future__ import annotations

from decimal import Decimal
from typing import Optional

from .base import BaseStrategy, Category, MarketContext, Side, Signal


class GapAndGoStrategy(BaseStrategy):
    strategy_id = "GAP_AND_GO_V1"
    display_name = "Gap and Go"
    category = Category.INTRADAY
    default_rr = Decimal("2.5")

    def evaluate(self, ctx: MarketContext) -> Optional[Signal]:
        if ctx.pct_from_prev_close >= Decimal("3.0") and ctx.close > ctx.open and ctx.close > ctx.vwap:
            stop = ctx.open - ctx.atr_14 * Decimal("0.5")
            return self._build_signal(ctx, Side.BUY, stop, Decimal("0.75"), "Bullish gap >=3% holding above open/VWAP")
        return None


class GapFadeShortStrategy(BaseStrategy):
    strategy_id = "GAP_FADE_SHORT_V1"
    display_name = "Gap Fade Short"
    category = Category.INTRADAY
    default_rr = Decimal("2.0")

    def evaluate(self, ctx: MarketContext) -> Optional[Signal]:
        if ctx.pct_from_prev_close >= Decimal("3.0") and ctx.close < ctx.open and ctx.close < ctx.vwap:
            stop = ctx.high + ctx.atr_14 * Decimal("0.3")
            return self._build_signal(ctx, Side.SELL, stop, Decimal("0.72"), "Extended gap fading below open/VWAP")
        return None


class BullBandScreenerStrategy(BaseStrategy):
    strategy_id = "BAND_BULL_3TO6_V1"
    display_name = "Bullish +3% to +6% Band Momentum"
    category = Category.INTRADAY
    default_rr = Decimal("2.5")

    def evaluate(self, ctx: MarketContext) -> Optional[Signal]:
        if Decimal("3.0") <= ctx.pct_from_prev_close <= Decimal("6.0") and ctx.close > ctx.vwap:
            stop = ctx.vwap - ctx.atr_14 * Decimal("0.6")
            return self._build_signal(ctx, Side.BUY, stop, Decimal("0.77"), "Active +3% to +6% bullish band")
        return None


class BearBandScreenerStrategy(BaseStrategy):
    strategy_id = "BAND_BEAR_3TO6_V1"
    display_name = "Bearish -3% to -6% Band Momentum"
    category = Category.INTRADAY
    default_rr = Decimal("2.5")

    def evaluate(self, ctx: MarketContext) -> Optional[Signal]:
        if Decimal("-6.0") <= ctx.pct_from_prev_close <= Decimal("-3.0") and ctx.close < ctx.vwap:
            stop = ctx.vwap + ctx.atr_14 * Decimal("0.6")
            return self._build_signal(ctx, Side.SELL, stop, Decimal("0.77"), "Active -3% to -6% bearish band")
        return None


class VwapBreakdownShortStrategy(BaseStrategy):
    strategy_id = "VWAP_BREAKDOWN_SHORT_V1"
    display_name = "VWAP Breakdown Short"
    category = Category.INTRADAY
    default_rr = Decimal("2.0")

    def evaluate(self, ctx: MarketContext) -> Optional[Signal]:
        if ctx.open > ctx.vwap and ctx.close < ctx.vwap and ctx.volume >= ctx.avg_volume_20 * Decimal("1.2"):
            stop = ctx.vwap + ctx.atr_14 * Decimal("0.5")
            return self._build_signal(ctx, Side.SELL, stop, Decimal("0.74"), "High-volume breakdown below VWAP")
        return None
