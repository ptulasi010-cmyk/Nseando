from __future__ import annotations

import tempfile
import unittest
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from cost_and_tca import compute_nse_tca
from execution_simulator import evaluate_bar_exit, round_down_to_lot, simulate_partial_fill
from lifecycle_and_indicators import TradeLifecycleManager
from risk_engine import CAPITAL_INR, PortfolioStabilizer, RegimeDecision
from smart_paper_desk import SmartPaperDesk

IST = ZoneInfo("Asia/Kolkata")
D = Decimal


class _Desk:
    def __init__(self, stab: PortfolioStabilizer | None = None) -> None:
        self.stabilizer = stab or PortfolioStabilizer()


def _open(mgr: TradeLifecycleManager, *, trade_id: str = "T1", bucket: str = "INTRADAY",
          sector: str = "ENERGY", qty: int = 500, entry: str = "1000.00", strategy: str = "KULLAMAGI_ORB") -> None:
    mgr.open_trade(
        trade_id=trade_id, signal_id=f"sig-{trade_id}", symbol="RELIANCE", sector=sector, bucket=bucket,
        strategy_id=strategy, side="BUY", entry_price=D(entry), stop_price=D("980.00"),
        target_price=D("1080.00"), quantity=qty, entry_timestamp=datetime(2026, 12, 2, 9, 45, tzinfo=IST),
    )


def _close_ts(hour: int = 10) -> datetime:
    return datetime(2026, 12, 2, hour, 0, tzinfo=IST)


class SectorLedgerTests(unittest.TestCase):
    def test_full_close_releases_entry_reservation(self) -> None:
        desk = _Desk()
        desk.stabilizer.reserve_sector("ENERGY", D("500000.00"))
        mgr = TradeLifecycleManager(desk=desk)
        _open(mgr)
        mgr.transition_trade(trade_id="T1", new_status="CLOSED", exit_price=D("1040.00"),
                             exit_timestamp=_close_ts(), exit_reason="TARGET_HIT")
        self.assertEqual(desk.stabilizer.sector_notional, {})

    def test_partial_exits_release_proportionally_and_end_at_zero(self) -> None:
        desk = _Desk()
        desk.stabilizer.reserve_sector("ENERGY", D("500000.00"))
        mgr = TradeLifecycleManager(desk=desk)
        _open(mgr)
        mgr.transition_trade(trade_id="T1", new_status="PARTIAL_EXIT", exit_price=D("1040.00"),
                             exit_timestamp=_close_ts(), exit_reason="RR2", close_quantity=250)
        self.assertEqual(desk.stabilizer.sector_notional["ENERGY"], D("250000.00"))
        mgr.transition_trade(trade_id="T1", new_status="CLOSED", exit_price=D("1040.00"),
                             exit_timestamp=_close_ts(11), exit_reason="TARGET_HIT")
        self.assertNotIn("ENERGY", desk.stabilizer.sector_notional)
        self.assertEqual(mgr.trades["T1"].reserved_sector_notional, D("0.00"))

    def test_options_bucket_never_touches_sector_ledger(self) -> None:
        desk = _Desk()
        desk.stabilizer.reserve_sector("ENERGY", D("300000.00"))
        mgr = TradeLifecycleManager(desk=desk)
        _open(mgr, bucket="OPTIONS")
        mgr.transition_trade(trade_id="T1", new_status="CLOSED", exit_price=D("1040.00"),
                             exit_timestamp=_close_ts(), exit_reason="TARGET_HIT")
        self.assertEqual(desk.stabilizer.sector_notional["ENERGY"], D("300000.00"))


