"""5 Swing / positional trend strategies."""
from __future__ import annotations

from decimal import Decimal
from typing import Optional

from .base import BaseStrategy, Category, MarketContext, Side, Signal


class EmaCrossSwingStrategy(BaseStrategy):
    strategy_id = "EMA_9_20_CROSS_SWING_V1"
    display_name = "EMA 9/20 Crossover Swing"
    category = Category.SWING
    default_rr = Decimal("3.0")

    def evaluate(self, ctx: MarketContext) -> Optional[Signal]:
        if ctx.ema_9 > ctx.ema_20 and ctx.close > ctx.sma_50 and ctx.rsi_14 > Decimal("52"):
            stop = ctx.ema_20 - ctx.atr_14
            return self._build_signal(ctx, Side.BUY, stop, Decimal("0.74"), "EMA9 > EMA20 above SMA50")
        return None


class GoldenSlopeTrendStrategy(BaseStrategy):
    strategy_id = "SMA50_TREND_CONT_V1"
    display_name = "SMA 50 Trend Continuation"
    category = Category.SWING
    default_rr = Decimal("3.0")

    def evaluate(self, ctx: MarketContext) -> Optional[Signal]:
        if ctx.close > ctx.sma_50 and ctx.sma_25 > ctx.sma_50 and ctx.adx_14 >= Decimal("22"):
            stop = ctx.sma_50 - ctx.atr_14 * Decimal("0.5")
            return self._build_signal(ctx, Side.BUY, stop, Decimal("0.76"), "Uptrend continuation above SMA50")
        return None


class BollingerBreakoutSwingStrategy(BaseStrategy):
    strategy_id = "BB_BREAKOUT_SWING_V1"
    display_name = "Bollinger Band Breakout Swing"
    category = Category.SWING
    default_rr = Decimal("2.5")

    def evaluate(self, ctx: MarketContext) -> Optional[Signal]:
        if ctx.close > ctx.bb_upper and ctx.volume >= ctx.avg_volume_20 * Decimal("1.3"):
            stop = ctx.ema_20
            return self._build_signal(ctx, Side.BUY, stop, Decimal("0.73"), "Close above upper Bollinger band on volume")
        return None


class PullbackToSma50Strategy(BaseStrategy):
    strategy_id = "SMA50_PULLBACK_V1"
    display_name = "SMA 50 Support Pullback"
    category = Category.SWING
    default_rr = Decimal("2.5")

    def evaluate(self, ctx: MarketContext) -> Optional[Signal]:
        if ctx.low <= ctx.sma_50 <= ctx.close and ctx.rsi_14 >= Decimal("40"):
            stop = ctx.sma_50 - ctx.atr_14
            return self._build_signal(ctx, Side.BUY, stop, Decimal("0.75"), "Hold and bounce off SMA50 support")
        return None


class BreakdownSwingShortStrategy(BaseStrategy):
    strategy_id = "SWING_BREAKDOWN_SHORT_V1"
    display_name = "Swing Breakdown Short"
    category = Category.SWING
    default_rr = Decimal("2.5")

    def evaluate(self, ctx: MarketContext) -> Optional[Signal]:
        if ctx.close < ctx.sma_50 and ctx.ema_9 < ctx.ema_20 and ctx.adx_14 >= Decimal("25"):
            stop = ctx.ema_20 + ctx.atr_14
            return self._build_signal(ctx, Side.SELL, stop, Decimal("0.74"), "Bearish breakdown below SMA50")
        return None
