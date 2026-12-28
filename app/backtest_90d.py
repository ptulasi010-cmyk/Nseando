from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal

from cost_and_tca import compute_nse_tca
from data_feeds.market_data_loader import HistoricalOptionBar
from risk_engine import evaluate_market_regime
from smart_paper_desk import SmartPaperDesk, evaluate_option_bar


@dataclass(frozen=True, slots=True)
class SimulatedOptionSession:
    timestamp: datetime
    underlying: Literal["NIFTY", "BANKNIFTY"]
    spot_price: Decimal
    signal_side: Literal["BUY", "SELL"]
    bid_premium: Decimal
    ask_premium: Decimal
    iv_pct: Decimal
    exit_bar_ts: datetime
    bar_low_prem: Decimal
    bar_high_prem: Decimal
    bar_close_prem: Decimal
    expiry_date: str = "2026-12-03"
    expiry_code: str = "26D03"
    is_expiry_day: bool = False
    data_source: str = "SYNTHETIC_SIMULATION"


def sessions_from_historical_bars(bars: list[HistoricalOptionBar]) -> list[SimulatedOptionSession]:
    out: list[SimulatedOptionSession] = []
    for b in bars:
        und: Literal["NIFTY", "BANKNIFTY"] = "BANKNIFTY" if b.underlying == "BANKNIFTY" else "NIFTY"
        side: Literal["BUY", "SELL"] = "SELL" if b.signal_side == "SELL" else "BUY"
        out.append(
            SimulatedOptionSession(
                timestamp=b.timestamp,
                underlying=und,
                spot_price=b.spot_price,
                signal_side=side,
                bid_premium=b.bid_premium,
                ask_premium=b.ask_premium,
                iv_pct=b.iv_pct,
                exit_bar_ts=b.exit_bar_ts,
                bar_low_prem=b.bar_low_prem,
                bar_high_prem=b.bar_high_prem,
                bar_close_prem=b.bar_close_prem,
                data_source=b.data_source,
            )
        )
    return out


def run_90d_option_replay(
    sessions: list[SimulatedOptionSession],
    *,
    data_source_label: str | None = None,
) -> dict[str, object]:
    desk = SmartPaperDesk()
    regime = evaluate_market_regime(india_vix=Decimal("14.5"), nifty_intraday_drawdown_pct=Decimal("0.2"))
    executed = 0
    wins = 0
    net_total = Decimal("0.00")
    sources = {s.data_source for s in sessions} if sessions else {"NONE"}
    resolved_source = data_source_label or (next(iter(sources)) if len(sources) == 1 else "MIXED_SOURCES")

    for sess in sessions:
        plan = desk.enter_option_buy(
            underlying=sess.underlying,
            spot_price=sess.spot_price,
            signal_side=sess.signal_side,
            expiry_date=sess.expiry_date,
            expiry_code=sess.expiry_code,
            is_expiry_day=sess.is_expiry_day,
            bid_premium=sess.bid_premium,
            ask_premium=sess.ask_premium,
            iv_pct=sess.iv_pct,
            timestamp=sess.timestamp,
            regime=regime,
        )
        if plan is None:
            continue
        ev = evaluate_option_bar(
            plan,
            bar_ts=sess.exit_bar_ts,
            low_prem=sess.bar_low_prem,
            high_prem=sess.bar_high_prem,
            close_prem=sess.bar_close_prem,
        )
        if ev.effective_exit_price is None:
            continue
        tca = compute_nse_tca(
            segment="NFO_OPTIONS",
            side="BUY",
            entry_price=plan.entry_premium,
            exit_price=ev.effective_exit_price,
            quantity=plan.quantity,
        )
        executed += 1
        net_total += tca.net_pnl_inr
        if tca.net_pnl_inr > Decimal("0.00"):
            wins += 1

    return {
        "mode": "PAPER_ONLY",
        "data_source": resolved_source,
        "executed_trades": executed,
        "wins": wins,
        "net_pnl_inr": str(net_total.quantize(Decimal("0.01"))),
    }
