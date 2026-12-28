from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import unittest

from nse_desk.rotation_bridge import normalise_rotation_inputs, run_sector_rotation_cycle


class RotationInputHardeningTests(unittest.TestCase):
    def test_feed_list_of_dicts_is_normalised_and_indicators_are_derived(self):
        start = datetime(2026, 11, 27, 3, 45, tzinfo=timezone.utc)
        candles = []
        for i in range(35):
            px = 100.0 + i * 0.25
            candles.append({
                "timestamp": int((start + timedelta(minutes=5 * i)).timestamp()),
                "open": px,
                "high": px + 1.0,
                "low": px - 0.5,
                "close": px + 0.5,
                "volume": 1000 + i * 20,
            })

        frame = normalise_rotation_inputs({"TEST": candles})["TEST"]
        self.assertEqual(len(frame), 35)
        self.assertTrue(frame["ts"].dt.tz is not None)
        self.assertIn("session_date", frame.columns)
        self.assertGreater(float(frame.iloc[-1]["vwap"]), 0)
        self.assertGreater(float(frame.iloc[-1]["atr14"]), 0)
        self.assertGreater(float(frame.iloc[-1]["rel_vol"]), 0)

    def test_dataframe_fixture_without_volume_keeps_supplied_indicators(self):
        import pandas as pd
        rows = [{
            "ts": f"2026-11-27T09:{15 + i * 5:02d}:00+05:30",
            "open": 100 + i, "high": 102 + i, "low": 99 + i,
            "close": 101 + i, "vwap": 100 + i,
            "atr14": 2, "rel_vol": 1.8,
        } for i in range(4)]
        frame = normalise_rotation_inputs({"TEST": pd.DataFrame(rows)})["TEST"]
        self.assertEqual(len(frame), 4)
        self.assertEqual(float(frame.iloc[-1]["atr14"]), 2.0)
        self.assertEqual(float(frame.iloc[-1]["rel_vol"]), 1.8)

    def test_usdinr_override_is_forwarded_to_detector(self):
        class CapturingDetector:
            def __init__(self):
                self.kwargs = None
            def detect_movements(self, **kwargs):
                self.kwargs = kwargs
                return []

        detector = CapturingDetector()
        result = run_sector_rotation_cycle(
            db=None, ohlcv_by_symbol={}, inr_usd_override=Decimal("0.40"),
            order_executor=lambda signal: None, sector_detector=detector,
        )
        self.assertEqual(detector.kwargs["usdinr_change_pct"], Decimal("0.40"))
        self.assertEqual(result["usdinr_change_pct"], "0.40")


if __name__ == "__main__":
    unittest.main()
