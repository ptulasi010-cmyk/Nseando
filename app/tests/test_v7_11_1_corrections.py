"""Regression tests for the v7.1.1 corrections.

Each test fails against v7.1.0 and passes after the fix, so the defect cannot come back
unnoticed. Finding ids (C1..C5, H1..H9, M1..M10, L1..L6) refer to the review report
delivered with this release.
"""
from __future__ import annotations

import os
import tempfile
import unittest
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

os.environ.setdefault("PAPER_ONLY", "true")
os.environ.setdefault("PAPER_WEBHOOK_SECRET", "ci_test_webhook_secret_key_987654")

D = Decimal
IST = ZoneInfo("Asia/Kolkata")


class StreakBreakerTests(unittest.TestCase):
    """C1: the losing-streak halt is scoped to the session, not permanent."""

    def setUp(self) -> None:
        from risk_engine import PortfolioLedger

        self.ledger = PortfolioLedger()
        self.ledger.roll_day(date(2026, 12, 21))

    def _lose(self, n: int, strategy: str = "KULLAMAGI_ORB") -> None:
        for _ in range(n):
            self.ledger.record_trade_outcome(strategy, False, D("-1000.00"))

    def test_three_losses_halt_the_session(self) -> None:
        self.assertFalse(self.ledger.kill_switch_triggered)
        self._lose(3)
        self.assertTrue(self.ledger.kill_switch_triggered)
        self.assertIn("CONSECUTIVE_LOSS_HALT", self.ledger.kill_switch_reason())
        self.assertFalse(self.ledger.can_open("IT", D("100000.00")))

    def test_next_session_can_trade_again(self) -> None:
        self._lose(3)
        self.assertTrue(self.ledger.kill_switch_triggered)
        self.ledger.roll_day(date(2026, 12, 22))
        # The counter persists (it is information), but the halt does not.
        self.assertEqual(self.ledger.consecutive_losses, 3)
        self.assertFalse(self.ledger.kill_switch_triggered)
        self.assertTrue(self.ledger.can_open("IT", D("100000.00")))

    def test_operator_can_reset_a_latched_halt(self) -> None:
        from risk_engine import PortfolioLedger

        deep = PortfolioLedger(peak_equity_inr=D("11000000.00"), equity_inr=D("10000000.00"))
        self.assertTrue(deep.kill_switch_triggered)  # 9% from peak
        deep.reset_kill_switch("reviewed by operator")
        self.assertFalse(deep.kill_switch_triggered)

    def test_manual_halt_survives_roll_day(self) -> None:
        self.ledger.halt_manually("regulatory review")
        self.ledger.roll_day(date(2026, 12, 22))
        self.assertTrue(self.ledger.kill_switch_triggered)
        self.assertIn("MANUAL_HALT", self.ledger.kill_switch_reason())


class StrategyPauseTests(unittest.TestCase):
    """L2: a paused strategy gets a bounded shadow period, not a life sentence."""

    def test_pause_expires_after_the_shadow_window(self) -> None:
        from risk_engine import PortfolioLedger
        from risk_limits import STRATEGY_PAUSE_SHADOW_TRADES, STRATEGY_PAUSE_WINDOW

        ledger = PortfolioLedger()
        for _ in range(STRATEGY_PAUSE_WINDOW):
            ledger.record_trade_outcome("BB_MEAN_REV_V1", False, D("-100.00"))
        self.assertTrue(ledger.is_strategy_paused("BB_MEAN_REV_V1"))

        for _ in range(STRATEGY_PAUSE_SHADOW_TRADES + 1):
            ledger.record_trade_outcome("OTHER", True, D("100.00"))
        self.assertFalse(ledger.is_strategy_paused("BB_MEAN_REV_V1"))

    def test_window_is_one_constant(self) -> None:
        from risk_engine import PortfolioLedger
        from risk_limits import STRATEGY_PAUSE_WINDOW

        ledger = PortfolioLedger()
        # Nine losses in ten trades is 10%: paused. The old code checked >= 8 then read [-10:].
        for _ in range(9):
            ledger.record_trade_outcome("S", False, D("-1.00"))
        self.assertFalse(ledger.is_strategy_paused("S"))
        ledger.record_trade_outcome("S", False, D("-1.00"))
        self.assertTrue(ledger.is_strategy_paused("S"))
        self.assertEqual(len(ledger.strategy_history["S"]), STRATEGY_PAUSE_WINDOW)


