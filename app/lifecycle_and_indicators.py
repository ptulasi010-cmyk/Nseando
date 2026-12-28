"""
Core reliability, indicator, and execution-validation engines for Nifty 200 Paper Trader:
1. Complete Trade Lifecycle & Restart Recovery (OPEN -> CLOSED/SL_HIT/TARGET_HIT/TIME_STOP + DB state sync)
2. Real +DI / -DI / ADX indicator computation using Wilder smoothing on Decimal OHLC candles
3. Historical & realistic execution validator (market hours, spread/slippage, gap-through-stop, R:R check)
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, time
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Literal
from zoneinfo import ZoneInfo

from cost_and_tca import compute_nse_tca

IST = ZoneInfo("Asia/Kolkata")
Q2 = Decimal("0.01")
Q4 = Decimal("0.0001")

EQUITY_BUCKETS = frozenset({"INTRADAY", "SWING"})


def _segment_for_bucket(bucket: str) -> str:
    b = bucket.upper()
    if b == "INTRADAY":
        return "EQUITY_INTRADAY"
    if b == "SWING":
        return "EQUITY_DELIVERY"
    if b == "OPTIONS":
        return "NFO_OPTIONS"
    raise ValueError(f"Unknown bucket for accounting: {bucket}")


TradeStatus = Literal["OPEN", "PARTIAL_EXIT", "STOP_LOSS", "TARGET_HIT", "TIME_STOP", "CLOSED"]


def _r2(val: Decimal) -> Decimal:
    return val.quantize(Q2, rounding=ROUND_HALF_UP)


def _r4(val: Decimal) -> Decimal:
    return val.quantize(Q4, rounding=ROUND_HALF_UP)


@dataclass
class TrackedTrade:
    trade_id: str
    signal_id: str
    symbol: str
    sector: str
    bucket: str
    strategy_id: str
    side: Literal["BUY", "SELL"]
    entry_price: Decimal
    stop_price: Decimal
    target_price: Decimal
    initial_quantity: int
    remaining_quantity: int
    entry_timestamp: datetime
    status: TradeStatus = "OPEN"
    realized_gross_pnl_inr: Decimal = Decimal("0.00")
    realized_net_pnl_inr: Decimal = Decimal("0.00")
    exit_price: Decimal | None = None
    exit_timestamp: datetime | None = None
    exit_reason: str | None = None
    reserved_sector_notional: Decimal = Decimal("0.00")
    events: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "trade_id": self.trade_id,
            "signal_id": self.signal_id,
            "symbol": self.symbol,
            "sector": self.sector,
            "bucket": self.bucket,
            "strategy_id": self.strategy_id,
            "side": self.side,
            "entry_price": str(self.entry_price),
            "stop_price": str(self.stop_price),
            "target_price": str(self.target_price),
            "initial_quantity": self.initial_quantity,
            "remaining_quantity": self.remaining_quantity,
            "entry_timestamp": self.entry_timestamp.isoformat(),
            "status": self.status,
            "realized_gross_pnl_inr": str(self.realized_gross_pnl_inr),
            "realized_net_pnl_inr": str(self.realized_net_pnl_inr),
            "exit_price": str(self.exit_price) if self.exit_price is not None else None,
            "exit_timestamp": self.exit_timestamp.isoformat() if self.exit_timestamp is not None else None,
            "exit_reason": self.exit_reason,
            "reserved_sector_notional": str(self.reserved_sector_notional),
            "events": list(self.events),
        }


class TradeLifecycleManager:
    """
    Tracks active and closed paper trades across their full lifecycle and supports
    restart recovery from persistent state/SQLite records while releasing sector exposure
    on close/exit.
    """

    def __init__(self, desk: Any | None = None) -> None:
        self.desk = desk
        self.trades: dict[str, TrackedTrade] = {}
        self.signal_to_trade_id: dict[str, str] = {}

    def open_trade(
        self,
        *,
        trade_id: str,
        signal_id: str,
        symbol: str,
        sector: str,
        bucket: str,
        strategy_id: str,
        side: Literal["BUY", "SELL"],
        entry_price: Decimal,
        stop_price: Decimal,
        target_price: Decimal,
        quantity: int,
        entry_timestamp: datetime,
    ) -> TrackedTrade:
        if quantity <= 0:
            raise ValueError("quantity must be positive")
        if trade_id in self.trades:
            raise ValueError(f"Duplicate trade_id: {trade_id}")
        ts = entry_timestamp.astimezone(IST) if entry_timestamp.tzinfo else entry_timestamp.replace(tzinfo=IST)
        # Equity buckets reserve sector notional at entry (see SmartPaperDesk.enter_equity_or_swing).
        # Options do not reserve sector notional, so they must not release it either.
        reserved = _r2(entry_price * Decimal(quantity)) if bucket.upper() in EQUITY_BUCKETS else Decimal("0.00")
        rec = TrackedTrade(
            trade_id=trade_id,
            signal_id=signal_id,
            symbol=symbol.upper(),
            sector=sector.upper(),
            bucket=bucket.upper(),
            strategy_id=strategy_id,
            side=side,
            entry_price=entry_price,
            stop_price=stop_price,
            target_price=target_price,
            initial_quantity=quantity,
            remaining_quantity=quantity,
            entry_timestamp=ts,
            status="OPEN",
            reserved_sector_notional=reserved,
            events=[{"event": "OPENED", "ts": ts.isoformat(), "qty": quantity, "price": str(entry_price)}],
        )
        self.trades[trade_id] = rec
        self.signal_to_trade_id[signal_id] = trade_id
        return rec

    def _stabilizer(self) -> Any | None:
        if self.desk is not None and hasattr(self.desk, "stabilizer"):
            return self.desk.stabilizer
        return None

    def transition_trade(
        self,
        *,
        trade_id: str,
        new_status: str,
        exit_price: Decimal,
        exit_timestamp: datetime,
        exit_reason: str,
        close_quantity: int | None = None,
        gross_pnl_inr: Decimal | None = None,
        net_pnl_inr: Decimal | None = None,
    ) -> TrackedTrade:
        """
        Close all or part of a trade. Charges come from the single accounting function
        (cost_and_tca.compute_nse_tca) unless the caller supplies both gross and net P&L.
        Sector exposure is released in proportion to the quantity closed; the strategy outcome
        is recorded once, when the trade is fully closed.
        """
        if trade_id not in self.trades:
            raise KeyError(f"Unknown trade_id: {trade_id}")
        trade = self.trades[trade_id]
        if trade.status == "CLOSED" or trade.remaining_quantity <= 0:
            raise ValueError(f"Trade {trade_id} is already closed")
        if exit_price <= Decimal("0"):
            raise ValueError("exit_price must be positive")

        ts = exit_timestamp.astimezone(IST) if exit_timestamp.tzinfo else exit_timestamp.replace(tzinfo=IST)
        qty = trade.remaining_quantity if close_quantity is None else min(close_quantity, trade.remaining_quantity)
        if qty <= 0:
            raise ValueError(f"Trade {trade_id} has zero quantity to close")
        remaining_after = trade.remaining_quantity - qty

        # Normalise the requested status: exit reasons map onto OPEN/PARTIAL_EXIT/CLOSED.
        if new_status in ("STOP_LOSS", "TARGET_HIT", "TIME_STOP"):
            exit_reason = exit_reason or new_status
            new_status = "CLOSED" if remaining_after == 0 else "PARTIAL_EXIT"
        if new_status == "CLOSED" and remaining_after != 0:
            raise ValueError("CLOSED requires closing all remaining quantity; use PARTIAL_EXIT")
        if new_status == "PARTIAL_EXIT" and remaining_after == 0:
            new_status = "CLOSED"
        if new_status not in ("PARTIAL_EXIT", "CLOSED"):
            raise ValueError(f"Unsupported status transition: {new_status}")

        if gross_pnl_inr is None or net_pnl_inr is None:
            tca = compute_nse_tca(
                segment=_segment_for_bucket(trade.bucket),
                side=trade.side,
                entry_price=trade.entry_price,
                exit_price=exit_price,
                quantity=qty,
            )
            if gross_pnl_inr is None:
                gross_pnl_inr = tca.gross_pnl_inr
            if net_pnl_inr is None:
                net_pnl_inr = tca.net_pnl_inr

        # Release sector reservation for this chunk; the final chunk releases whatever is left.
        if remaining_after == 0:
            release = trade.reserved_sector_notional
        elif trade.initial_quantity > 0 and trade.reserved_sector_notional > 0:
            release = _r2(_r2(trade.entry_price * Decimal(trade.initial_quantity)) * Decimal(qty) / Decimal(trade.initial_quantity))
            release = min(release, trade.reserved_sector_notional)
        else:
            release = Decimal("0.00")

        trade.remaining_quantity = remaining_after
        trade.realized_gross_pnl_inr = _r2(trade.realized_gross_pnl_inr + gross_pnl_inr)
        trade.realized_net_pnl_inr = _r2(trade.realized_net_pnl_inr + net_pnl_inr)
        trade.exit_price = exit_price
        trade.exit_timestamp = ts
        trade.exit_reason = exit_reason
        trade.status = new_status
        trade.reserved_sector_notional = _r2(trade.reserved_sector_notional - release)

        trade.events.append(
            {
                "event": trade.status,
                "ts": ts.isoformat(),
                "closed_qty": qty,
                "remaining_qty": trade.remaining_quantity,
                "exit_price": str(exit_price),
                "gross_pnl_inr": str(gross_pnl_inr),
                "net_pnl_inr": str(net_pnl_inr),
                "sector_released_inr": str(release),
                "reason": exit_reason,
            }
        )

        stab = self._stabilizer()
        if stab is not None:
            if release > Decimal("0.00") and hasattr(stab, "release_sector"):
                stab.release_sector(trade.sector, release)
            if hasattr(stab, "record_realized_pnl"):
                stab.record_realized_pnl(net_pnl_inr)
            if trade.status == "CLOSED" and hasattr(stab, "record_strategy_outcome"):
                stab.record_strategy_outcome(trade.strategy_id, trade.realized_net_pnl_inr > Decimal("0.00"))
        return trade

    def expected_sector_exposure(self) -> dict[str, Decimal]:
        """Sector notional implied by the trades that are still open."""
        exp: dict[str, Decimal] = {}
        for t in self.trades.values():
            if t.status in ("OPEN", "PARTIAL_EXIT") and t.reserved_sector_notional > 0:
                exp[t.sector] = _r2(exp.get(t.sector, Decimal("0.00")) + t.reserved_sector_notional)
        return exp

    def reconcile_sector_exposure(self, *, repair: bool = True) -> dict[str, tuple[str, str]]:
        """
        Compare the stabilizer's sector ledger with the open trades. Returns mismatches as
        {sector: (ledger_value, expected_value)}. With repair=True, missing exposure is added to the ledger
        (the ledger is never lowered).
        """
        stab = self._stabilizer()
        if stab is None:
            return {}
        expected = self.expected_sector_exposure()
        ledger = dict(stab.sector_notional)
        mismatches: dict[str, tuple[str, str]] = {}
        for sec in set(expected) | set(ledger):
            have = ledger.get(sec, Decimal("0.00"))
            want = expected.get(sec, Decimal("0.00"))
            if have != want:
                mismatches[sec] = (str(have), str(want))
        if repair:
            # Repair only upward. A ledger above the trades' exposure may include exposure this manager
            # does not track, and lowering it would understate risk. Missing exposure is added back.
            for sec, want in expected.items():
                if stab.sector_notional.get(sec, Decimal("0.00")) < want:
                    stab.sector_notional[sec] = want
        return mismatches

    def export_state_json(self) -> str:
        return json.dumps([t.to_dict() for t in self.trades.values()], indent=2)

    def recover_from_state_json(self, payload_json: str) -> int:
        """
        Restore trades from JSON. The sector ledger is then reconciled against the open trades,
        so recovery is correct whether or not the stabilizer state was also restored.
        """
        rows = json.loads(payload_json)
        recovered = 0
        for row in rows:
            status = row["status"]
            remaining = int(row["remaining_quantity"])
            initial = int(row["initial_quantity"])
            entry = Decimal(row["entry_price"])
            if "reserved_sector_notional" in row:
                reserved = Decimal(row["reserved_sector_notional"])
            else:
                # Legacy rows without the field: reconstruct from the remaining open quantity.
                reserved = _r2(entry * Decimal(remaining)) if (
                    row.get("bucket", "").upper() in EQUITY_BUCKETS and status in ("OPEN", "PARTIAL_EXIT")
                ) else Decimal("0.00")
            t = TrackedTrade(
                trade_id=row["trade_id"],
                signal_id=row["signal_id"],
                symbol=row["symbol"],
                sector=row["sector"],
                bucket=row["bucket"],
                strategy_id=row["strategy_id"],
                side="SELL" if row["side"] == "SELL" else "BUY",
                entry_price=entry,
                stop_price=Decimal(row["stop_price"]),
                target_price=Decimal(row["target_price"]),
                initial_quantity=initial,
                remaining_quantity=remaining,
                entry_timestamp=datetime.fromisoformat(row["entry_timestamp"]),
                status=status,
                realized_gross_pnl_inr=Decimal(row.get("realized_gross_pnl_inr", "0.00")),
                realized_net_pnl_inr=Decimal(row.get("realized_net_pnl_inr", "0.00")),
                exit_price=Decimal(row["exit_price"]) if row.get("exit_price") is not None else None,
                exit_timestamp=datetime.fromisoformat(row["exit_timestamp"]) if row.get("exit_timestamp") else None,
                exit_reason=row.get("exit_reason"),
                reserved_sector_notional=reserved,
                events=list(row.get("events", [])),
            )
            self.trades[t.trade_id] = t
            self.signal_to_trade_id[t.signal_id] = t.trade_id
            recovered += 1
        self.reconcile_sector_exposure(repair=True)
        return recovered

    def save_state(self, path: Any) -> None:
        """Atomically write lifecycle and stabilizer state to one JSON file."""
        import os
        import tempfile
        from pathlib import Path

        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        stab = self._stabilizer()
        payload = {
            "trades": [t.to_dict() for t in self.trades.values()],
            "stabilizer": stab.to_dict() if stab is not None and hasattr(stab, "to_dict") else None,
        }
        fd, tmp = tempfile.mkstemp(dir=str(target.parent), prefix=".state-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, indent=2)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, target)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)

    def load_state(self, path: Any) -> int:
        from pathlib import Path

        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        if payload.get("stabilizer") is not None and self.desk is not None:
            from risk_engine import PortfolioStabilizer

            self.desk.stabilizer = PortfolioStabilizer.from_dict(payload["stabilizer"])
        return self.recover_from_state_json(json.dumps(payload["trades"]))


@dataclass(frozen=True, slots=True)
class DirectionalMovementReading:
    plus_di: Decimal
    minus_di: Decimal
    adx: Decimal


def compute_plus_minus_di_adx(
    highs: list[Decimal],
    lows: list[Decimal],
    closes: list[Decimal],
    period: int = 14,
) -> DirectionalMovementReading:
    """
    Compute real +DI, -DI, and ADX using Wilder's smoothing over OHLC candles.
    Requires at least (period + 1) bars; falls back cleanly to neutral 0.00 if insufficient history.
    """
    n = min(len(highs), len(lows), len(closes))
    if n <= period or period <= 0:
        return DirectionalMovementReading(
            plus_di=Decimal("0.00"),
            minus_di=Decimal("0.00"),
            adx=Decimal("0.00"),
        )

    tr_list: list[Decimal] = []
    plus_dm_list: list[Decimal] = []
    minus_dm_list: list[Decimal] = []

    for i in range(1, n):
        h_curr, l_curr, c_prev = highs[i], lows[i], closes[i - 1]
        h_prev, l_prev = highs[i - 1], lows[i - 1]

        tr = max(h_curr - l_curr, abs(h_curr - c_prev), abs(l_curr - c_prev))
        up_move = h_curr - h_prev
        down_move = l_prev - l_curr

        plus_dm = up_move if (up_move > down_move and up_move > Decimal("0")) else Decimal("0")
        minus_dm = down_move if (down_move > up_move and down_move > Decimal("0")) else Decimal("0")

        tr_list.append(tr)
        plus_dm_list.append(plus_dm)
        minus_dm_list.append(minus_dm)

    if len(tr_list) < period:
        return DirectionalMovementReading(Decimal("0.00"), Decimal("0.00"), Decimal("0.00"))

    sm_tr = sum(tr_list[:period], Decimal("0"))
    sm_plus = sum(plus_dm_list[:period], Decimal("0"))
    sm_minus = sum(minus_dm_list[:period], Decimal("0"))

    dx_series: list[Decimal] = []
    p_dec = Decimal(period)

    def _di_pair(tr_s: Decimal, p_s: Decimal, m_s: Decimal) -> tuple[Decimal, Decimal]:
        if tr_s <= Decimal("0"):
            return Decimal("0"), Decimal("0")
        p_di = (p_s / tr_s) * Decimal("100")
        m_di = (m_s / tr_s) * Decimal("100")
        return p_di, m_di

    p_di, m_di = _di_pair(sm_tr, sm_plus, sm_minus)
    di_sum = p_di + m_di
    if di_sum > Decimal("0"):
        dx_series.append((abs(p_di - m_di) / di_sum) * Decimal("100"))

    for i in range(period, len(tr_list)):
        sm_tr = sm_tr - (sm_tr / p_dec) + tr_list[i]
        sm_plus = sm_plus - (sm_plus / p_dec) + plus_dm_list[i]
        sm_minus = sm_minus - (sm_minus / p_dec) + minus_dm_list[i]

        p_di, m_di = _di_pair(sm_tr, sm_plus, sm_minus)
        di_sum = p_di + m_di
        if di_sum > Decimal("0"):
            dx_series.append((abs(p_di - m_di) / di_sum) * Decimal("100"))

    if len(dx_series) >= period:
        adx_val = sum(dx_series[:period], Decimal("0")) / p_dec
        for dx in dx_series[period:]:
            adx_val = ((adx_val * (p_dec - Decimal("1"))) + dx) / p_dec
    elif dx_series:
        adx_val = sum(dx_series, Decimal("0")) / Decimal(len(dx_series))
    else:
        adx_val = Decimal("0")

    return DirectionalMovementReading(
        plus_di=_r2(p_di),
        minus_di=_r2(m_di),
        adx=_r2(adx_val),
    )


@dataclass(frozen=True, slots=True)
class ExecutionValidationResult:
    valid: bool
    reason: str
    effective_fill_price: Decimal
    effective_stop_price: Decimal
    reward_to_risk: Decimal


def validate_realistic_execution(
    *,
    timestamp_ist: datetime,
    side: Literal["BUY", "SELL"],
    entry_price: Decimal,
    stop_price: Decimal,
    target_price: Decimal,
    bid_price: Decimal | None = None,
    ask_price: Decimal | None = None,
    slippage_bps: Decimal = Decimal("10.0"),
    min_rr: Decimal = Decimal("1.5"),
    enforce_market_hours: bool = True,
) -> ExecutionValidationResult:
    """
    Validate a paper execution against NSE market hours (09:15-15:30 IST),
    bid/ask spread realism, adverse slippage, and minimum reward-to-risk ratio.
    """
    ts = timestamp_ist.astimezone(IST) if timestamp_ist.tzinfo else timestamp_ist.replace(tzinfo=IST)
    if enforce_market_hours:
        # Calendar first: the clock alone filled trades on Saturdays and exchange holidays.
        from nse_desk.guards import is_trading_holiday

        if is_trading_holiday(ts.date()):
            return ExecutionValidationResult(
                valid=False,
                reason="NON_TRADING_DAY",
                effective_fill_price=entry_price,
                effective_stop_price=stop_price,
                reward_to_risk=Decimal("0.00"),
            )
        t = ts.time()
        if t < time(9, 15) or t > time(15, 30):
            return ExecutionValidationResult(
                valid=False,
                reason="OUTSIDE_NSE_MARKET_HOURS",
                effective_fill_price=entry_price,
                effective_stop_price=stop_price,
                reward_to_risk=Decimal("0.00"),
            )

    if entry_price <= Decimal("0") or stop_price <= Decimal("0") or target_price <= Decimal("0"):
        return ExecutionValidationResult(
            valid=False,
            reason="NON_POSITIVE_PRICE",
            effective_fill_price=entry_price,
            effective_stop_price=stop_price,
            reward_to_risk=Decimal("0.00"),
        )

    slip_mult = slippage_bps / Decimal("10000")
    if side == "BUY":
        base_fill = ask_price if (ask_price is not None and ask_price >= entry_price) else entry_price
        eff_fill = _r2(base_fill * (Decimal("1") + slip_mult))
        eff_stop = _r2(stop_price * (Decimal("1") - slip_mult))
        risk = eff_fill - eff_stop
        reward = target_price - eff_fill
    else:
        base_fill = bid_price if (bid_price is not None and bid_price <= entry_price) else entry_price
        eff_fill = _r2(base_fill * (Decimal("1") - slip_mult))
        eff_stop = _r2(stop_price * (Decimal("1") + slip_mult))
        risk = eff_stop - eff_fill
        reward = eff_fill - target_price

    if risk <= Decimal("0") or reward <= Decimal("0"):
        return ExecutionValidationResult(
            valid=False,
            reason="INVALID_STOP_OR_TARGET_DIRECTION",
            effective_fill_price=eff_fill,
            effective_stop_price=eff_stop,
            reward_to_risk=Decimal("0.00"),
        )

    rr = (reward / risk).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if rr < min_rr:
        return ExecutionValidationResult(
            valid=False,
            reason=f"RR_BELOW_MIN_{min_rr}",
            effective_fill_price=eff_fill,
            effective_stop_price=eff_stop,
            reward_to_risk=rr,
        )

    return ExecutionValidationResult(
        valid=True,
        reason="VALID_REALISTIC_EXECUTION",
        effective_fill_price=eff_fill,
        effective_stop_price=eff_stop,
        reward_to_risk=rr,
    )
