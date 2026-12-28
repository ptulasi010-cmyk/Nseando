from __future__ import annotations

import random
import tempfile
import unittest
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from backtest_engine import (
    OhlcvBar, Trade, compute_metrics, load_ohlcv_csv, monte_carlo_trade_bootstrap,
    run_intraday_backtest, validate_bars, walk_forward_stability,
)
from band_screener import build_market_bar_context
from candle_builder import CandleBuilder, OUT_OF_ORDER, OUTSIDE_SESSION
from instrument_master import build_equity_token_map
from nifty200_universe import NIFTY_200_SYMBOLS, build_nifty200_token_map
from smartwebsocket_v2_feed import SmartWebSocketV2ReadOnlyFeed, SmartWebSocketV2Auth

IST = ZoneInfo("Asia/Kolkata")
SYN = "SYNTHETIC_TEST_FIXTURE"
D = Decimal


def make_bars(days: int = 3, seed: int = 7, source: str = SYN) -> list[OhlcvBar]:
    """Deterministic random-walk fixture. It is not market data and must never be reported as performance."""
    rng = random.Random(seed)
    bars: list[OhlcvBar] = []
    price = D("1000.00")
    for d in range(days):
        start = datetime(2026, 12, 1 + d, 9, 15, tzinfo=IST)
        for m in range(375):
            o = price
            c = max(D("1.00"), (o + D(str(round(rng.uniform(-2, 2), 2)))).quantize(D("0.05")))
            hi = (max(o, c) + D(str(round(rng.uniform(0, 1), 2)))).quantize(D("0.05"))
            lo = (min(o, c) - D(str(round(rng.uniform(0, 1), 2)))).quantize(D("0.05"))
            bars.append(OhlcvBar(start + timedelta(minutes=m), o.quantize(D("0.05")), hi, lo, c,
                                 rng.randint(1000, 5000), source))
            price = c
    return bars


