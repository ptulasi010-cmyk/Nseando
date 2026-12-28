"""Operator controls: the audited resets the review asked for.

The risk controls were correct but unreachable: `reset_kill_switch()` and
`clear_strategy_pause()` existed as Python methods with no endpoint, so a latched halt
could only be cleared by editing a file. These tests pin the endpoints and the audit trail.
"""
from __future__ import annotations

import os
import tempfile
import unittest
from decimal import Decimal

os.environ.setdefault("PAPER_ONLY", "true")
os.environ.setdefault("PAPER_WEBHOOK_SECRET", "ci_test_webhook_secret_key_987654")
os.environ.setdefault("PAPER_ADMIN_TOKEN", "test_admin_token_0123456789abcdef")
# The reset endpoints persist risk state and write an audit row; keep both out of the tree.
_TMP = tempfile.mkdtemp(prefix="node709_operator_test_")
os.environ["LIFECYCLE_STATE_PATH"] = os.path.join(_TMP, "lifecycle_state.json")
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(_TMP, 'paper_desk.db')}"

from datetime import date  # noqa: E402

D = Decimal


class KillSwitchResetTests(unittest.TestCase):
    def setUp(self) -> None:
        from risk_engine import PortfolioLedger

        self.ledger = PortfolioLedger(peak_equity_inr=D("11000000.00"), equity_inr=D("10000000.00"))

    def test_drawdown_halt_needs_a_deliberate_reset(self) -> None:
        self.assertTrue(self.ledger.kill_switch_triggered)
        self.assertIn("PEAK_DRAWDOWN_HALT", self.ledger.kill_switch_reason())
        self.ledger.reset_kill_switch("reviewed with the desk")
        self.assertFalse(self.ledger.kill_switch_triggered)
        self.assertEqual(self.ledger.kill_switch_reason(), "OK")

    def test_reset_survives_a_round_trip_through_state(self) -> None:
        from risk_engine import PortfolioLedger

        self.ledger.reset_kill_switch("reviewed")
        restored = PortfolioLedger.from_dict(self.ledger.to_dict())
        self.assertFalse(restored.kill_switch_triggered)


class StrategyUnpauseTests(unittest.TestCase):
    def test_unpause_clears_the_shadow_flag(self) -> None:
        from risk_engine import PortfolioLedger
        from risk_limits import STRATEGY_PAUSE_WINDOW

        ledger = PortfolioLedger()
        for _ in range(STRATEGY_PAUSE_WINDOW):
            ledger.record_trade_outcome("BB_MEAN_REV_V1", False, D("-100.00"))
        self.assertTrue(ledger.is_strategy_paused("BB_MEAN_REV_V1"))
        ledger.clear_strategy_pause("BB_MEAN_REV_V1")
        self.assertFalse(ledger.is_strategy_paused("BB_MEAN_REV_V1"))
        self.assertEqual(ledger.paused_strategies, set())


class ResetEndpointTests(unittest.TestCase):
    """The endpoints themselves, exercised as the operator would call them."""

    def setUp(self) -> None:
        import main as app_main
        import importlib

        self.main = importlib.reload(app_main)
        self.main.desk.stabilizer.reset_kill_switch("test setup")
        self.main.desk.stabilizer.halt_manually("test halt")

    def test_reset_endpoint_clears_the_halt_and_audits(self) -> None:
        self.assertTrue(self.main.desk.stabilizer.kill_switch_triggered)
        out = self.main.reset_kill_switch(self.main.RiskResetReq(reason="cleared after review"))
        self.assertEqual(out["status"], "RESET")
        self.assertFalse(out["after"]["kill_switch_triggered"])
        self.assertFalse(self.main.desk.stabilizer.kill_switch_triggered)

    def test_reset_requires_a_real_reason(self) -> None:
        from pydantic import ValidationError

        with self.assertRaises(ValidationError):
            self.main.RiskResetReq(reason="short")

    def test_unpause_endpoint_returns_the_paused_set(self) -> None:
        self.main.desk.stabilizer.paused_strategies.add("KULLAMAGI_ORB")
        out = self.main.unpause_strategy("kullamagi_orb", self.main.RiskResetReq(reason="earned another look"))
        self.assertEqual(out["status"], "UNPAUSED")
        self.assertEqual(out["strategy_id"], "KULLAMAGI_ORB")
        self.assertTrue(out["was_paused"])
        self.assertNotIn("KULLAMAGI_ORB", out["paused_strategies"])

    def test_reset_routes_are_not_public(self) -> None:
        # Only these paths bypass the admin token; a risk reset must not be one of them.
        self.assertNotIn("/api/v5/risk/reset-kill-switch", self.main.PUBLIC_PATHS)
        self.assertNotIn("/api/v5/risk/strategies/X/unpause", self.main.PUBLIC_PATHS)


