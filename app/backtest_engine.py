"""
Intraday equity backtester for NIFTY 200 stocks.

Rules that keep results honest
------------------------------
* No look-ahead: a decision on bar k uses bars 0..k only. Entry is at the open of bar k+1.
* Exits: stop and target via execution_simulator.evaluate_bar_exit (gap and same-bar rules).
  A position still open at the last bar of the session is closed at that bar's close.
* Costs: every trade is priced by cost_and_tca.compute_nse_tca. Slippage is included in that function.
* Risk: sizing via risk_engine.compute_position_sizing; sector and gross exposure and the kill switch
  are enforced via PortfolioStabilizer. One position per symbol at a time.
* Data provenance: every report states its data source. Anything not prefixed REAL_ is labelled
  NON-REAL, and must not be presented as trading performance.

Stop placement uses ATR and is an assumption of this backtest, not a validated strategy rule.
The regime is fixed at NORMAL because no historical regime feed is included.
"""
from __future__ import annotations

import csv
import random
import statistics
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Callable
from zoneinfo import ZoneInfo

from band_screener import build_market_bar_context
from cost_and_tca import compute_nse_tca
from execution_simulator import evaluate_bar_exit
from risk_engine import CAPITAL_INR, PortfolioStabilizer, RegimeDecision, compute_position_sizing
from strategies_registry import STRATEGY_REGISTRY, MarketBarContext, resolve_authoritative_sector

IST = ZoneInfo("Asia/Kolkata")
SESSION_OPEN = time(9, 15)
SESSION_CLOSE = time(15, 30)
REQUIRED_COLUMNS = ("timestamp", "open", "high", "low", "close", "volume", "data_source")
DISCLAIMER = (
    "Historical simulation under stated assumptions. It is not evidence of live or future trading performance "
    "unless the data source is real, the period is out of sample, and the assumptions have been validated."
)


@dataclass(frozen=True, slots=True)
class OhlcvBar:
    ts: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int
    data_source: str


@dataclass(frozen=True, slots=True)
class Trade:
    symbol: str
    strategy_id: str
    side: str
    entry_ts: datetime
    exit_ts: datetime
    entry_price: Decimal
    exit_price: Decimal
    exit_reason: str
    quantity: int
    gross_pnl_inr: Decimal
    net_pnl_inr: Decimal
    initial_risk_inr: Decimal
    r_multiple: Decimal


def load_ohlcv_csv(path: str | Path) -> list[OhlcvBar]:
    """Load bars from CSV. Timestamps must include an offset. The data_source column is required."""
    bars: list[OhlcvBar] = []
    with open(path, newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        missing = set(REQUIRED_COLUMNS) - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"missing columns: {sorted(missing)}")
        for row in reader:
            ts = datetime.fromisoformat(row["timestamp"])
            if ts.tzinfo is None:
                raise ValueError("timestamps must include an offset, e.g. +05:30")
            bars.append(
                OhlcvBar(
                    ts=ts.astimezone(IST),
                    open=Decimal(row["open"]),
                    high=Decimal(row["high"]),
                    low=Decimal(row["low"]),
                    close=Decimal(row["close"]),
                    volume=int(row["volume"]),
                    data_source=row["data_source"].strip(),
                )
            )
    return bars


def validate_bars(bars: list[OhlcvBar]) -> list[str]:
    """Return data-quality problems. An empty list means the bars are usable."""
    if not bars:
        return ["no bars"]
    issues: list[str] = []
    sources = {b.data_source for b in bars}
    if len(sources) > 1:
        issues.append(f"mixed data sources: {sorted(sources)}")
    for idx, b in enumerate(bars):
        if min(b.open, b.high, b.low, b.close) <= Decimal("0"):
            issues.append(f"bar {idx}: non-positive price")
        if not (b.low <= min(b.open, b.close) and b.high >= max(b.open, b.close) and b.low <= b.high):
            issues.append(f"bar {idx}: inconsistent OHLC")
        if b.volume < 0:
            issues.append(f"bar {idx}: negative volume")
        t = b.ts.timetz().replace(tzinfo=None)
        if not (SESSION_OPEN <= t < SESSION_CLOSE):
            issues.append(f"bar {idx}: outside session {b.ts.isoformat()}")
        if idx and b.ts <= bars[idx - 1].ts:
            issues.append(f"bar {idx}: timestamp not strictly increasing")
        if len(issues) > 50:
            issues.append("...more issues truncated")
            break
    return issues


