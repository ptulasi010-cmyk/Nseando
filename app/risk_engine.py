from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from zoneinfo import ZoneInfo

from risk_limits import (  # noqa: F401  (re-exported for existing callers)
    BASE_RISK_PCT,
    CAPITAL_INR,
    DAILY_LOSS_LIMIT_PCT,
    DRAWDOWN_RISK_STEPS,
    MAX_CONSECUTIVE_LOSSES,
    MAX_GROSS_EXPOSURE_PCT,
    MAX_PEAK_DRAWDOWN_PCT,
    MAX_SECTOR_NOTIONAL_PCT,
    MAX_SINGLE_TRADE_NOTIONAL_PCT,
    STRATEGY_PAUSE_MIN_WIN_RATE,
    STRATEGY_PAUSE_SHADOW_TRADES,
    STRATEGY_PAUSE_WINDOW,
)

IST = ZoneInfo("Asia/Kolkata")
# Kept as an alias so existing callers keep working; the value now comes from risk_limits.
DAILY_DRAWDOWN_KILL_PCT = DAILY_LOSS_LIMIT_PCT


@dataclass(frozen=True, slots=True)
class RegimeDecision:
    state: str  # "NORMAL" | "ELEVATED_VOL" | "DISLOCATION_HALT"
    risk_multiplier: Decimal
    reason: str


@dataclass(frozen=True, slots=True)
class SizingResult:
    quantity: int
    notional_value: Decimal
    risk_amount_inr: Decimal          # the budget the trade was authorised for
    rr_targets: dict[int, Decimal]
    regime_state: str
    # What the quantity actually puts at risk after the notional cap trimmed it.
    # Risk multiples must divide by this, not by risk_amount_inr.
    actual_risk_inr: Decimal = Decimal("0.00")


def evaluate_market_regime(
    *,
    india_vix: Decimal,
    nifty_intraday_drawdown_pct: Decimal,
) -> RegimeDecision:
    if india_vix >= Decimal("26.0") or nifty_intraday_drawdown_pct >= Decimal("2.25"):
        return RegimeDecision(
            state="DISLOCATION_HALT",
            risk_multiplier=Decimal("0.00"),
            reason=f"DISLOCATION_HALT: VIX={india_vix}, NiftyDD={nifty_intraday_drawdown_pct}%",
        )
    if india_vix >= Decimal("19.0") or nifty_intraday_drawdown_pct >= Decimal("1.25"):
        return RegimeDecision(
            state="ELEVATED_VOL",
            risk_multiplier=Decimal("0.50"),
            reason=f"ELEVATED_VOL: VIX={india_vix}, NiftyDD={nifty_intraday_drawdown_pct}%",
        )
    return RegimeDecision(
        state="NORMAL",
        risk_multiplier=Decimal("1.00"),
        reason="NORMAL_REGIME",
    )


def drawdown_risk_scale(drawdown_pct: Decimal) -> Decimal:
    """Step risk down as peak-to-trough drawdown deepens (1.00 / 0.50 / 0.25)."""
    for threshold, scale in DRAWDOWN_RISK_STEPS:
        if drawdown_pct >= threshold:
            return scale
    return Decimal("1.00")


