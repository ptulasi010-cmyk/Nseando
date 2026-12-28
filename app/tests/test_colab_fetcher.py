from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from angel_one_colab_fetcher import fetch_smartapi_option_chain_quotes, run_colab_fetcher_loop
from options_strategy_builder import load_option_chain_csv


class ColabFetcherTests(unittest.TestCase):
    def test_smartapi_quote_fetch_and_colab_loop(self) -> None:
        def _fake_post(_url, _headers, _body):
            return {
                "status": True,
                "data": {
                    "fetched": [
                        {
                            "tradingSymbol": "NIFTY03DEC2624500CE",
                            "strikePrice": "24500",
                            "optionType": "CE",
                            "opnInterest": 300000,
                            "changeOi": 25000,
                            "iv": "14.25",
                            "depth": {
                                "buy": [{"price": "124.50"}],
                                "sell": [{"price": "125.50"}],
                            },
                        }
                    ]
                },
            }

        quotes = fetch_smartapi_option_chain_quotes(
            exchange_tokens={"NFO": ["41234"]},
            jwt_token="test_jwt",
            api_key="test_key",
            http_post_json=_fake_post,
        )
        self.assertEqual(len(quotes), 1)
        self.assertEqual(quotes[0]["bid"], "124.50")
        self.assertEqual(quotes[0]["ask"], "125.50")

        with tempfile.TemporaryDirectory() as tmpdir:
            cycles = run_colab_fetcher_loop(
                underlying="NIFTY",
                interval_seconds=0,
                tokens=["41234"],
                jwt_token="test_jwt",
                api_key="test_key",
                data_feeds_dir=tmpdir,
                enforce_market_hours=False,
                max_iterations=1,
                http_post_json=_fake_post,
            )
            self.assertEqual(cycles, 1)
            out_csv = Path(tmpdir) / "angel_one_nifty_option_chain.csv"
            rows = load_option_chain_csv(out_csv)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0].ce_oi, 300000)



    def test_auto_select_chain_tokens_around_spot(self) -> None:
        from angel_one_colab_fetcher import select_chain_tokens_around_spot

        scrip = [
            {"name": "NIFTY", "exch_seg": "NFO", "instrumenttype": "OPTIDX", "expiry": "03DEC2026", "strike": "2440000.0", "token": "1001"},
            {"name": "NIFTY", "exch_seg": "NFO", "instrumenttype": "OPTIDX", "expiry": "03DEC2026", "strike": "2450000.0", "token": "1002"},
            {"name": "NIFTY", "exch_seg": "NFO", "instrumenttype": "OPTIDX", "expiry": "03DEC2026", "strike": "2460000.0", "token": "1003"},
            {"name": "NIFTY", "exch_seg": "NFO", "instrumenttype": "OPTIDX", "expiry": "03DEC2026", "strike": "2550000.0", "token": "1999"},
        ]
        toks = select_chain_tokens_around_spot(scrip, underlying="NIFTY", spot_price=24510.0, strikes_each_side=2)
        self.assertEqual(toks, ["1001", "1002", "1003"])


if __name__ == "__main__":
    unittest.main()