class SizingCapTests(unittest.TestCase):
    """C4 / H8 / M9: one sizing function, capped, on current equity."""

    def test_tight_stop_cannot_exceed_the_notional_cap(self) -> None:
        from nse_desk.cost_calculator import compute_position_qty
        from risk_limits import MAX_SINGLE_TRADE_NOTIONAL_PCT

        qty = compute_position_qty(D("10000000"), D("1000.00"), D("997.50"))
        self.assertGreater(qty, 0)
        self.assertLessEqual(D(qty) * D("1000.00"), D("10000000") * MAX_SINGLE_TRADE_NOTIONAL_PCT)

    def test_stop_inside_minimum_distance_is_refused(self) -> None:
        from nse_desk.cost_calculator import compute_position_qty

        self.assertEqual(compute_position_qty(D("10000000"), D("1000.00"), D("999.50")), 0)

    def test_sizing_follows_current_equity(self) -> None:
        from risk_engine import RegimeDecision, compute_position_sizing

        regime = RegimeDecision(state="NORMAL", risk_multiplier=D("1.00"), reason="NORMAL")
        full = compute_position_sizing(
            symbol="INFY", side="BUY", entry_price=D("100.00"), stop_price=D("99.00"),
            atr_pct=D("1.0"), regime=regime, current_equity=D("10000000"),
        )
        half = compute_position_sizing(
            symbol="INFY", side="BUY", entry_price=D("100.00"), stop_price=D("99.00"),
            atr_pct=D("1.0"), regime=regime, current_equity=D("5000000"),
        )
        assert full is not None and half is not None
        self.assertEqual(half.risk_amount_inr, full.risk_amount_inr / 2)

    def test_actual_risk_never_exceeds_the_budget(self) -> None:
        from risk_engine import RegimeDecision, compute_position_sizing

        regime = RegimeDecision(state="NORMAL", risk_multiplier=D("1.00"), reason="NORMAL")
        # A tight stop would buy a huge quantity; the notional cap trims it.
        sz = compute_position_sizing(
            symbol="X", side="BUY", entry_price=D("1000.00"), stop_price=D("998.00"),
            atr_pct=D("1.0"), regime=regime, current_equity=D("10000000"),
        )
        assert sz is not None
        self.assertLess(sz.actual_risk_inr, sz.risk_amount_inr)
        self.assertEqual(sz.actual_risk_inr, D(sz.quantity) * D("2.00"))

    def test_drawdown_steps_risk_down(self) -> None:
        from risk_engine import RegimeDecision, compute_position_sizing

        regime = RegimeDecision(state="NORMAL", risk_multiplier=D("1.00"), reason="NORMAL")
        normal = compute_position_sizing(
            symbol="X", side="BUY", entry_price=D("100.00"), stop_price=D("95.00"),
            atr_pct=D("1.0"), regime=regime, drawdown_pct=D("0"),
        )
        deep = compute_position_sizing(
            symbol="X", side="BUY", entry_price=D("100.00"), stop_price=D("95.00"),
            atr_pct=D("1.0"), regime=regime, drawdown_pct=D("6"),
        )
        assert normal is not None and deep is not None
        self.assertEqual(deep.risk_amount_inr, normal.risk_amount_inr / 2)