def _rows(bars: list[OhlcvBar]) -> list[dict[str, str]]:
    return [
        {"ts": b.ts.isoformat(), "open": str(b.open), "high": str(b.high), "low": str(b.low),
         "close": str(b.close), "volume": str(b.volume)}
        for b in bars
    ]


def _q2(v: Decimal) -> Decimal:
    return v.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def run_intraday_backtest(
    *,
    symbol: str,
    bars: list[OhlcvBar],
    strategy_id: str,
    lookback: int = 120,
    stop_atr_mult: Decimal = Decimal("1.5"),
    target_rr: Decimal = Decimal("2"),
    capital: Decimal = CAPITAL_INR,
    evaluator: Callable[[MarketBarContext], tuple[bool, str, str]] | None = None,
) -> dict[str, object]:
    issues = validate_bars(bars)
    if issues:
        raise ValueError("bar data failed validation: " + "; ".join(issues[:5]))
    if evaluator is None:
        if strategy_id not in STRATEGY_REGISTRY:
            raise KeyError(f"unknown strategy: {strategy_id}")
        evaluator = STRATEGY_REGISTRY[strategy_id].evaluator

    sym = symbol.strip().upper()
    sector = resolve_authoritative_sector(sym)
    regime = RegimeDecision(state="NORMAL", risk_multiplier=Decimal("1.00"), reason="NORMAL_REGIME")
    stab = PortfolioStabilizer(capital_inr=capital, equity_inr=capital, peak_equity_inr=capital)
    rows = _rows(bars)
    trades: list[Trade] = []
    decisions_skipped = {"kill_switch": 0, "paused": 0, "sizing": 0, "sector_or_gross": 0}
    # Days on which the risk state blocked every new entry. Reported alongside the metrics:
    # a run that spends a third of its sessions halted does not have the expectancy it prints.
    days_halted: set[date] = set()
    days_seen: set[date] = set()
    pos: dict[str, object] | None = None
    n = len(bars)

    for k in range(n):
        bar = bars[k]
        day = bar.ts.date()
        stab.roll_day(day)
        days_seen.add(day)

        if pos is not None:
            last_of_day = (k == n - 1) or (bars[k + 1].ts.date() != day)
            exit_hit = evaluate_bar_exit(
                side=pos["side"], stop_price=pos["stop"], target_price=pos["target"],
                bar_open=bar.open, bar_high=bar.high, bar_low=bar.low,
            )
            if exit_hit.triggered:
                exit_price, reason = exit_hit.fill_price, exit_hit.reason
            elif last_of_day:
                exit_price, reason = bar.close, "SESSION_CLOSE"
            else:
                continue
            tca = compute_nse_tca(
                segment="EQUITY_INTRADAY", side=pos["side"], entry_price=pos["entry"],
                exit_price=exit_price, quantity=pos["qty"],
            )
            stab.release_sector(sector, pos["notional"])
            stab.record_trade_outcome(pos["strategy_id"], tca.net_pnl_inr > Decimal("0"), tca.net_pnl_inr)
            risk = pos["risk"]
            trades.append(Trade(
                symbol=sym, strategy_id=pos["strategy_id"], side=pos["side"], entry_ts=pos["entry_ts"],
                exit_ts=bar.ts, entry_price=pos["entry"], exit_price=exit_price, exit_reason=reason,
                quantity=pos["qty"], gross_pnl_inr=tca.gross_pnl_inr, net_pnl_inr=tca.net_pnl_inr,
                initial_risk_inr=risk,
                r_multiple=(tca.net_pnl_inr / risk).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP) if risk > 0 else Decimal("0"),
            ))
            pos = None
            continue

        # Entry decision. Uses bars 0..k only and fills at the open of bar k+1.
        if k < lookback - 1 or k + 1 >= n or bars[k + 1].ts.date() != day:
            continue
        if stab.kill_switch_triggered:
            decisions_skipped["kill_switch"] += 1
            days_halted.add(day)
            continue
        if stab.is_strategy_paused(strategy_id):
            decisions_skipped["paused"] += 1
            continue

        ctx = build_market_bar_context(sym, rows[k - lookback + 1: k + 1])
        ok, side, _reason = evaluator(ctx)
        if not ok or ctx.atr_14 <= 0 or side not in ("BUY", "SELL"):
            continue

        entry = bars[k + 1].open
        stop_dist = Decimal(stop_atr_mult) * ctx.atr_14
        if side == "BUY":
            stop = _q2(entry - stop_dist)
            target = _q2(entry + target_rr * (entry - stop))
        else:
            stop = _q2(entry + stop_dist)
            target = _q2(entry - target_rr * (stop - entry))
        if stop <= 0 or target <= 0 or stop == entry:
            continue

        sizing = compute_position_sizing(
            symbol=sym, side=side, entry_price=entry, stop_price=stop,
            atr_pct=(ctx.atr_14 / entry * Decimal("100")), regime=regime,
            current_equity=stab.equity_inr, drawdown_pct=stab.drawdown_pct,
        )
        if sizing is None:
            decisions_skipped["sizing"] += 1
            continue
        if not stab.can_open(sector, sizing.notional_value):
            decisions_skipped["sector_or_gross"] += 1
            continue
        stab.reserve_sector(sector, sizing.notional_value)
        pos = {
            "side": side, "entry": entry, "stop": stop, "target": target, "qty": sizing.quantity,
            "notional": sizing.notional_value, "strategy_id": strategy_id, "entry_ts": bars[k + 1].ts,
            # R multiples divide by what the quantity actually risks, not by the pre-cap budget.
            "risk": sizing.actual_risk_inr if sizing.actual_risk_inr > Decimal("0") else sizing.risk_amount_inr,
        }

    source = bars[0].data_source
    report = {
        "symbol": sym,
        "strategy_id": strategy_id,
        "data_source": source,
        "is_real_data": source.startswith("REAL_"),
        "label": "REAL DATA" if source.startswith("REAL_") else "NON-REAL DATA: not evidence of performance",
        "bars": n,
        "trades": trades,
        "skipped_decisions": decisions_skipped,
        "sessions": len(days_seen),
        "sessions_halted": len(days_halted),
        "halted_fraction": (round(len(days_halted) / len(days_seen), 4) if days_seen else 0.0),
        "metrics": compute_metrics(trades, capital),
        "disclaimer": DISCLAIMER,
    }
    return report


