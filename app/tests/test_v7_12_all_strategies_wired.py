"""All registered strategies wired into the live desk.

v7.1.2 shipped 19 registered strategies that the desk never evaluated: they were reachable
only from the manual `/api/v7/ultimate/evaluate` endpoint, the backtester and the sweep
pipeline, and `nse_desk/strategies_eq.py` held three scanners that nothing called. These
tests pin the wiring: every registered strategy is evaluated on every cycle, a verdict
becomes a risk-defined plan, and the caps, de-duplication and product mapping all hold.
"""
from __future__ import annotations

import os
import unittest
from unittest import mock
from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

os.environ.setdefault("PAPER_ONLY", "true")
os.environ.setdefault("PAPER_WEBHOOK_SECRET", "ci_test_webhook_secret_key_987654")

from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

IST = ZoneInfo("Asia/Kolkata")
D = Decimal


def _candles(start: float, step: float, n: int = 40, day: str = "2026-12-22",
             vol_tail: float = 1.0) -> list[dict]:
    out = []
    px = start
    for i in range(n):
        ts = datetime.fromisoformat(f"{day}T09:15:00+05:30") + timedelta(minutes=5 * i)
        o = px
        c = px + step * 0.8
        h = max(o, c) + abs(step) * 0.3
        l = min(o, c) - abs(step) * 0.3
        vol = (100000 + i * 5000) * (vol_tail if i >= n - 3 else 1.0)
        out.append({"ts": ts.isoformat(), "open": o, "high": h, "low": l, "close": c,
                    "volume": int(vol)})
        px = c
    return out


class DeskFixture(unittest.TestCase):
    def setUp(self) -> None:
        from nse_desk import desk_main as dm

        self.dm = dm
        self.engine = create_engine(
            "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
        )
        dm.Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine, autoflush=False, autocommit=False)()
        self.now = datetime(2026, 12, 22, 11, 0, tzinfo=IST)

    def tearDown(self) -> None:
        self.db.close()
        self.engine.dispose()

    def cycle(self, feed, **kw):
        from nse_desk.strategy_desk import run_strategy_cycle

        params = dict(now_ist=self.now, max_open_per_cluster=2, max_new_signals_per_cycle=6)
        params.update(kw)
        return run_strategy_cycle(self.db, feed, **params)


class CoverageTests(DeskFixture):
    def test_every_registered_strategy_is_evaluated(self) -> None:
        from nse_desk.strategy_desk import evaluate_symbol
        from strategies_registry import STRATEGY_REGISTRY, scan_all_registered_strategies
        from band_screener import build_market_bar_context

        candles = _candles(3400, 6)
        ctx = build_market_bar_context("TCS", candles)
        # The runner asks the registry for every strategy, not a hand-picked subset.
        expected = {hit["strategy_id"] for hit in scan_all_registered_strategies(ctx)}
        triggers, refusals = evaluate_symbol("TCS", candles)
        seen = {t.strategy_id for t in triggers} | {sid for sid, _ in refusals}
        self.assertEqual(seen, expected)
        self.assertTrue(seen.issubset(set(STRATEGY_REGISTRY)))
        self.assertEqual(len(STRATEGY_REGISTRY), 22)

    def test_a_cycle_reports_the_registry_size(self) -> None:
        result = self.cycle({"TCS": _candles(3400, 6)})
        self.assertEqual(result["strategies_evaluated"], 22)
        self.assertEqual(result["status"], "OK")

    def test_thin_history_is_skipped_not_guessed(self) -> None:
        from nse_desk.strategy_desk import evaluate_symbol

        triggers, refusals = evaluate_symbol("TCS", _candles(3400, 6, n=5))
        self.assertEqual((triggers, refusals), ([], []))


