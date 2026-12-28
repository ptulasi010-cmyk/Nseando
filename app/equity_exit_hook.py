"""
Automatic Kill-Switch Wiring for Equity Exits.
Computes net Decimal P&L after NSE TCA charges and updates PortfolioStabilizer
automatically on equity SL/Target/EOD exits (matching option exits).
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Callable, Literal

from cost_and_tca import compute_nse_tca
from risk_engine import PortfolioStabilizer
from telegram_notifier import TelegramPaperNotifier


def close_equity_position(
    *,
    trade_id: str,
    symbol: str,
    strategy_id: str,
    segment: Literal["EQUITY_INTRADAY", "EQUITY_DELIVERY"] = "EQUITY_INTRADAY",
    side: Literal["BUY", "SELL"],
    quantity: int,
    entry_price: Decimal,
    exit_price: Decimal,
    exit_reason: str,
    exit_timestamp: datetime,
    stabilizer: PortfolioStabilizer,
    record_outcome_fn: Callable[..., dict] | None = None,
    notifier: TelegramPaperNotifier | None = None,
) -> dict:
    tca = compute_nse_tca(
        segment=segment,
        side=side,
        entry_price=entry_price,
        exit_price=exit_price,
        quantity=quantity,
    )
    is_win = tca.net_pnl_inr > Decimal("0.00")
    stabilizer.record_trade_outcome(
        strategy_id=strategy_id,
        is_win=is_win,
        net_pnl_inr=tca.net_pnl_inr,
    )

    callback_res = None
    if record_outcome_fn is not None:
        callback_res = record_outcome_fn(
            trade_id=trade_id,
            symbol=symbol,
            strategy_id=strategy_id,
            net_pnl_inr=tca.net_pnl_inr,
            exit_reason=exit_reason,
            exit_timestamp=exit_timestamp.isoformat(),
        )

    ks = stabilizer.kill_switch_triggered() if callable(stabilizer.kill_switch_triggered) else stabilizer.kill_switch_triggered
    if notifier is not None:
        notifier.notify_trade_exit(
            symbol_or_contract=symbol,
            exit_reason=exit_reason,
            entry_price=entry_price,
            effective_exit_price=tca.effective_exit_price,
            gross_pnl_inr=tca.gross_pnl_inr,
            charges_and_slippage_inr=tca.total_charges_and_slippage_inr,
            net_pnl_inr=tca.net_pnl_inr,
        )
        if ks:
            notifier.notify_guard_or_halt(
                event_type="KILL_SWITCH_TRIGGERED",
                detail=f"Triggered after {symbol} ({strategy_id}) exit: {exit_reason}",
            )
    return {
        "trade_id": trade_id,
        "symbol": symbol,
        "strategy_id": strategy_id,
        "gross_pnl_inr": str(tca.gross_pnl_inr),
        "charges_and_slippage_inr": str(tca.total_charges_and_slippage_inr),
        "net_pnl_inr": str(tca.net_pnl_inr),
        "is_win": is_win,
        "exit_reason": exit_reason,
        "consecutive_losses": stabilizer.consecutive_losses,
        "kill_switch_triggered": bool(ks),
        "callback": callback_res,
    }
