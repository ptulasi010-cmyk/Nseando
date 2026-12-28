"""Production-readiness regression & negative boundary tests for Node709 v7.2.0."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import hmac
from pathlib import Path
import tempfile
import unittest
import warnings

from angel_one_adapter import AngelOneChainAdapter, AngelOneConfig
from guardrail_audit import audit_codebase_guardrails
from nse_desk.stabilizer import FeedHeartbeatGuard
from risk_engine import PortfolioStabilizer as RiskEngineStabilizer
from security_hardening import (
    SeenSignatureCache,
    SlidingWindowRateLimiter,
    validate_strong_secret,
    verify_timestamped_webhook_signature,
)
from tier_outcome_logger import TierOutcomeLogger, TierOutcomeRecord
import ultimate_runtime
import version as app_version


class ProductionReadinessV720Tests(unittest.TestCase):
    def test_01_version_metadata_is_v720(self) -> None:
        self.assertEqual(app_version.__version__, "7.2.0")
        self.assertEqual(app_version.APP_VERSION, "v7.2.0")
        self.assertEqual(app_version.SEMVER, "7.2.0")

    def test_02_durable_replay_cache_survives_process_restart(self) -> None:
        secret = "prod_test_strong_secret_key_9876543210_xyz"
        body = b'{"symbol":"RELIANCE","side":"BUY"}'
        ts = 1766910000
        sig = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()

        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "security_state.sqlite"
            cache_run1 = SeenSignatureCache(ttl_seconds=300, db_path=db_file)
            ok1, code1 = verify_timestamped_webhook_signature(
                raw_body=body,
                secret=secret,
                signature_hex=sig,
                timestamp_header=str(ts),
                now_epoch=ts + 2,
                replay_cache=cache_run1,
            )
            self.assertTrue(ok1)
            self.assertEqual(code1, "OK")

            cache_run2 = SeenSignatureCache(ttl_seconds=300, db_path=db_file)
            ok2, code2 = verify_timestamped_webhook_signature(
                raw_body=body,
                secret=secret,
                signature_hex=sig,
                timestamp_header=str(ts),
                now_epoch=ts + 5,
                replay_cache=cache_run2,
            )
            self.assertFalse(ok2)
            self.assertEqual(code2, "REPLAY_DETECTED")

    def test_03_durable_rate_limiter_persists_across_instances(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "rl_state.sqlite"
            rl1 = SlidingWindowRateLimiter(max_requests=2, window_seconds=60.0, db_path=db_file)
            self.assertTrue(rl1.allow("client-a", now_ts=1000.0))
            self.assertTrue(rl1.allow("client-a", now_ts=1005.0))

            rl2 = SlidingWindowRateLimiter(max_requests=2, window_seconds=60.0, db_path=db_file)
            self.assertFalse(rl2.allow("client-a", now_ts=1010.0))
            self.assertTrue(rl2.allow("client-a", now_ts=1065.0))

    def test_04_strong_secret_validator_rejects_weak_and_placeholder_values(self) -> None:
        for bad in ["", "short_secret", "changeme_please_make_this_long_enough_1234", "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"]:
            ok, _ = validate_strong_secret(bad)
            self.assertFalse(ok, f"Expected rejection for secret: {bad!r}")
        ok, code = validate_strong_secret("N709_Prod_Strong_Key_9f8e7d6c5b4a3210_XYZ")
        self.assertTrue(ok)
        self.assertEqual(code, "OK")

    def test_05_paper_only_negative_broker_execution_boundary(self) -> None:
        issues = audit_codebase_guardrails(Path(__file__).resolve().parents[1])
        self.assertEqual(issues, [])
        adapter = AngelOneChainAdapter(AngelOneConfig(api_key="", client_code="", password_or_mpin="", totp_secret=""))
        for forbidden in ("placeOrder", "modifyOrder", "cancelOrder", "place_order", "modify_order", "cancel_order"):
            self.assertFalse(hasattr(adapter, forbidden), f"Forbidden live order method present: {forbidden}")

    def test_06_stale_feed_rejection_guard(self) -> None:
        guard = FeedHeartbeatGuard(max_stale_seconds=30)
        t0 = datetime(2026, 12, 28, 10, 0, 0, tzinfo=timezone.utc)
        guard.beat(t0)
        ok_fresh, _ = guard.is_healthy(t0 + timedelta(seconds=10))
        ok_stale, reason_stale = guard.is_healthy(t0 + timedelta(seconds=45))
        self.assertTrue(ok_fresh)
        self.assertFalse(ok_stale)
        self.assertIn("STALE", reason_stale)

    def test_07_kill_switch_session_cooldown_and_roll_day(self) -> None:
        stab = RiskEngineStabilizer()
        d1 = date(2026, 12, 28)
        d2 = date(2026, 12, 29)
        stab.roll_day(d1)
        for _ in range(3):
            stab.record_strategy_outcome("KULLAMAGI_ORB", False)
        self.assertTrue(stab.kill_switch_triggered)
        self.assertFalse(stab.can_open("IT", Decimal("100000.00")))
        stab.roll_day(d2)
        self.assertFalse(stab.kill_switch_triggered)
        self.assertTrue(stab.can_open("IT", Decimal("100000.00")))

    def test_08_zero_sqlite_resource_warnings_on_runtime_and_logger(self) -> None:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", ResourceWarning)
            with tempfile.TemporaryDirectory() as tmp:
                db1 = Path(tmp) / "ultimate.sqlite"
                cls_name = next((n for n in dir(ultimate_runtime) if n.endswith("Runtime")), None)
                if cls_name:
                    getattr(ultimate_runtime, cls_name)(db_path=db1)
                    self.assertTrue(db1.exists())

                db2 = Path(tmp) / "tiers.sqlite"
                logger = TierOutcomeLogger(db_path=db2)
                row = TierOutcomeRecord(
                    trade_id="T-720-1",
                    symbol="TCS",
                    strategy_id="KULLAMAGI_ORB",
                    side="BUY",
                    tier_label="1R2",
                    rr_multiple=Decimal("2.00"),
                    entry_price=Decimal("4000.00"),
                    stop_price=Decimal("3960.00"),
                    target_price=Decimal("4080.00"),
                    quantity=10,
                    gross_pnl=Decimal("800.00"),
                    estimated_charges=Decimal("22.50"),
                    net_pnl=Decimal("777.50"),
                    outcome_status="TARGET_HIT",
                )
                self.assertEqual(logger.log_rows([row]), 1)
                self.assertEqual(logger.log_rows([row]), 0)
            rw = [w for w in caught if issubclass(w.category, ResourceWarning)]
            self.assertEqual(rw, [], f"Unexpected ResourceWarnings: {rw}")


if __name__ == "__main__":
    unittest.main()