class OutcomeAccountingTests(unittest.TestCase):
    def test_one_strategy_outcome_per_trade_but_pnl_per_chunk(self) -> None:
        desk = _Desk()
        mgr = TradeLifecycleManager(desk=desk)
        _open(mgr)
        mgr.transition_trade(trade_id="T1", new_status="PARTIAL_EXIT", exit_price=D("1040.00"),
                             exit_timestamp=_close_ts(), exit_reason="RR2", close_quantity=250)
        mgr.transition_trade(trade_id="T1", new_status="CLOSED", exit_price=D("1040.00"),
                             exit_timestamp=_close_ts(11), exit_reason="TARGET_HIT")
        self.assertEqual(desk.stabilizer.strategy_history["KULLAMAGI_ORB"], [True])
        expected_net = mgr.trades["T1"].realized_net_pnl_inr
        self.assertEqual(desk.stabilizer.daily_realized_pnl_inr, expected_net)
        self.assertEqual(desk.stabilizer.equity_inr, CAPITAL_INR + expected_net)

    def test_charges_applied_when_pnl_not_supplied(self) -> None:
        desk = _Desk()
        mgr = TradeLifecycleManager(desk=desk)
        _open(mgr)
        tr = mgr.transition_trade(trade_id="T1", new_status="CLOSED", exit_price=D("1040.00"),
                                  exit_timestamp=_close_ts(), exit_reason="TARGET_HIT")
        tca = compute_nse_tca(segment="EQUITY_INTRADAY", side="BUY", entry_price=D("1000.00"),
                              exit_price=D("1040.00"), quantity=500)
        self.assertEqual(tr.realized_gross_pnl_inr, tca.gross_pnl_inr)
        self.assertEqual(tr.realized_net_pnl_inr, tca.net_pnl_inr)
        self.assertLess(tr.realized_net_pnl_inr, tr.realized_gross_pnl_inr)

    def test_status_validation(self) -> None:
        mgr = TradeLifecycleManager(desk=_Desk())
        _open(mgr)
        with self.assertRaises(ValueError):
            mgr.transition_trade(trade_id="T1", new_status="CLOSED", exit_price=D("1040.00"),
                                 exit_timestamp=_close_ts(), exit_reason="X", close_quantity=100)
        tr = mgr.transition_trade(trade_id="T1", new_status="STOP_LOSS", exit_price=D("980.00"),
                                  exit_timestamp=_close_ts(), exit_reason="STOP", close_quantity=100)
        self.assertEqual(tr.status, "PARTIAL_EXIT")
        tr = mgr.transition_trade(trade_id="T1", new_status="PARTIAL_EXIT", exit_price=D("980.00"),
                                  exit_timestamp=_close_ts(11), exit_reason="STOP")
        self.assertEqual(tr.status, "CLOSED")
        with self.assertRaises(ValueError):
            mgr.transition_trade(trade_id="T1", new_status="CLOSED", exit_price=D("980.00"),
                                 exit_timestamp=_close_ts(12), exit_reason="STOP")


class RiskLimitTests(unittest.TestCase):
    def test_daily_pnl_resets_on_new_day_but_streak_persists(self) -> None:
        s = PortfolioStabilizer()
        s.roll_day(date(2026, 12, 2))
        s.record_trade_outcome("A", False, D("-400000.00"))
        self.assertTrue(s.kill_switch_triggered)
        s.roll_day(date(2026, 12, 3))
        self.assertEqual(s.daily_realized_pnl_inr, D("0.00"))
        self.assertEqual(s.consecutive_losses, 1)
        self.assertFalse(s.kill_switch_triggered)

    def test_peak_drawdown_kill_switch(self) -> None:
        s = PortfolioStabilizer(peak_equity_inr=D("11000000.00"), equity_inr=D("10000000.00"))
        self.assertGreaterEqual(s.drawdown_pct, D("8.00"))
        self.assertTrue(s.kill_switch_triggered)
        s2 = PortfolioStabilizer(peak_equity_inr=D("10500000.00"), equity_inr=D("10000000.00"))
        self.assertFalse(s2.kill_switch_triggered)

    def test_gross_exposure_cap_blocks_new_positions(self) -> None:
        s = PortfolioStabilizer()
        for i in range(6):
            s.reserve_sector(f"SEC{i}", D("1500000.00"))  # 90 lakh gross
        self.assertFalse(s.can_open("NEWSEC", D("1500000.00")))
        self.assertTrue(s.can_open("NEWSEC", D("1000000.00")))

    def test_release_never_goes_negative_or_creates_entries(self) -> None:
        s = PortfolioStabilizer()
        s.release_sector("ENERGY", D("100.00"))
        self.assertEqual(s.sector_notional, {})


class QuotaPersistenceTests(unittest.TestCase):
    def test_daily_counts_survive_serialization_and_prune_old_days(self) -> None:
        desk = SmartPaperDesk(stabilizer=PortfolioStabilizer())
        d1, d2 = date(2026, 12, 2), date(2026, 12, 3)
        desk.stabilizer.roll_day(d1)
        desk._bump(d1, "INTRADAY")
        desk._bump(d1, "INTRADAY")
        restored = PortfolioStabilizer.from_dict(desk.stabilizer.to_dict())
        desk2 = SmartPaperDesk(stabilizer=restored)
        self.assertEqual(desk2.snapshot(d1)["intraday_used"], 2)
        desk2.stabilizer.roll_day(d2)
        self.assertEqual(desk2.snapshot(d2)["intraday_used"], 0)
        self.assertEqual(desk2.stabilizer.bucket_counts, {})


