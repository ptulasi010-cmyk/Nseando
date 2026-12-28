from __future__ import annotations

import re
import unittest
from pathlib import Path

from strategies_registry import STRATEGY_REGISTRY


class FrontendAndPineScriptAlignmentTests(unittest.TestCase):
    def test_frontend_uses_v5_api_paths(self) -> None:
        html = (Path(__file__).resolve().parent.parent / "frontend" / "index.html").read_text(encoding="utf-8")
        self.assertIn("/api/v5/strategies", html)
        self.assertIn("/api/v5/paper-trades/quotas", html)
        self.assertIn("PAPER_ONLY", html)

    def test_pinescript_v6_strategy_ids_match_registry(self) -> None:
        pine = (Path(__file__).resolve().parent.parent / "pinescript" / "nifty200_paper_scanner_v5_4.pine").read_text(encoding="utf-8")
        self.assertIn("//@version=6", pine)
        quoted = re.findall(r'"([A-Z0-9_]+)"', pine)
        known_ids = {tok for tok in quoted if tok in STRATEGY_REGISTRY}
        self.assertGreaterEqual(len(known_ids), 7)
        for req_key in ("bucket", "strategy_id", "symbol", "side", "entry_price", "stop_price", "atr_pct", "data_source"):
            self.assertIn(f'"{req_key}"', pine)


if __name__ == "__main__":
    unittest.main()