class ProfitLockTests(unittest.TestCase):
    """C5: the intraday profit lock resets with the session."""

    def test_floor_does_not_carry_into_the_next_session(self) -> None:
        from nse_desk.stabilizer import PortfolioStabilizer

        stab = PortfolioStabilizer(D("10000000"), D("1.00"))
        day1 = stab.evaluate(D("200000"), 0, session_date=date(2026, 12, 21))
        self.assertFalse(day1.halted)
        self.assertEqual(day1.mtm_floor, D("100000.00"))

        day2 = stab.evaluate(D("0"), 0, session_date=date(2026, 12, 22))
        self.assertFalse(day2.halted)
        self.assertIsNone(day2.mtm_floor)

    def test_floor_still_works_inside_one_session(self) -> None:
        from nse_desk.stabilizer import PortfolioStabilizer

        stab = PortfolioStabilizer(D("10000000"), D("1.00"))
        stab.evaluate(D("200000"), 0, session_date=date(2026, 12, 21))
        breach = stab.evaluate(D("90000"), 0, session_date=date(2026, 12, 21))
        self.assertTrue(breach.halted)
        self.assertIn("MTM_PROFIT_LOCK", breach.reason)

    def test_read_only_state_does_not_move_the_floor(self) -> None:
        from nse_desk.stabilizer import PortfolioStabilizer

        stab = PortfolioStabilizer(D("10000000"), D("1.00"))
        stab.state(D("500000"), 0, session_date=date(2026, 12, 21))
        self.assertEqual(stab.mtm_peak, D("0.00"))


class ChargeModelTests(unittest.TestCase):
    """H5: one charge model for equity and options."""

    def test_desk_charges_match_the_canonical_function(self) -> None:
        from nse_desk.cost_calculator import calculate_leg_charges
        from nse_desk.stabilizer import calc_nse_charges_decimal

        desk = calc_nse_charges_decimal("MONTHLY_SWING_OPT", "SELL", 75, D("185.00"))
        canonical = calculate_leg_charges("NFO_OPTIONS", "SELL", D("13875.00"), 1)["total_charges"]
        self.assertEqual(desk, canonical)

    def test_option_sale_stt_is_the_current_statutory_rate(self) -> None:
        from nse_desk.cost_calculator import calculate_leg_charges

        charges = calculate_leg_charges("NFO_OPTIONS", "SELL", D("100000.00"), 1)
        # 0.15% on premium from 1 April 2026 (Finance Act 2026, NSE circular 02/2026).
        self.assertEqual(charges["stt"], D("150.00"))


class LotSizeTests(unittest.TestCase):
    """H4: one lot table, and no guessed default."""

    def test_index_lots_are_present(self) -> None:
        from nse_desk.stabilizer import resolve_lot_size

        self.assertEqual(resolve_lot_size("NIFTY"), 75)
        self.assertEqual(resolve_lot_size("BANKNIFTY"), 30)
        self.assertEqual(resolve_lot_size("FINNIFTY"), 65)
        self.assertEqual(resolve_lot_size("MIDCPNIFTY"), 120)

    def test_unknown_symbol_is_refused_rather_than_guessed(self) -> None:
        from nse_desk.stabilizer import resolve_lot_size

        self.assertIsNone(resolve_lot_size("NOT_A_LISTED_FNO"))

    def test_single_lot_table(self) -> None:
        from nse_desk.stabilizer import NSE_LOT_SIZES
        from strategy_trade_plan import LOT_SIZES

        self.assertEqual(LOT_SIZES, NSE_LOT_SIZES)


class GapAwareExitTests(unittest.TestCase):
    """H6: virtual accounts fill at the open when the bar gaps through a level."""

    def _account(self):
        from strategy_trade_plan import StrategyVirtualAccount

        acc = StrategyVirtualAccount(strategy_id="T", allocated_capital_inr=D("500000"), cash_inr=D("500000"))
        acc.open_position("TCS", 10, D("100.00"), D("95.00"), D("110.00"))
        return acc

    def test_gap_through_stop_fills_at_the_open(self) -> None:
        acc = self._account()
        res = acc.evaluate_exits_on_bar(
            "TCS",
            open_price=D("92.00"),
            high_price=D("93.00"),
            low_price=D("91.00"),
            close_price=D("92.50"),
        )
        self.assertIsNotNone(res)
        self.assertEqual(res["trade"]["exit_price"], "92.00")

    def test_level_fill_when_there_is_no_gap(self) -> None:
        acc = self._account()
        res = acc.evaluate_exits_on_bar(
            "TCS",
            open_price=D("101.00"),
            high_price=D("102.00"),
            low_price=D("94.00"),
            close_price=D("96.00"),
        )
        self.assertEqual(res["trade"]["exit_price"], "95.00")

    def test_equity_is_marked_to_market(self) -> None:
        acc = self._account()
        acc.evaluate_exits_on_bar(
            "TCS", open_price=D("105.00"), high_price=D("106.00"),
            low_price=D("104.00"), close_price=D("106.00"),
        )
        summary = acc.summary()
        self.assertEqual(summary["unrealized_pnl_inr"], "60.00")


