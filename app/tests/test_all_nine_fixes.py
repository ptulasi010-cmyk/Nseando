from __future__ import annotations

import hashlib
import hmac
import os
import sys
import tempfile
import time
import types
import unittest
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

APP_DIR = Path(__file__).resolve().parents[1]
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

os.environ.setdefault("PAPER_ADMIN_TOKEN", "test-admin-token-at-least-24-chars-long")
os.environ.setdefault("PAPER_WEBHOOK_SECRET", "test-webhook-secret-12345")

from assistant_tool_router import run_assistant_turn  # noqa: E402
from strategies_registry import MarketBarContext  # noqa: E402
from strategy_trade_plan import StrategyVirtualAccount, build_equity_trade_plan, build_index_option_trade_plan  # noqa: E402
from ultimate_runtime import UltimatePaperRuntime  # noqa: E402


class TestAllNineFixes(unittest.TestCase):
    def test_2r_wins_before_4r_when_bar_crosses_both(self) -> None:
        acc = StrategyVirtualAccount(
            strategy_id="TEST_BRACKET",
            allocated_capital_inr=Decimal("100000.00"),
            cash_inr=Decimal("100000.00"),
        )
        # Entry 100.00, SL 95.00 (R = 5.00) -> 2R=110.00, 3R=115.00, 4R=120.00
        opened = acc.open_position("INFY", 10, Decimal("100.00"), Decimal("95.00"), Decimal("110.00"), target_1r3=Decimal("115.00"), target_1r4=Decimal("120.00"))
        self.assertTrue(opened["ok"])
        # Single bar crosses 2R, 3R, and 4R (high=125.00) -> must fill at 2R (110.00)
        res = acc.evaluate_exits_on_bar("INFY", high_price=Decimal("125.00"), low_price=Decimal("99.00"), close_price=Decimal("122.00"))
        self.assertIsNotNone(res)
        self.assertEqual(res["trade"]["exit_reason"], "TARGET_1R2_HIT")
        self.assertEqual(res["trade"]["exit_price"], "110.00")
        self.assertGreater(Decimal(res["trade"]["entry_charges_inr"]), Decimal("0.00"))
        self.assertGreater(Decimal(res["trade"]["exit_charges_inr"]), Decimal("0.00"))

    def test_index_skip_same_bar_cooldown_and_no_invented_option_premium(self) -> None:
        unquoted = build_index_option_trade_plan(
            strategy_id="INDEX_ORB_CE_OPTION",
            underlying_symbol="NIFTY",
            spot_ltp=Decimal("24500.00"),
            option_right="CE",
            market_option_ltp=None,
        )
        self.assertIsNone(unquoted.market_premium_inr)
        self.assertEqual(unquoted.quote_source, "MISSING_MARKET_OPTION_QUOTE")

        short_plan = build_equity_trade_plan(
            strategy_id="KOTEGAWA_25MA_MR",
            side="SELL",
            entry_price=Decimal("100.00"),
            atr_14=Decimal("4.00"),
        )
        self.assertEqual(short_plan.side, "SELL")
        self.assertLess(short_plan.target_1r2, short_plan.entry_price)

        ist = ZoneInfo("Asia/Kolkata")
        with tempfile.TemporaryDirectory() as td:
            rt = UltimatePaperRuntime(per_strategy_capital_inr=Decimal("200000.00"), db_path=Path(td) / "t9.db")
            idx_bar = MarketBarContext(
                ema_9=Decimal("24475.50"),
                sma_50=Decimal("24010.00"),
                bb_upper=Decimal("24990.00"),
                bb_lower=Decimal("24010.00"),
                avg_volume_20=Decimal("1000000"),
                iv_rank=Decimal("50"),
                symbol="NIFTY",
                sector="INDEX",
                timestamp=datetime(2026, 12, 10, 10, 0, tzinfo=ist),
                ltp=Decimal("24500.00"),
                open_price=Decimal("24400.00"),
                high_price=Decimal("24550.00"),
                low_price=Decimal("24380.00"),
                prev_close=Decimal("24350.00"),
                ema_20=Decimal("24420.00"),
                ema_50=Decimal("24300.00"),
                sma_25=Decimal("24410.00"),
                vwap=Decimal("24440.00"),
                orb_15m_high=Decimal("24480.00"),
                orb_15m_low=Decimal("24390.00"),
                adx_14=Decimal("28.00"),
                rsi_14=Decimal("62.00"),
                atr_14=Decimal("85.00"),
                rvol=Decimal("2.10"),
                alpha_score=Decimal("78.00"),
                breadth_adv_dec_ratio=Decimal("1.75"),
            )
            r_idx = rt.evaluate_bar_across_all_strategies(idx_bar, auto_open_paper=True)
            self.assertEqual(r_idx["approved_count"], 0)
            self.assertTrue(any(d.reason_code == "INDEX_SPOT_SKIPPED_USE_DERIVATIVE_BRANCH" for d in rt.registry.shadow_log))

            # Same-bar exit cooldown check
            acc = rt.registry.get_or_create_account("KULLAMAGI_ORB")
            acc.open_position("RELIANCE", 10, Decimal("1000.00"), Decimal("990.00"), Decimal("1020.00"))
            acc.close_position("RELIANCE", Decimal("1020.00"), exit_reason="TARGET_1R2_HIT")
            reopen = acc.open_position("RELIANCE", 10, Decimal("1021.00"), Decimal("1011.00"), Decimal("1041.00"))
            self.assertFalse(reopen["ok"])
            self.assertEqual(reopen["reason"], "SAME_BAR_EXIT_COOLDOWN")

        with patch.dict("os.environ", {"ANTHROPIC_API_KEY": "sk-ant-test"}, clear=False):
            res = run_assistant_turn("test")
            self.assertEqual(res.provider_mode, "deterministic_local_agent")

    def test_stale_webhook_signature_returns_401(self) -> None:
        try:
            import main as main_mod
        except ModuleNotFoundError:
            from tests.test_v7_4_app_wiring import _stub_modules
            with patch.dict(sys.modules, _stub_modules()):
                if "main" in sys.modules:
                    del sys.modules["main"]
                import main as main_mod

        secret = os.environ["PAPER_WEBHOOK_SECRET"]
        stale_ts = str(int(time.time()) - 900)
        body = b'{"symbol":"RELIANCE"}'
        bad_sig = hmac.new(secret.encode(), f"{stale_ts}.".encode() + body, hashlib.sha256).hexdigest()
        with self.assertRaises(main_mod.HTTPException) as ctx:
            main_mod._enforce_webhook_and_rate_limit(
                client_key="tv_test",
                raw_body=body,
                signature_header=bad_sig,
                timestamp_header=stale_ts,
            )
        self.assertEqual(ctx.exception.status_code, 401)


if __name__ == "__main__":
    unittest.main()
