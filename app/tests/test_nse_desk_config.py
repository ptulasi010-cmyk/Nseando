from __future__ import annotations

import os
import unittest
from decimal import Decimal
from unittest.mock import patch

from nse_desk.config import Settings


class NseDeskCapitalConfigTests(unittest.TestCase):
    def test_defaults_match_one_crore_paper_account_and_one_percent_risk(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            settings = Settings(_env_file=None)
        self.assertEqual(settings.initial_capital, Decimal("10000000.00"))
        self.assertEqual(settings.base_risk_per_trade_pct, Decimal("1.00"))

    def test_canonical_environment_names_are_applied(self) -> None:
        with patch.dict(os.environ, {
            "INITIAL_CAPITAL": "12500000.00",
            "BASE_RISK_PER_TRADE_PCT": "0.75",
        }, clear=True):
            settings = Settings(_env_file=None)
        self.assertEqual(settings.initial_capital, Decimal("12500000.00"))
        self.assertEqual(settings.base_risk_per_trade_pct, Decimal("0.75"))

    def test_launcher_legacy_environment_names_remain_supported(self) -> None:
        with patch.dict(os.environ, {
            "INITIAL_CAPITAL_INR": "10000000.00",
            "MAX_RISK_PER_TRADE_PCT": "1.0",
        }, clear=True):
            settings = Settings(_env_file=None)
        self.assertEqual(settings.initial_capital, Decimal("10000000.00"))
        self.assertEqual(settings.base_risk_per_trade_pct, Decimal("1.0"))


if __name__ == "__main__":
    unittest.main()
