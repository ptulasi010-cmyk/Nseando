from __future__ import annotations

import sqlite3
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

from cost_and_tca import compute_nse_tca
from database import backup_sqlite_db, init_db, restore_sqlite_db
from guardrail_audit import audit_codebase_guardrails
from nifty200_universe import NIFTY_200_SYMBOLS
from risk_engine import CAPITAL_INR, compute_position_sizing, evaluate_market_regime
from setup_and_run import main as launcher_main
from strategies import ALL_STRATEGY_CLASSES
from strategies_registry import STRATEGY_REGISTRY
from tier_outcome_logger import TierOutcomeLogger, build_tier_outcome_rows


class TestV7InstitutionalUpgrade(unittest.TestCase):
    def test_01_guardrail_audit_clean(self):
        root = Path(__file__).resolve().parent.parent
        self.assertEqual(audit_codebase_guardrails(root), [])

    def test_02_all_registered_individual_strategies_intact(self):
        self.assertEqual(len(ALL_STRATEGY_CLASSES), 22)
        seen_ids = set()
        for cls in ALL_STRATEGY_CLASSES:
            inst = cls()
            self.assertNotIn(inst.strategy_id, seen_ids)
            seen_ids.add(inst.strategy_id)
            self.assertIn(inst.strategy_id, STRATEGY_REGISTRY)

        ctx = SimpleNamespace(
            symbol="NIFTY",
            ltp=Decimal("24500.00"),
            open_price=Decimal("24200.00"),
            high_price=Decimal("24550.00"),
            low_price=Decimal("24150.00"),
            prev_close=Decimal("24000.00"),
            ema_20=Decimal("24180.00"),
            ema_50=Decimal("23900.00"),
            sma_25=Decimal("26500.00"),
            vwap=Decimal("24100.00"),
            orb_15m_high=Decimal("24300.00"),
            orb_15m_low=Decimal("24050.00"),
            adx_14=Decimal("32.0"),
            rsi_14=Decimal("65.0"),
            atr_14=Decimal("250.00"),
            rvol=Decimal("2.5"),
            alpha_score=Decimal("90.0"),
            breadth_adv_dec_ratio=Decimal("2.1"),
            # Inputs the strategy library needs (v7.1.6).
            ema_9=Decimal("24260.00"),
            sma_50=Decimal("23900.00"),
            bb_upper=Decimal("24700.00"),
            bb_lower=Decimal("23900.00"),
            avg_volume_20=Decimal("1000000"),
            iv_rank=Decimal("50"),
        )
        for cls in ALL_STRATEGY_CLASSES:
            # The desk calls the registry evaluator, which adapts the bar for library
            # strategies; calling the class directly would pass the wrong context type.
            ok, side, reason = STRATEGY_REGISTRY[cls().strategy_id].evaluator(ctx)
            self.assertIsInstance(ok, bool)
            if ok:
                # A strategy that does not fire has no side to report; the old contract
                # returned one anyway, which meant nothing.
                self.assertIn(side, {"BUY", "SELL"})
                self.assertTrue(len(reason) > 0)

    def test_03_sqlite_wal_migrations_backup_and_restore(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            db_file = tmp_path / "inst_v7.db"
            Session = init_db(f"sqlite:///{db_file.as_posix()}")
            s = Session()
            s.close()

            conn = sqlite3.connect(str(db_file))
            mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
            migrations = conn.execute("SELECT version FROM schema_migration_history ORDER BY version").fetchall()
            conn.close()

            self.assertEqual(mode.lower(), "wal")
            self.assertEqual([m[0] for m in migrations], ["001_v7_initial_tables", "002_v7_wal_and_indexes"])

            snap = backup_sqlite_db(db_file, tmp_path / "backups")
            self.assertTrue(snap.exists())
            db_file.unlink()
            self.assertFalse(db_file.exists())
            restore_sqlite_db(snap, db_file)
            self.assertTrue(db_file.exists())

    def test_04_tier_outcome_logger_idempotency(self):
        tca = compute_nse_tca(
            segment="EQUITY_INTRADAY",
            side="BUY",
            entry_price=Decimal("1000.00"),
            exit_price=Decimal("1080.00"),
            quantity=100,
        )
        rows = build_tier_outcome_rows(
            trade_id="TRD-V7-001",
            symbol="RELIANCE",
            strategy_id="KULLAMAGI_ORB",
            side="LONG",
            entry_price=Decimal("1000.00"),
            stop_price=Decimal("960.00"),
            quantity=100,
            estimated_charges=tca.total_charges_and_slippage_inr,
        )
        self.assertEqual(len(rows), 6)
        with tempfile.TemporaryDirectory() as tmp:
            logger = TierOutcomeLogger(Path(tmp) / "tiers.db")
            self.assertEqual(logger.log_rows(rows), 6)
            self.assertEqual(logger.log_rows(rows), 0)

    def test_05_capital_risk_and_launcher_validate_config(self):
        self.assertEqual(CAPITAL_INR, Decimal("10000000.00"))
        regime = evaluate_market_regime(india_vix=Decimal("13.5"), nifty_intraday_drawdown_pct=Decimal("0.1"))
        sz = compute_position_sizing(
            symbol="INFY",
            side="BUY",
            entry_price=Decimal("1500.00"),
            stop_price=Decimal("1470.00"),
            atr_pct=Decimal("1.4"),
            regime=regime,
        )
        self.assertIsNotNone(sz)
        assert sz is not None
        self.assertEqual(sz.risk_amount_inr, Decimal("100000.00"))
        import setup_and_run
        from unittest import mock
        project_root = Path(__file__).resolve().parents[1]
        project_env, project_data = project_root / ".env", project_root / "data"
        env_before, data_before = project_env.exists(), project_data.exists()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            patches = {
                "ENV_FILE": root / ".env",
                "DATA_DIR": root / "data",
                "DEFAULT_DB": root / "data" / "test.db",
                "PID_FILE": root / "data" / "v7_server.pid",
                "BACKUP_DIR": root / "backups",
            }
            with mock.patch.multiple(setup_and_run, **patches):
                rc = launcher_main(["--allow-non-312", "validate-config"])
        self.assertEqual((project_env.exists(), project_data.exists()), (env_before, data_before))
        self.assertEqual(rc, 0)
        self.assertEqual(len(NIFTY_200_SYMBOLS), 200)


if __name__ == "__main__":
    unittest.main()
