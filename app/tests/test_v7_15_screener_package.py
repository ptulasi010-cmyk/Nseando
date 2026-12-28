"""The screener package adopted in v7.1.7.

Three screeners now have one definition each: band (+3..+6% / -3..-6% with a relative-volume
and VWAP gate), alpha (excess return over a benchmark) and news (whole-word keyword scoring).
The band and news rules that already existed in the repo delegate here, so the desk cannot
report two different answers to the same question.
"""
from __future__ import annotations

import os
import unittest
from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

os.environ.setdefault("PAPER_ONLY", "true")
os.environ.setdefault("PAPER_WEBHOOK_SECRET", "ci_test_webhook_secret_key_987654")
os.environ.setdefault("PAPER_ADMIN_TOKEN", "test_admin_token_0123456789abcdef")

IST = ZoneInfo("Asia/Kolkata")
D = Decimal


def _candles(prev_close: float, last_close: float, *, n: int = 25, last_volume: int = 3_000_000):
    """A session of flat bars, then a closing bar at `last_close` on heavy volume."""
    out = []
    base = prev_close
    for i in range(n - 1):
        ts = datetime(2026, 12, 2, 9, 15, tzinfo=IST) + timedelta(minutes=5 * i)
        out.append({"ts": ts.isoformat(), "open": base, "high": base + 0.5, "low": base - 0.5,
                    "close": base, "volume": 400_000})
    ts = datetime(2026, 12, 2, 9, 15, tzinfo=IST) + timedelta(minutes=5 * (n - 1))
    out.append({"ts": ts.isoformat(), "open": base, "high": max(base, last_close) + 0.5,
                "low": min(base, last_close) - 0.5, "close": last_close, "volume": last_volume})
    return out


class BandRuleTests(unittest.TestCase):
    def test_band_rule_requires_volume_and_vwap(self) -> None:
        from band_screener import scan_bullish_3_to_6_pct

        # +4.5% on heavy volume, above VWAP: reported.
        strong = scan_bullish_3_to_6_pct({"STRONG": _candles(100.0, 104.5)})
        self.assertEqual([m.symbol for m in strong], ["STRONG"])

        # Same move on thin volume: the shared rule rejects it.
        thin = scan_bullish_3_to_6_pct({"THIN": _candles(100.0, 104.5, last_volume=50_000)})
        self.assertEqual(thin, [])

    def test_bearish_band_still_works(self) -> None:
        from band_screener import scan_bearish_3_to_6_pct

        bears = scan_bearish_3_to_6_pct({"DOWN": _candles(200.0, 191.0)})
        self.assertEqual([m.symbol for m in bears], ["DOWN"])
        self.assertLess(bears[0].pct_change, D("0"))

    def test_outside_the_band_is_ignored(self) -> None:
        from band_screener import scan_3_to_6_pct_movers

        movers = scan_3_to_6_pct_movers({"BIG": _candles(100.0, 109.0)})
        self.assertEqual(movers, {"bullish": [], "bearish": []})

    def test_the_package_and_the_desk_agree(self) -> None:
        from band_screener import scan_bullish_3_to_6_pct
        from screener.adapters import band_snapshots
        from screener.band_screener import BandScreener

        candles = {"A": _candles(100.0, 104.5), "B": _candles(200.0, 191.0)}
        snaps, _ = band_snapshots(candles)
        direct = {c.symbol for c in BandScreener().scan(snaps)}
        via_desk = {m.symbol for m in scan_bullish_3_to_6_pct(candles)}
        self.assertEqual(via_desk, {"A"})
        self.assertEqual(direct, {"A", "B"})  # the package reports both directions


class NewsMatchingTests(unittest.TestCase):
    def _score(self, headline: str):
        from screener.news_screener import NewsItem, NewsScreener

        return NewsScreener().score_item(NewsItem(symbol="X", headline=headline))

    def test_a_term_inside_a_longer_word_does_not_flip_sentiment(self) -> None:
        # "beat" sits inside "beaten"; substring matching called this BULLISH.
        self.assertEqual(self._score("ITC beaten down on weak demand").sentiment.value, "NEUTRAL")

    def test_dismissed_is_not_a_miss(self) -> None:
        scored = self._score("Shares dismissed downgrade talk")
        self.assertEqual(scored.sentiment.value, "BEARISH")
        self.assertEqual(scored.score, D("-1.00"))  # downgrade only

    def test_whole_words_still_match(self) -> None:
        self.assertEqual(self._score("TCS announces record revenue and order win").sentiment.value, "BULLISH")
        self.assertEqual(self._score("Wipro faces lawsuit and downgrade").sentiment.value, "BEARISH")

    def test_desk_headline_scoring_uses_the_same_matcher(self) -> None:
        from news_stock_scanner import score_headline_for_stocks

        bearish = score_headline_for_stocks("ITC beaten down on weak demand")
        self.assertEqual(bearish.bias, "BEARISH")  # "WEAK", not "BEAT"
        bullish = score_headline_for_stocks("Wipro order win lifts outlook")
        self.assertEqual(bullish.bias, "BULLISH")


