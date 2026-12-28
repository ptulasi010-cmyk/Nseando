from __future__ import annotations

from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from smart_paper_desk import BUCKET_CAPS, COMPULSORY_OPTION_BUYING_ONLY, TOTAL_DAILY_CAP, SmartPaperDesk
from telegram_notifier import TelegramPaperNotifier


def build_full_day_workflow_report(
    *,
    desk: SmartPaperDesk,
    trade_date: date,
    premarket_news: list[dict[str, Any]],
    executed_trades: list[dict[str, Any]],
    notifier: TelegramPaperNotifier | None = None,
    notify_telegram: bool = False,
) -> dict[str, Any]:
    """Builds structured premarket news, compulsory 5I/2S/8O execution ledger, and EOD reasoning."""
    quota = desk.snapshot(trade_date)

    news_section = [
        {
            "headline": str(item.get("headline", "")).strip(),
            "symbol": str(item.get("symbol", "MARKET")).strip().upper(),
            "sector": str(item.get("sector", "GENERAL")).strip().upper(),
            "bias": str(item.get("bias", "NEUTRAL")).strip().upper(),
            "catalyst_tag": str(item.get("catalyst_tag", "MACRO")).strip(),
        }
        for item in premarket_news
    ]

    ledger_rows: list[dict[str, Any]] = []
    bucket_counts = {"INTRADAY": 0, "SWING": 0, "OPTIONS": 0}
    total_net_pnl = Decimal("0.00")
    wins = 0
    losses = 0

    for tr in executed_trades:
        bucket = str(tr.get("bucket", "INTRADAY")).strip().upper()
        if bucket in bucket_counts:
            bucket_counts[bucket] += 1
        strategy_id = str(tr.get("strategy_id", "UNKNOWN")).strip().upper()
        trade_type = str(tr.get("trade_type", f"{bucket}_BUY")).strip().upper()
        symbol = str(tr.get("symbol", "")).strip().upper()
        entry_px = Decimal(str(tr.get("entry_price", "0.00")))
        exit_px = Decimal(str(tr.get("exit_price", "0.00")))
        net_pnl = Decimal(str(tr.get("net_pnl_inr", "0.00"))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        exit_reason = str(tr.get("exit_reason", "SESSION_CLOSE")).strip().upper()

        total_net_pnl += net_pnl
        if net_pnl > Decimal("0.00"):
            wins += 1
            outcome = "WIN"
        elif net_pnl < Decimal("0.00"):
            losses += 1
            outcome = "LOSS"
        else:
            outcome = "SCRATCH"

        reasoning = str(tr.get("reasoning") or "").strip()
        if not reasoning:
            reasoning = (
                f"{outcome} ({exit_reason}): {symbol} via {strategy_id} ({trade_type}) "
                f"entered at ₹{entry_px} and exited at ₹{exit_px} for net ₹{net_pnl}."
            )

        ledger_rows.append(
            {
                "symbol": symbol,
                "bucket": bucket,
                "trade_type": trade_type,
                "strategy_id": strategy_id,
                "entry_price": str(entry_px),
                "exit_price": str(exit_px),
                "exit_reason": exit_reason,
                "outcome": outcome,
                "net_pnl_inr": str(net_pnl),
                "day_end_reasoning": reasoning,
            }
        )

    compulsory_plan = {
        "intraday_target": BUCKET_CAPS["INTRADAY"],
        "intraday_logged": bucket_counts["INTRADAY"],
        "swing_target": BUCKET_CAPS["SWING"],
        "swing_logged": bucket_counts["SWING"],
        "option_buying_target": BUCKET_CAPS["OPTIONS"],
        "option_buying_logged": bucket_counts["OPTIONS"],
        "option_buying_only": COMPULSORY_OPTION_BUYING_ONLY,
        "total_target": TOTAL_DAILY_CAP,
        "total_logged": sum(bucket_counts.values()),
        "compulsory_mix_complete": (
            bucket_counts["INTRADAY"] == BUCKET_CAPS["INTRADAY"]
            and bucket_counts["SWING"] == BUCKET_CAPS["SWING"]
            and bucket_counts["OPTIONS"] == BUCKET_CAPS["OPTIONS"]
        ),
    }

    day_end_summary = {
        "trade_date": trade_date.isoformat(),
        "total_trades": len(ledger_rows),
        "wins": wins,
        "losses": losses,
        "net_pnl_inr": str(total_net_pnl.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
        "compulsory_plan": compulsory_plan,
        "desk_quota_snapshot": quota,
    }

    tg_sent = False
    if notify_telegram:
        tg = notifier or TelegramPaperNotifier()
        msg = (
            f"*[PAPER_ONLY] FULL DAY WORKFLOW REPORT ({trade_date.isoformat()})*\n"
            f"*Premarket News Items:* `{len(news_section)}`\n"
            f"*Compulsory Mix (5I / 2S / 8O-Buy):* "
            f"`I:{bucket_counts['INTRADAY']}/5 | S:{bucket_counts['SWING']}/2 | O:{bucket_counts['OPTIONS']}/8`\n"
            f"*Day-End Result:* `{wins}W / {losses}L` | *Net P&L:* `₹{day_end_summary['net_pnl_inr']}`"
        )
        tg_sent = tg.send_markdown(msg)

    return {
        "mode": "PAPER_ONLY",
        "trade_date": trade_date.isoformat(),
        "premarket_news_scan": news_section,
        "day_trade_execution_ledger": ledger_rows,
        "day_end_result_and_reasoning": day_end_summary,
        "telegram_sent": tg_sent,
    }
