"""Ultimate Integrated Paper-Trading & Research Runtime for Node709 (PAPER_ONLY)."""
from __future__ import annotations

from contextlib import closing
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from assistant_tool_router import AssistantTurnResult, run_assistant_turn
from daily_summary import ClosedPaperTrade
from journal_exporter import export_journal_to_xlsx
from liquidity_sweep_pipeline import run_liquidity_sweep_pipeline
from security_hardening import SlidingWindowRateLimiter, verify_timestamped_webhook_signature
from strategies_registry import MarketBarContext, STRATEGY_REGISTRY, cluster_of, scan_all_19_strategies
from strategy_trade_plan import (
    LOT_SIZES,
    ShadowAndVirtualAccountRegistry,
    StrategyTradePlan,
    build_equity_trade_plan,
    build_index_option_trade_plan,
    compute_nse_leg_charges,
)
from version import APP_VERSION

IST = ZoneInfo("Asia/Kolkata")
ZERO = Decimal("0.00")
INDEX_SYMBOLS = frozenset({"NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY"})


def _q2(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


@dataclass
class UltimatePaperRuntime:
    per_strategy_capital_inr: Decimal = Decimal("500000.00")
    risk_per_trade_pct: Decimal = Decimal("0.01")
    # How many strategies may hold the same symbol at once, across all clusters.
    max_positions_per_symbol: int = 2
    charges_per_leg_inr: Decimal | None = None
    db_path: Path | None = None
    webhook_limiter: SlidingWindowRateLimiter = field(
        default_factory=lambda: SlidingWindowRateLimiter(max_requests=60, window_seconds=60.0)
    )
    scanner_limiter: SlidingWindowRateLimiter = field(
        default_factory=lambda: SlidingWindowRateLimiter(max_requests=20, window_seconds=60.0)
    )
    registry: ShadowAndVirtualAccountRegistry = field(init=False)
    regime_log: list[dict[str, Any]] = field(default_factory=list)
    closed_trades: list[ClosedPaperTrade] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.registry = ShadowAndVirtualAccountRegistry(per_strategy_capital_inr=self.per_strategy_capital_inr)
        if self.db_path is not None:
            self._init_sqlite(self.db_path)

    def _init_sqlite(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS shadow_decisions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp_ist TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    strategy_id TEXT NOT NULL,
                    bucket TEXT NOT NULL,
                    decision TEXT NOT NULL,
                    reason_code TEXT NOT NULL,
                    entry_price TEXT,
                    stop_loss TEXT,
                    target_1r2 TEXT,
                    target_1r3 TEXT,
                    target_1r4 TEXT
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS strategy_accounts (
                    strategy_id TEXT PRIMARY KEY,
                    allocated_capital_inr TEXT NOT NULL,
                    cash_inr TEXT NOT NULL,
                    equity_inr TEXT NOT NULL,
                    realized_pnl_inr TEXT NOT NULL,
                    closed_count INTEGER NOT NULL
                )
                """
            )
            conn.commit()

    def _persist_decision_and_account(self, rec: Any, strategy_id: str) -> None:
        if self.db_path is None:
            return
        acc = self.registry.get_or_create_account(strategy_id)
        s = acc.summary()
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute(
                """
                INSERT INTO shadow_decisions (
                    timestamp_ist, symbol, strategy_id, bucket, decision, reason_code,
                    entry_price, stop_loss, target_1r2, target_1r3, target_1r4
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rec.timestamp_ist,
                    rec.symbol,
                    rec.strategy_id,
                    rec.bucket,
                    rec.decision,
                    rec.reason_code,
                    rec.entry_price,
                    rec.stop_loss,
                    rec.target_1r2,
                    rec.target_1r3,
                    rec.target_1r4,
                ),
            )
            conn.execute(
                """
                INSERT INTO strategy_accounts (
                    strategy_id, allocated_capital_inr, cash_inr, equity_inr, realized_pnl_inr, closed_count
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(strategy_id) DO UPDATE SET
                    allocated_capital_inr = excluded.allocated_capital_inr,
                    cash_inr = excluded.cash_inr,
                    equity_inr = excluded.equity_inr,
                    realized_pnl_inr = excluded.realized_pnl_inr,
                    closed_count = excluded.closed_count
                """,
                (
                    s["strategy_id"],
                    s["allocated_capital_inr"],
                    s["cash_inr"],
                    s["equity_inr"],
                    s["realized_pnl_inr"],
                    int(s["closed_count"]),
                ),
            )
            conn.commit()

    def evaluate_bar_across_all_strategies(
        self,
        bar: MarketBarContext,
        *,
        auto_open_paper: bool = True,
        market_option_ltp: Decimal | None = None,
    ) -> dict[str, Any]:
        """Evaluate exits on open positions, then evaluate all 19 strategies with cash/lot caps & cooldowns."""
        sym = bar.symbol.strip().upper()
        closed_this_bar: list[dict[str, Any]] = []
        approved_plans: list[dict[str, Any]] = []
        rejected_count = 0
        matched_map = {m["strategy_id"]: m for m in scan_all_19_strategies(bar)}

        for sid, spec in STRATEGY_REGISTRY.items():
            bucket = spec.default_bucket
            acc = self.registry.get_or_create_account(sid)
            acc.clear_bar_cooldowns()

            exit_res = acc.evaluate_exits_on_bar(
                sym,
                high_price=bar.high_price,
                low_price=bar.low_price,
                close_price=bar.ltp,
                open_price=bar.open_price,
                exit_charges_inr=self.charges_per_leg_inr,
            )
            if exit_res and exit_res.get("ok"):
                tr = exit_res["trade"]
                closed_this_bar.append(tr)
                self.closed_trades.append(
                    ClosedPaperTrade(
                        trade_date=bar.timestamp.astimezone(IST).strftime("%Y-%m-%d"),
                        bucket=bucket,
                        strategy_id=sid,
                        gross_pnl_inr=Decimal(tr["gross_pnl_inr"]),
                        drag_inr=Decimal(tr["charges_inr"]),
                        net_pnl_inr=Decimal(tr["net_pnl_inr"]),
                    )
                )

            match_info = matched_map.get(sid)
            if not match_info:
                rejected_count += 1
                rec = self.registry.record_evaluation(
                    symbol=sym,
                    strategy_id=sid,
                    bucket=bucket,
                    approved=False,
                    reason_code="STRATEGY_CONDITIONS_NOT_MET",
                    ts=bar.timestamp,
                )
                self._persist_decision_and_account(rec, sid)
                continue

            if sym in acc.closed_on_bar_symbols:
                rejected_count += 1
                rec = self.registry.record_evaluation(
                    symbol=sym,
                    strategy_id=sid,
                    bucket=bucket,
                    approved=False,
                    reason_code="SAME_BAR_EXIT_COOLDOWN",
                    ts=bar.timestamp,
                )
                self._persist_decision_and_account(rec, sid)
                continue

            raw_side = str(match_info.get("side", "BUY")).upper()
            is_option = bucket == "OPTIONS" or "OPTION" in sid

            if is_option:
                right = "PE" if "PE" in sid else "CE"
                plan: StrategyTradePlan = build_index_option_trade_plan(
                    strategy_id=sid,
                    underlying_symbol=sym,
                    spot_ltp=bar.ltp,
                    option_right=right,
                    market_option_ltp=market_option_ltp,
                )
                if plan.market_premium_inr is None:
                    rejected_count += 1
                    rec = self.registry.record_evaluation(
                        symbol=sym,
                        strategy_id=sid,
                        bucket=bucket,
                        approved=False,
                        reason_code="MISSING_MARKET_OPTION_QUOTE",
                        ts=bar.timestamp,
                    )
                    self._persist_decision_and_account(rec, sid)
                    continue

                unit_price = plan.market_premium_inr
                unit_sl = plan.est_option_sl_inr or unit_price
                unit_t12 = plan.est_option_t1r2_inr or unit_price
                lot_sz = plan.lot_size or LOT_SIZES.get(sym)
                if not lot_sz or lot_sz <= 0:
                    rejected_count += 1
                    rec = self.registry.record_evaluation(
                        symbol=sym,
                        strategy_id=sid,
                        bucket=bucket,
                        approved=False,
                        reason_code="UNKNOWN_LOT_SIZE",
                        ts=bar.timestamp,
                    )
                    self._persist_decision_and_account(rec, sid)
                    continue
                # Size from the STOP DISTANCE, like the equity branch, and use the configured
                # risk percentage. The previous code multiplied the budget by 10 and sized from
                # premium notional, so a "1% risk" option trade risked about 10x that.
                risk_per_unit = abs(unit_price - unit_sl)
                if risk_per_unit <= Decimal("0.00"):
                    rejected_count += 1
                    rec = self.registry.record_evaluation(
                        symbol=sym,
                        strategy_id=sid,
                        bucket=bucket,
                        approved=False,
                        reason_code="INVALID_OPTION_STOP",
                        ts=bar.timestamp,
                    )
                    self._persist_decision_and_account(rec, sid)
                    continue
                risk_budget = acc.allocated_capital_inr * self.risk_per_trade_pct
                per_lot_premium = max(Decimal("0.05"), unit_price * Decimal(lot_sz))
                per_lot_risk = max(Decimal("0.01"), risk_per_unit * Decimal(lot_sz))
                max_cash_lots = int(acc.cash_inr // per_lot_premium)
                risk_lots = int(risk_budget // per_lot_risk)
                lots = min(max_cash_lots, risk_lots)
                qty = lots * lot_sz
                plan_side = "BUY"
                segment = "NFO_OPTIONS"
            else:
                if sym in INDEX_SYMBOLS:
                    rejected_count += 1
                    rec = self.registry.record_evaluation(
                        symbol=sym,
                        strategy_id=sid,
                        bucket=bucket,
                        approved=False,
                        reason_code="INDEX_SPOT_SKIPPED_USE_DERIVATIVE_BRANCH",
                        ts=bar.timestamp,
                    )
                    self._persist_decision_and_account(rec, sid)
                    continue

                plan_side = "SELL" if raw_side in ("SELL", "SHORT") else "BUY"
                plan = build_equity_trade_plan(
                    strategy_id=sid,
                    side=plan_side,
                    entry_price=bar.ltp,
                    atr_14=bar.atr_14,
                )
                unit_price = plan.entry_price
                unit_sl = plan.stop_loss
                unit_t12 = plan.target_1r2
                lot_sz = None
                segment = "EQ_INTRADAY"

                risk_inr = _q2(acc.allocated_capital_inr * self.risk_per_trade_pct)
                risk_qty = int(risk_inr // max(Decimal("0.05"), plan.risk_per_unit))
                unit_est_charge = compute_nse_leg_charges(segment=segment, side=plan_side, price=unit_price, qty=1)
                per_unit_cost = unit_price + unit_est_charge
                max_cash_qty = int(acc.cash_inr // max(Decimal("0.05"), per_unit_cost))
                qty = min(max(0, risk_qty), max(0, max_cash_qty))

            if qty <= 0:
                rejected_count += 1
                rec = self.registry.record_evaluation(
                    symbol=sym,
                    strategy_id=sid,
                    bucket=bucket,
                    approved=False,
                    reason_code="INSUFFICIENT_STRATEGY_CASH",
                    ts=bar.timestamp,
                )
                self._persist_decision_and_account(rec, sid)
                continue

            opened_ok = False
            open_reason = "SHADOW_ONLY"
            if auto_open_paper:
                if sym in acc.open_positions:
                    open_reason = "POSITION_ALREADY_OPEN"
                elif self.registry.open_positions_for_symbol(sym) >= self.max_positions_per_symbol:
                    # Nine strategies firing on one bar must not become nine positions.
                    open_reason = "SYMBOL_EXPOSURE_CAP"
                else:
                    res_open = acc.open_position(
                        sym,
                        qty,
                        unit_price,
                        unit_sl,
                        unit_t12,
                        side=plan_side,
                        segment=segment,
                        target_1r3=plan.target_1r3,
                        target_1r4=plan.target_1r4,
                    )
                    opened_ok = bool(res_open.get("ok"))
                    open_reason = str(res_open.get("reason", "OPENED"))

            is_approved = opened_ok or (not auto_open_paper)
            reason_code = (
                "SIGNAL_MATCHED_PAPER_OPENED"
                if opened_ok
                else ("SIGNAL_MATCHED_SHADOW_ONLY" if not auto_open_paper else open_reason)
            )
            if not is_approved:
                rejected_count += 1

            rec = self.registry.record_evaluation(
                symbol=sym,
                strategy_id=sid,
                bucket=bucket,
                approved=is_approved,
                reason_code=reason_code,
                entry_price=unit_price,
                stop_loss=unit_sl,
                target_1r2=plan.target_1r2,
                target_1r3=plan.target_1r3,
                target_1r4=plan.target_1r4,
                ts=bar.timestamp,
            )
            self._persist_decision_and_account(rec, sid)

            if is_approved:
                approved_plans.append(
                    {
                        "strategy_id": sid,
                        "cluster": cluster_of(sid),
                        "bucket": bucket,
                        "side": plan_side,
                        "qty": qty,
                        "entry_price": str(unit_price),
                        "stop_loss": str(unit_sl),
                        "target_1r2": str(plan.target_1r2),
                        "target_1r3": str(plan.target_1r3),
                        "target_1r4": str(plan.target_1r4),
                        "option_symbol": plan.option_symbol,
                        "lot_size": lot_sz,
                        "paper_opened": opened_ok,
                        "paper_status": open_reason,
                    }
                )

        sweep_res = run_liquidity_sweep_pipeline(bar, auto_execute_paper=False)
        return {
            "mode": "PAPER_ONLY",
            "version": APP_VERSION,
            "symbol": sym,
            "approved_count": len(approved_plans),
            "rejected_count": rejected_count,
            "approved_clusters": sorted({p["cluster"] for p in approved_plans}),
            "closed_this_bar": closed_this_bar,
            "approved_plans": approved_plans,
            "cluster_leaderboard": self.registry.cluster_leaderboard(),
            "sweep_guardian_approved": sweep_res.guardian.approved,
            "sweep_guardian_reason": sweep_res.guardian.reason_code,
        }

    def verify_inbound_webhook(
        self,
        *,
        client_key: str,
        raw_body: bytes,
        secret: str,
        signature_hex: str,
        timestamp_header: str,
    ) -> tuple[bool, str]:
        if not self.webhook_limiter.allow(client_key):
            return False, "RATE_LIMIT_EXCEEDED"
        return verify_timestamped_webhook_signature(
            raw_body=raw_body,
            secret=secret,
            signature_hex=signature_hex,
            timestamp_header=timestamp_header,
        )

    def ask_assistant(
        self,
        prompt: str,
        *,
        requested_tools: list[dict[str, Any]] | None = None,
        invoke_llm: bool = True,
    ) -> AssistantTurnResult:
        return run_assistant_turn(prompt, requested_tools=requested_tools, invoke_llm=invoke_llm)

    def export_full_workbook(self, output_path: str | Path) -> Path:
        shadow_rows = [
            {
                "timestamp_ist": r.timestamp_ist,
                "symbol": r.symbol,
                "strategy_id": r.strategy_id,
                "bucket": r.bucket,
                "decision": r.decision,
                "reason_code": r.reason_code,
            }
            for r in self.registry.shadow_log
        ]
        return export_journal_to_xlsx(
            self.closed_trades,
            output_path,
            shadow_decisions=shadow_rows,
            strategy_accounts=self.registry.leaderboard(),
            regime_events=self.regime_log,
        )