class CalendarTests(unittest.TestCase):
    """M5 / M6: expiry rolls forward, and an uncovered year fails closed."""

    def test_expiry_rolls_forward_when_the_month_has_passed(self) -> None:
        from nse_desk.stabilizer import get_nse_monthly_expiry

        december = get_nse_monthly_expiry(2026, 12)
        self.assertEqual(december, date(2026, 12, 29))
        rolled = get_nse_monthly_expiry(2026, 12, today=date(2026, 12, 30))
        self.assertGreater(rolled, date(2026, 12, 30))
        self.assertEqual(rolled.month, 1)

    def test_uncovered_year_blocks_trading(self) -> None:
        from nse_desk.guards import calendar_status, is_trading_holiday

        self.assertTrue(is_trading_holiday(date(2031, 6, 10)))
        self.assertIn("CALENDAR_NOT_COVERED", calendar_status(date(2031, 6, 10)))
        # A covered, ordinary trading day still passes.
        self.assertFalse(is_trading_holiday(date(2026, 12, 22)))

    def test_single_holiday_calendar(self) -> None:
        from nse_desk import guards, stabilizer

        self.assertIs(stabilizer.NSE_HOLIDAYS_2026, guards.NSE_HOLIDAYS)


class RiskLimitSourceTests(unittest.TestCase):
    """H9: one daily loss limit, one streak limit."""

    def test_all_paths_read_the_same_limits(self) -> None:
        import risk_engine
        import risk_limits
        from nse_desk import guards as desk_guards

        self.assertEqual(risk_engine.DAILY_DRAWDOWN_KILL_PCT, risk_limits.DAILY_LOSS_LIMIT_PCT)
        self.assertEqual(risk_limits.DAILY_LOSS_LIMIT_PCT, D("2.00"))
        self.assertEqual(risk_engine.MAX_CONSECUTIVE_LOSSES, risk_limits.MAX_CONSECUTIVE_LOSSES)
        # The desk breaker now compares percentages, like everything else.
        ok, msg = desk_guards.check_risk_circuit_breakers(
            day_start_equity=D("10000000"), current_equity=D("9790000"), consecutive_sl_count=0
        )
        self.assertFalse(ok)
        self.assertIn("2.10", msg)


class RegimeFilterTests(unittest.TestCase):
    """M1: the daily regime filter fails closed on thin history."""

    def test_twenty_bars_is_not_enough_for_a_fifty_period_ema(self) -> None:
        import pandas as pd
        from nse_desk.regime_filter import evaluate_daily_regime

        closes = [1000 + i * 5 for i in range(20)]
        thin = pd.DataFrame({"high": [c + 8 for c in closes], "low": [c - 6 for c in closes], "close": closes})
        verdict = evaluate_daily_regime(thin, "BUY")
        self.assertEqual(verdict.regime, "UNKNOWN")
        self.assertFalse(verdict.aligned)
        self.assertIn("failing closed", verdict.reason)

    def test_enough_history_still_classifies(self) -> None:
        import pandas as pd
        from nse_desk.regime_filter import evaluate_daily_regime

        closes = [1000 + i * 5 for i in range(70)]
        enough = pd.DataFrame({"high": [c + 8 for c in closes], "low": [c - 6 for c in closes], "close": closes})
        self.assertTrue(evaluate_daily_regime(enough, "BUY").aligned)


