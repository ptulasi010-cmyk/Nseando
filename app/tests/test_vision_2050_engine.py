from __future__ import annotations

import sys
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[1]
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from vision_2050_engine import (  # noqa: E402
    apply_reconstitution_and_redistribute,
    audit_sebi_nse_api_readiness,
    build_equal_weight_nifty200_snapshot,
    evaluate_walk_forward_drift,
)


class TestVision2050Engine(unittest.TestCase):
    def test_reconstitution_and_proportional_weight_redistribution(self) -> None:
        snap = build_equal_weight_nifty200_snapshot(date(2026, 3, 31))
        self.assertEqual(snap.review_cutoff, "JAN_31")
        self.assertEqual(len(snap.active_symbols), 200)
        self.assertEqual(snap.total_weight_pct(), Decimal("100.0000"))

        # Exclude 2 symbols without replacement -> weight redistributes proportionally back to ~100%
        removed = snap.active_symbols[:2]
        updated = apply_reconstitution_and_redistribute(
            snap,
            effective_date=date(2026, 5, 29),
            exclusions=removed,
        )
        self.assertEqual(len(updated.active_symbols), 198)
        self.assertEqual(updated.total_weight_pct(), Decimal("100.0000"))

    def test_walk_forward_drift_gates(self) -> None:
        healthy_outcomes = [Decimal("2.0")] * 15 + [Decimal("-1.0")] * 15
        st = evaluate_walk_forward_drift("KULLAMAGI_ORB", "2026-Q4", healthy_outcomes, Decimal("3.20"))
        self.assertEqual(st.drift_status, "HEALTHY")
        self.assertEqual(st.net_expectancy_r, Decimal("0.5000"))

        decay_outcomes = [Decimal("1.0")] * 8 + [Decimal("-1.0")] * 22
        st_decay = evaluate_walk_forward_drift("TEST_STRAT", "2026-Q4", decay_outcomes, Decimal("4.00"))
        self.assertEqual(st_decay.drift_status, "EDGE_DECAY_PAUSE")

    def test_sebi_nse_api_readiness_audit(self) -> None:
        ok = audit_sebi_nse_api_readiness(paper_only=True, orders_per_sec=4, algo_tag="99999")
        self.assertTrue(ok.passed)

        bad_ops = audit_sebi_nse_api_readiness(paper_only=True, orders_per_sec=15, algo_tag="99999")
        self.assertFalse(bad_ops.passed)


if __name__ == "__main__":
    unittest.main()
