from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from chain_snapshot_runner import is_nse_market_hours, run_scheduled_loop, run_snapshot_once
from options_strategy_builder import load_option_chain_csv

IST = ZoneInfo("Asia/Kolkata")


class SnapshotRunnerAndUiTests(unittest.TestCase):
    def test_market_hours_and_scheduled_snapshot_loop(self) -> None:
        self.assertTrue(is_nse_market_hours(datetime(2026, 12, 1, 10, 30, tzinfo=IST)))
        self.assertFalse(is_nse_market_hours(datetime(2026, 12, 1, 18, 0, tzinfo=IST)))
        self.assertFalse(is_nse_market_hours(datetime(2026, 12, 5, 11, 0, tzinfo=IST)))

        with tempfile.TemporaryDirectory() as tmpdir:
            q_path = Path(tmpdir) / "quotes.json"
            q_path.write_text(
                json.dumps([
                    {"strike": "24500", "option_type": "CE", "oi": 180000, "change_oi": 9000, "iv": "14.10", "bid": "120.00", "ask": "121.00"},
                    {"strike": "24500", "option_type": "PE", "oi": 210000, "change_oi": 12000, "iv": "14.50", "bid": "114.00", "ask": "115.00"},
                ]),
                encoding="utf-8",
            )
            cycles = run_scheduled_loop(
                underlying="NIFTY",
                interval_seconds=0,
                quotes_json=q_path,
                data_feeds_dir=tmpdir,
                enforce_market_hours=False,
                max_iterations=2,
            )
            self.assertEqual(cycles, 2)
            out_csv = Path(tmpdir) / "angel_one_nifty_option_chain.csv"
            self.assertTrue(out_csv.exists())
            rows = load_option_chain_csv(out_csv)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0].ce_oi, 180000)

    def test_frontend_has_csv_upload_controls(self) -> None:
        html = (Path(__file__).resolve().parent.parent / "frontend" / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="chain-csv-file"', html)
        self.assertIn('/api/v5/options/chain/${underlying}/upload-csv', html)
        self.assertIn('function uploadChainCsv()', html)


if __name__ == "__main__":
    unittest.main()
