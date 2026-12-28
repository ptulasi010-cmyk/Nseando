"""Unified Trade Plan, Market-Quote Option P&L, Shadow Log & Per-Strategy Ledger (PAPER_ONLY)."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Any
from zoneinfo import ZoneInfo

from nse_desk.cost_calculator import calculate_leg_charges
from nse_desk.stabilizer import NSE_LOT_SIZES
from execution_simulator import evaluate_bar_exit

IST = ZoneInfo("Asia/Kolkata")
ZERO = Decimal("0.00")
TWO = Decimal("2")
THREE = Decimal("3")
FOUR = Decimal("4")

LOT_SIZES: dict[str, int] = dict(NSE_LOT_SIZES)

STRIKE_STEPS: dict[str, Decimal] = {
    "NIFTY": Decimal("50"),
    "BANKNIFTY": Decimal("100"),
    "FINNIFTY": Decimal("50"),
    "MIDCPNIFTY": Decimal("25"),
}


def _q2(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


@dataclass(frozen=True, slots=True)
class StrategyTradePlan:
    strategy_id: str
    side: str  # "BUY" | "SELL"
    entry_price: Decimal
    stop_loss: Decimal
    risk_per_unit: Decimal
    target_1r2: Decimal
    target_1r3: Decimal
    target_1r4: Decimal
    exit_policy: str
    quote_source: str = "MARKET_BAR"
    option_symbol: str | None = None
    option_right: str | None = None
    strike_price: Decimal | None = None
    lot_size: int | None = None
    market_premium_inr: Decimal | None = None
    est_option_sl_inr: Decimal | None = None
    est_option_t1r2_inr: Decimal | None = None
    est_option_t1r3_inr: Decimal | None = None
    est_option_t1r4_inr: Decimal | None = None


def build_equity_trade_plan(
    *,
    strategy_id: str,
    side: str,
    entry_price: Decimal,
    atr_14: Decimal,
    exit_policy: str = "BRACKET_1R2_1R3_1R4_OR_EOD",
) -> StrategyTradePlan:
    entry = _q2(entry_price)
    atr = atr_14 if atr_14 > ZERO else _q2(entry * Decimal("0.01"))
    risk_dist = _q2(max(atr * Decimal("1.25"), entry * Decimal("0.0035")))
    norm_side = "SELL" if str(side).strip().upper() in ("SELL", "SHORT") else "BUY"

    if norm_side == "BUY":
        stop = _q2(max(Decimal("0.05"), entry - risk_dist))
        actual_r = max(Decimal("0.05"), _q2(entry - stop))
        t12 = _q2(entry + actual_r * TWO)
        t13 = _q2(entry + actual_r * THREE)
        t14 = _q2(entry + actual_r * FOUR)
    else:
        stop = _q2(entry + risk_dist)
        actual_r = max(Decimal("0.05"), _q2(stop - entry))
        t12 = _q2(max(Decimal("0.05"), entry - actual_r * TWO))
        t13 = _q2(max(Decimal("0.05"), entry - actual_r * THREE))
        t14 = _q2(max(Decimal("0.05"), entry - actual_r * FOUR))

    return StrategyTradePlan(
        strategy_id=strategy_id,
        side=norm_side,
        entry_price=entry,
        stop_loss=stop,
        risk_per_unit=actual_r,
        target_1r2=t12,
        target_1r3=t13,
        target_1r4=t14,
        exit_policy=exit_policy,
        quote_source="MARKET_BAR",
    )


def build_index_option_trade_plan(
    *,
    strategy_id: str,
    underlying_symbol: str,
    spot_ltp: Decimal,
    option_right: str,
    atr_14: Decimal | None = None,
    market_option_ltp: Decimal | None = None,
    option_stop_ltp: Decimal | None = None,
) -> StrategyTradePlan:
    """Build option plan strictly from supplied market option quote/LTP (never fabricates premiums)."""
    idx = underlying_symbol.strip().upper()
    step = STRIKE_STEPS.get(idx, Decimal("50"))
    lot = LOT_SIZES.get(idx, 50)
    right = "PE" if option_right.strip().upper() in ("PE", "PUT") else "CE"
    atm_strike = (spot_ltp / step).quantize(Decimal("1"), rounding=ROUND_HALF_UP) * step
    strike = (atm_strike - step) if right == "CE" else (atm_strike + step)

    if market_option_ltp is None or market_option_ltp <= ZERO:
        return StrategyTradePlan(
            strategy_id=strategy_id,
            side="BUY",
            entry_price=_q2(spot_ltp),
            stop_loss=_q2(spot_ltp),
            risk_per_unit=ZERO,
            target_1r2=_q2(spot_ltp),
            target_1r3=_q2(spot_ltp),
            target_1r4=_q2(spot_ltp),
            exit_policy="NO_MARKET_OPTION_QUOTE",
            quote_source="MISSING_MARKET_OPTION_QUOTE",
            option_symbol=f"{idx}_{int(strike)}{right}",
            option_right=right,
            strike_price=_q2(strike),
            lot_size=lot,
            market_premium_inr=None,
        )

    prem = _q2(market_option_ltp)
    if option_stop_ltp is not None and option_stop_ltp > ZERO and option_stop_ltp < prem:
        opt_sl = _q2(option_stop_ltp)
    else:
        opt_sl = _q2(max(Decimal("0.05"), prem * Decimal("0.80")))
    opt_r = max(Decimal("0.05"), _q2(prem - opt_sl))

    return StrategyTradePlan(
        strategy_id=strategy_id,
        side="BUY",
        entry_price=prem,
        stop_loss=opt_sl,
        risk_per_unit=opt_r,
        target_1r2=_q2(prem + opt_r * TWO),
        target_1r3=_q2(prem + opt_r * THREE),
        target_1r4=_q2(prem + opt_r * FOUR),
        exit_policy="OPTION_BRACKET_1R2_1R3_1R4_OR_EXPIRY_CUTOFF",
        quote_source="LIVE_OR_FEED_OPTION_QUOTE",
        option_symbol=f"{idx}_{int(strike)}{right}",
        option_right=right,
        strike_price=_q2(strike),
        lot_size=lot,
        market_premium_inr=prem,
        est_option_sl_inr=opt_sl,
        est_option_t1r2_inr=_q2(prem + opt_r * TWO),
        est_option_t1r3_inr=_q2(prem + opt_r * THREE),
        est_option_t1r4_inr=_q2(prem + opt_r * FOUR),
    )


def compute_nse_leg_charges(
    *,
    segment: str,
    side: str,
    price: Decimal,
    qty: int,
) -> Decimal:
    turnover = _q2(Decimal(max(0, qty)) * price)
    if turnover <= ZERO:
        return ZERO
    action = "BUY" if side.strip().upper() in ("BUY", "LONG") else "SELL"
    breakdown = calculate_leg_charges(segment=segment, order_action=action, turnover=turnover, num_orders=1)
    return _q2(Decimal(str(breakdown["total_charges"])))


@dataclass(frozen=True, slots=True)
class ShadowDecisionRecord:
    timestamp_ist: str
    symbol: str
    strategy_id: str
    bucket: str
    decision: str  # "APPROVED" | "REJECTED"
    reason_code: str
    entry_price: str | None = None
    stop_loss: str | None = None
    target_1r2: str | None = None
    target_1r3: str | None = None
    target_1r4: str | None = None


@dataclass
class StrategyVirtualAccount:
    strategy_id: str
    allocated_capital_inr: Decimal
    cash_inr: Decimal
    realized_pnl_inr: Decimal = ZERO
    open_positions: dict[str, dict[str, Any]] = field(default_factory=dict)
    closed_trades: list[dict[str, Any]] = field(default_factory=list)
    closed_on_bar_symbols: set[str] = field(default_factory=set)

    def clear_bar_cooldowns(self) -> None:
        self.closed_on_bar_symbols.clear()

    def open_position(
        self,
        symbol: str,
        qty: int,
        entry_price: Decimal,
        stop_loss: Decimal,
        target_1r2: Decimal,
        *,
        side: str = "BUY",
        segment: str = "EQ_INTRADAY",
        target_1r3: Decimal | None = None,
        target_1r4: Decimal | None = None,
    ) -> dict[str, Any]:
        sym = symbol.strip().upper()
        if sym in self.closed_on_bar_symbols:
            return {"ok": False, "reason": "SAME_BAR_EXIT_COOLDOWN"}
        norm_side = "SELL" if str(side).strip().upper() in ("SELL", "SHORT") else "BUY"
        notional = _q2(Decimal(qty) * entry_price)
        entry_charges = compute_nse_leg_charges(segment=segment, side=norm_side, price=entry_price, qty=qty)
        total_required = _q2(notional + entry_charges)
        if qty <= 0 or entry_price <= ZERO or total_required > self.cash_inr:
            return {"ok": False, "reason": "INSUFFICIENT_STRATEGY_CASH"}

        self.cash_inr = _q2(self.cash_inr - total_required)
        self.realized_pnl_inr = _q2(self.realized_pnl_inr - entry_charges)
        pos = {
            "symbol": sym,
            "side": norm_side,
            "segment": segment,
            "qty": qty,
            "entry_price": str(_q2(entry_price)),
            "stop_loss": str(_q2(stop_loss)),
            "target_1r2": str(_q2(target_1r2)),
            "target_1r3": str(_q2(target_1r3 if target_1r3 is not None else target_1r2)),
            "target_1r4": str(_q2(target_1r4 if target_1r4 is not None else target_1r2)),
            "notional_inr": str(notional),
            "entry_charges_inr": str(entry_charges),
            # Last known price, for mark-to-market equity. Starts at entry.
            "last_price": str(_q2(entry_price)),
        }
        self.open_positions[sym] = pos
        return {"ok": True, "position": pos}

    def close_position(
        self,
        symbol: str,
        exit_price: Decimal,
        exit_charges_inr: Decimal | None = None,
        *,
        exit_reason: str = "MANUAL_CLOSE",
    ) -> dict[str, Any]:
        sym = symbol.strip().upper()
        pos = self.open_positions.pop(sym, None)
        if not pos:
            return {"ok": False, "reason": "POSITION_NOT_FOUND"}
        qty = int(pos["qty"])
        entry = Decimal(pos["entry_price"])
        entry_charges = Decimal(pos.get("entry_charges_inr", "0.00"))
        side = str(pos.get("side", "BUY"))
        segment = str(pos.get("segment", "EQ_INTRADAY"))
        ex_px = _q2(exit_price)

        close_action = "SELL" if side == "BUY" else "BUY"
        ex_charges = (
            _q2(exit_charges_inr)
            if exit_charges_inr is not None
            else compute_nse_leg_charges(segment=segment, side=close_action, price=ex_px, qty=qty)
        )

        if side == "BUY":
            gross = _q2(Decimal(qty) * (ex_px - entry))
            cash_proceeds = _q2(Decimal(qty) * ex_px - ex_charges)
        else:
            gross = _q2(Decimal(qty) * (entry - ex_px))
            notional = Decimal(pos.get("notional_inr", str(Decimal(qty) * entry)))
            cash_proceeds = _q2(notional + gross - ex_charges)

        net_on_close = _q2(gross - ex_charges)
        total_round_trip_charges = _q2(entry_charges + ex_charges)
        self.cash_inr = _q2(self.cash_inr + cash_proceeds)
        self.realized_pnl_inr = _q2(self.realized_pnl_inr + net_on_close)
        self.closed_on_bar_symbols.add(sym)

        rec = {
            "strategy_id": self.strategy_id,
            "symbol": sym,
            "side": side,
            "qty": qty,
            "entry_price": str(entry),
            "exit_price": str(ex_px),
            "exit_reason": exit_reason,
            "gross_pnl_inr": str(gross),
            "entry_charges_inr": str(entry_charges),
            "exit_charges_inr": str(ex_charges),
            "charges_inr": str(total_round_trip_charges),
            "net_pnl_inr": str(_q2(gross - total_round_trip_charges)),
        }
        self.closed_trades.append(rec)
        return {"ok": True, "trade": rec}

    def evaluate_exits_on_bar(
        self,
        symbol: str,
        *,
        high_price: Decimal,
        low_price: Decimal,
        close_price: Decimal,
        open_price: Decimal | None = None,
        exit_charges_inr: Decimal | None = None,
    ) -> dict[str, Any] | None:
        """Check stop-loss first, then first target crossed in ascending order: 2R -> 3R -> 4R.

        Fills go through execution_simulator.evaluate_bar_exit, so a bar that opens through a
        level fills at the open (the gap) rather than at the level. Before this, the virtual
        accounts filled at the stop price and could not see a gap at all.
        """
        sym = symbol.strip().upper()
        pos = self.open_positions.get(sym)
        if not pos:
            return None
        side = str(pos.get("side", "BUY"))
        pos["last_price"] = str(_q2(close_price))
        sl = Decimal(pos["stop_loss"])
        t12 = Decimal(pos["target_1r2"])
        t13 = Decimal(pos.get("target_1r3", pos["target_1r2"]))
        t14 = Decimal(pos.get("target_1r4", pos["target_1r2"]))

        sim_side = "BUY" if side == "BUY" else "SELL"
        targets = (("TARGET_1R2_HIT", t12), ("TARGET_1R3_HIT", t13), ("TARGET_1R4_HIT", t14))

        if open_price is None:
            # No bar open supplied, so a gap cannot be modelled. Evaluate on the levels only,
            # which is the pre-v7.1.1 behaviour. Callers that have the open (the runtime does)
            # get the gap-aware path below.
            if side == "BUY":
                if low_price <= sl:
                    return self.close_position(sym, sl, exit_charges_inr=exit_charges_inr, exit_reason="STOP_LOSS_HIT")
                for label, tgt in targets:
                    if high_price >= tgt:
                        return self.close_position(sym, tgt, exit_charges_inr=exit_charges_inr, exit_reason=label)
            else:
                if high_price >= sl:
                    return self.close_position(sym, sl, exit_charges_inr=exit_charges_inr, exit_reason="STOP_LOSS_HIT")
                for label, tgt in targets:
                    if low_price <= tgt:
                        return self.close_position(sym, tgt, exit_charges_inr=exit_charges_inr, exit_reason=label)
            return None

        bar_open = open_price
        for label, tgt in targets:
            if sim_side == "BUY" and tgt <= sl:
                continue
            if sim_side == "SELL" and tgt >= sl:
                continue
            try:
                hit = evaluate_bar_exit(
                    side=sim_side,
                    stop_price=sl,
                    target_price=tgt,
                    bar_open=bar_open,
                    bar_high=high_price,
                    bar_low=low_price,
                )
            except ValueError:
                return None
            if not hit.triggered or hit.fill_price is None:
                continue
            if hit.reason == "STOP_LOSS":
                return self.close_position(
                    sym, hit.fill_price, exit_charges_inr=exit_charges_inr, exit_reason="STOP_LOSS_HIT"
                )
            return self.close_position(
                sym, hit.fill_price, exit_charges_inr=exit_charges_inr, exit_reason=label
            )
        return None

    def summary(self) -> dict[str, Any]:
        """Equity marked to the last known price, not to entry.

        Cash was reduced by the position's notional at entry, so equity is cash plus the
        position's current value: notional plus unrealized P&L for both sides.
        """
        open_value = ZERO
        unrealized = ZERO
        for p in self.open_positions.values():
            qty = Decimal(int(p["qty"]))
            entry = Decimal(p["entry_price"])
            last = Decimal(p.get("last_price", p["entry_price"]))
            sign = Decimal("1") if str(p.get("side", "BUY")) == "BUY" else Decimal("-1")
            open_value += Decimal(p["notional_inr"])
            unrealized += (last - entry) * qty * sign
        equity = _q2(self.cash_inr + open_value + unrealized)
        return {
            "strategy_id": self.strategy_id,
            "allocated_capital_inr": str(_q2(self.allocated_capital_inr)),
            "cash_inr": str(_q2(self.cash_inr)),
            "equity_inr": str(equity),
            "unrealized_pnl_inr": str(_q2(unrealized)),
            "realized_pnl_inr": str(_q2(self.realized_pnl_inr)),
            "open_count": len(self.open_positions),
            "closed_count": len(self.closed_trades),
        }


class ShadowAndVirtualAccountRegistry:
    def __init__(self, *, per_strategy_capital_inr: Decimal = Decimal("500000.00")) -> None:
        self.per_strategy_capital_inr = _q2(per_strategy_capital_inr)
        self.shadow_log: list[ShadowDecisionRecord] = []
        self.accounts: dict[str, StrategyVirtualAccount] = {}

    def get_or_create_account(self, strategy_id: str) -> StrategyVirtualAccount:
        sid = strategy_id.strip().upper()
        if sid not in self.accounts:
            self.accounts[sid] = StrategyVirtualAccount(
                strategy_id=sid,
                allocated_capital_inr=self.per_strategy_capital_inr,
                cash_inr=self.per_strategy_capital_inr,
            )
        return self.accounts[sid]

    def record_evaluation(
        self,
        *,
        symbol: str,
        strategy_id: str,
        bucket: str,
        approved: bool,
        reason_code: str,
        entry_price: Decimal | None = None,
        stop_loss: Decimal | None = None,
        target_1r2: Decimal | None = None,
        target_1r3: Decimal | None = None,
        target_1r4: Decimal | None = None,
        ts: datetime | None = None,
    ) -> ShadowDecisionRecord:
        now_ist = (ts or datetime.now(IST)).astimezone(IST).isoformat()
        rec = ShadowDecisionRecord(
            timestamp_ist=now_ist,
            symbol=symbol.strip().upper(),
            strategy_id=strategy_id.strip().upper(),
            bucket=bucket.strip().upper(),
            decision="APPROVED" if approved else "REJECTED",
            reason_code=reason_code,
            entry_price=str(_q2(entry_price)) if entry_price is not None else None,
            stop_loss=str(_q2(stop_loss)) if stop_loss is not None else None,
            target_1r2=str(_q2(target_1r2)) if target_1r2 is not None else None,
            target_1r3=str(_q2(target_1r3)) if target_1r3 is not None else None,
            target_1r4=str(_q2(target_1r4)) if target_1r4 is not None else None,
        )
        self.shadow_log.append(rec)
        return rec

    def rejected_decisions(self, strategy_id: str | None = None) -> list[ShadowDecisionRecord]:
        sid = strategy_id.strip().upper() if strategy_id else None
        return [
            r for r in self.shadow_log
            if r.decision == "REJECTED" and (sid is None or r.strategy_id == sid)
        ]

    def leaderboard(self) -> list[dict[str, Any]]:
        return [acc.summary() for acc in sorted(self.accounts.values(), key=lambda a: a.strategy_id)]

    def open_positions_for_symbol(self, symbol: str) -> int:
        """How many strategies currently hold this symbol. Used for the symbol exposure cap."""
        sym = symbol.strip().upper()
        return sum(1 for acc in self.accounts.values() if sym in acc.open_positions)

    def cluster_leaderboard(self) -> list[dict[str, Any]]:
        """P&L grouped by trigger cluster.

        Strategies that fire together are one idea, so this is the honest scoreboard; the
        per-strategy table ranks near-identical rules against each other on noise.
        """
        from strategies_registry import cluster_of

        groups: dict[str, dict[str, Any]] = {}
        for acc in self.accounts.values():
            cluster = cluster_of(acc.strategy_id)
            g = groups.setdefault(
                cluster,
                {
                    "cluster": cluster,
                    "strategies": [],
                    "allocated_capital_inr": ZERO,
                    "realized_pnl_inr": ZERO,
                    "unrealized_pnl_inr": ZERO,
                    "open_count": 0,
                    "closed_count": 0,
                },
            )
            s = acc.summary()
            g["strategies"].append(acc.strategy_id)
            g["allocated_capital_inr"] += Decimal(s["allocated_capital_inr"])
            g["realized_pnl_inr"] += Decimal(s["realized_pnl_inr"])
            g["unrealized_pnl_inr"] += Decimal(s["unrealized_pnl_inr"])
            g["open_count"] += int(s["open_count"])
            g["closed_count"] += int(s["closed_count"])
        out = []
        for g in sorted(groups.values(), key=lambda x: x["cluster"]):
            out.append(
                {
                    **g,
                    "strategies": sorted(g["strategies"]),
                    "allocated_capital_inr": str(_q2(g["allocated_capital_inr"])),
                    "realized_pnl_inr": str(_q2(g["realized_pnl_inr"])),
                    "unrealized_pnl_inr": str(_q2(g["unrealized_pnl_inr"])),
                }
            )
        return out
