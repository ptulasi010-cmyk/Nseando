"""Liquidity Sweep & Multi-Stage Gate Pipeline for NIFTY 200 Paper Trader (PAPER_ONLY).

Adapts the multi-agent liquidity-mapping -> sweep-detection -> setup-analyst ->
risk-guardian -> paper-execution pattern into deterministic, Decimal-first Python
stages compatible with `MarketBarContext`, `STRATEGY_REGISTRY`, and `SmartPaperDesk`.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Any
from zoneinfo import ZoneInfo

from strategies_registry import MarketBarContext, STRATEGY_REGISTRY, STRATEGY_VERSION

IST = ZoneInfo("Asia/Kolkata")
ZERO = Decimal("0")
ONE = Decimal("1")
TWO = Decimal("2")
HUNDRED = Decimal("100")


def _q2(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


@dataclass(frozen=True, slots=True)
class LiquidityZone:
    symbol: str
    zone_type: str  # "BUY_SIDE_LIQUIDITY" | "SELL_SIDE_LIQUIDITY"
    level: Decimal
    strength: Decimal  # 0..100
    touches: int
    source: str


@dataclass(frozen=True, slots=True)
class SweepEvent:
    symbol: str
    sector: str
    side: str  # "BUY" (after sell-side sweep reclaim) | "SELL" (after buy-side sweep rejection)
    swept_zone: LiquidityZone
    sweep_wick_pct: Decimal
    reclaimed_close: Decimal
    rvol: Decimal
    timestamp_ist: str


@dataclass(frozen=True, slots=True)
class AnalystDecision:
    approved: bool
    strategy_id: str
    side: str
    entry_price: Decimal
    stop_loss: Decimal
    target_1: Decimal
    target_2: Decimal
    confidence_pct: Decimal
    rationale: str


@dataclass(frozen=True, slots=True)
class GuardianDecision:
    approved: bool
    reason_code: str
    max_risk_inr: Decimal
    position_qty: int
    notes: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class SweepPipelineResult:
    mode: str
    version: str
    symbol: str
    zones: list[LiquidityZone]
    sweep: SweepEvent | None
    analyst: AnalystDecision
    guardian: GuardianDecision
    executed: dict[str, Any] | None


def map_liquidity_zones(ctx: MarketBarContext) -> list[LiquidityZone]:
    """Stage 1 (Liquidity Mapper): Derive buy-side and sell-side liquidity pools."""
    zones: list[LiquidityZone] = []

    if ctx.orb_15m_high > ZERO:
        orb_hi_strength = min(HUNDRED, max(Decimal("25"), ctx.rvol * Decimal("35")))
        zones.append(
            LiquidityZone(
                symbol=ctx.symbol,
                zone_type="BUY_SIDE_LIQUIDITY",
                level=_q2(ctx.orb_15m_high),
                strength=_q2(orb_hi_strength),
                touches=2,
                source="ORB_15M_HIGH",
            )
        )

    if ctx.high_price > ZERO and ctx.high_price >= ctx.orb_15m_high:
        zones.append(
            LiquidityZone(
                symbol=ctx.symbol,
                zone_type="BUY_SIDE_LIQUIDITY",
                level=_q2(ctx.high_price),
                strength=_q2(min(HUNDRED, Decimal("50") + ctx.rvol * Decimal("20"))),
                touches=1,
                source="SESSION_HIGH",
            )
        )

    if ctx.orb_15m_low > ZERO:
        orb_lo_strength = min(HUNDRED, max(Decimal("25"), ctx.rvol * Decimal("35")))
        zones.append(
            LiquidityZone(
                symbol=ctx.symbol,
                zone_type="SELL_SIDE_LIQUIDITY",
                level=_q2(ctx.orb_15m_low),
                strength=_q2(orb_lo_strength),
                touches=2,
                source="ORB_15M_LOW",
            )
        )

    if ctx.low_price > ZERO and ctx.low_price <= ctx.orb_15m_low:
        zones.append(
            LiquidityZone(
                symbol=ctx.symbol,
                zone_type="SELL_SIDE_LIQUIDITY",
                level=_q2(ctx.low_price),
                strength=_q2(min(HUNDRED, Decimal("50") + ctx.rvol * Decimal("20"))),
                touches=1,
                source="SESSION_LOW",
            )
        )

    return zones


def detect_liquidity_sweep(
    ctx: MarketBarContext,
    zones: list[LiquidityZone],
    min_rvol: Decimal = Decimal("1.20"),
) -> SweepEvent | None:
    """Stage 2 (Sweep Detector): Detect wick probe beyond liquidity with reclaim/rejection close."""
    ts_ist = ctx.timestamp.astimezone(IST).isoformat() if ctx.timestamp.tzinfo else ctx.timestamp.isoformat()

    # Bearish sweep: price pokes above a buy-side liquidity level (high_price > level) and closes below it
    buy_side_zones = sorted(
        [z for z in zones if z.zone_type == "BUY_SIDE_LIQUIDITY" and z.level > ZERO],
        key=lambda z: z.level,
    )
    for z in buy_side_zones:
        if ctx.high_price > z.level and ctx.ltp < z.level and ctx.rvol >= min_rvol:
            wick_pct = _q2(((ctx.high_price - z.level) / z.level) * HUNDRED)
            return SweepEvent(
                symbol=ctx.symbol,
                sector=ctx.sector,
                side="SELL",
                swept_zone=z,
                sweep_wick_pct=wick_pct,
                reclaimed_close=_q2(ctx.ltp),
                rvol=_q2(ctx.rvol),
                timestamp_ist=ts_ist,
            )

    # Bullish sweep: price pokes below a sell-side liquidity level (low_price < level) and closes above it
    sell_side_zones = sorted(
        [z for z in zones if z.zone_type == "SELL_SIDE_LIQUIDITY" and z.level > ZERO],
        key=lambda z: z.level,
        reverse=True,
    )
    for z in sell_side_zones:
        if ctx.low_price < z.level and ctx.ltp > z.level and ctx.rvol >= min_rvol:
            wick_pct = _q2(((z.level - ctx.low_price) / z.level) * HUNDRED)
            return SweepEvent(
                symbol=ctx.symbol,
                sector=ctx.sector,
                side="BUY",
                swept_zone=z,
                sweep_wick_pct=wick_pct,
                reclaimed_close=_q2(ctx.ltp),
                rvol=_q2(ctx.rvol),
                timestamp_ist=ts_ist,
            )

    return None


def evaluate_sweep_setup(
    ctx: MarketBarContext,
    sweep: SweepEvent | None,
    min_confidence_pct: Decimal = Decimal("60.00"),
) -> AnalystDecision:
    """Stage 3 (Analyst Gate): Validate directional alignment with strategy registry & compute levels."""
    if sweep is None:
        return AnalystDecision(
            approved=False,
            strategy_id="LIQUIDITY_SWEEP_GATE",
            side="NONE",
            entry_price=_q2(ctx.ltp),
            stop_loss=_q2(ctx.ltp),
            target_1=_q2(ctx.ltp),
            target_2=_q2(ctx.ltp),
            confidence_pct=Decimal("0.00"),
            rationale="No qualifying liquidity sweep detected on current bar.",
        )

    matched_strategies: list[str] = []
    for sdef in STRATEGY_REGISTRY.values():
        ok, side, _ = sdef.evaluator(ctx)
        if ok and side.upper() == sweep.side:
            matched_strategies.append(sdef.strategy_id)

    atr_buffer = ctx.atr_14 if ctx.atr_14 > ZERO else max(Decimal("0.50"), _q2(ctx.ltp * Decimal("0.005")))
    entry = _q2(ctx.ltp)

    if sweep.side == "BUY":
        aligned_with_structure = ctx.ltp >= ctx.vwap and ctx.rsi_14 >= Decimal("40")
        raw_conf = Decimal("50") + min(Decimal("25"), sweep.rvol * Decimal("10")) + min(Decimal("25"), Decimal(len(matched_strategies)) * Decimal("8"))
        if not aligned_with_structure and not matched_strategies:
            raw_conf -= Decimal("20")
        conf = max(Decimal("0.00"), min(HUNDRED, _q2(raw_conf)))
        stop = _q2(min(ctx.low_price, entry - atr_buffer))
        if stop >= entry:
            stop = _q2(entry - max(Decimal("0.50"), atr_buffer))
        risk_dist = max(Decimal("0.05"), entry - stop)
        t1 = _q2(entry + risk_dist * Decimal("1.5"))
        t2 = _q2(entry + risk_dist * Decimal("3.0"))
        strat_label = matched_strategies[0] if matched_strategies else "LIQUIDITY_SWEEP_RECLAIM"
    else:
        aligned_with_structure = ctx.ltp <= ctx.vwap and ctx.rsi_14 <= Decimal("65")
        raw_conf = Decimal("50") + min(Decimal("25"), sweep.rvol * Decimal("10")) + min(Decimal("25"), Decimal(len(matched_strategies)) * Decimal("8"))
        if not aligned_with_structure and not matched_strategies:
            raw_conf -= Decimal("20")
        conf = max(Decimal("0.00"), min(HUNDRED, _q2(raw_conf)))
        stop = _q2(max(ctx.high_price, entry + atr_buffer))
        if stop <= entry:
            stop = _q2(entry + max(Decimal("0.50"), atr_buffer))
        risk_dist = max(Decimal("0.05"), stop - entry)
        t1 = _q2(entry - risk_dist * Decimal("1.5"))
        t2 = _q2(entry - risk_dist * Decimal("3.0"))
        strat_label = matched_strategies[0] if matched_strategies else "LIQUIDITY_SWEEP_REJECTION"

    approved = conf >= min_confidence_pct and t1 > ZERO and t2 > ZERO and entry > ZERO
    reasons = [
        f"Sweep {sweep.side} on {sweep.swept_zone.source} ({sweep.swept_zone.level}) wick={sweep.sweep_wick_pct}%",
        f"RVOL={sweep.rvol}",
        f"Matched strategies={len(matched_strategies)}",
    ]
    return AnalystDecision(
        approved=approved,
        strategy_id=strat_label,
        side=sweep.side,
        entry_price=entry,
        stop_loss=stop,
        target_1=t1,
        target_2=t2,
        confidence_pct=conf,
        rationale="; ".join(reasons),
    )


def evaluate_risk_guardian(
    analyst: AnalystDecision,
    *,
    paper_only: bool = True,
    kill_switch_active: bool = False,
    available_capital: Decimal = Decimal("10000000.00"),
    max_risk_pct: Decimal = Decimal("0.50"),
    india_vix: Decimal = Decimal("14.00"),
    max_vix: Decimal = Decimal("26.00"),
) -> GuardianDecision:
    """Stage 4 (Risk Guardian): Hard veto gate before any paper trade execution."""
    notes: list[str] = []

    if not paper_only:
        return GuardianDecision(False, "PAPER_ONLY_VIOLATION", Decimal("0.00"), 0, ["Live order path blocked"])
    if kill_switch_active:
        return GuardianDecision(False, "KILL_SWITCH_ACTIVE", Decimal("0.00"), 0, ["Kill switch engaged"])
    if not analyst.approved:
        return GuardianDecision(False, "ANALYST_REJECTED", Decimal("0.00"), 0, [analyst.rationale])
    if india_vix > max_vix:
        return GuardianDecision(False, "VIX_CIRCUIT_BREAKER", Decimal("0.00"), 0, [f"VIX {india_vix} > {max_vix}"])

    per_share_risk = abs(analyst.entry_price - analyst.stop_loss)
    if per_share_risk <= ZERO:
        return GuardianDecision(False, "ZERO_STOP_DISTANCE", Decimal("0.00"), 0, ["Stop distance must be > 0"])

    max_risk_inr = _q2((available_capital * max_risk_pct) / HUNDRED)
    if india_vix >= Decimal("20.00"):
        max_risk_inr = _q2(max_risk_inr * Decimal("0.50"))
        notes.append("Elevated VIX (>=20): risk budget halved")

    qty = int((max_risk_inr / per_share_risk).to_integral_value(rounding=ROUND_HALF_UP))
    if qty < 1:
        return GuardianDecision(
            False,
            "INSUFFICIENT_QTY",
            max_risk_inr,
            0,
            [f"Per-share risk {per_share_risk} exceeds budget {max_risk_inr} for 1 share"],
        )

    notes.append(f"Risk budget INR {max_risk_inr}, qty={qty}, per-share risk={per_share_risk}")
    return GuardianDecision(
        approved=True,
        reason_code="APPROVED_PAPER",
        max_risk_inr=max_risk_inr,
        position_qty=qty,
        notes=notes,
    )


def run_liquidity_sweep_pipeline(
    ctx: MarketBarContext,
    *,
    paper_desk: Any = None,
    paper_only: bool = True,
    kill_switch_active: bool = False,
    available_capital: Decimal = Decimal("10000000.00"),
    max_risk_pct: Decimal = Decimal("0.50"),
    india_vix: Decimal = Decimal("14.00"),
    min_rvol: Decimal = Decimal("1.20"),
    min_confidence_pct: Decimal = Decimal("60.00"),
    auto_execute_paper: bool = False,
) -> SweepPipelineResult:
    """Execute the full Liquidity Mapper -> Sweep Detector -> Analyst -> Guardian -> Paper Desk flow."""
    zones = map_liquidity_zones(ctx)
    sweep = detect_liquidity_sweep(ctx, zones, min_rvol=min_rvol)
    analyst = evaluate_sweep_setup(ctx, sweep, min_confidence_pct=min_confidence_pct)
    guardian = evaluate_risk_guardian(
        analyst,
        paper_only=paper_only,
        kill_switch_active=kill_switch_active,
        available_capital=available_capital,
        max_risk_pct=max_risk_pct,
        india_vix=india_vix,
    )

    executed: dict[str, Any] | None = None
    if auto_execute_paper and guardian.approved and paper_desk is not None and hasattr(paper_desk, "open_position"):
        executed = paper_desk.open_position(
            symbol=ctx.symbol,
            side=analyst.side,
            qty=guardian.position_qty,
            entry_price=analyst.entry_price,
            stop_loss=analyst.stop_loss,
            target_price=analyst.target_1,
            strategy=analyst.strategy_id,
            reason=analyst.rationale,
        )

    return SweepPipelineResult(
        mode="PAPER_ONLY",
        version=STRATEGY_VERSION,
        symbol=ctx.symbol,
        zones=zones,
        sweep=sweep,
        analyst=analyst,
        guardian=guardian,
        executed=executed,
    )