def compute_metrics(trades: list[Trade], capital: Decimal = CAPITAL_INR) -> dict[str, object]:
    n = len(trades)
    if n == 0:
        return {"trades": 0, "net_pnl_inr": "0.00", "win_rate": None, "profit_factor": None,
                "expectancy_inr": None, "avg_r": None, "max_drawdown_inr": "0.00", "max_drawdown_pct": "0.00",
                "recovery_factor": None, "sharpe_trade_level": None, "sortino_trade_level": None,
                "max_consecutive_wins": 0, "max_consecutive_losses": 0}
    nets = [t.net_pnl_inr for t in trades]
    total = sum(nets, Decimal("0"))
    wins = [x for x in nets if x > 0]
    losses = [x for x in nets if x <= 0]
    gross_profit = sum(wins, Decimal("0"))
    gross_loss = -sum(losses, Decimal("0"))

    equity = capital
    peak = capital
    max_dd = Decimal("0")
    for x in nets:
        equity += x
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
    max_dd_pct = (max_dd / peak * Decimal("100")) if peak > 0 else Decimal("0")

    mean = float(total) / n
    sd = statistics.stdev([float(x) for x in nets]) if n > 1 else 0.0
    downside = [min(float(x), 0.0) for x in nets]
    dd_dev = (sum(d * d for d in downside) / n) ** 0.5
    # This is the t-statistic of the mean trade, not a Sharpe ratio: multiplying by sqrt(n)
    # makes it grow with trade count at constant per-trade performance. Reported as such.
    t_stat = (mean / sd) * (n ** 0.5) if sd > 0 else None
    sortino = (mean / dd_dev) * (n ** 0.5) if dd_dev > 0 else None

    max_w = max_l = cur_w = cur_l = 0
    for x in nets:
        if x > 0:
            cur_w += 1
            cur_l = 0
        else:
            cur_l += 1
            cur_w = 0
        max_w = max(max_w, cur_w)
        max_l = max(max_l, cur_l)

    return {
        "trades": n,
        "net_pnl_inr": str(_q2(total)),
        "gross_profit_inr": str(_q2(gross_profit)),
        "gross_loss_inr": str(_q2(gross_loss)),
        "win_rate": round(len(wins) / n, 4),
        "profit_factor": round(float(gross_profit / gross_loss), 4) if gross_loss > 0 else None,
        "expectancy_inr": str(_q2(total / n)),
        "avg_r": round(float(sum((t.r_multiple for t in trades), Decimal("0")) / n), 4),
        "max_drawdown_inr": str(_q2(max_dd)),
        "max_drawdown_pct": str(max_dd_pct.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
        "recovery_factor": round(float(total / max_dd), 4) if max_dd > 0 else None,
        "mean_trade_inr": round(mean, 2),
        "stdev_trade_inr": round(sd, 2),
        # Kept under the old key for existing reports; it is a t-statistic.
        "sharpe_trade_level": round(t_stat, 4) if t_stat is not None else None,
        "t_stat": round(t_stat, 4) if t_stat is not None else None,
        "sortino_trade_level": round(sortino, 4) if sortino is not None else None,
        "max_consecutive_wins": max_w,
        "max_consecutive_losses": max_l,
    }


def walk_forward_stability(trades: list[Trade], folds: int = 4, capital: Decimal = CAPITAL_INR) -> list[dict[str, object]]:
    """
    Split trades into contiguous chronological folds and report metrics per fold.
    This is a stability check. No parameters are fitted, so there is no in-sample selection to leak.
    """
    if folds < 1:
        raise ValueError("folds must be >= 1")
    if not trades:
        return []
    k = min(folds, len(trades))
    size = -(-len(trades) // k)
    out = []
    for i in range(0, len(trades), size):
        chunk = trades[i:i + size]
        out.append({"fold": len(out) + 1, "from": chunk[0].entry_ts.isoformat(),
                    "to": chunk[-1].exit_ts.isoformat(), "metrics": compute_metrics(chunk, capital)})
    return out


def monte_carlo_trade_bootstrap(trades: list[Trade], *, sims: int = 1000, seed: int = 42,
                                capital: Decimal = CAPITAL_INR) -> dict[str, object] | None:
    """
    Bootstrap resampling of trade net P&L. Shows dispersion under resampling of the observed trades only.
    It does not model regime change, new strategies, or unseen market conditions.
    """
    if not trades:
        return None
    rng = random.Random(seed)
    finals: list[float] = []
    dds: list[float] = []
    pool = [float(t.net_pnl_inr) for t in trades]
    for _ in range(sims):
        path = [rng.choice(pool) for _ in range(len(pool))]
        eq = float(capital)
        peak = eq
        dd = 0.0
        for x in path:
            eq += x
            peak = max(peak, eq)
            dd = max(dd, peak - eq)
        finals.append(eq)
        dds.append(dd)
    finals.sort()
    dds.sort()

    def pct(xs: list[float], p: float) -> float:
        return xs[min(len(xs) - 1, int(p * (len(xs) - 1)))]

    return {
        "simulations": sims,
        "seed": seed,
        "final_equity_p5": round(pct(finals, 0.05), 2),
        "final_equity_p50": round(pct(finals, 0.50), 2),
        "final_equity_p95": round(pct(finals, 0.95), 2),
        "max_drawdown_p50": round(pct(dds, 0.50), 2),
        "max_drawdown_p95": round(pct(dds, 0.95), 2),
    }
