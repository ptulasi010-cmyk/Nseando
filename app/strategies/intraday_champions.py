"""5 Trader-Champion strategies (strict Decimal math)."""
from __future__ import annotations

from decimal import Decimal
from typing import Optional

from .base import BaseStrategy, Category, MarketContext, Side, Signal


class KullamaggiOrbStrategy(BaseStrategy):
    strategy_id = "KULLAMAGGI_ORB_V1"
    display_name = "Kullamaggi Opening Range Breakout"
    category = Category.INTRADAY
    default_rr = Decimal("3.0")

    def evaluate(self, ctx: MarketContext) -> Optional[Signal]:
        if ctx.close > ctx.orb_high and ctx.volume >= ctx.avg_volume_20 * Decimal("1.5"):
            return self._build_signal(
                ctx, Side.BUY, ctx.orb_low, Decimal("0.82"),
                "ORB breakout on >=1.5x avg volume",
            )
        return None


class RaschkeAdxPullbackStrategy(BaseStrategy):
    strategy_id = "RASCHKE_ADX_PB_V1"
    display_name = "Raschke Holy Grail ADX Pullback"
    category = Category.INTRADAY
    default_rr = Decimal("2.5")

    def evaluate(self, ctx: MarketContext) -> Optional[Signal]:
        if ctx.adx_14 >= Decimal("30") and ctx.low <= ctx.ema_20 <= ctx.close:
            stop = ctx.ema_20 - ctx.atr_14 * Decimal("0.75")
            return self._build_signal(
                ctx, Side.BUY, stop, Decimal("0.79"),
                "Strong ADX trend pullback to EMA20",
            )
        return None


class KotegawaMeanRevStrategy(BaseStrategy):
    strategy_id = "KOTEGAWA_25MA_MR_V4"
    display_name = "Kotegawa 25-MA Mean Reversion"
    category = Category.SWING
    default_rr = Decimal("2.0")

    def evaluate(self, ctx: MarketContext) -> Optional[Signal]:
        if ctx.sma_25 == Decimal("0"):
            return None
        deviation = ((ctx.close - ctx.sma_25) / ctx.sma_25) * Decimal("100")
        if deviation <= Decimal("-6.0") and ctx.rsi_14 <= Decimal("30"):
            stop = ctx.close - ctx.atr_14 * Decimal("1.2")
            return self._build_signal(
                ctx, Side.BUY, stop, Decimal("0.80"),
                "Oversold deviation below 25-MA with RSI <= 30",
            )
        return None


class AzizVwapSetupStrategy(BaseStrategy):
    strategy_id = "AZIZ_VWAP_SETUP_V1"
    display_name = "Aziz VWAP Reclaim & Hold"
    category = Category.INTRADAY
    default_rr = Decimal("2.0")

    def evaluate(self, ctx: MarketContext) -> Optional[Signal]:
        if ctx.open < ctx.vwap and ctx.close > ctx.vwap and ctx.volume > ctx.avg_volume_20:
            stop = ctx.vwap - ctx.atr_14 * Decimal("0.5")
            return self._build_signal(
                ctx, Side.BUY, stop, Decimal("0.76"),
                "VWAP reclaim with above-average volume",
            )
        return None


class SchwartzBreadthMomentumStrategy(BaseStrategy):
    strategy_id = "SCHWARTZ_BREADTH_MOM_V1"
    display_name = "Schwartz Breadth Momentum"
    category = Category.INTRADAY
    default_rr = Decimal("2.5")

    def evaluate(self, ctx: MarketContext) -> Optional[Signal]:
        if ctx.breadth_adv_dec >= Decimal("1.5") and ctx.close > ctx.ema_9 > ctx.ema_20:
            stop = ctx.ema_20 - ctx.atr_14 * Decimal("0.5")
            return self._build_signal(
                ctx, Side.BUY, stop, Decimal("0.78"),
                "Strong market breadth with EMA9 > EMA20 alignment",
            )
        return None
