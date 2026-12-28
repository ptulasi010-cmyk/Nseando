from __future__ import annotations

import sys
import unittest
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

APP_DIR = Path(__file__).resolve().parents[1]
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from liquidity_sweep_pipeline import (  # noqa: E402
    detect_liquidity_sweep,
    evaluate_risk_guardian,
    evaluate_sweep_setup,
    map_liquidity_zones,
    run_liquidity_sweep_pipeline,
)
from strategies_registry import MarketBarContext  # noqa: E402

IST = ZoneInfo("Asia/Kolkata")


def _sample_bullish_sweep_ctx() -> MarketBarContext:
    # Low pokes below orb_15m_low (1000.00 -> 994.00) and reclaims above (1006.50)
    return MarketBarContext(
                ema_9=Decimal("1005.49"),
                sma_50=Decimal("986.37"),
                bb_upper=Decimal("1026.63"),
                bb_lower=Decimal("986.37"),
                avg_volume_20=Decimal("1000000"),
                iv_rank=Decimal("50"),
        symbol="RELIANCE",
        sector="ENERGY",
        timestamp=datetime(2026, 12, 10, 10, 15, tzinfo=IST),
        ltp=Decimal("1006.50"),
        open_price=Decimal("1002.00"),
        high_price=Decimal("1010.00"),
        low_price=Decimal("994.00"),
        prev_close=Decimal("1001.00"),
        ema_20=Decimal("1003.00"),
        ema_50=Decimal("998.00"),
        sma_25=Decimal("1001.50"),
        vwap=Decimal("1004.00"),
        orb_15m_high=Decimal("1012.00"),
        orb_15m_low=Decimal("1000.00"),
        adx_14=Decimal("28.00"),
        rsi_14=Decimal("56.00"),
        atr_14=Decimal("8.00"),
        rvol=Decimal("1.85"),
        alpha_score=Decimal("74.00"),
        breadth_adv_dec_ratio=Decimal("1.60"),
    )


class TestLiquiditySweepPipeline(unittest.TestCase):
    def test_zones_sweep_analyst_guardian_decimal_flow(self) -> None:
        ctx = _sample_bullish_sweep_ctx()
        zones = map_liquidity_zones(ctx)
        self.assertTrue(len(zones) >= 2)

        sweep = detect_liquidity_sweep(ctx, zones)
        self.assertIsNotNone(sweep)
        assert sweep is not None
        self.assertEqual(sweep.side, "BUY")
        self.assertEqual(sweep.swept_zone.level, Decimal("1000.00"))
        self.assertEqual(sweep.sweep_wick_pct, Decimal("0.60"))

        analyst = evaluate_sweep_setup(ctx, sweep)
        self.assertTrue(analyst.approved)
        self.assertIsInstance(analyst.entry_price, Decimal)
        self.assertIsInstance(analyst.stop_loss, Decimal)
        self.assertIsInstance(analyst.target_1, Decimal)
        self.assertGreater(analyst.target_1, analyst.entry_price)
        self.assertLess(analyst.stop_loss, analyst.entry_price)

        guardian = evaluate_risk_guardian(analyst, available_capital=Decimal("10000000.00"))
        self.assertTrue(guardian.approved)
        self.assertGreater(guardian.position_qty, 0)
        self.assertEqual(guardian.max_risk_inr, Decimal("50000.00"))

    def test_guardian_vetoes_on_kill_switch_or_high_vix(self) -> None:
        ctx = _sample_bullish_sweep_ctx()
        res_ks = run_liquidity_sweep_pipeline(ctx, kill_switch_active=True)
        self.assertFalse(res_ks.guardian.approved)
        self.assertEqual(res_ks.guardian.reason_code, "KILL_SWITCH_ACTIVE")

        res_vix = run_liquidity_sweep_pipeline(ctx, india_vix=Decimal("30.00"))
        self.assertFalse(res_vix.guardian.approved)
        self.assertEqual(res_vix.guardian.reason_code, "VIX_CIRCUIT_BREAKER")


if __name__ == "__main__":
    unittest.main()
