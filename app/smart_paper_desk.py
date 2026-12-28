from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal, ROUND_HALF_UP
from typing import Literal
from zoneinfo import ZoneInfo

from risk_engine import (
    CAPITAL_INR,
    PortfolioStabilizer,
    RegimeDecision,
    compute_position_sizing,
)
from strategies_registry import resolve_authoritative_sector

IST = ZoneInfo("Asia/Kolkata")
INDEX_LOT_SIZES: dict[str, int] = {"NIFTY": 65, "BANKNIFTY": 30}
INDEX_STRIKE_STEPS: dict[str, Decimal] = {"NIFTY": Decimal("50"), "BANKNIFTY": Decimal("100")}

BUCKET_CAPS: dict[str, int] = {"INTRADAY": 5, "SWING": 2, "OPTIONS": 8}
COMPULSORY_OPTION_BUYING_ONLY = True
TOTAL_DAILY_CAP = 15


@dataclass(frozen=True, slots=True)
class EquityPaperPlan:
    symbol: str
    sector: str
    bucket: str
    strategy_id: str
    side: str
    quantity: int
    notional_value: Decimal
    entry_price: Decimal
    stop_price: Decimal
    rr_targets: dict[int, Decimal]
    regime_state: str


@dataclass(frozen=True, slots=True)
class OptionPaperPlan:
    option_symbol: str
    underlying: str
    strategy_id: str
    strike: Decimal
    option_type: Literal["CE", "PE"]
    lot_size: int
    lots: int
    quantity: int
    entry_premium: Decimal
    stop_premium: Decimal
    target_premium: Decimal
    spread_pct: Decimal
    iv_pct: Decimal
    is_expiry_day: bool


@dataclass(frozen=True, slots=True)
class OptionBarEvaluation:
    status: Literal["OPEN", "STOP_LOSS", "TARGET_HIT", "TIME_STOP"]
    effective_exit_price: Decimal | None