class NseDeskRiskTests(unittest.TestCase):
    """The NSE desk exposes its own guard state and a profit-lock reset."""

    def setUp(self) -> None:
        from unittest import mock

        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker
        from sqlalchemy.pool import StaticPool

        from nse_desk import desk_main as dm

        self.dm = dm
        self.secret = "test_secret_for_risk_reset_0123456789"
        self.patch = mock.patch.object(dm.settings, "tradingview_webhook_secret", self.secret)
        self.patch.start()
        # The real app creates the tables in its lifespan hook; a bare call does not, so the
        # endpoint gets its own in-memory book.
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        dm.Base.metadata.create_all(self.engine)
        self.factory = sessionmaker(bind=self.engine, autoflush=False, autocommit=False)
        self._orig_session = dm.SessionLocal
        dm.SessionLocal = self.factory
        dm.stabilizer.reset_session(dm.settings.now_ist().date())

    def tearDown(self) -> None:
        self.patch.stop()
        self.dm.SessionLocal = self._orig_session
        self.dm.stabilizer.reset_session(self.dm.settings.now_ist().date())
        self.engine.dispose()

    def test_profit_lock_reset_clears_the_floor(self) -> None:
        today = self.dm.settings.now_ist().date()
        self.dm.stabilizer.evaluate(D("200000"), 0, session_date=today)
        self.assertIsNotNone(self.dm.stabilizer.mtm_floor)
        out = self.dm.reset_profit_lock(self.dm.RiskResetReq(secret=self.secret, reason="manual unlock"))
        self.assertEqual(out["status"], "RESET")
        self.assertIsNone(self.dm.stabilizer.mtm_floor)
        self.assertEqual(self.dm.stabilizer.mtm_peak, D("0.00"))

    def test_profit_lock_reset_needs_the_secret(self) -> None:
        from fastapi import HTTPException

        with self.assertRaises(HTTPException) as ctx:
            self.dm.reset_profit_lock(self.dm.RiskResetReq(secret="wrong", reason="manual unlock"))
        self.assertEqual(ctx.exception.status_code, 401)

    def test_risk_state_reports_the_guard(self) -> None:
        out = self.dm.risk_state()
        for key in ("session_date", "calendar", "mtm_floor", "open_by_cluster",
                    "max_open_per_cluster", "strategies_registered", "strategy_scan_enabled"):
            self.assertIn(key, out)
        self.assertEqual(out["strategies_registered"], 22)


class WalkForwardGateTests(unittest.TestCase):
    """The pre-capital gate: the harness runs, so only the data is missing."""

    def _bars(self, sessions: int = 12, per_session: int = 30):
        from datetime import datetime, timedelta, time
        from zoneinfo import ZoneInfo

        from backtest_engine import OhlcvBar

        ist = ZoneInfo("Asia/Kolkata")
        out = []
        price = D("1000.00")
        day = date(2026, 9, 1)
        made = 0
        while made < sessions:
            if day.weekday() < 5:
                for b in range(per_session):
                    ts = datetime.combine(day, time(9, 15), tzinfo=ist) + timedelta(minutes=5 * b)
                    price = price + D("0.60")
                    out.append(OhlcvBar(ts=ts, open=price, high=price + 2, low=price - 2,
                                        close=price + 1, volume=10000, data_source="SYNTHETIC_TEST"))
                made += 1
            day = date.fromordinal(day.toordinal() + 1)
        return out

    def test_walk_forward_reports_per_fold_metrics(self) -> None:
        from backtest_engine import run_intraday_backtest, walk_forward_stability

        report = run_intraday_backtest(
            symbol="TCS", bars=self._bars(), strategy_id="GAP_AND_GO_MOMENTUM",
            lookback=20, evaluator=lambda ctx: (True, "BUY", "always"),
        )
        folds = walk_forward_stability(report["trades"], folds=4)
        self.assertTrue(folds)
        for fold in folds:
            self.assertIn("metrics", fold)
            self.assertIn("t_stat", fold["metrics"])

    def test_report_refuses_non_real_data_as_performance(self) -> None:
        from backtest_engine import run_intraday_backtest

        report = run_intraday_backtest(
            symbol="TCS", bars=self._bars(), strategy_id="GAP_AND_GO_MOMENTUM",
            lookback=20, evaluator=lambda ctx: (True, "BUY", "always"),
        )
        self.assertFalse(report["is_real_data"])
        self.assertIn("NON-REAL", report["label"])


if __name__ == "__main__":
    unittest.main()