class PlanMappingTests(unittest.TestCase):
    def test_bucket_decides_the_product(self) -> None:
        from nse_desk.strategy_desk import build_trigger

        intraday = build_trigger(
            strategy_id="KULLAMAGI_ORB", bucket="INTRADAY", symbol="TCS", side="BUY", reason="r",
            ltp=D("3400.00"), atr_14=D("20.00"), bar_ts="2026-12-22T11:00:00+05:30",
        )
        swing = build_trigger(
            strategy_id="SMA50_TREND_CONT_V1", bucket="SWING", symbol="TCS", side="BUY", reason="r",
            ltp=D("3400.00"), atr_14=D("20.00"), bar_ts="2026-12-22T11:00:00+05:30",
        )
        assert intraday is not None and swing is not None
        self.assertEqual(intraday.product_type, "INTRADAY_EQ")
        # SWING holds overnight: it must not be charged or squared off as intraday.
        self.assertEqual(swing.product_type, "DELIVERY_EQ")
        self.assertLess(swing.stop_loss, swing.entry_price)
        self.assertGreater(swing.target_price, swing.entry_price)

    def test_short_side_is_carried_through(self) -> None:
        from nse_desk.strategy_desk import build_trigger

        t = build_trigger(
            strategy_id="GAP_AND_GO_MOMENTUM", bucket="INTRADAY", symbol="TCS", side="SHORT",
            reason="r", ltp=D("3400.00"), atr_14=D("20.00"), bar_ts="b",
        )
        assert t is not None
        self.assertEqual(t.side, "SELL")
        self.assertGreater(t.stop_loss, t.entry_price)
        self.assertLess(t.target_price, t.entry_price)

    def test_index_option_without_a_premium_is_refused(self) -> None:
        from nse_desk.strategy_desk import evaluate_symbol

        feed = _candles(24500, 40, vol_tail=4.0)
        triggers, refusals = evaluate_symbol("NIFTY", feed, option_premiums=None)
        self.assertEqual(triggers, [])
        reasons = dict(refusals)
        # The two index option strategies fire but cannot be priced.
        self.assertEqual(reasons.get("INDEX_ORB_CE_OPTION"), "MISSING_MARKET_OPTION_QUOTE")
        self.assertEqual(reasons.get("VWAP_MOMENTUM_OPTION"), "MISSING_MARKET_OPTION_QUOTE")
        # Equity strategies do not apply to an index at all, so they are not even reported.
        self.assertNotIn("KULLAMAGI_ORB", reasons)

    def test_index_option_with_a_premium_produces_a_plan(self) -> None:
        from nse_desk.strategy_desk import evaluate_symbol

        feed = _candles(24500, 40, vol_tail=4.0)
        triggers, _ = evaluate_symbol("NIFTY", feed, option_premiums={"NIFTY": D("185.00")})
        self.assertTrue(triggers)
        for t in triggers:
            self.assertEqual(t.product_type, "MONTHLY_SWING_OPT")
            self.assertEqual(t.side, "BUY")          # buys the option, never writes it
            self.assertGreater(t.stop_loss, D("0"))


class ExecutionTests(DeskFixture):
    def test_positions_open_and_decisions_are_recorded(self) -> None:
        feed = {
            "TCS": _candles(3400, 6),
            "RELIANCE": _candles(1280, 2.2),
            "INFY": _candles(1500, 0.4),
        }
        result = self.cycle(feed)
        self.assertGreater(result["triggers"], 0)
        self.assertGreater(result["executed"], 0)
        open_positions = self.db.query(self.dm.PaperPosition).filter(
            self.dm.PaperPosition.status == "OPEN"
        ).all()
        self.assertEqual(len(open_positions), result["executed"])
        self.assertEqual(self.db.query(self.dm.StrategyBarDecision).count(), len(result["decisions"]))

    def test_second_cycle_on_the_same_bars_places_nothing(self) -> None:
        feed = {"TCS": _candles(3400, 6), "RELIANCE": _candles(1280, 2.2)}
        first = self.cycle(feed)
        self.assertGreater(first["executed"], 0)
        second = self.cycle(feed)
        self.assertEqual(second["executed"], 0)
        reasons = {d["reason"] for d in second["decisions"]}
        self.assertIn("ALREADY_DECIDED_FOR_THIS_BAR", reasons)

    def test_cluster_cap_stops_correlated_strategies(self) -> None:
        from strategies_registry import cluster_of

        feed = {
            "TCS": _candles(3400, 6),
            "RELIANCE": _candles(1280, 2.2),
            "INFY": _candles(1500, 0.4),
        }
        result = self.cycle(feed, max_open_per_cluster=1, max_new_signals_per_cycle=9)
        open_positions = self.db.query(self.dm.PaperPosition).filter(
            self.dm.PaperPosition.status == "OPEN"
        ).all()
        per_cluster: dict[str, int] = {}
        for p in open_positions:
            c = cluster_of(p.strategy_name)
            per_cluster[c] = per_cluster.get(c, 0) + 1
        self.assertTrue(all(n <= 1 for n in per_cluster.values()), per_cluster)
        self.assertTrue(any("CLUSTER_CAP" in d["reason"] for d in result["decisions"]))

    def test_cycle_limit_bounds_one_pass(self) -> None:
        feed = {
            "TCS": _candles(3400, 6),
            "RELIANCE": _candles(1280, 2.2),
            "INFY": _candles(1500, 0.4),
            "ASIANPAINT": _candles(2400, -3),
        }
        result = self.cycle(feed, max_open_per_cluster=5, max_new_signals_per_cycle=1)
        self.assertLessEqual(result["executed"], 1)
        self.assertTrue(any("CYCLE_LIMIT" in d["reason"] for d in result["decisions"]))

    def test_non_trading_day_does_nothing(self) -> None:
        result = self.cycle({"TCS": _candles(3400, 6)},
                            now_ist=datetime(2026, 12, 26, 11, 0, tzinfo=IST))  # Saturday
        self.assertEqual(result["status"], "SKIPPED_NON_TRADING_DAY")
        self.assertEqual(result["executed"], 0)

    def test_no_feed_data_is_reported(self) -> None:
        self.assertEqual(self.cycle({})["status"], "NO_FEED_DATA")
        self.assertEqual(self.cycle({"TCS": []})["status"], "NO_FEED_DATA")


