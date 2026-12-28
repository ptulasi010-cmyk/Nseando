from __future__ import annotations

import inspect
import unittest
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from equity_exit_hook import close_equity_position
from extra_strategies import scan_extended_strategies
from premarket_sentiment import (
    PreMarketHeadline,
    build_gate_from_headlines,
    evaluate_post_0930_absorption_override,
)
from risk_engine import PortfolioStabilizer
from smartapi_scanner import scan_all_with_extended
from strategies import ALL_STRATEGY_CLASSES
from strategies_registry import MarketBarContext, scan_all_registered_strategies

IST = ZoneInfo("Asia/Kolkata")


class MasterV60SuiteTests(unittest.TestCase):
    def test_all_registered_strategies_have_unique_logic_and_option_index_filter(self) -> None:
        sources = set()
        for cls in ALL_STRATEGY_CLASSES:
            src = inspect.getsource(cls.evaluate)
            cond_lines = [line.strip() for line in src.splitlines() if "return " not in line]
            sources.add("\n".join(cond_lines))
        self.assertEqual(len(sources), 22)

        eq_ctx = MarketBarContext(
                ema_9=Decimal("1348.65"),
                sma_50=Decimal("1323.00"),
                bb_upper=Decimal("1377.00"),
                bb_lower=Decimal("1323.00"),
                avg_volume_20=Decimal("1000000"),
                iv_rank=Decimal("50"),
            symbol="RELIANCE",
            sector="ENERGY",
            timestamp=datetime(2026, 12, 2, 10, 0, tzinfo=IST),
            ltp=Decimal("1350.00"),
            open_price=Decimal("1320.00"),
            high_price=Decimal("1355.00"),
            low_price=Decimal("1318.00"),
            prev_close=Decimal("1315.00"),
            ema_20=Decimal("1330.00"),
            ema_50=Decimal("1310.00"),
            sma_25=Decimal("1315.00"),
            vwap=Decimal("1332.00"),
            orb_15m_high=Decimal("1340.00"),
            orb_15m_low=Decimal("1319.00"),
            adx_14=Decimal("28.0"),
            rsi_14=Decimal("64.0"),
            atr_14=Decimal("18.00"),
            rvol=Decimal("2.1"),
            alpha_score=Decimal("88.0"),
            breadth_adv_dec_ratio=Decimal("1.8"),
        )
        matched_ids = {m["strategy_id"] for m in scan_all_registered_strategies(eq_ctx)}
        self.assertNotIn("INDEX_ORB_CE_OPTION", matched_ids)
        self.assertNotIn("INDEX_ORB_PE_OPTION", matched_ids)
        self.assertNotIn("VWAP_MOMENTUM_OPTION", matched_ids)

    def test_premarket_block_absorption_and_equity_exit_kill_switch(self) -> None:
        gate = build_gate_from_headlines(
            [PreMarketHeadline("ITCHOTELS", "BAT stake sale in ITCHOTELS at ₹175 cleared; strong demand", block_cleared=True)],
            advances=140,
            declines=60,
        )
        ok, reason = evaluate_post_0930_absorption_override(
            timestamp_ist=datetime(2026, 12, 2, 9, 40, tzinfo=IST),
            ltp=Decimal("182.00"),
            orb_15m_high=Decimal("179.50"),
            vwap=Decimal("178.40"),
            rvol=Decimal("2.2"),
            gate=gate,
        )
        self.assertTrue(ok)
        self.assertEqual(reason, "CLEAN_BLOCK_ABSORPTION_CONFIRMED")

        stab = PortfolioStabilizer()
        res = close_equity_position(
            trade_id="T-EQ-001",
            symbol="ITCHOTELS",
            strategy_id="VWAP_BREAKDOWN_SHORT_V1",
            side="BUY",
            quantity=100,
            entry_price=Decimal("182.00"),
            exit_price=Decimal("175.00"),
            exit_reason="STOP_LOSS",
            exit_timestamp=datetime(2026, 12, 2, 11, 0, tzinfo=IST),
            stabilizer=stab,
        )
        self.assertEqual(res["consecutive_losses"], 1)
        self.assertTrue(Decimal(res["net_pnl_inr"]) < Decimal("0.00"))


if __name__ == "__main__":
    unittest.main()