class BacktestHonestyTests(unittest.TestCase):
    """C2 / M8: the report says how often the risk state blocked trading."""

    def _bars(self, days: int = 3, bars_per_day: int = 30):
        from backtest_engine import OhlcvBar

        out = []
        price = D("1000.00")
        for d in range(days):
            day = date(2026, 11, 2) + timedelta(days=d)
            for b in range(bars_per_day):
                ts = datetime.combine(day, time(9, 15), tzinfo=IST) + timedelta(minutes=5 * b)
                price = price + D("0.50")
                out.append(OhlcvBar(ts=ts, open=price, high=price + 2, low=price - 2,
                                    close=price + 1, volume=10000, data_source="SYNTHETIC_TEST"))
        return out

    def test_report_includes_halted_sessions_and_a_t_statistic(self) -> None:
        from backtest_engine import run_intraday_backtest

        report = run_intraday_backtest(
            symbol="TCS", bars=self._bars(), strategy_id="GAP_AND_GO_MOMENTUM",
            lookback=20, evaluator=lambda ctx: (True, "BUY", "always"),
        )
        self.assertIn("sessions", report)
        self.assertIn("sessions_halted", report)
        self.assertIn("halted_fraction", report)
        self.assertIn("t_stat", report["metrics"])
        # The old key is kept, and is the same number as t_stat.
        self.assertEqual(report["metrics"]["sharpe_trade_level"], report["metrics"]["t_stat"])


class PayloadValidationTests(unittest.TestCase):
    """H1: no invented indicator defaults."""

    def test_empty_payload_is_rejected(self) -> None:
        from pydantic import ValidationError

        import main as app_main

        with self.assertRaises(ValidationError):
            app_main.BarContextReq()

    def test_auto_open_defaults_to_false(self) -> None:
        import main as app_main

        payload = {
            "symbol": "TCS", "sector": "IT",
            "ltp": "3500", "open_price": "3480", "high_price": "3512", "low_price": "3475",
            "prev_close": "3470", "ema_20": "3480", "ema_50": "3450", "sma_25": "3478",
            "vwap": "3490", "orb_15m_high": "3495", "orb_15m_low": "3455",
            "adx_14": "26", "rsi_14": "63", "atr_14": "30", "rvol": "2.3",
            "alpha_score": "80", "breadth_adv_dec_ratio": "1.6",
        }
        self.assertFalse(app_main.BarContextReq(**payload).auto_open_paper)


class ClusterExposureTests(unittest.TestCase):
    """H2 / H3: nine strategies firing on one bar do not become nine positions."""

    def _context(self):
        from strategies_registry import MarketBarContext

        return MarketBarContext(
                ema_9=D("3496.50"),
                sma_50=D("3430.00"),
                bb_upper=D("3570.00"),
                bb_lower=D("3430.00"),
                avg_volume_20=D("1000000"),
                iv_rank=D("50"),
            symbol="TCS", sector="IT", timestamp=datetime.now(IST),
            ltp=D("3500.00"), open_price=D("3480.00"), high_price=D("3512.00"), low_price=D("3475.00"),
            prev_close=D("3470.00"), ema_20=D("3480.00"), ema_50=D("3450.00"), sma_25=D("3478.00"),
            vwap=D("3490.00"), orb_15m_high=D("3495.00"), orb_15m_low=D("3455.00"), adx_14=D("26.00"),
            rsi_14=D("63.00"), atr_14=D("30.00"), rvol=D("2.30"), alpha_score=D("80.00"),
            breadth_adv_dec_ratio=D("1.60"),
        )

    def test_symbol_exposure_is_capped_across_strategies(self) -> None:
        from ultimate_runtime import UltimatePaperRuntime

        rt = UltimatePaperRuntime(max_positions_per_symbol=2)
        out = rt.evaluate_bar_across_all_strategies(self._context(), auto_open_paper=True)
        opened = [p for p in out["approved_plans"] if p["paper_opened"]]
        self.assertEqual(len(opened), 2)
        # The strategies beyond the cap are recorded as rejected, with the reason.
        capped = [
            r for r in rt.registry.shadow_log
            if r.reason_code == "SYMBOL_EXPOSURE_CAP"
        ]
        self.assertGreaterEqual(len(capped), 1)
        self.assertEqual(rt.registry.open_positions_for_symbol("TCS"), 2)

    def test_plans_carry_their_cluster(self) -> None:
        from strategies_registry import cluster_of

        self.assertEqual(cluster_of("KULLAMAGI_ORB"), cluster_of("AZIZ_VWAP_RECLAIM"))
        self.assertNotEqual(cluster_of("KULLAMAGI_ORB"), cluster_of("KOTEGAWA_25MA_MR"))
        self.assertEqual(cluster_of("UNKNOWN_STRATEGY"), "UNKNOWN_STRATEGY")


