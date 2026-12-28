"""The v7.1.6 strategy library, integrated.

The library replaced the hand-written strategies: 19 library strategies (six of which keep
the ids the desk already traded) plus the three index-option strategies = 22. These tests pin
the integration points that make that safe: the id mapping, the adapter that feeds a
`MarketBarContext` to a library strategy, the plan passthrough, and the two strategies that
price themselves off the underlying rather than an option premium.
"""
from __future__ import annotations

import os
import unittest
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


def _candles(start: float, step: float, n: int = 40, vol_tail: float = 1.0) -> list[dict]:
    out = []
    px = start
    for i in range(n):
        ts = datetime.fromisoformat("2026-12-22T09:15:00+05:30") + timedelta(minutes=5 * i)
        o = px
        c = px + step * 0.8
        h = max(o, c) + abs(step) * 0.3
        l = min(o, c) - abs(step) * 0.3
        vol = (100000 + i * 5000) * (vol_tail if i >= n - 3 else 1.0)
        out.append({"ts": ts.isoformat(), "open": o, "high": h, "low": l, "close": c, "volume": int(vol)})
        px = c
    return out


class RegistryShapeTests(unittest.TestCase):
    def test_registry_holds_22_strategies(self) -> None:
        from strategies_registry import STRATEGY_REGISTRY

        self.assertEqual(len(STRATEGY_REGISTRY), 22)

    def test_historical_ids_are_preserved(self) -> None:
        from strategies_registry import LIB_ID_MAP, STRATEGY_REGISTRY

        self.assertEqual(len(LIB_ID_MAP), 6)
        for historical in LIB_ID_MAP.values():
            self.assertIn(historical, STRATEGY_REGISTRY)
        # The library's own id must not leak into the registry as a second entry.
        for library_id in LIB_ID_MAP:
            self.assertNotIn(library_id, STRATEGY_REGISTRY)

    def test_index_options_survive_the_replacement(self) -> None:
        from strategies_registry import STRATEGY_REGISTRY

        for sid in ("INDEX_ORB_CE_OPTION", "INDEX_ORB_PE_OPTION", "VWAP_MOMENTUM_OPTION"):
            self.assertIn(sid, STRATEGY_REGISTRY)
            self.assertEqual(STRATEGY_REGISTRY[sid].default_bucket, "OPTIONS")

    def test_every_strategy_is_clustered(self) -> None:
        from strategies_registry import STRATEGY_CLUSTERS, STRATEGY_REGISTRY

        self.assertEqual(set(STRATEGY_REGISTRY), set(STRATEGY_CLUSTERS))

    def test_superseded_modules_are_gone(self) -> None:
        from pathlib import Path

        strat_dir = Path(__file__).resolve().parents[1] / "strategies"
        for retired in ("alpha_i_leadership", "clean_block_absorption", "ema_stack_continuation",
                        "high_rvol_expansion", "vwap_band_bounce", "swing_20ema_trend"):
            self.assertFalse((strat_dir / f"{retired}.py").exists(), retired)
        for kept in ("index_orb_ce_option", "index_orb_pe_option", "vwap_momentum_option",
                     "library", "base", "intraday_champions"):
            self.assertTrue((strat_dir / f"{kept}.py").exists(), kept)


class AdapterTests(unittest.TestCase):
    def _ctx(self, **overrides):
        from strategies_registry import MarketBarContext

        base = dict(
            symbol="TCS", sector="IT", timestamp=datetime.now(IST),
            ltp=D("3500.00"), open_price=D("3480.00"), high_price=D("3512.00"), low_price=D("3475.00"),
            prev_close=D("3470.00"), ema_20=D("3480.00"), ema_50=D("3450.00"), sma_25=D("3478.00"),
            vwap=D("3490.00"), orb_15m_high=D("3495.00"), orb_15m_low=D("3455.00"), adx_14=D("26.00"),
            rsi_14=D("63.00"), atr_14=D("30.00"), rvol=D("2.30"), alpha_score=D("80.00"),
            breadth_adv_dec_ratio=D("1.60"), ema_9=D("3492.00"), sma_50=D("3450.00"),
            bb_upper=D("3520.00"), bb_lower=D("3440.00"), avg_volume_20=D("1000000"),
            iv_rank=D("50"),
        )
        base.update(overrides)
        return MarketBarContext(**base)

    def test_bar_is_adapted_to_the_library_context(self) -> None:
        from strategies_registry import to_market_context

        market = to_market_context(self._ctx())
        self.assertIsNotNone(market)
        assert market is not None
        self.assertEqual(market.close, D("3500.00"))
        self.assertEqual(market.ema_9, D("3492.00"))
        self.assertEqual(market.bb_upper, D("3520.00"))

    def test_missing_inputs_make_the_strategy_decline(self) -> None:
        from strategies_registry import to_market_context

        self.assertIsNone(to_market_context(self._ctx(bb_upper=D("0"))))
        self.assertIsNone(to_market_context(self._ctx(avg_volume_20=D("0"))))

    def test_duck_typed_bar_does_not_crash_the_scan(self) -> None:
        from types import SimpleNamespace

        from strategies_registry import scan_all_19_strategies

        # A caller passing the wrong object must get no signals, not an exception.
        self.assertEqual(scan_all_19_strategies(SimpleNamespace(symbol="TCS", ltp=D("100"))), [])

    def test_library_verdict_is_a_buy_with_a_reason(self) -> None:
        from strategies_registry import STRATEGY_REGISTRY

        # Raschke needs ADX >= 30 with the price pulling back into the 20-EMA.
        ok, side, reason = STRATEGY_REGISTRY["RASCHKE_ADX_PULLBACK"].evaluator(self._ctx(adx_14=D("32")))
        self.assertTrue(ok)
        self.assertEqual(side, "BUY")
        self.assertTrue(reason)


