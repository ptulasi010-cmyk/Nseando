from __future__ import annotations

import unittest
from datetime import datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from band_screener import build_market_bar_context
from lifecycle_and_indicators import compute_plus_minus_di_adx
from strategies.intraday_champions import RaschkeAdxPullbackStrategy
from strategies_registry import STRATEGY_REGISTRY

IST = ZoneInfo("Asia/Kolkata")


def _rising_rows(n: int = 60, start: str = "100.00", step: str = "0.50") -> list[dict]:
    t0 = datetime(2026, 12, 1, 9, 15, tzinfo=IST)
    rows = []
    for i in range(n):
        base = Decimal(start) + Decimal(step) * i
        rows.append({
            "ts": (t0 + timedelta(minutes=5 * i)).isoformat(),
            "open": str(base),
            "high": str(base + Decimal("0.80")),
            "low": str(base - Decimal("0.20")),
            "close": str(base + Decimal("0.40")),
            "volume": "1000",
        })
    return rows


def _falling_rows(n: int = 60) -> list[dict]:
    rows = _rising_rows(n, start="200.00", step="-0.50")
    return rows


def _ctx(**overrides):
    base = dict(low_price=Decimal("99"), ema_20=Decimal("100"), ltp=Decimal("101"),
                adx_14=Decimal("30"), plus_di_14=Decimal("25"), minus_di_14=Decimal("10"))
    base.update(overrides)
    return SimpleNamespace(**base)


class DirectionalMovementTests(unittest.TestCase):
    def test_uptrend_has_plus_di_above_minus_di(self) -> None:
        rows = _rising_rows()
        reading = compute_plus_minus_di_adx(
            [Decimal(str(r["high"])) for r in rows],
            [Decimal(str(r["low"])) for r in rows],
            [Decimal(str(r["close"])) for r in rows],
            period=14,
        )
        self.assertGreater(reading.plus_di, reading.minus_di)
        self.assertGreater(reading.adx, Decimal("0"))

    def test_downtrend_has_minus_di_above_plus_di(self) -> None:
        rows = _falling_rows()
        reading = compute_plus_minus_di_adx(
            [Decimal(str(r["high"])) for r in rows],
            [Decimal(str(r["low"])) for r in rows],
            [Decimal(str(r["close"])) for r in rows],
            period=14,
        )
        self.assertGreater(reading.minus_di, reading.plus_di)


class ScreenerAdxTests(unittest.TestCase):
    def test_screener_no_longer_uses_placeholder_adx(self) -> None:
        ctx_up = build_market_bar_context("INFY", _rising_rows())
        ctx_down = build_market_bar_context("INFY", _falling_rows())
        self.assertNotIn(ctx_up.adx_14, (Decimal("28.50"), Decimal("18.00")))
        self.assertGreater(ctx_up.plus_di_14, ctx_up.minus_di_14)
        self.assertGreater(ctx_down.minus_di_14, ctx_down.plus_di_14)


def _full_ctx(**overrides):
    """A complete bar for the library strategy: it needs the derived inputs too."""
    from strategies_registry import MarketBarContext

    base = dict(
        symbol="INFY", sector="IT", timestamp=datetime(2026, 12, 1, 10, 0, tzinfo=IST),
        ltp=Decimal("101.00"), open_price=Decimal("100.00"), high_price=Decimal("102.00"),
        low_price=Decimal("99.50"), prev_close=Decimal("100.00"), ema_20=Decimal("100.50"),
        ema_50=Decimal("99.00"), sma_25=Decimal("100.00"), vwap=Decimal("100.60"),
        orb_15m_high=Decimal("101.50"), orb_15m_low=Decimal("99.00"), adx_14=Decimal("32"),
        rsi_14=Decimal("58"), atr_14=Decimal("1.20"), rvol=Decimal("1.80"),
        alpha_score=Decimal("75"), breadth_adv_dec_ratio=Decimal("1.50"),
        ema_9=Decimal("100.90"), sma_50=Decimal("99.00"), bb_upper=Decimal("103.00"),
        bb_lower=Decimal("98.00"), avg_volume_20=Decimal("1000000"), iv_rank=Decimal("50"),
    )
    base.update(overrides)
    return MarketBarContext(**base)


class RaschkeDirectionTests(unittest.TestCase):
    """The library's Raschke rule: strong ADX with a pullback into the 20-EMA.

    The previous implementation also gated on +DI/-DI. The v7.1.6 strategy does not read
    the DI pair, so these tests pin the rule that actually runs.
    """

    def _evaluate(self, ctx):
        return STRATEGY_REGISTRY["RASCHKE_ADX_PULLBACK"].evaluator(ctx)

    def test_pullback_into_ema20_in_a_strong_trend_triggers_long(self) -> None:
        ok, side, _ = self._evaluate(_full_ctx())
        self.assertTrue(ok)
        self.assertEqual(side, "BUY")

    def test_weak_trend_is_refused(self) -> None:
        ok, _, _ = self._evaluate(_full_ctx(adx_14=Decimal("18")))
        self.assertFalse(ok)

    def test_price_above_the_ema20_band_is_not_a_pullback(self) -> None:
        ok, _, _ = self._evaluate(_full_ctx(low_price=Decimal("101.00")))
        self.assertFalse(ok)


if __name__ == "__main__":
    unittest.main()