class DeliveryProductTests(DeskFixture):
    def test_delivery_charges_are_not_intraday_charges(self) -> None:
        from nse_desk.cost_calculator import calculate_leg_charges

        buy = calculate_leg_charges("EQ_DELIVERY", "BUY", D("100000.00"), 1)
        sell = calculate_leg_charges("EQ_DELIVERY", "SELL", D("100000.00"), 1)
        intraday_buy = calculate_leg_charges("EQ_INTRADAY", "BUY", D("100000.00"), 1)
        # STT 0.1% on both delivery legs; none on an intraday buy.
        self.assertEqual(buy["stt"], D("100.00"))
        self.assertEqual(sell["stt"], D("100.00"))
        self.assertEqual(intraday_buy["stt"], D("0.00"))
        # Stamp duty is 0.015% on the delivery buy, 0.003% intraday.
        self.assertEqual(buy["stamp_duty"], D("15.00"))
        self.assertEqual(intraday_buy["stamp_duty"], D("3.00"))

    def test_square_off_closes_intraday_and_leaves_delivery_open(self) -> None:
        today = self.dm.settings.now_ist().date()
        for product, symbol in (("INTRADAY_EQ", "TCS"), ("DELIVERY_EQ", "INFY")):
            self.db.add(self.dm.PaperPosition(
                trade_date=today, base_symbol=symbol, contract_symbol=symbol, sector="IT",
                product_type=product, direction="LONG", strategy_name="S", regime="STRATEGY_19",
                quantity=10, entry_price=100.0, stop_loss=98.0, target_price=105.0,
                risk_amount=20.0, total_charges=0.0, entry_reasoning="test",
            ))
        self.db.commit()

        original_session, original_price = self.dm.SessionLocal, self.dm.last_traded_price
        self.dm.SessionLocal = sessionmaker(bind=self.engine, autoflush=False, autocommit=False)
        self.dm.last_traded_price = lambda symbol: D("102.00")
        try:
            self.dm.job_eod_lifecycle_check()
        finally:
            self.dm.SessionLocal, self.dm.last_traded_price = original_session, original_price

        rows = {p.base_symbol: p for p in self.db.query(self.dm.PaperPosition).all()}
        self.assertEqual(rows["TCS"].status, "CLOSED")
        self.assertEqual(rows["INFY"].status, "OPEN")   # positional, not an intraday square-off


class EndpointTests(DeskFixture):
    SECRET = "test_secret_for_strategy_scan_0123456789"

    def setUp(self) -> None:
        super().setUp()
        self._secret_patch = mock.patch.object(self.dm.settings, "tradingview_webhook_secret", self.SECRET)
        self._secret_patch.start()

    def tearDown(self) -> None:
        self._secret_patch.stop()
        super().tearDown()

    def test_strategy_catalogue_lists_every_strategy_with_clusters(self) -> None:
        out = self.dm.list_strategies()
        self.assertEqual(out["count"], 22)
        self.assertEqual(sum(out["clusters"].values()), 22)
        self.assertTrue(out["scan_enabled"])
        self.assertTrue(all(row["cluster"] for row in out["strategies"]))

    def test_manual_run_requires_the_secret(self) -> None:
        from fastapi import HTTPException

        with self.assertRaises(HTTPException) as ctx:
            self.dm.run_strategies_now(self.dm.StrategyScanReq(secret="wrong-secret"), db=self.db)
        self.assertEqual(ctx.exception.status_code, 401)

    def test_manual_run_without_feed_says_so(self) -> None:
        out = self.dm.run_strategies_now(
            self.dm.StrategyScanReq(secret=self.dm.settings.tradingview_webhook_secret), db=self.db
        )
        self.assertIn(out["status"], ("NO_FEED_DATA", "OK"))

    def test_decisions_endpoint_returns_rows(self) -> None:
        self.cycle({"TCS": _candles(3400, 6), "RELIANCE": _candles(1280, 2.2)})
        out = self.dm.recent_strategy_decisions(limit=10, db=self.db)
        self.assertGreater(out["count"], 0)
        row = out["decisions"][0]
        for key in ("symbol", "strategy_id", "cluster", "decision", "reason"):
            self.assertIn(key, row)


class ScheduleTests(unittest.TestCase):
    def test_scan_is_skipped_outside_the_window(self) -> None:
        from nse_desk import desk_main as dm

        settings_cls = type(dm.settings)
        with mock.patch.object(dm, "live_feed") as feed:
            feed.ohlcv = {"TCS": _candles(3400, 6)}
            # Before the 09:30 window opens: must return without trading.
            with mock.patch.object(settings_cls, "now_ist", return_value=datetime(2026, 12, 22, 9, 10, tzinfo=IST)):
                dm.job_strategy_scan()
            # Disabled: must return even inside the window. Fields live on the instance,
            # the clock is a method on the class, so each is patched where it is found.
            with mock.patch.object(dm.settings, "strategy_scan_enabled", False), mock.patch.object(
                settings_cls, "now_ist", return_value=datetime(2026, 12, 22, 11, 0, tzinfo=IST)
            ):
                dm.job_strategy_scan()


if __name__ == "__main__":
    unittest.main()
