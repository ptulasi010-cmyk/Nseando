from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Any
from zoneinfo import ZoneInfo

from backtest_engine import OhlcvBar, Trade, compute_metrics, run_intraday_backtest
from strategies_registry import STRATEGY_REGISTRY
from telegram_notifier import TelegramPaperNotifier

IST = ZoneInfo("Asia/Kolkata")


@dataclass(frozen=True, slots=True)
class Strategy90DayEvaluation:
    strategy_id: str
    strategy_name: str
    bucket: str
    total_trades: int
    wins_count: int
    losses_count: int
    win_rate_pct: Decimal
    loss_rate_pct: Decimal
    rating_out_of_5: Decimal
    rating_tier: str
    net_pnl_inr: Decimal
    profit_factor: float | None
    max_drawdown_pct: Decimal
    winning_condition_1_to_90d: str
    losing_condition_1_to_90d: str
    phase_breakdown: list[dict[str, Any]]
    sample_win_trades: list[dict[str, Any]]
    sample_loss_trades: list[dict[str, Any]]


def _rating_from_win_rate(win_rate_pct: Decimal, net_pnl_inr: Decimal) -> tuple[Decimal, str]:
    # 0% -> 1.00, 50% -> 3.00, 100% -> 5.00, with small penalty if net P&L is negative
    raw = Decimal("1.00") + (win_rate_pct / Decimal("100")) * Decimal("4.00")
    if net_pnl_inr < Decimal("0.00"):
        raw -= Decimal("0.50")
    clamped = max(Decimal("1.00"), min(Decimal("5.00"), raw)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if clamped >= Decimal("4.20"):
        tier = "HIGH_WINNING_LEADER"
    elif clamped >= Decimal("3.20"):
        tier = "SOLID_POSITIVE"
    elif clamped >= Decimal("2.20"):
        tier = "MIXED_CAUTION"
    else:
        tier = "HIGH_LOSING_WEAK"
    return clamped, tier


def _describe_winning_and_losing_conditions(
    *,
    strategy_id: str,
    strategy_name: str,
    bucket: str,
    trades: list[Trade],
    phase_breakdown: list[dict[str, Any]],
) -> tuple[str, str]:
    win_reasons: dict[str, int] = {}
    loss_reasons: dict[str, int] = {}
    for t in trades:
        if t.net_pnl_inr > Decimal("0.00"):
            win_reasons[t.exit_reason] = win_reasons.get(t.exit_reason, 0) + 1
        else:
            loss_reasons[t.exit_reason] = loss_reasons.get(t.exit_reason, 0) + 1

    phase_summary = "; ".join(
        f"{p['phase']}: WR {p['win_rate_pct']}% / LR {p['loss_rate_pct']}% (Net ₹{p['net_pnl_inr']})"
        for p in phase_breakdown
    )

    win_desc = (
        f"[{strategy_id} — {strategy_name} ({bucket})] Day 1→Day 90 Winning Condition: "
        f"Strategy rules trigger with valid ATR stop/target sizing and positive net P&L after NSE TCA; "
        f"exit breakdown={win_reasons or {'NONE': 0}}. Progression across 90d: {phase_summary}."
    )
    loss_desc = (
        f"[{strategy_id} — {strategy_name} ({bucket})] Day 1→Day 90 Losing Condition: "
        f"False breakouts/reversals hit stop-loss or close adverse at session end before target, "
        f"or charges/slippage erode small moves; exit breakdown={loss_reasons or {'NONE': 0}}. "
        f"Progression across 90d: {phase_summary}."
    )
    return win_desc, loss_desc


def evaluate_90d_strategy_leaderboard(
    *,
    symbol: str,
    bars: list[OhlcvBar],
    strategy_ids: list[str] | None = None,
    lookback: int = 20,
    notifier: TelegramPaperNotifier | None = None,
    notify_telegram: bool = False,
) -> dict[str, Any]:
    if not bars:
        raise ValueError("bars must not be empty")

    ordered = sorted(bars, key=lambda b: b.ts)
    end_ts = ordered[-1].ts
    start_90d = end_ts - timedelta(days=90)
    bars_90d = [b for b in ordered if b.ts >= start_90d] or ordered
    day1_ts = bars_90d[0].ts

    # Three 30-day windows spanning Day 1 -> Day 30 -> Day 60 -> Day 90
    d30 = day1_ts + timedelta(days=30)
    d60 = day1_ts + timedelta(days=60)

    target_ids = strategy_ids or list(STRATEGY_REGISTRY.keys())
    evaluations: list[Strategy90DayEvaluation] = []
    eff_lookback = min(lookback, max(2, len(bars_90d) // 4)) if len(bars_90d) >= 4 else 2

    for sid in target_ids:
        sdef = STRATEGY_REGISTRY.get(sid)
        if sdef is None:
            continue
        rep = run_intraday_backtest(
            symbol=symbol,
            bars=bars_90d,
            strategy_id=sid,
            lookback=eff_lookback,
        )
        trades: list[Trade] = list(rep["trades"])
        n = len(trades)
        wins = [t for t in trades if t.net_pnl_inr > Decimal("0.00")]
        losses = [t for t in trades if t.net_pnl_inr <= Decimal("0.00")]
        w_cnt = len(wins)
        l_cnt = len(losses)

        if n > 0:
            win_pct = ((Decimal(w_cnt) / Decimal(n)) * Decimal("100")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            loss_pct = ((Decimal(l_cnt) / Decimal(n)) * Decimal("100")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        else:
            win_pct = Decimal("0.00")
            loss_pct = Decimal("0.00")

        net_pnl = Decimal(str(rep["metrics"].get("net_pnl_inr") or "0.00"))
        rating, tier = _rating_from_win_rate(win_pct, net_pnl)

        phases_spec = [
            ("Day 1-30", lambda ts: ts <= d30),
            ("Day 31-60", lambda ts: d30 < ts <= d60),
            ("Day 61-90", lambda ts: ts > d60),
        ]
        phase_rows: list[dict[str, Any]] = []
        for pname, pred in phases_spec:
            p_trades = [t for t in trades if pred(t.entry_ts)]
            pn = len(p_trades)
            pw = sum(1 for t in p_trades if t.net_pnl_inr > Decimal("0.00"))
            pl = pn - pw
            pwr = ((Decimal(pw) / Decimal(pn)) * Decimal("100")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if pn else Decimal("0.00")
            plr = ((Decimal(pl) / Decimal(pn)) * Decimal("100")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if pn else Decimal("0.00")
            pnet = sum((t.net_pnl_inr for t in p_trades), Decimal("0.00")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            phase_rows.append(
                {
                    "phase": pname,
                    "trades": pn,
                    "wins": pw,
                    "losses": pl,
                    "win_rate_pct": str(pwr),
                    "loss_rate_pct": str(plr),
                    "net_pnl_inr": str(pnet),
                }
            )

        win_cond, loss_cond = _describe_winning_and_losing_conditions(
            strategy_id=sid,
            strategy_name=sdef.name,
            bucket=sdef.default_bucket,
            trades=trades,
            phase_breakdown=phase_rows,
        )

        evaluations.append(
            Strategy90DayEvaluation(
                strategy_id=sid,
                strategy_name=sdef.name,
                bucket=sdef.default_bucket,
                total_trades=n,
                wins_count=w_cnt,
                losses_count=l_cnt,
                win_rate_pct=win_pct,
                loss_rate_pct=loss_pct,
                rating_out_of_5=rating,
                rating_tier=tier,
                net_pnl_inr=net_pnl,
                profit_factor=rep["metrics"].get("profit_factor"),
                max_drawdown_pct=Decimal(str(rep["metrics"].get("max_drawdown_pct") or "0.00")),
                winning_condition_1_to_90d=win_cond,
                losing_condition_1_to_90d=loss_cond,
                phase_breakdown=phase_rows,
                sample_win_trades=[
                    {
                        "entry_ts": t.entry_ts.isoformat(),
                        "exit_ts": t.exit_ts.isoformat(),
                        "exit_reason": t.exit_reason,
                        "net_pnl_inr": str(t.net_pnl_inr),
                        "r_multiple": str(t.r_multiple),
                    }
                    for t in wins[:3]
                ],
                sample_loss_trades=[
                    {
                        "entry_ts": t.entry_ts.isoformat(),
                        "exit_ts": t.exit_ts.isoformat(),
                        "exit_reason": t.exit_reason,
                        "net_pnl_inr": str(t.net_pnl_inr),
                        "r_multiple": str(t.r_multiple),
                    }
                    for t in losses[:3]
                ],
            )
        )

    evaluations.sort(key=lambda e: (e.win_rate_pct, e.net_pnl_inr, e.total_trades), reverse=True)
    leader = evaluations[0] if evaluations else None

    tg_sent = False
    if notify_telegram and evaluations:
        tg = notifier or TelegramPaperNotifier()
        tg_sent = tg.notify_90d_strategy_leaderboard(symbol=symbol.upper(), evaluations=evaluations[:5])

    return {
        "mode": "PAPER_ONLY",
        "symbol": symbol.upper(),
        "window_days": 90,
        "from_ts": bars_90d[0].ts.isoformat(),
        "to_ts": bars_90d[-1].ts.isoformat(),
        "data_source": bars_90d[0].data_source,
        "label": "REAL DATA" if bars_90d[0].data_source.startswith("REAL_") else "NON-REAL DATA: not evidence of performance",
        "highest_winning_strategy": (
            {
                "strategy_id": leader.strategy_id,
                "name": leader.strategy_name,
                "bucket": leader.bucket,
                "win_rate_pct": str(leader.win_rate_pct),
                "loss_rate_pct": str(leader.loss_rate_pct),
                "rating_out_of_5": str(leader.rating_out_of_5),
                "rating_tier": leader.rating_tier,
                "net_pnl_inr": str(leader.net_pnl_inr),
                "winning_condition_1_to_90d": leader.winning_condition_1_to_90d,
                "losing_condition_1_to_90d": leader.losing_condition_1_to_90d,
                "phase_breakdown": leader.phase_breakdown,
            }
            if leader is not None
            else None
        ),
        "telegram_sent": tg_sent,
        "strategies": [
            {
                "strategy_id": e.strategy_id,
                "name": e.strategy_name,
                "bucket": e.bucket,
                "total_trades": e.total_trades,
                "wins": e.wins_count,
                "losses": e.losses_count,
                "win_rate_pct": str(e.win_rate_pct),
                "loss_rate_pct": str(e.loss_rate_pct),
                "rating_out_of_5": str(e.rating_out_of_5),
                "rating_tier": e.rating_tier,
                "net_pnl_inr": str(e.net_pnl_inr),
                "profit_factor": e.profit_factor,
                "max_drawdown_pct": str(e.max_drawdown_pct),
                "winning_condition_1_to_90d": e.winning_condition_1_to_90d,
                "losing_condition_1_to_90d": e.losing_condition_1_to_90d,
                "phase_breakdown": e.phase_breakdown,
                "sample_win_trades": e.sample_win_trades,
                "sample_loss_trades": e.sample_loss_trades,
            }
            for e in evaluations
        ],
    }
