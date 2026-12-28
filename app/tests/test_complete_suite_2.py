from __future__ import annotations

import os
import tempfile
import unittest
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from alpha_screener import evaluate_clean_block_absorption
from analytics.strategy_analytics import compute_strategy_analytics
from backtest_90d import run_90d_option_replay, sessions_from_historical_bars
from cost_and_tca import compute_nse_tca
from daily_summary import ClosedPaperTrade, summarize_day_wise
from data_feeds.market_data_loader import (
    AngelOneFeedAdapter,
    BinanceFeedAdapter,
    BrokerFeedConfig,
    DhanFeedAdapter,
    load_historical_option_bars,
)
from database import PaperTradeRecord, init_db
from guardrail_audit import audit_codebase_guardrails
from journal_exporter import export_journal_to_xlsx
from reconcile import reconcile_db_ledger_journal
from risk_engine import PortfolioStabilizer, evaluate_market_regime
from smart_paper_desk import SmartPaperDesk, evaluate_option_bar
from strategies_registry import (
    MarketBarContext,
    STRATEGY_REGISTRY,
    resolve_authoritative_sector,
    scan_all_registered_strategies,
)
from telegram_notifier import TelegramPaperNotifier

IST = ZoneInfo("Asia/Kolkata")


class CompleteMasterSuiteV54Tests(unittest.TestCase):
    def test_01_all_registered_strategies_registered_and_callable(self) -> None:
        self.assertEqual(len(STRATEGY_REGISTRY), 22)
        ctx = MarketBarContext(
                ema_9=Decimal("1318.68"),
                sma_50=Decimal("1293.60"),
                bb_upper=Decimal("1346.40"),
                bb_lower=Decimal("1293.60"),
                avg_volume_20=Decimal("1000000"),
                iv_rank=Decimal("50"),
            symbol="RELIANCE",
            sector="ENERGY",
            timestamp=datetime(2026, 12, 1, 10, 0, tzinfo=IST),
            ltp=Decimal("1320.00"),
            open_price=Decimal("1285.00"),
            high_price=Decimal("1322.00"),
            low_price=Decimal("1280.00"),
            prev_close=Decimal("1255.00"),
            ema_20=Decimal("1290.00"),
            ema_50=Decimal("1260.00"),
            sma_25=Decimal("1275.00"),
            vwap=Decimal("1305.00"),
            orb_15m_high=Decimal("1310.00"),
            orb_15m_low=Decimal("1282.00"),
            adx_14=Decimal("31.0"),
            rsi_14=Decimal("64.0"),
            atr_14=Decimal("18.00"),
            rvol=Decimal("2.5"),
            alpha_score=Decimal("91.0"),
            breadth_adv_dec_ratio=Decimal("2.1"),
        )
        signals = scan_all_registered_strategies(ctx)
        self.assertGreaterEqual(len(signals), 4)

    def test_02_nse_circular_02_2026_options_stt_0_15_pct(self) -> None:
        tca = compute_nse_tca(
            segment="NFO_OPTIONS",
            side="BUY",
            entry_price=Decimal("120.00"),
            exit_price=Decimal("200.00"),
            quantity=65,
            slippage_bps=Decimal("0.0"),
        )
        self.assertEqual(tca.stt_inr, Decimal("19.50"))
        self.assertLess(tca.net_pnl_inr, tca.gross_pnl_inr)

    def test_03_unmapped_symbol_sector_cannot_bypass_caps(self) -> None:
        # Unmapped symbol is forced into UNMAPPED_OTHER rather than caller's chosen sector
        self.assertEqual(resolve_authoritative_sector("UNKNOWNXYZ", "BANKING"), "UNMAPPED_OTHER")
        self.assertEqual(resolve_authoritative_sector("HDFCBANK", "PHARMA"), "BANKING")

        desk = SmartPaperDesk()
        ts = datetime(2026, 12, 1, 10, 30, tzinfo=IST)
        regime = evaluate_market_regime(india_vix=Decimal("13.0"), nifty_intraday_drawdown_pct=Decimal("0.1"))
        p1 = desk.enter_equity_or_swing(
            bucket="INTRADAY",
            strategy_id="KULLAMAGI_ORB",
            symbol="UNMAPPED1",
            side="BUY",
            entry_price=Decimal("1500.00"),
            stop_price=Decimal("1490.00"),
            timestamp=ts,
            atr_pct=Decimal("1.20"),
            regime=regime,
            sector="BANKING",
        )
        self.assertIsNotNone(p1)
        assert p1 is not None
        self.assertEqual(p1.sector, "UNMAPPED_OTHER")

    def test_04_loss_streak_and_daily_dd_wired_into_desk(self) -> None:
        desk = SmartPaperDesk()
        ts = datetime(2026, 12, 1, 10, 15, tzinfo=IST)
        regime = evaluate_market_regime(india_vix=Decimal("14.0"), nifty_intraday_drawdown_pct=Decimal("0.2"))
        opt = desk.enter_option_buy(
            underlying="NIFTY",
            spot_price=Decimal("24500.00"),
            signal_side="BUY",
            expiry_date="2026-12-03",
            expiry_code="26D03",
            is_expiry_day=False,
            bid_premium=Decimal("119.50"),
            ask_premium=Decimal("120.00"),
            iv_pct=Decimal("15.00"),
            timestamp=ts,
            regime=regime,
        )
        self.assertIsNotNone(opt)
        assert opt is not None
        ev = evaluate_option_bar(
            opt,
            bar_ts=datetime(2026, 12, 1, 11, 0, tzinfo=IST),
            low_prem=Decimal("80.00"),
            high_prem=Decimal("90.00"),
            close_prem=Decimal("82.00"),
        )
        self.assertEqual(ev.status, "STOP_LOSS")
        assert ev.effective_exit_price is not None
        tca = compute_nse_tca(
            segment="NFO_OPTIONS",
            side="BUY",
            entry_price=opt.entry_premium,
            exit_price=ev.effective_exit_price,
            quantity=opt.quantity,
        )
        desk.record_closed_outcome(strategy_id=opt.strategy_id, net_pnl_inr=tca.net_pnl_inr)
        desk.record_closed_outcome(strategy_id=opt.strategy_id, net_pnl_inr=Decimal("-10000.00"))
        self.assertFalse(desk.stabilizer.kill_switch_triggered)
        desk.record_closed_outcome(strategy_id=opt.strategy_id, net_pnl_inr=Decimal("-10000.00"))
        self.assertTrue(desk.stabilizer.kill_switch_triggered)

        blocked = desk.enter_equity_or_swing(
            bucket="INTRADAY",
            strategy_id="KULLAMAGI_ORB",
            symbol="RELIANCE",
            side="BUY",
            entry_price=Decimal("1320.00"),
            stop_price=Decimal("1300.00"),
            timestamp=ts,
            atr_pct=Decimal("1.20"),
            regime=regime,
        )
        self.assertIsNone(blocked)

    def test_05_guardrail_audit_excludes_self_and_passes(self) -> None:
        self.assertEqual(audit_codebase_guardrails("nifty200_paper_trader_v5_complete"), [])

    def test_06_historical_csv_fixture_and_feeds(self) -> None:
        csv_path = Path(__file__).resolve().parent.parent / "data_feeds" / "sample_90d_options.csv"
        bars = load_historical_option_bars(csv_path)
        self.assertEqual(len(bars), 3)
        rep = run_90d_option_replay(sessions_from_historical_bars(bars))
        self.assertEqual(rep["data_source"], "HISTORICAL_CSV")
        self.assertEqual(rep["executed_trades"], 3)

        with tempfile.TemporaryDirectory() as tmpdir:
            trades = [
                ClosedPaperTrade("2026-09-01", "OPTIONS", "KULLAMAGI_ORB", Decimal("4600.00"), Decimal("100.00"), Decimal("4500.00"))
            ]
            xlsx_path = export_journal_to_xlsx(trades, Path(tmpdir) / "journal.xlsx")
            self.assertTrue(xlsx_path.exists())
            rec = reconcile_db_ledger_journal(
                db_signal_ids=["SIG-1"],
                ledger_net_pnls=[Decimal("4500.00")],
                journal_trades=trades,
            )
            self.assertTrue(rec.is_balanced)
            stats = compute_strategy_analytics([("KULLAMAGI_ORB", Decimal("4500.00"))])
            self.assertTrue(stats[0].low_sample_warning)

        self.assertEqual(DhanFeedAdapter(BrokerFeedConfig(provider="DHAN")).build_subscription_payload(["13"])["broker"], "DHAN")
        self.assertEqual(AngelOneFeedAdapter(BrokerFeedConfig(provider="ANGEL")).build_subscription_payload(["999"])["broker"], "ANGEL_ONE")
        self.assertIn("btcusdt@trade", BinanceFeedAdapter(BrokerFeedConfig(provider="BINANCE")).build_stream_url(["btcusdt@trade"]))

    def test_07_block_deal_and_telegram_daily_summary(self) -> None:
        ts = datetime(2026, 12, 1, 10, 15, tzinfo=IST)
        blk = evaluate_clean_block_absorption(
            symbol="ITCHOTELS",
            timestamp=ts,
            block_price=Decimal("175.00"),
            stake_cleared_cleanly=True,
            ltp=Decimal("186.10"),
            orb_15m_high=Decimal("181.50"),
            vwap=Decimal("180.20"),
            rvol=Decimal("3.4"),
        )
        self.assertTrue(blk.allow_trade)

        sent: list[str] = []

        class _Resp:
            status = 200
            def __enter__(self): return self
            def __exit__(self, *a): return False

        def _fake_open(req, timeout=4.0):
            import json
            sent.append(json.loads(req.data.decode("utf-8"))["text"])
            return _Resp()

        notifier = TelegramPaperNotifier(bot_token="123:ABC", chat_id="-100999")
        with patch("urllib.request.urlopen", side_effect=_fake_open):
            ok = notifier.notify_daily_summary(
                trade_date="2026-12-01",
                buckets="I:2/5 S:0/3 O:1 (3/15)",
                gross_pnl_inr="43400.00",
                drag_inr="1350.00",
                net_pnl_inr="42050.00",
                cum_net_pnl_inr="76500.00",
            )
        self.assertTrue(ok)
        self.assertIn("42050.00", sent[0])


if __name__ == "__main__":
    unittest.main()