def _alternating_evaluator():
    state = {"i": 0}

    def ev(ctx):
        state["i"] += 1
        if state["i"] % 40 == 0:
            return True, ("BUY" if (state["i"] // 40) % 2 else "SELL"), "fixture signal"
        return False, "", ""

    return ev


def _trade(net: str, i: int = 0) -> Trade:
    t = datetime(2026, 12, 1, 9, 30, tzinfo=IST) + timedelta(minutes=i)
    return Trade(symbol="X", strategy_id="S", side="BUY", entry_ts=t, exit_ts=t + timedelta(minutes=5),
                 entry_price=D("100"), exit_price=D("101"), exit_reason="TARGET_HIT", quantity=10,
                 gross_pnl_inr=D(net), net_pnl_inr=D(net), initial_risk_inr=D("1000"), r_multiple=D(net) / D("1000"))


class InstrumentMasterTests(unittest.TestCase):
    def _master(self, skip: str | None = None, dup: str | None = None):
        rows = []
        for i, sym in enumerate(NIFTY_200_SYMBOLS):
            if sym == skip:
                continue
            rows.append({"token": str(90000 + i), "symbol": f"{sym}-EQ", "name": sym, "exch_seg": "NSE"})
            if sym == dup:
                rows.append({"token": "99999", "symbol": f"{sym}-EQ", "name": sym, "exch_seg": "NSE"})
        return rows

    def test_complete_master_maps_all_200(self) -> None:
        self.assertEqual(len(build_nifty200_token_map(self._master())), 200)

    def test_missing_symbol_fails_closed(self) -> None:
        with self.assertRaises(ValueError):
            build_nifty200_token_map(self._master(skip="RELIANCE"))

    def test_ambiguous_symbol_fails_closed(self) -> None:
        mapping, problems = build_equity_token_map(NIFTY_200_SYMBOLS, self._master(dup="TCS"))
        self.assertNotIn("TCS", mapping)
        self.assertTrue(any("ambiguous" in p and "TCS" in p for p in problems))

    def test_no_token_generation_without_master(self) -> None:
        with self.assertRaises(TypeError):
            build_nifty200_token_map()  # type: ignore[call-arg]

    def test_only_nse_equity_rows_are_used(self) -> None:
        rows = [{"token": "1", "symbol": "RELIANCE-EQ", "name": "RELIANCE", "exch_seg": "BSE"}]
        mapping, problems = build_equity_token_map(["RELIANCE"], rows)
        self.assertEqual(mapping, {})
        self.assertTrue(problems)


class CandleBuilderTests(unittest.TestCase):
    def _ts(self, hh: int, mm: int, ss: int = 0) -> datetime:
        return datetime(2026, 12, 2, hh, mm, ss, tzinfo=IST)

    def test_one_minute_boundaries_close_candles(self) -> None:
        cb = CandleBuilder(interval_minutes=1)
        cb.add_tick(symbol="RELIANCE", token="1", ltp=D("100"), cumulative_volume=1000, ts=self._ts(9, 15, 10))
        cb.add_tick(symbol="RELIANCE", token="1", ltp=D("105"), cumulative_volume=1200, ts=self._ts(9, 15, 40))
        cb.add_tick(symbol="RELIANCE", token="1", ltp=D("98"), cumulative_volume=1300, ts=self._ts(9, 15, 59))
        cb.add_tick(symbol="RELIANCE", token="1", ltp=D("102"), cumulative_volume=1450, ts=self._ts(9, 16, 5))
        closed = cb.closed("RELIANCE")
        self.assertEqual(len(closed), 1)
        c = closed[0]
        self.assertEqual((c.open, c.high, c.low, c.close), (D("100"), D("105"), D("98"), D("98")))
        self.assertEqual(c.start, self._ts(9, 15))
        self.assertEqual(c.volume, 300)  # 1300 - 1000: the day total is never used as bar volume
        self.assertEqual(cb.current("RELIANCE").volume, 150)  # 1450 - 1300 since the prior candle closed

    def test_five_minute_bucket_is_anchored_to_session_open(self) -> None:
        cb = CandleBuilder(interval_minutes=5)
        self.assertEqual(cb.bucket_start(self._ts(9, 19, 59)), self._ts(9, 15))
        self.assertEqual(cb.bucket_start(self._ts(9, 20, 0)), self._ts(9, 20))

    def test_outside_session_and_out_of_order_are_rejected(self) -> None:
        cb = CandleBuilder(interval_minutes=1)
        self.assertEqual(cb.add_tick(symbol="A", token="1", ltp=D("1"), cumulative_volume=1, ts=self._ts(9, 14, 59)),
                         OUTSIDE_SESSION)
        self.assertEqual(cb.add_tick(symbol="A", token="1", ltp=D("1"), cumulative_volume=1, ts=self._ts(15, 30, 0)),
                         OUTSIDE_SESSION)
        cb.add_tick(symbol="A", token="1", ltp=D("1"), cumulative_volume=10, ts=self._ts(9, 20, 1))
        self.assertEqual(cb.add_tick(symbol="A", token="1", ltp=D("1"), cumulative_volume=11, ts=self._ts(9, 19, 1)),
                         OUT_OF_ORDER)
        self.assertEqual(cb.rejected[OUTSIDE_SESSION], 2)
        self.assertEqual(cb.rejected[OUT_OF_ORDER], 1)

    def test_volume_regression_is_ignored_and_counted(self) -> None:
        cb = CandleBuilder(interval_minutes=1)
        cb.add_tick(symbol="A", token="1", ltp=D("1"), cumulative_volume=500, ts=self._ts(9, 15, 5))
        cb.add_tick(symbol="A", token="1", ltp=D("1"), cumulative_volume=400, ts=self._ts(9, 15, 20))
        self.assertEqual(cb.current("A").volume, 0)
        self.assertEqual(cb.rejected["VOLUME_REGRESSION"], 1)

    def test_end_session_flushes_open_candle(self) -> None:
        cb = CandleBuilder(interval_minutes=5)
        cb.add_tick(symbol="A", token="1", ltp=D("7"), cumulative_volume=10, ts=self._ts(15, 25, 0))
        last = cb.end_session("A")
        self.assertIsNotNone(last)
        self.assertEqual(cb.closed("A")[-1].close, D("7"))


class FeedUnitTests(unittest.TestCase):
    def test_paise_rule(self) -> None:
        tok = {"1": "RELIANCE"}
        ts = "2026-12-02T09:35:00+05:30"
        self.assertEqual(SmartWebSocketV2ReadOnlyFeed.parse_packet({"token": "1", "last_traded_price": 134500, "timestamp_ist": ts}, tok).ltp, D("1345.00"))
        self.assertEqual(SmartWebSocketV2ReadOnlyFeed.parse_packet({"token": "1", "last_traded_price": "1340.00", "timestamp_ist": ts}, tok).ltp, D("1340.00"))
        self.assertEqual(SmartWebSocketV2ReadOnlyFeed.parse_packet({"token": "1", "last_traded_price": 1340, "ltp_in_paise": False, "timestamp_ist": ts}, tok).ltp, D("1340"))
        self.assertEqual(SmartWebSocketV2ReadOnlyFeed.parse_packet({"token": "1", "last_traded_price": 134500, "ltp_in_paise": True, "timestamp_ist": ts}, tok).ltp, D("1345.00"))

    def test_large_integer_rupee_price_not_divided_when_declared(self) -> None:
        # Previously any integer above 50,000 was divided by 100. With an explicit flag it is kept.
        tok = {"1": "MRF"}
        t = SmartWebSocketV2ReadOnlyFeed.parse_packet(
            {"token": "1", "last_traded_price": 60000, "ltp_in_paise": False, "timestamp_ist": "2026-12-02T09:35:00+05:30"}, tok)
        self.assertEqual(t.ltp, D("60000"))


class ContextTests(unittest.TestCase):
    def test_opening_range_uses_first_fifteen_minutes_not_first_three_bars(self) -> None:
        bars = make_bars(days=1, seed=3)
        rows = [{"ts": b.ts.isoformat(), "open": str(b.open), "high": str(b.high), "low": str(b.low),
                 "close": str(b.close), "volume": str(b.volume)} for b in bars[:60]]
        ctx = build_market_bar_context("RELIANCE", rows)
        expected_high = max(b.high for b in bars[:60] if b.ts.time() < datetime(2026, 1, 1, 9, 30).time())
        expected_low = min(b.low for b in bars[:60] if b.ts.time() < datetime(2026, 1, 1, 9, 30).time())
        self.assertEqual(ctx.orb_15m_high, expected_high)
        self.assertEqual(ctx.orb_15m_low, expected_low)


class DataValidationTests(unittest.TestCase):
    def test_valid_fixture_has_no_issues(self) -> None:
        self.assertEqual(validate_bars(make_bars(days=1)), [])

    def test_bad_ohlc_mixed_sources_and_unsorted_are_flagged(self) -> None:
        bars = make_bars(days=1)
        bad = bars[5]
        bars[5] = OhlcvBar(bad.ts, bad.open, bad.low - D("1"), bad.low, bad.close, bad.volume, bad.data_source)
        self.assertTrue(any("inconsistent OHLC" in i for i in validate_bars(bars)))
        mixed = make_bars(days=1) + make_bars(days=1, source="REAL_ANGEL_ONE_HIST")
        self.assertTrue(any("mixed" in i for i in validate_bars(mixed)))
        unsorted = make_bars(days=1)
        unsorted[10], unsorted[11] = unsorted[11], unsorted[10]
        self.assertTrue(any("strictly increasing" in i for i in validate_bars(unsorted)))

    def test_csv_loader_requires_columns_and_offset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "a.csv"
            p.write_text("timestamp,open,high,low,close\n2026-12-02T09:15:00+05:30,1,1,1,1\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_ohlcv_csv(p)
            p.write_text("timestamp,open,high,low,close,volume,data_source\n"
                         "2026-12-02T09:15:00,1,1,1,1,10,SYNTHETIC_TEST_FIXTURE\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_ohlcv_csv(p)
            p.write_text("timestamp,open,high,low,close,volume,data_source\n"
                         "2026-12-02T09:15:00+05:30,1,1,1,1,10,SYNTHETIC_TEST_FIXTURE\n", encoding="utf-8")
            self.assertEqual(len(load_ohlcv_csv(p)), 1)


class BacktestTests(unittest.TestCase):
    def test_report_is_labelled_non_real_for_synthetic_data(self) -> None:
        r = run_intraday_backtest(symbol="RELIANCE", bars=make_bars(days=2), strategy_id="", evaluator=_alternating_evaluator())
        self.assertFalse(r["is_real_data"])
        self.assertTrue(str(r["label"]).startswith("NON-REAL"))
        self.assertIn("not evidence", str(r["disclaimer"]))

    def test_real_source_label(self) -> None:
        r = run_intraday_backtest(symbol="RELIANCE", bars=make_bars(days=1, source="REAL_ANGEL_ONE_HIST"),
                                  strategy_id="", evaluator=_alternating_evaluator())
        self.assertTrue(r["is_real_data"])
        self.assertEqual(r["label"], "REAL DATA")

    def test_trades_respect_invariants_and_risk_cap(self) -> None:
        r = run_intraday_backtest(symbol="RELIANCE", bars=make_bars(days=3), strategy_id="", evaluator=_alternating_evaluator())
        trades = r["trades"]
        self.assertGreater(len(trades), 0)
        for t in trades:
            self.assertLessEqual(t.entry_ts, t.exit_ts)
            self.assertEqual(t.entry_ts.date(), t.exit_ts.date())  # intraday only
            self.assertGreater(t.quantity, 0)
            self.assertLessEqual(t.initial_risk_inr, D("100000.00"))  # 1% of 1 crore
            self.assertIn(t.exit_reason, ("STOP_LOSS", "TARGET_HIT", "SESSION_CLOSE"))
            self.assertLess(t.net_pnl_inr, t.gross_pnl_inr + D("0.01"))  # charges never increase P&L

    def test_deterministic_across_runs(self) -> None:
        a = run_intraday_backtest(symbol="RELIANCE", bars=make_bars(days=2), strategy_id="", evaluator=_alternating_evaluator())
        b = run_intraday_backtest(symbol="RELIANCE", bars=make_bars(days=2), strategy_id="", evaluator=_alternating_evaluator())
        self.assertEqual(a["trades"], b["trades"])

    def test_no_look_ahead_trades_before_cutoff_are_unchanged(self) -> None:
        bars = make_bars(days=3)
        full = run_intraday_backtest(symbol="RELIANCE", bars=bars, strategy_id="", evaluator=_alternating_evaluator())["trades"]
        cut = 2 * 375 + 100
        cutoff = bars[cut - 1].ts
        part = run_intraday_backtest(symbol="RELIANCE", bars=bars[:cut], strategy_id="", evaluator=_alternating_evaluator())["trades"]
        full_before = [t for t in full if t.exit_ts < cutoff]
        part_before = [t for t in part if t.exit_ts < cutoff]
        self.assertGreater(len(full_before), 0)
        self.assertEqual(full_before, part_before)

    def test_registry_strategy_runs_end_to_end(self) -> None:
        r = run_intraday_backtest(symbol="RELIANCE", bars=make_bars(days=2), strategy_id="KULLAMAGI_ORB")
        self.assertIn("metrics", r)

    def test_unknown_strategy_rejected(self) -> None:
        with self.assertRaises(KeyError):
            run_intraday_backtest(symbol="RELIANCE", bars=make_bars(days=1), strategy_id="NOPE")


class MetricsTests(unittest.TestCase):
    def test_metrics_hand_computed(self) -> None:
        m = compute_metrics([_trade("100", 0), _trade("-50", 1), _trade("200", 2)], capital=D("10000000"))
        self.assertEqual(m["trades"], 3)
        self.assertEqual(m["net_pnl_inr"], "250.00")
        self.assertEqual(m["win_rate"], 0.6667)
        self.assertEqual(m["profit_factor"], 6.0)
        self.assertEqual(m["expectancy_inr"], "83.33")
        self.assertEqual(m["max_drawdown_inr"], "50.00")
        self.assertEqual(m["recovery_factor"], 5.0)
        self.assertEqual(m["max_consecutive_wins"], 1)
        self.assertEqual(m["max_consecutive_losses"], 1)

    def test_empty_metrics_do_not_divide_by_zero(self) -> None:
        m = compute_metrics([])
        self.assertEqual(m["trades"], 0)
        self.assertIsNone(m["profit_factor"])

    def test_walk_forward_partitions_all_trades(self) -> None:
        trades = [_trade(str(i), i) for i in range(10)]
        folds = walk_forward_stability(trades, folds=4)
        self.assertEqual(sum(f["metrics"]["trades"] for f in folds), 10)
        self.assertLessEqual(len(folds), 4)

    def test_bootstrap_is_seeded_and_ordered(self) -> None:
        trades = [_trade(str(x), i) for i, x in enumerate([100, -50, 200, -30, 80])]
        a = monte_carlo_trade_bootstrap(trades, sims=200, seed=1)
        b = monte_carlo_trade_bootstrap(trades, sims=200, seed=1)
        self.assertEqual(a, b)
        self.assertLessEqual(a["final_equity_p5"], a["final_equity_p50"])
        self.assertLessEqual(a["final_equity_p50"], a["final_equity_p95"])
        self.assertIsNone(monte_carlo_trade_bootstrap([]))


if __name__ == "__main__":
    unittest.main()