class NewsMatchingTests(unittest.TestCase):
    """M3 / L6: whole-word matching, and news alone never creates a signal."""

    def test_symbol_inside_another_word_does_not_match(self) -> None:
        from nse_desk.rotation_bridge import extract_news_catalysts

        flags, _ = extract_news_catalysts(["Switch to new-age IT vendors lifts deal pipeline"])
        self.assertEqual(flags, {})

    def test_real_headline_matches_on_the_word(self) -> None:
        from nse_desk.rotation_bridge import extract_news_catalysts

        flags, _ = extract_news_catalysts(["Wipro rally continues as deal pipeline surges"])
        self.assertEqual(flags.get("WIPRO"), "BULLISH_CATALYST")

    def test_a_catalyst_without_a_price_break_creates_no_signal(self) -> None:
        import pandas as pd

        from nse_desk.sector_rotation import SectorRotationDetector

        # Flat session: nothing breaks the opening range, so the catalyst is inert.
        rows = [
            {"session_date": "2026-11-27", "ts": f"2026-11-27T09:{15 + i * 5:02d}:00+05:30",
             "open": 1500, "high": 1502, "low": 1498, "close": 1500, "vwap": 1500,
             "atr14": 12.0, "rel_vol": 2.5}
            for i in range(6)
        ]
        signals = SectorRotationDetector().detect_movements(
            ohlcv_by_symbol={"WIPRO": pd.DataFrame(rows), "TCS": pd.DataFrame(rows)},
            news_flags_by_symbol={"WIPRO": "BULLISH_CATALYST"},
        )
        self.assertEqual(signals, [])