class PlanPassthroughTests(unittest.TestCase):
    def test_strategy_supplies_its_own_stop_and_target(self) -> None:
        from strategies_registry import STRATEGY_REGISTRY

        ctx = AdapterTests()._ctx()
        ok, side, _ = STRATEGY_REGISTRY["KULLAMAGI_ORB"].evaluator(ctx)
        self.assertTrue(ok)
        self.assertEqual(side, "BUY")

        scan = {h["strategy_id"]: h for h in __import__("strategies_registry").scan_all_19_strategies(ctx)}
        row = scan["KULLAMAGI_ORB"]
        for key in ("entry_price", "stop_loss", "target_price", "confidence"):
            self.assertIn(key, row)
        self.assertLess(float(row["stop_loss"]), float(row["entry_price"]))
        self.assertGreater(float(row["target_price"]), float(row["entry_price"]))

    def test_desk_uses_the_supplied_plan(self) -> None:
        from nse_desk.strategy_desk import build_trigger

        trigger = build_trigger(
            strategy_id="KULLAMAGI_ORB", bucket="INTRADAY", symbol="TCS", side="BUY", reason="r",
            ltp=D("3500.00"), atr_14=D("30.00"), bar_ts="b",
            signal_plan=(D("3500.00"), D("3470.00"), D("3590.00")),
        )
        assert trigger is not None
        self.assertEqual(trigger.stop_loss, D("3470.00"))
        self.assertEqual(trigger.target_price, D("3590.00"))

    def test_without_a_plan_the_generic_atr_plan_is_used(self) -> None:
        from nse_desk.strategy_desk import build_trigger

        trigger = build_trigger(
            strategy_id="INDEX_ORB_CE_OPTION", bucket="INTRADAY", symbol="TCS", side="BUY", reason="r",
            ltp=D("3500.00"), atr_14=D("30.00"), bar_ts="b",
        )
        assert trigger is not None
        # 1.25 x ATR stop, 2R target, from build_equity_trade_plan
        self.assertLess(trigger.stop_loss, D("3500.00"))
        self.assertGreater(trigger.target_price, D("3500.00"))


class SpotPricedProxyTests(unittest.TestCase):
    """The two library "options" strategies price off the underlying; they must not be
    treated as option premiums."""

    def test_proxies_run_on_the_equity_book(self) -> None:
        from strategies_registry import STRATEGY_REGISTRY

        for sid in ("OPT_HIGH_IV_CONDOR_V1", "OPT_LOW_IV_BREAKOUT_V1"):
            self.assertEqual(STRATEGY_REGISTRY[sid].default_bucket, "INTRADAY", sid)

    def test_neutral_iv_rank_leaves_them_inert(self) -> None:
        from strategies_registry import STRATEGY_REGISTRY

        ctx = AdapterTests()._ctx(iv_rank=D("50"))
        for sid in ("OPT_HIGH_IV_CONDOR_V1", "OPT_LOW_IV_BREAKOUT_V1"):
            ok, _, _ = STRATEGY_REGISTRY[sid].evaluator(ctx)
            self.assertFalse(ok, sid)

    def test_high_iv_rank_activates_the_condor_proxy(self) -> None:
        from strategies_registry import STRATEGY_REGISTRY

        ctx = AdapterTests()._ctx(iv_rank=D("70"), adx_14=D("15"))
        ok, side, _ = STRATEGY_REGISTRY["OPT_HIGH_IV_CONDOR_V1"].evaluator(ctx)
        self.assertTrue(ok)
        self.assertEqual(side, "SELL")


class IndicatorTests(unittest.TestCase):
    def test_builder_supplies_the_library_inputs(self) -> None:
        from band_screener import build_market_bar_context

        ctx = build_market_bar_context("TCS", _candles(3400, 6))
        self.assertGreater(ctx.ema_9, D("0"))
        self.assertGreater(ctx.sma_50, D("0"))
        self.assertGreater(ctx.bb_upper, ctx.bb_lower)
        self.assertGreater(ctx.avg_volume_20, D("0"))
        # No IV feed exists, so the rank stays neutral rather than being invented.
        self.assertEqual(ctx.iv_rank, D("50"))

    def test_short_history_still_produces_a_usable_bar(self) -> None:
        from band_screener import build_market_bar_context

        ctx = build_market_bar_context("TCS", _candles(3400, 6, n=12))
        self.assertGreater(ctx.bb_upper, D("0"))
        self.assertGreater(ctx.avg_volume_20, D("0"))


class CycleTests(unittest.TestCase):
    def setUp(self) -> None:
        from nse_desk import desk_main as dm

        self.dm = dm
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        dm.Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine, autoflush=False, autocommit=False)()

    def tearDown(self) -> None:
        self.db.close()
        self.engine.dispose()

    def test_a_cycle_places_library_plans(self) -> None:
        from nse_desk.strategy_desk import run_strategy_cycle

        result = run_strategy_cycle(
            self.db,
            {"TCS": _candles(3400, 6), "RELIANCE": _candles(1280, 2.2)},
            now_ist=datetime(2026, 12, 22, 11, 0, tzinfo=IST),
            max_new_signals_per_cycle=6,
        )
        self.assertEqual(result["strategies_evaluated"], 22)
        self.assertGreater(result["executed"], 0)
        positions = self.db.query(self.dm.PaperPosition).filter(self.dm.PaperPosition.status == "OPEN").all()
        self.assertTrue(positions)
        for p in positions:
            self.assertNotEqual(p.stop_loss, p.entry_price)
            self.assertGreater(abs(p.target_price - p.entry_price), 0)


if __name__ == "__main__":
    unittest.main()