class ReconciliationAndRecoveryTests(unittest.TestCase):
    def test_reconcile_repairs_upward_only(self) -> None:
        desk = _Desk()
        desk.stabilizer.reserve_sector("ENERGY", D("1000000.00"))  # exposure not tracked by lifecycle
        mgr = TradeLifecycleManager(desk=desk)
        _open(mgr, qty=500)  # 500,000 open, ledger already higher
        self.assertEqual(desk.stabilizer.sector_notional["ENERGY"], D("1000000.00"))
        mismatches = mgr.reconcile_sector_exposure(repair=True)
        self.assertIn("ENERGY", mismatches)
        self.assertEqual(desk.stabilizer.sector_notional["ENERGY"], D("1000000.00"))

    def test_reconcile_restores_missing_exposure(self) -> None:
        desk = _Desk()
        mgr = TradeLifecycleManager(desk=desk)
        _open(mgr, qty=500)  # trade open, ledger empty (e.g. lost ledger)
        mgr.reconcile_sector_exposure(repair=True)
        self.assertEqual(desk.stabilizer.sector_notional["ENERGY"], D("500000.00"))

    def test_save_and_load_round_trip_restores_trades_ledger_and_counts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            desk = SmartPaperDesk(stabilizer=PortfolioStabilizer())
            desk.stabilizer.roll_day(date(2026, 12, 2))
            desk._bump(date(2026, 12, 2), "INTRADAY")
            desk.stabilizer.reserve_sector("ENERGY", D("500000.00"))
            mgr = TradeLifecycleManager(desk=desk)
            _open(mgr)
            mgr.transition_trade(trade_id="T1", new_status="PARTIAL_EXIT", exit_price=D("1040.00"),
                                 exit_timestamp=_close_ts(), exit_reason="RR2", close_quantity=100)
            mgr.save_state(path)

            desk2 = SmartPaperDesk(stabilizer=PortfolioStabilizer())
            mgr2 = TradeLifecycleManager(desk=desk2)
            mgr2.load_state(path)
            self.assertEqual(mgr2.trades["T1"].remaining_quantity, 400)
            self.assertEqual(desk2.stabilizer.sector_notional["ENERGY"], D("400000.00"))
            self.assertEqual(desk2.snapshot(date(2026, 12, 2))["intraday_used"], 1)
            self.assertEqual(desk2.stabilizer.daily_realized_pnl_inr, mgr.trades["T1"].realized_net_pnl_inr)

    def test_recovery_from_legacy_rows_without_reservation_field(self) -> None:
        desk = _Desk()
        mgr = TradeLifecycleManager(desk=desk)
        _open(mgr, qty=100)
        rows = [t.to_dict() for t in mgr.trades.values()]
        for r in rows:
            r.pop("reserved_sector_notional", None)
        mgr2 = TradeLifecycleManager(desk=_Desk())
        mgr2.recover_from_state_json(__import__("json").dumps(rows))
        self.assertEqual(mgr2.trades["T1"].reserved_sector_notional, D("100000.00"))


class EndToEndDeskTests(unittest.TestCase):
    def test_entry_reservation_and_exit_release_match(self) -> None:
        desk = SmartPaperDesk(stabilizer=PortfolioStabilizer())
        regime = RegimeDecision(state="NORMAL", risk_multiplier=D("1.00"), reason="NORMAL_REGIME")
        ts = datetime(2026, 12, 2, 9, 45, tzinfo=IST)
        plan = desk.enter_equity_or_swing(
            bucket="INTRADAY", strategy_id="KULLAMAGI_ORB", symbol="RELIANCE", side="BUY",
            entry_price=D("1000.00"), stop_price=D("980.00"), timestamp=ts, atr_pct=D("1.40"), regime=regime,
        )
        self.assertIsNotNone(plan)
        assert plan is not None
        self.assertEqual(sum(desk.stabilizer.sector_notional.values()), plan.notional_value)

        mgr = TradeLifecycleManager(desk=desk)
        mgr.open_trade(
            trade_id="E2E", signal_id="sig-e2e", symbol="RELIANCE", sector=plan.sector, bucket="INTRADAY",
            strategy_id="KULLAMAGI_ORB", side="BUY", entry_price=plan.entry_price, stop_price=plan.stop_price,
            target_price=plan.rr_targets[2], quantity=plan.quantity, entry_timestamp=ts,
        )
        mgr.transition_trade(trade_id="E2E", new_status="STOP_LOSS", exit_price=plan.stop_price,
                             exit_timestamp=datetime(2026, 12, 2, 11, 0, tzinfo=IST), exit_reason="STOP_LOSS")
        self.assertEqual(desk.stabilizer.sector_notional, {})
        self.assertEqual(desk.stabilizer.strategy_history["KULLAMAGI_ORB"], [False])


