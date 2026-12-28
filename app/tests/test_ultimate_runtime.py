from __future__ import annotations

import hashlib
import hmac
import sys
import tempfile
import unittest
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

APP_DIR = Path(__file__).resolve().parents[1]
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from strategies_registry import MarketBarContext  # noqa: E402
from ultimate_runtime import UltimatePaperRuntime  # noqa: E402


class TestUltimatePaperRuntime(unittest.TestCase):
    def test_full_pipeline_shadow_accounts_options_and_webhook_auth(self) -> None:
        ist = ZoneInfo("Asia/Kolkata")
        with tempfile.TemporaryDirectory() as td:
            rt = UltimatePaperRuntime(
                per_strategy_capital_inr=Decimal("500000.00"),
                db_path=Path(td) / "ultimate_test.db",
            )
            bar = MarketBarContext(
                ema_9=Decimal("1013.98"),
                sma_50=Decimal("994.70"),
                bb_upper=Decimal("1035.30"),
                bb_lower=Decimal("994.70"),
                avg_volume_20=Decimal("1000000"),
                iv_rank=Decimal("50"),
                symbol="RELIANCE",
                sector="ENERGY",
                timestamp=datetime(2026, 12, 10, 10, 5, tzinfo=ist),
                ltp=Decimal("1015.00"),
                open_price=Decimal("1002.00"),
                high_price=Decimal("1018.00"),
                low_price=Decimal("998.00"),
                prev_close=Decimal("1000.00"),
                ema_20=Decimal("1004.00"),
                ema_50=Decimal("996.00"),
                sma_25=Decimal("1002.00"),
                vwap=Decimal("1005.00"),
                orb_15m_high=Decimal("1010.00"),
                orb_15m_low=Decimal("999.00"),
                adx_14=Decimal("28.00"),
                rsi_14=Decimal("62.00"),
                atr_14=Decimal("10.00"),
                rvol=Decimal("2.10"),
                alpha_score=Decimal("78.00"),
                breadth_adv_dec_ratio=Decimal("1.75"),
            )
            res = rt.evaluate_bar_across_all_strategies(bar, auto_open_paper=True)
            self.assertEqual(res["mode"], "PAPER_ONLY")
            self.assertGreater(res["approved_count"], 0)
            self.assertGreater(res["rejected_count"], 0)
            self.assertEqual(res["approved_count"] + res["rejected_count"], 22)

            secret = "sec_123"
            body = b'{"event":"tick"}'
            ts = "1733870000"
            sig = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
            ok, reason = rt.verify_inbound_webhook(
                client_key="127.0.0.1",
                raw_body=body,
                secret=secret,
                signature_hex=sig,
                timestamp_header=ts,
            )
            self.assertFalse(ok)
            self.assertEqual(reason, "REPLAY_WINDOW_EXPIRED")


if __name__ == "__main__":
    unittest.main()
