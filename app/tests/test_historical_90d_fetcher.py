from __future__ import annotations

import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from data_feeds.historical_90d_fetcher import (
    load_real_90d_option_csv,
    parse_smartapi_candle_rows,
)


class Historical90dFetcherTests(unittest.TestCase):
    def test_sample_csv_rejected_as_real_90d_history(self) -> None:
        sample_csv = Path(__file__).resolve().parent.parent / "data_feeds" / "sample_90d_options.csv"
        with self.assertRaises(ValueError):
            load_real_90d_option_csv(sample_csv)

    def test_real_source_csv_and_smartapi_candles(self) -> None:
        rows = parse_smartapi_candle_rows(
            [
                ["2026-09-01T10:00:00+05:30", 120.0, 145.0, 115.0, 138.0, 50000],
            ],
            underlying="NIFTY",
            spot_price=Decimal("24500.00"),
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].data_source, "REAL_ANGEL_ONE_HIST")
        self.assertEqual(rows[0].bar_close_prem, Decimal("138.0"))

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "real_90d.csv"
            p.write_text(
                "timestamp,underlying,spot_price,signal_side,bid_premium,ask_premium,iv_pct,exit_bar_ts,bar_low_prem,bar_high_prem,bar_close_prem,data_source\n"
                "2026-09-01T10:00:00+05:30,NIFTY,24500.00,BUY,119.50,120.00,14.50,2026-09-01T14:30:00+05:30,110.00,195.00,188.00,REAL_ANGEL_ONE_HIST\n",
                encoding="utf-8",
            )
            loaded = load_real_90d_option_csv(p)
            self.assertEqual(len(loaded), 1)
            self.assertEqual(loaded[0].data_source, "REAL_ANGEL_ONE_HIST")


if __name__ == "__main__":
    unittest.main()