class AlphaRuleTests(unittest.TestCase):
    def test_excess_return_over_the_benchmark_decides(self) -> None:
        from screener.adapters import alpha_snapshots
        from screener.alpha_screener import AlphaMomentumScreener

        candles = {"LEADER": _candles(100.0, 104.5)}
        # +4.5% stock against a +3.0% benchmark is only 1.5pp of excess: at the threshold.
        inside = AlphaMomentumScreener().scan(
            alpha_snapshots(candles, benchmark_pct_change=D("3.0"))
        )
        self.assertEqual([c.symbol for c in inside], ["LEADER"])

        # A benchmark that moved more than the stock leaves nothing.
        outside = AlphaMomentumScreener().scan(
            alpha_snapshots(candles, benchmark_pct_change=D("4.4"))
        )
        self.assertEqual(outside, [])

    def test_candidates_are_ranked_by_score(self) -> None:
        from screener.adapters import alpha_snapshots
        from screener.alpha_screener import AlphaMomentumScreener

        candles = {"BIG": _candles(100.0, 105.5), "SMALL": _candles(100.0, 103.5)}
        ranked = AlphaMomentumScreener().scan(alpha_snapshots(candles))
        self.assertEqual([c.symbol for c in ranked], ["BIG", "SMALL"])
        self.assertGreater(ranked[0].alpha_score, ranked[1].alpha_score)


class AdapterTests(unittest.TestCase):
    def test_snapshots_carry_the_context_numbers(self) -> None:
        from screener.adapters import band_snapshots

        snaps, meta = band_snapshots({"A": _candles(100.0, 104.5)})
        self.assertEqual(len(snaps), 1)
        snap = snaps[0]
        self.assertEqual(snap.symbol, "A")
        self.assertGreater(snap.avg_volume_20, D("0"))
        self.assertGreater(snap.vwap, D("0"))
        self.assertIn("A", meta)

    def test_malformed_symbol_does_not_break_the_screen(self) -> None:
        from screener.adapters import band_snapshots

        snaps, _ = band_snapshots({"GOOD": _candles(100.0, 104.5), "BAD": [{"close": "x"}]})
        self.assertEqual([s.symbol for s in snaps], ["GOOD"])

    def test_min_session_volume_is_honoured(self) -> None:
        from screener.adapters import band_snapshots

        snaps, _ = band_snapshots({"A": _candles(100.0, 104.5)}, min_session_volume=50_000_000)
        self.assertEqual(snaps, [])


class EndpointTests(unittest.TestCase):
    def setUp(self) -> None:
        import importlib

        import main as app_main

        self.main = importlib.reload(app_main)
        self.main.scanner.candles_by_symbol = {
            "LEADER": _candles(100.0, 104.5),
            "LAGGARD": _candles(200.0, 191.0),
        }

    def test_alpha_endpoint_ranks_candidates(self) -> None:
        out = self.main.get_alpha_momentum_screener(benchmark_pct="0.0")
        self.assertEqual(out["screener"], "ALPHA_MOMENTUM")
        self.assertEqual(out["count"], 1)
        self.assertEqual(out["candidates"][0]["symbol"], "LEADER")

    def test_pipeline_endpoint_returns_all_three(self) -> None:
        out = self.main.get_screener_pipeline(benchmark_pct="0.0", headlines=False)
        for key in ("band_candidates", "alpha_candidates", "news"):
            self.assertIn(key, out)
        self.assertEqual({c["symbol"] for c in out["band_candidates"]}, {"LEADER", "LAGGARD"})

    def test_bullish_and_bearish_endpoints_still_work(self) -> None:
        bull = self.main.get_bullish_3_to_6_screener(notify=False)
        bear = self.main.get_bearish_3_to_6_screener(notify=False)
        self.assertEqual([s["symbol"] for s in bull["stocks"]], ["LEADER"])
        self.assertEqual([s["symbol"] for s in bear["stocks"]], ["LAGGARD"])


if __name__ == "__main__":
    unittest.main()