def compute_position_sizing(
    *,
    symbol: str,
    side: str,
    entry_price: Decimal,
    stop_price: Decimal,
    atr_pct: Decimal,
    regime: RegimeDecision,
    current_equity: Decimal | None = None,
    drawdown_pct: Decimal = Decimal("0.00"),
) -> SizingResult | None:
    """Risk-based sizing on *current* equity, capped by single-trade notional.

    `current_equity` defaults to CAPITAL_INR for backwards compatibility; callers that
    track equity must pass it so that a shrinking account risks less, not the same.
    """
    if regime.state == "DISLOCATION_HALT" or regime.risk_multiplier <= Decimal("0.00"):
        return None
    risk_per_share = abs(entry_price - stop_price)
    if risk_per_share <= Decimal("0.00"):
        return None
    equity = current_equity if current_equity is not None and current_equity > Decimal("0.00") else CAPITAL_INR

    vol_scale = Decimal("1.00")
    if atr_pct > Decimal("3.50"):
        vol_scale = Decimal("0.50")
    elif atr_pct > Decimal("2.25"):
        vol_scale = Decimal("0.75")

    effective_risk_inr = (
        equity * BASE_RISK_PCT * regime.risk_multiplier * vol_scale * drawdown_risk_scale(drawdown_pct)
    ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    raw_qty = int(effective_risk_inr / risk_per_share)
    if raw_qty <= 0:
        return None

    max_notional = equity * MAX_SINGLE_TRADE_NOTIONAL_PCT
    notional = (Decimal(raw_qty) * entry_price).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if notional > max_notional:
        raw_qty = int(max_notional / entry_price)
        if raw_qty <= 0:
            return None
        notional = (Decimal(raw_qty) * entry_price).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    direction = Decimal("1") if side.upper() == "BUY" else Decimal("-1")
    rr_targets: dict[int, Decimal] = {}
    for mult in range(2, 8):
        target = entry_price + (direction * risk_per_share * Decimal(mult))
        rr_targets[mult] = target.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    return SizingResult(
        quantity=raw_qty,
        notional_value=notional,
        risk_amount_inr=effective_risk_inr,
        rr_targets=rr_targets,
        regime_state=regime.state,
        actual_risk_inr=(Decimal(raw_qty) * risk_per_share).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
    )


@dataclass
class PortfolioLedger:
    """
    Single authoritative ledger for portfolio risk state.

    * sector_notional is the only sector ledger (the legacy `_sector_notional` name is an alias).
    * Daily realized P&L resets at the start of each trading day via roll_day().
    * Peak-to-trough drawdown is measured on equity = capital + cumulative realized net P&L.
    * The consecutive-loss breaker halts the SESSION, not the desk: roll_day() clears it.
      A permanent halt was the v7.1.0 behaviour and deadlocked the desk after three losses.
    * The peak-drawdown halt is the only latch that survives a session; reset_kill_switch()
      clears it deliberately, by an operator, with a reason.

    Renamed from PortfolioStabilizer, which collided with the different class of the same
    name in nse_desk/stabilizer.py. The old name is aliased below for existing callers.
    """

    capital_inr: Decimal = CAPITAL_INR
    sector_notional: dict[str, Decimal] = field(default_factory=dict)
    trading_day: date | None = None
    daily_realized_pnl_inr: Decimal = field(default_factory=lambda: Decimal("0.00"))
    equity_inr: Decimal = CAPITAL_INR
    peak_equity_inr: Decimal = CAPITAL_INR
    consecutive_losses: int = 0
    paused_strategies: set[str] = field(default_factory=set)
    strategy_history: dict[str, list[bool]] = field(default_factory=dict)
    bucket_counts: dict[str, int] = field(default_factory=dict)
    # Session in which the losing streak tripped. The halt applies to that session only.
    streak_halt_day: date | None = None
    # Counts completed trades; used to give a strategy pause an expiry.
    strategy_trade_index: int = 0
    pause_shadow_until: dict[str, int] = field(default_factory=dict)
    # Operator-set halt that no automatic path clears.
    manual_halt: bool = False
    manual_halt_reason: str = ""

    # Legacy alias kept so older call sites and API responses keep working.
    @property
    def _sector_notional(self) -> dict[str, Decimal]:
        return self.sector_notional

    @property
    def gross_notional_inr(self) -> Decimal:
        return sum(self.sector_notional.values(), Decimal("0.00"))

    @property
    def drawdown_pct(self) -> Decimal:
        if self.peak_equity_inr <= 0:
            return Decimal("0.00")
        dd = (self.peak_equity_inr - self.equity_inr) / self.peak_equity_inr * Decimal("100")
        return max(Decimal("0.00"), dd.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))

    @property
    def streak_halted(self) -> bool:
        """True only during the session in which the losing streak tripped."""
        return (
            self.consecutive_losses >= MAX_CONSECUTIVE_LOSSES
            and self.streak_halt_day == self.trading_day
        )

    @property
    def kill_switch_triggered(self) -> bool:
        max_daily_loss = -(self.capital_inr * (DAILY_LOSS_LIMIT_PCT / Decimal("100")))
        return (
            self.manual_halt
            or self.daily_realized_pnl_inr <= max_daily_loss
            or self.streak_halted
            or self.drawdown_pct >= MAX_PEAK_DRAWDOWN_PCT
        )

    def kill_switch_reason(self) -> str:
        """Why entries are blocked, for the dashboard and the audit log."""
        if self.manual_halt:
            return f"MANUAL_HALT: {self.manual_halt_reason or 'operator halt'}"
        max_daily_loss = -(self.capital_inr * (DAILY_LOSS_LIMIT_PCT / Decimal("100")))
        if self.daily_realized_pnl_inr <= max_daily_loss:
            return f"DAILY_LOSS_LIMIT (realized {self.daily_realized_pnl_inr})"
        if self.streak_halted:
            return f"CONSECUTIVE_LOSS_HALT ({self.consecutive_losses} in a row, session only)"
        if self.drawdown_pct >= MAX_PEAK_DRAWDOWN_PCT:
            return f"PEAK_DRAWDOWN_HALT ({self.drawdown_pct}% from peak, needs reset_kill_switch)"
        return "OK"

    def reset_kill_switch(self, reason: str = "operator reset") -> None:
        """Clear the latched halts deliberately. The streak counter is left intact."""
        self.manual_halt = False
        self.manual_halt_reason = ""
        self.streak_halt_day = None
        if self.drawdown_pct >= MAX_PEAK_DRAWDOWN_PCT:
            # Re-baseline the peak so the drawdown halt does not re-fire immediately.
            self.peak_equity_inr = self.equity_inr

    def halt_manually(self, reason: str) -> None:
        self.manual_halt = True
        self.manual_halt_reason = reason

    def roll_day(self, trade_date: date) -> None:
        """Reset per-day counters when the trading date changes.

        Drawdown and the losing streak count are not reset, but the streak HALT is
        session-scoped, so a new session may trade again.
        """
        if self.trading_day == trade_date:
            return
        self.trading_day = trade_date
        self.daily_realized_pnl_inr = Decimal("0.00")
        prefix = trade_date.isoformat() + "|"
        self.bucket_counts = {k: v for k, v in self.bucket_counts.items() if k.startswith(prefix)}

    def can_open(self, sector: str, notional_inr: Decimal) -> bool:
        if self.kill_switch_triggered:
            return False
        if notional_inr <= Decimal("0.00"):
            return False
        if self.gross_notional_inr + notional_inr > self.capital_inr * MAX_GROSS_EXPOSURE_PCT:
            return False
        sec = sector.upper()
        current = self.sector_notional.get(sec, Decimal("0.00"))
        return (current + notional_inr) <= self.capital_inr * MAX_SECTOR_NOTIONAL_PCT

    def can_allocate_sector(self, sector: str, notional_inr: Decimal) -> bool:
        return self.can_open(sector, notional_inr)

    def reserve_sector(self, sector: str, notional_inr: Decimal) -> None:
        sec = sector.upper()
        self.sector_notional[sec] = self.sector_notional.get(sec, Decimal("0.00")) + notional_inr

    def release_sector(self, sector: str, notional_inr: Decimal) -> None:
        sec = sector.upper()
        if sec not in self.sector_notional:
            return
        remaining = self.sector_notional[sec] - notional_inr
        if remaining <= Decimal("0.00"):
            del self.sector_notional[sec]
        else:
            self.sector_notional[sec] = remaining

    def record_realized_pnl(self, net_pnl_inr: Decimal) -> None:
        """Apply realized net P&L to daily and equity figures. Safe to call once per exit chunk."""
        self.daily_realized_pnl_inr += net_pnl_inr
        self.equity_inr += net_pnl_inr
        if self.equity_inr > self.peak_equity_inr:
            self.peak_equity_inr = self.equity_inr

    def record_strategy_outcome(self, strategy_id: str, is_win: bool) -> None:
        """Record one completed trade for streak and strategy-health tracking. Call once per trade."""
        if is_win:
            self.consecutive_losses = 0
        else:
            self.consecutive_losses += 1
            if self.consecutive_losses >= MAX_CONSECUTIVE_LOSSES:
                # Halt this session only; roll_day() clears it.
                self.streak_halt_day = self.trading_day

        hist = self.strategy_history.setdefault(strategy_id, [])
        hist.append(is_win)
        self.strategy_trade_index += 1
        window = hist[-STRATEGY_PAUSE_WINDOW:]
        if len(window) >= STRATEGY_PAUSE_WINDOW:
            win_rate = Decimal(sum(1 for x in window if x)) / Decimal(len(window))
            if win_rate < STRATEGY_PAUSE_MIN_WIN_RATE:
                # Pause, but for a bounded shadow period: the strategy keeps being
                # evaluated and can earn its way back.
                self.paused_strategies.add(strategy_id)
                self.pause_shadow_until[strategy_id] = (
                    self.strategy_trade_index + STRATEGY_PAUSE_SHADOW_TRADES
                )

    def is_strategy_paused(self, strategy_id: str) -> bool:
        """True while a strategy is in its shadow period. Expiry re-enables it."""
        if strategy_id not in self.paused_strategies:
            return False
        until = self.pause_shadow_until.get(strategy_id)
        if until is None:
            return True
        if self.strategy_trade_index >= until:
            self.paused_strategies.discard(strategy_id)
            self.pause_shadow_until.pop(strategy_id, None)
            return False
        return True

    def clear_strategy_pause(self, strategy_id: str) -> None:
        self.paused_strategies.discard(strategy_id)
        self.pause_shadow_until.pop(strategy_id, None)

    def record_trade_outcome(self, strategy_id: str, is_win: bool, net_pnl_inr: Decimal) -> None:
        """Combined path for single-exit trades: realized P&L plus one strategy outcome."""
        self.record_realized_pnl(net_pnl_inr)
        self.record_strategy_outcome(strategy_id, is_win)

    def to_dict(self) -> dict:
        return {
            "capital_inr": str(self.capital_inr),
            "sector_notional": {k: str(v) for k, v in self.sector_notional.items()},
            "trading_day": self.trading_day.isoformat() if self.trading_day else None,
            "daily_realized_pnl_inr": str(self.daily_realized_pnl_inr),
            "equity_inr": str(self.equity_inr),
            "peak_equity_inr": str(self.peak_equity_inr),
            "consecutive_losses": self.consecutive_losses,
            "paused_strategies": sorted(self.paused_strategies),
            "strategy_history": {k: list(v) for k, v in self.strategy_history.items()},
            "bucket_counts": dict(self.bucket_counts),
            "streak_halt_day": self.streak_halt_day.isoformat() if self.streak_halt_day else None,
            "strategy_trade_index": self.strategy_trade_index,
            "pause_shadow_until": dict(self.pause_shadow_until),
            "manual_halt": self.manual_halt,
            "manual_halt_reason": self.manual_halt_reason,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "PortfolioLedger":
        td = data.get("trading_day")
        shd = data.get("streak_halt_day")
        return cls(
            capital_inr=Decimal(data["capital_inr"]),
            sector_notional={k: Decimal(v) for k, v in data.get("sector_notional", {}).items()},
            trading_day=date.fromisoformat(td) if td else None,
            daily_realized_pnl_inr=Decimal(data["daily_realized_pnl_inr"]),
            equity_inr=Decimal(data["equity_inr"]),
            peak_equity_inr=Decimal(data["peak_equity_inr"]),
            consecutive_losses=int(data["consecutive_losses"]),
            paused_strategies=set(data.get("paused_strategies", [])),
            strategy_history={k: [bool(x) for x in v] for k, v in data.get("strategy_history", {}).items()},
            bucket_counts={k: int(v) for k, v in data.get("bucket_counts", {}).items()},
            streak_halt_day=date.fromisoformat(shd) if shd else None,
            strategy_trade_index=int(data.get("strategy_trade_index", 0)),
            pause_shadow_until={k: int(v) for k, v in data.get("pause_shadow_until", {}).items()},
            manual_halt=bool(data.get("manual_halt", False)),
            manual_halt_reason=str(data.get("manual_halt_reason", "")),
        )


# Backwards-compatible name. New code should import PortfolioLedger.
PortfolioStabilizer = PortfolioLedger