class SmartPaperDesk:
    def __init__(self, stabilizer: PortfolioStabilizer | None = None) -> None:
        self.stabilizer = stabilizer or PortfolioStabilizer()

    @staticmethod
    def _count_key(trade_date: date, bucket: str) -> str:
        return f"{trade_date.isoformat()}|{bucket}"

    def _count(self, trade_date: date, bucket: str) -> int:
        return self.stabilizer.bucket_counts.get(self._count_key(trade_date, bucket), 0)

    def _bump(self, trade_date: date, bucket: str) -> None:
        key = self._count_key(trade_date, bucket)
        self.stabilizer.bucket_counts[key] = self.stabilizer.bucket_counts.get(key, 0) + 1

    def snapshot(self, trade_date: date) -> dict[str, int | bool]:
        i_used = self._count(trade_date, "INTRADAY")
        s_used = self._count(trade_date, "SWING")
        o_used = self._count(trade_date, "OPTIONS")
        total_used = i_used + s_used + o_used
        i_rem = max(0, BUCKET_CAPS["INTRADAY"] - i_used)
        s_rem = max(0, BUCKET_CAPS["SWING"] - s_used)
        o_rem = max(0, BUCKET_CAPS["OPTIONS"] - o_used)
        return {
            "intraday_used": i_used,
            "intraday_cap": BUCKET_CAPS["INTRADAY"],
            "intraday_remaining": i_rem,
            "swing_used": s_used,
            "swing_cap": BUCKET_CAPS["SWING"],
            "swing_remaining": s_rem,
            "options_used": o_used,
            "options_cap": BUCKET_CAPS["OPTIONS"],
            "options_remaining": o_rem,
            "total_used": total_used,
            "total_cap": TOTAL_DAILY_CAP,
            "compulsory_target_met": (i_rem == 0 and s_rem == 0 and o_rem == 0),
            "option_buying_only": COMPULSORY_OPTION_BUYING_ONLY,
        }

    def _can_take_bucket(self, trade_date: date, bucket: str) -> bool:
        self.stabilizer.roll_day(trade_date)
        if self.stabilizer.kill_switch_triggered:
            return False
        snap = self.snapshot(trade_date)
        if snap["total_used"] >= TOTAL_DAILY_CAP:
            return False
        return snap[f"{bucket.lower()}_used"] < BUCKET_CAPS[bucket]

    def record_closed_outcome(self, *, strategy_id: str, net_pnl_inr: Decimal) -> None:
        is_win = net_pnl_inr > Decimal("0.00")
        self.stabilizer.record_trade_outcome(strategy_id, is_win, net_pnl_inr)

    def enter_equity_or_swing(
        self,
        *,
        bucket: Literal["INTRADAY", "SWING"],
        strategy_id: str,
        symbol: str,
        side: Literal["BUY", "SELL"],
        entry_price: Decimal,
        stop_price: Decimal,
        timestamp: datetime,
        atr_pct: Decimal,
        regime: RegimeDecision,
        sector: str | None = None,
    ) -> EquityPaperPlan | None:
        if self.stabilizer.is_strategy_paused(strategy_id):
            return None
        ts_ist = timestamp.astimezone(IST) if timestamp.tzinfo else timestamp.replace(tzinfo=IST)
        if not self._can_take_bucket(ts_ist.date(), bucket):
            return None

        sizing = compute_position_sizing(
            symbol=symbol,
            side=side,
            entry_price=entry_price,
            stop_price=stop_price,
            atr_pct=atr_pct,
            regime=regime,
        )
        if sizing is None:
            return None

        authoritative_sector = resolve_authoritative_sector(symbol, sector)
        if not self.stabilizer.can_allocate_sector(authoritative_sector, sizing.notional_value):
            return None

        self.stabilizer.reserve_sector(authoritative_sector, sizing.notional_value)
        self._bump(ts_ist.date(), bucket)

        return EquityPaperPlan(
            symbol=symbol.upper(),
            sector=authoritative_sector,
            bucket=bucket,
            strategy_id=strategy_id,
            side=side,
            quantity=sizing.quantity,
            notional_value=sizing.notional_value,
            entry_price=entry_price,
            stop_price=stop_price,
            rr_targets=sizing.rr_targets,
            regime_state=sizing.regime_state,
        )

    def enter_option_buy(
        self,
        *,
        underlying: Literal["NIFTY", "BANKNIFTY"],
        spot_price: Decimal,
        signal_side: Literal["BUY", "SELL"],
        expiry_date: str,
        expiry_code: str,
        is_expiry_day: bool,
        bid_premium: Decimal,
        ask_premium: Decimal,
        iv_pct: Decimal,
        timestamp: datetime,
        regime: RegimeDecision,
        strategy_id: str = "INDEX_ORB_CE_OPTION",
    ) -> OptionPaperPlan | None:
        if regime.state == "DISLOCATION_HALT":
            return None
        ts_ist = timestamp.astimezone(IST) if timestamp.tzinfo else timestamp.replace(tzinfo=IST)
        if is_expiry_day and ts_ist.time() >= time(14, 45):
            return None
        if not self._can_take_bucket(ts_ist.date(), "OPTIONS"):
            return None
        if iv_pct > Decimal("28.0") or ask_premium <= Decimal("0.00") or bid_premium <= Decimal("0.00"):
            return None

        mid = (bid_premium + ask_premium) / Decimal("2")
        spread_pct = (((ask_premium - bid_premium) / mid) * Decimal("100")).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        if spread_pct > Decimal("1.50"):
            return None

        lot_size = INDEX_LOT_SIZES[underlying]
        step = INDEX_STRIKE_STEPS[underlying]
        atm_strike = (spot_price / step).quantize(Decimal("1"), rounding=ROUND_HALF_UP) * step
        opt_type: Literal["CE", "PE"] = "CE" if signal_side == "BUY" else "PE"

        risk_budget = CAPITAL_INR * Decimal("0.005") * regime.risk_multiplier
        per_lot_risk = ask_premium * Decimal("0.30") * Decimal(lot_size)
        if per_lot_risk <= Decimal("0.00"):
            return None
        lots = max(1, int(risk_budget / per_lot_risk))
        qty = lots * lot_size

        stop_prem = (ask_premium * Decimal("0.70")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        target_prem = (ask_premium * Decimal("1.60")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        opt_symbol = f"{underlying}{expiry_code}{int(atm_strike)}{opt_type}"

        self._bump(ts_ist.date(), "OPTIONS")
        return OptionPaperPlan(
            option_symbol=opt_symbol,
            underlying=underlying,
            strategy_id=strategy_id,
            strike=atm_strike,
            option_type=opt_type,
            lot_size=lot_size,
            lots=lots,
            quantity=qty,
            entry_premium=ask_premium,
            stop_premium=stop_prem,
            target_premium=target_prem,
            spread_pct=spread_pct,
            iv_pct=iv_pct,
            is_expiry_day=is_expiry_day,
        )


def evaluate_option_bar(
    plan: OptionPaperPlan,
    *,
    bar_ts: datetime,
    low_prem: Decimal,
    high_prem: Decimal,
    close_prem: Decimal,
    exit_slippage_bps: Decimal = Decimal("25.0"),
) -> OptionBarEvaluation:
    ts_ist = bar_ts.astimezone(IST) if bar_ts.tzinfo else bar_ts.replace(tzinfo=IST)
    slip_mult = Decimal("1") - (exit_slippage_bps / Decimal("10000"))

    if low_prem <= plan.stop_premium:
        eff = (plan.stop_premium * slip_mult).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        return OptionBarEvaluation(status="STOP_LOSS", effective_exit_price=eff)

    if high_prem >= plan.target_premium:
        eff = (plan.target_premium * slip_mult).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        return OptionBarEvaluation(status="TARGET_HIT", effective_exit_price=eff)

    if ts_ist.time() >= time(14, 30):
        eff = (close_prem * slip_mult).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        return OptionBarEvaluation(status="TIME_STOP", effective_exit_price=eff)

    return OptionBarEvaluation(status="OPEN", effective_exit_price=None)