class DeskSquareOffTests(unittest.TestCase):
    """C3 / H7: square-off uses a real price, and undersized budgets are refused."""

    def test_square_off_books_the_feed_price(self) -> None:
        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker
        from sqlalchemy.pool import StaticPool

        from nse_desk import desk_main as dm

        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        dm.Base.metadata.create_all(engine)
        factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
        db = factory()
        db.add(dm.PaperPosition(
            trade_date=dm.settings.now_ist().date(), base_symbol="TCS", contract_symbol="TCS",
            sector="IT", product_type="INTRADAY_EQ", direction="LONG", strategy_name="T",
            regime="TREND", quantity=10, entry_price=3500.0, stop_loss=3480.0, target_price=3550.0,
            risk_amount=200.0, total_charges=0.0, entry_reasoning="test",
        ))
        db.commit()

        original_session, original_price = dm.SessionLocal, dm.last_traded_price
        dm.SessionLocal = factory
        dm.last_traded_price = lambda symbol: D("3520.00")
        try:
            dm.job_eod_lifecycle_check()
        finally:
            dm.SessionLocal, dm.last_traded_price = original_session, original_price

        pos = db.query(dm.PaperPosition).first()
        self.assertEqual(pos.status, "CLOSED")
        self.assertEqual(pos.exit_price, 3520.0)
        self.assertGreater(pos.gross_pnl, 0.0)  # 10 x Rs 20, not zero
        self.assertEqual(pos.exit_reason, "EOD_SQUAREOFF_1529")

    def test_square_off_leaves_the_position_open_without_a_price(self) -> None:
        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker
        from sqlalchemy.pool import StaticPool

        from nse_desk import desk_main as dm

        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        dm.Base.metadata.create_all(engine)
        factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
        db = factory()
        db.add(dm.PaperPosition(
            trade_date=dm.settings.now_ist().date(), base_symbol="ZZZ", contract_symbol="ZZZ",
            sector="IT", product_type="INTRADAY_EQ", direction="LONG", strategy_name="T",
            regime="TREND", quantity=10, entry_price=100.0, stop_loss=99.0, target_price=102.0,
            risk_amount=10.0, total_charges=0.0, entry_reasoning="test",
        ))
        db.commit()

        original_session, original_price = dm.SessionLocal, dm.last_traded_price
        dm.SessionLocal = factory
        dm.last_traded_price = lambda symbol: None
        try:
            dm.job_eod_lifecycle_check()
        finally:
            dm.SessionLocal, dm.last_traded_price = original_session, original_price

        pos = db.query(dm.PaperPosition).first()
        self.assertEqual(pos.status, "OPEN")

    def test_budget_too_small_is_refused_not_rounded_up(self) -> None:
        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker
        from sqlalchemy.pool import StaticPool

        from nse_desk import desk_main as dm

        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        dm.Base.metadata.create_all(engine)
        db = sessionmaker(bind=engine)()
        res = dm.record_paper_order(
            dm.SignalOrderReq(
                # Rs 5,000 budget (0.5% of the desk's Rs 10,00,000) against Rs 10,000 of
                # risk per share: not even one share is affordable.
                secret="", symbol="MRF", sector="AUTO", product_type="INTRADAY_EQ", side="BUY",
                # Rs 1,50,000 of risk per unit against a Rs 1,00,000 budget: the desk must
                # refuse rather than round up to one share. (Was 200000/190000 when the
                # budget was Rs 5,000.)
                entry_price=D("200000.00"), stop_loss=D("50000.00"), target_price=D("220000.00"),
            ),
            db=db,
        )
        self.assertEqual(res["status"], "SKIPPED")
        self.assertIn("RISK_BUDGET_TOO_SMALL", res["reason"])

    def test_unknown_option_lot_is_refused(self) -> None:
        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker
        from sqlalchemy.pool import StaticPool

        from nse_desk import desk_main as dm

        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        dm.Base.metadata.create_all(engine)
        db = sessionmaker(bind=engine)()
        res = dm.record_paper_order(
            dm.SignalOrderReq(
                secret="", symbol="NOTLISTED", sector="IT", product_type="MONTHLY_SWING_OPT",
                side="BUY", entry_price=D("100.00"), stop_loss=D("80.00"), target_price=D("140.00"),
            ),
            db=db,
        )
        self.assertEqual(res["status"], "SKIPPED")
        self.assertIn("UNKNOWN_LOT_SIZE", res["reason"])


class CalendarGuardTests(unittest.TestCase):
    """M10: the legacy execution validator checks the calendar, not just the clock."""

    def test_saturday_is_not_executable(self) -> None:
        from lifecycle_and_indicators import validate_realistic_execution

        saturday = datetime(2026, 12, 26, 10, 30, tzinfo=IST)
        verdict = validate_realistic_execution(
            timestamp_ist=saturday, side="BUY", entry_price=D("100.00"),
            stop_price=D("98.00"), target_price=D("105.00"),
        )
        self.assertFalse(verdict.valid)
        self.assertEqual(verdict.reason, "NON_TRADING_DAY")

    def test_weekday_inside_hours_still_passes(self) -> None:
        from lifecycle_and_indicators import validate_realistic_execution

        verdict = validate_realistic_execution(
            timestamp_ist=datetime(2026, 12, 22, 10, 30, tzinfo=IST), side="BUY",
            entry_price=D("100.00"), stop_price=D("98.00"), target_price=D("105.00"),
        )
        self.assertTrue(verdict.valid)


if __name__ == "__main__":
    unittest.main()
