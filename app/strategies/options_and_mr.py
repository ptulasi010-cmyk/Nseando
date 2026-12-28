"""4 Mean-reversion and options-proxy volatility strategies."""
from __future__ import annotations

from decimal import Decimal
from typing import Optional

from .base import BaseStrategy, Category, MarketContext, Side, Signal


class BollingerMeanRevStrategy(BaseStrategy):
    strategy_id = "BB_MEAN_REV_V1"
    display_name = "Bollinger Lower-Band Mean Reversion"
    category = Category.SWING
    default_rr = Decimal("2.0")

    def evaluate(self, ctx: MarketContext) -> Optional[Signal]:
        if ctx.close < ctx.bb_lower and ctx.rsi_14 <= Decimal("32"):
            stop = ctx.close - ctx.atr_14 * Decimal("1.2")
            return self._build_signal(ctx, Side.BUY, stop, Decimal("0.73"), "Close below lower BB with oversold RSI")
        return None


class RsiOverboughtShortStrategy(BaseStrategy):
    strategy_id = "RSI_OB_SHORT_V1"
    display_name = "RSI Overbought Exhaustion Short"
    category = Category.INTRADAY
    default_rr = Decimal("2.0")

    def evaluate(self, ctx: MarketContext) -> Optional[Signal]:
        if ctx.rsi_14 >= Decimal("75") and ctx.close > ctx.bb_upper and ctx.close < ctx.open:
            stop = ctx.high + ctx.atr_14 * Decimal("0.5")
            return self._build_signal(ctx, Side.SELL, stop, Decimal("0.71"), "Overbought RSI >=75 rejection candle")
        return None


class HighIvIronCondorProxyStrategy(BaseStrategy):
    strategy_id = "OPT_HIGH_IV_CONDOR_V1"
    display_name = "High-IV Iron Condor Proxy"
    category = Category.OPTIONS
    default_rr = Decimal("1.5")

    def evaluate(self, ctx: MarketContext) -> Optional[Signal]:
        if ctx.iv_rank >= Decimal("65") and ctx.adx_14 <= Decimal("20"):
            stop = ctx.close + ctx.atr_14 * Decimal("1.5")
            return self._build_signal(ctx, Side.SELL, stop, Decimal("0.78"), "High IV rank with range-bound ADX <=20")
        return None


class LowIvStraddleBreakoutProxyStrategy(BaseStrategy):
    strategy_id = "OPT_LOW_IV_BREAKOUT_V1"
    display_name = "Low-IV Volatility Expansion Proxy"
    category = Category.OPTIONS
    default_rr = Decimal("3.0")

    def evaluate(self, ctx: MarketContext) -> Optional[Signal]:
        if ctx.iv_rank <= Decimal("25") and ctx.close > ctx.orb_high:
            stop = ctx.orb_low
            return self._build_signal(ctx, Side.BUY, stop, Decimal("0.76"), "Low IV compression breaking out above ORB high")
        return None
