from __future__ import annotations

import hashlib
import hmac
import sys
import tempfile
import time
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

APP_DIR = Path(__file__).resolve().parents[1]
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from assistant_tool_router import run_assistant_turn  # noqa: E402
from daily_summary import ClosedPaperTrade  # noqa: E402
from journal_exporter import export_journal_to_xlsx  # noqa: E402
from security_hardening import SlidingWindowRateLimiter, verify_timestamped_webhook_signature  # noqa: E402
from shadow_virtual_accounts import ShadowAndVirtualAccountRegistry  # noqa: E402
from strategy_trade_plan import build_equity_trade_plan, build_index_option_trade_plan  # noqa: E402


class TestAllEightFixes(unittest.TestCase):
    def test_equity_and_option_trade_plans(self) -> None:
        eq = build_equity_trade_plan(
            strategy_id="KULLAMAGI_ORB",
            side="BUY",
            entry_price=Decimal("1000.00"),
            atr_14=Decimal("10.00"),
        )
        self.assertLess(eq.stop_loss, eq.entry_price)
        self.assertGreater(eq.target_1r2, eq.entry_price)
        self.assertGreater(eq.target_1r3, eq.target_1r2)
        self.assertGreater(eq.target_1r4, eq.target_1r3)

        opt = build_index_option_trade_plan(
            strategy_id="INDEX_ORB_CE_OPTION",
            underlying_symbol="NIFTY",
            spot_ltp=Decimal("24510.00"),
            atr_14=Decimal("120.00"),
            option_right="CE",
        )
        self.assertEqual(opt.lot_size, 75)
        self.assertEqual(opt.option_right, "CE")
        self.assertIsNone(opt.market_premium_inr)
        quoted = build_index_option_trade_plan(
            strategy_id="INDEX_ORB_CE_OPTION",
            underlying_symbol="NIFTY",
            spot_ltp=Decimal("24510.00"),
            atr_14=Decimal("120.00"),
            option_right="CE",
            market_option_ltp=Decimal("150.00"),
        )
        self.assertEqual(quoted.market_premium_inr, Decimal("150.00"))
        self.assertGreater(quoted.est_option_t1r2_inr, quoted.market_premium_inr)

    def test_per_strategy_accounts_and_shadow_logging(self) -> None:
        reg = ShadowAndVirtualAccountRegistry(per_strategy_capital_inr=Decimal("250000.00"))
        reg.record_evaluation(symbol="INFY", strategy_id="KOTEGAWA_25MA_MR", bucket="INTRADAY", approved=False, reason_code="RSI_TOO_HIGH")
        self.assertEqual(len(reg.rejected_decisions("KOTEGAWA_25MA_MR")), 1)

        acc = reg.get_or_create_account("KULLAMAGI_ORB")
        opened = acc.open_position("RELIANCE", 100, Decimal("1000.00"), Decimal("987.50"), Decimal("1025.00"))
        self.assertTrue(opened["ok"])
        closed = acc.close_position("RELIANCE", Decimal("1025.00"), Decimal("30.00"))
        self.assertTrue(closed["ok"])
        self.assertEqual(acc.realized_pnl_inr, Decimal("2439.68"))  # Net after entry and exit charges

    def test_llm_client_and_rate_limit_replay_guard(self) -> None:
        class _FakeResp:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self):
                return b'{"choices":[{"message":{"content":"Paper desk note: stay in PAPER_ONLY."}}]}'

        with patch.dict("os.environ", {"LOCAL_LLM_BASE_URL": "http://127.0.0.1:11434/v1"}), patch("urllib.request.urlopen", return_value=_FakeResp()):
            res = run_assistant_turn("Summarize risk")
            self.assertEqual(res.provider_mode, "local_openai_compatible")
            self.assertIn("PAPER_ONLY", res.llm_response)

        limiter = SlidingWindowRateLimiter(max_requests=2, window_seconds=60.0)
        self.assertTrue(limiter.allow("ip1", 100.0))
        self.assertTrue(limiter.allow("ip1", 101.0))
        self.assertFalse(limiter.allow("ip1", 102.0))

        body = b'{"symbol":"NIFTY"}'
        secret = "test_secret"
        ts = str(int(time.time()))
        sig = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
        ok, code = verify_timestamped_webhook_signature(
            raw_body=body,
            secret=secret,
            signature_hex=sig,
            timestamp_header=ts,
        )
        self.assertTrue(ok)
        self.assertEqual(code, "OK")

    def test_multi_sheet_xlsx_export(self) -> None:
        try:
            import openpyxl  # noqa: F401
        except ImportError:
            self.skipTest("openpyxl not installed in interpreter environment")

        t = ClosedPaperTrade(
            trade_date="2026-12-10",
            bucket="INTRADAY",
            strategy_id="KULLAMAGI_ORB",
            gross_pnl_inr=Decimal("2500.00"),
            drag_inr=Decimal("30.00"),
            net_pnl_inr=Decimal("2470.00"),
        )
        with tempfile.TemporaryDirectory() as td:
            out = export_journal_to_xlsx(
                [t],
                Path(td) / "journal.xlsx",
                shadow_decisions=[{"timestamp_ist": "2026-12-10T10:00:00+05:30", "symbol": "TCS", "strategy_id": "KULLAMAGI_ORB", "bucket": "INTRADAY", "decision": "REJECTED", "reason_code": "RVOL_LOW"}],
                strategy_accounts=[{"strategy_id": "KULLAMAGI_ORB", "allocated_capital_inr": "500000.00", "cash_inr": "502470.00", "equity_inr": "502470.00", "realized_pnl_inr": "2470.00", "closed_count": 1}],
                regime_events=[{"timestamp_ist": "2026-12-10T09:15:00+05:30", "regime_state": "NORMAL", "risk_multiplier": "1.0", "reason": "VIX_OK"}],
            )
            wb = openpyxl.load_workbook(out)
            self.assertIn("ShadowDecisions", wb.sheetnames)
            self.assertIn("StrategyAccounts", wb.sheetnames)
            self.assertIn("RegimeLog", wb.sheetnames)


if __name__ == "__main__":
    unittest.main()