class ExecutionSimulatorTests(unittest.TestCase):
    def test_long_gap_below_stop_fills_at_open(self) -> None:
        r = evaluate_bar_exit(side="BUY", stop_price=D("100"), target_price=D("110"),
                              bar_open=D("95"), bar_high=D("98"), bar_low=D("94"))
        self.assertEqual((r.reason, r.fill_price, r.gap_through), ("STOP_LOSS", D("95"), True))

    def test_long_intrabar_stop_fills_at_stop(self) -> None:
        r = evaluate_bar_exit(side="BUY", stop_price=D("100"), target_price=D("110"),
                              bar_open=D("102"), bar_high=D("103"), bar_low=D("99"))
        self.assertEqual((r.reason, r.fill_price, r.gap_through), ("STOP_LOSS", D("100"), False))

    def test_long_target_intrabar(self) -> None:
        r = evaluate_bar_exit(side="BUY", stop_price=D("100"), target_price=D("110"),
                              bar_open=D("102"), bar_high=D("111"), bar_low=D("101"))
        self.assertEqual((r.reason, r.fill_price), ("TARGET_HIT", D("110")))

    def test_same_bar_conflict_resolves_to_stop(self) -> None:
        r = evaluate_bar_exit(side="BUY", stop_price=D("100"), target_price=D("110"),
                              bar_open=D("105"), bar_high=D("112"), bar_low=D("99"))
        self.assertEqual(r.reason, "STOP_LOSS")
        self.assertTrue(r.conflict_resolved_to_stop)

    def test_gap_above_target_fills_at_open(self) -> None:
        r = evaluate_bar_exit(side="BUY", stop_price=D("100"), target_price=D("110"),
                              bar_open=D("115"), bar_high=D("116"), bar_low=D("114"))
        self.assertEqual((r.reason, r.fill_price), ("TARGET_HIT", D("115")))

    def test_short_mirrors_long(self) -> None:
        r = evaluate_bar_exit(side="SELL", stop_price=D("110"), target_price=D("100"),
                              bar_open=D("112"), bar_high=D("113"), bar_low=D("111"))
        self.assertEqual((r.reason, r.fill_price, r.gap_through), ("STOP_LOSS", D("112"), True))
        r2 = evaluate_bar_exit(side="SELL", stop_price=D("110"), target_price=D("100"),
                               bar_open=D("105"), bar_high=D("106"), bar_low=D("99"))
        self.assertEqual((r2.reason, r2.fill_price), ("TARGET_HIT", D("100")))

    def test_no_exit_inside_range(self) -> None:
        r = evaluate_bar_exit(side="BUY", stop_price=D("100"), target_price=D("110"),
                              bar_open=D("103"), bar_high=D("106"), bar_low=D("101"))
        self.assertFalse(r.triggered)

    def test_invalid_inputs_rejected(self) -> None:
        with self.assertRaises(ValueError):
            evaluate_bar_exit(side="BUY", stop_price=D("110"), target_price=D("100"),
                              bar_open=D("105"), bar_high=D("106"), bar_low=D("104"))
        with self.assertRaises(ValueError):
            evaluate_bar_exit(side="BUY", stop_price=D("100"), target_price=D("110"),
                              bar_open=D("105"), bar_high=D("104"), bar_low=D("106"))

    def test_quantity_rounds_down_to_lot(self) -> None:
        self.assertEqual(round_down_to_lot(129, 65), 65)
        self.assertEqual(round_down_to_lot(130, 65), 130)
        self.assertEqual(round_down_to_lot(64, 65), 0)
        self.assertEqual(simulate_partial_fill(requested_qty=500, available_qty=130, lot_size=65), 130)


if __name__ == "__main__":
    unittest.main()
