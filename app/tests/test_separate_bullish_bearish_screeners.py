from __future__ import annotations

import unittest
from decimal import Decimal
from types import SimpleNamespace

from band_screener import scan_bearish_3_to_6_pct, scan_bullish_3_to_6_pct
from smartapi_scanner import Nifty200ScanConfig, SmartApiNifty200Scanner


class TestSeparateBullishBearishScreeners(unittest.TestCase):
    def test_separate_bullish_and_bearish_3_to_6_screeners(self):
        candles = {
            # Volume on the moving bar must clear the 1.2x relative-volume gate that the
            # shared band rule applies (v7.1.7): a mover on thin volume is not a mover.
            "BULL_MID": [
                {"ts": "2026-12-01T15:15:00+05:30", "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "volume": 500000},
                {"ts": "2026-12-02T09:20:00+05:30", "open": 101.0, "high": 105.0, "low": 100.5, "close": 104.5, "volume": 2500000},
            ],
            "BEAR_MID": [
                {"ts": "2026-12-01T15:15:00+05:30", "open": 200.0, "high": 201.0, "low": 199.0, "close": 200.0, "volume": 500000},
                {"ts": "2026-12-02T09:20:00+05:30", "open": 198.0, "high": 198.5, "low": 191.0, "close": 192.0, "volume": 3000000},
            ],
            "FLAT_LOW": [
                {"ts": "2026-12-01T15:15:00+05:30", "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "volume": 500000},
                {"ts": "2026-12-02T09:20:00+05:30", "open": 100.5, "high": 102.0, "low": 100.0, "close": 101.5, "volume": 400000},
            ],
        }
        bulls = scan_bullish_3_to_6_pct(candles, ref_mode="prev_close", min_pct=Decimal("3.00"), max_pct=Decimal("6.00"))
        bears = scan_bearish_3_to_6_pct(candles, ref_mode="prev_close", min_pct=Decimal("3.00"), max_pct=Decimal("6.00"))

        self.assertEqual([b.symbol for b in bulls], ["BULL_MID"])
        self.assertEqual(bulls[0].pct_change, Decimal("4.50"))
        self.assertEqual([s.symbol for s in bears], ["BEAR_MID"])
        self.assertEqual(bears[0].pct_change, Decimal("-4.00"))

        cfg = Nifty200ScanConfig(symbols=("BULL_MID", "BEAR_MID"), token_map={}, paper_mode=True)
        sc = SmartApiNifty200Scanner(SimpleNamespace(), cfg, desk=SimpleNamespace())
        sc.candles_by_symbol = candles
        self.assertEqual([x.symbol for x in sc.run_bullish_3_to_6_screener()], ["BULL_MID"])
        self.assertEqual([x.symbol for x in sc.run_bearish_3_to_6_screener()], ["BEAR_MID"])


if __name__ == "__main__":
    unittest.main()
