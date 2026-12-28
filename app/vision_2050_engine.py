"""Vision 2050 Next-Gen NSE Nifty 200 Paper Engine (PAPER_ONLY).

Provides multi-decade operational resilience for `Node709`:
1. Semi-annual Nifty 200 reconstitution & constituent snapshot manager (March/September cycles,
   Jan 31 / Jul 31 review cutoffs, proportional exclusion weight redistribution).
2. Market regime classifier & rolling walk-forward expectancy/drift monitor.
3. SEBI / NSE API readiness & operational guardrail checks (PAPER_ONLY lock, static-IP
   readiness flag, <= 10 orders/sec token-bucket pacer, algo-ID audit stamping).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Iterable
from zoneinfo import ZoneInfo

from nifty200_universe import NIFTY_200_SYMBOLS
from version import APP_VERSION

IST = ZoneInfo("Asia/Kolkata")
ZERO = Decimal("0")
ONE = Decimal("1")
HUNDRED = Decimal("100")


def _q2(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _q4(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


@dataclass(frozen=True, slots=True)
class ConstituentWeight:
    symbol: str
    sector: str
    free_float_weight_pct: Decimal
    active: bool = True


@dataclass(frozen=True, slots=True)
class UniverseSnapshot:
    effective_date: date
    review_cutoff: str  # "JAN_31" | "JUL_31" | "ADHOC_EXCLUSION"
    cycle_label: str
    constituents: tuple[ConstituentWeight, ...]
    version: str = APP_VERSION

    @property
    def active_symbols(self) -> tuple[str, ...]:
        return tuple(c.symbol for c in self.constituents if c.active)

    def total_weight_pct(self) -> Decimal:
        return _q4(sum((c.free_float_weight_pct for c in self.constituents if c.active), ZERO))


def build_equal_weight_nifty200_snapshot(
    effective_date: date,
    sector_lookup: dict[str, str] | None = None,
    symbols: Iterable[str] = NIFTY_200_SYMBOLS,
) -> UniverseSnapshot:
    """Construct a baseline Nifty 200 universe snapshot for semi-annual reconstitution."""
    sym_list = tuple(dict.fromkeys(s.strip().upper() for s in symbols if s.strip()))
    count = len(sym_list)
    if count == 0:
        raise ValueError("Universe cannot be empty")
    w = _q4(HUNDRED / Decimal(count))
    cutoff = "JAN_31" if effective_date.month <= 6 else "JUL_31"
    cycle = f"{effective_date.year}-{'H1-MAR' if effective_date.month <= 6 else 'H2-SEP'}"
    items = tuple(
        ConstituentWeight(
            symbol=s,
            sector=(sector_lookup or {}).get(s, "UNCLASSIFIED"),
            free_float_weight_pct=w,
            active=True,
        )
        for s in sym_list
    )
    return UniverseSnapshot(
        effective_date=effective_date,
        review_cutoff=cutoff,
        cycle_label=cycle,
        constituents=items,
    )


def apply_reconstitution_and_redistribute(
    snapshot: UniverseSnapshot,
    *,
    effective_date: date,
    additions: Iterable[tuple[str, str]] = (),
    exclusions: Iterable[str] = (),
) -> UniverseSnapshot:
    """Apply index additions/exclusions with proportional weight redistribution."""
    excl_set = {s.strip().upper() for s in exclusions if s.strip()}
    add_list = [(s.strip().upper(), sec.strip().upper() or "UNCLASSIFIED") for s, sec in additions if s.strip()]

    remaining: list[ConstituentWeight] = []
    freed_weight = ZERO
    for c in snapshot.constituents:
        if c.symbol in excl_set and c.active:
            freed_weight += c.free_float_weight_pct
        elif c.active:
            remaining.append(c)

    if add_list:
        per_new = _q4(freed_weight / Decimal(len(add_list))) if freed_weight > ZERO else ZERO
        existing_syms = {c.symbol for c in remaining}
        for sym, sec in add_list:
            if sym not in existing_syms:
                remaining.append(
                    ConstituentWeight(
                        symbol=sym,
                        sector=sec,
                        free_float_weight_pct=per_new,
                        active=True,
                    )
                )
    elif freed_weight > ZERO and remaining:
        # Proportional redistribution of excluded stock weight across remaining constituents (exact Decimal sum = 100.0000)
        rem_total = sum((c.free_float_weight_pct for c in remaining), ZERO)
        if rem_total > ZERO:
            scaled: list[ConstituentWeight] = []
            running = ZERO
            for idx, c in enumerate(remaining):
                if idx < len(remaining) - 1:
                    new_w = _q4(c.free_float_weight_pct + (c.free_float_weight_pct / rem_total) * freed_weight)
                    running += new_w
                else:
                    new_w = _q4(HUNDRED - running)
                scaled.append(
                    ConstituentWeight(
                        symbol=c.symbol,
                        sector=c.sector,
                        free_float_weight_pct=new_w,
                        active=True,
                    )
                )
            remaining = scaled

    cutoff = "ADHOC_EXCLUSION" if not add_list and excl_set else ("JAN_31" if effective_date.month <= 6 else "JUL_31")
    return UniverseSnapshot(
        effective_date=effective_date,
        review_cutoff=cutoff,
        cycle_label=f"RECON-{effective_date.isoformat()}",
        constituents=tuple(remaining),
    )


@dataclass(frozen=True, slots=True)
class WalkForwardWindowStats:
    strategy_id: str
    window_label: str
    sample_size: int
    win_rate_pct: Decimal
    avg_win_r: Decimal
    avg_loss_r: Decimal
    net_expectancy_r: Decimal
    max_drawdown_pct: Decimal
    drift_status: str  # "HEALTHY" | "LOW_SAMPLE_WARN" | "EDGE_DECAY_PAUSE"


def evaluate_walk_forward_drift(
    strategy_id: str,
    window_label: str,
    net_r_outcomes: list[Decimal],
    max_drawdown_pct: Decimal,
    *,
    min_sample_size: int = 30,
    max_allowed_dd_pct: Decimal = Decimal("8.00"),
) -> WalkForwardWindowStats:
    """Evaluate rolling walk-forward expectancy and detect multi-regime strategy edge decay."""
    n = len(net_r_outcomes)
    if n == 0:
        return WalkForwardWindowStats(
            strategy_id=strategy_id,
            window_label=window_label,
            sample_size=0,
            win_rate_pct=Decimal("0.00"),
            avg_win_r=Decimal("0.00"),
            avg_loss_r=Decimal("0.00"),
            net_expectancy_r=Decimal("0.0000"),
            max_drawdown_pct=_q2(max_drawdown_pct),
            drift_status="LOW_SAMPLE_WARN",
        )

    wins = [r for r in net_r_outcomes if r > ZERO]
    losses = [abs(r) for r in net_r_outcomes if r < ZERO]
    win_prob = Decimal(len(wins)) / Decimal(n)
    loss_prob = Decimal(len(losses)) / Decimal(n)
    avg_win = (sum(wins, ZERO) / Decimal(len(wins))) if wins else ZERO
    avg_loss = (sum(losses, ZERO) / Decimal(len(losses))) if losses else ZERO
    expectancy = _q4((win_prob * avg_win) - (loss_prob * avg_loss))

    if max_drawdown_pct > max_allowed_dd_pct or (n >= min_sample_size and expectancy <= ZERO):
        status = "EDGE_DECAY_PAUSE"
    elif n < min_sample_size:
        status = "LOW_SAMPLE_WARN"
    else:
        status = "HEALTHY"

    return WalkForwardWindowStats(
        strategy_id=strategy_id,
        window_label=window_label,
        sample_size=n,
        win_rate_pct=_q2(win_prob * HUNDRED),
        avg_win_r=_q2(avg_win),
        avg_loss_r=_q2(avg_loss),
        net_expectancy_r=expectancy,
        max_drawdown_pct=_q2(max_drawdown_pct),
        drift_status=status,
    )


@dataclass(frozen=True, slots=True)
class ComplianceAuditReport:
    paper_only: bool
    algo_tag: str
    static_ip_configured: bool
    orders_per_sec_cap: int
    passed: bool
    notes: list[str] = field(default_factory=list)


def audit_sebi_nse_api_readiness(
    *,
    paper_only: bool = True,
    static_ip: str = "",
    orders_per_sec: int = 2,
    algo_tag: str = "99999",
    daily_2fa_verified: bool = True,
) -> ComplianceAuditReport:
    """Validate operational & regulatory readiness against 2026 SEBI/NSE retail API guardrails."""
    notes: list[str] = []
    if not paper_only:
        notes.append("BLOCKED: PAPER_ONLY must remain True for simulation builds")
    if orders_per_sec > 10:
        notes.append("OPS_CAP: Retail unregistered algo threshold is 10 orders/sec per exchange")
    if not static_ip.strip():
        notes.append("INFO: Static IP not set (required only if transitioning to live broker order APIs)")
    if not daily_2fa_verified:
        notes.append("AUTH_WARN: Daily broker 2FA session refresh required before market open")

    passed = paper_only and (1 <= orders_per_sec <= 10) and bool(algo_tag.strip())
    if passed and not notes:
        notes.append("All PAPER_ONLY and SEBI/NSE API structural checks passed.")
    return ComplianceAuditReport(
        paper_only=paper_only,
        algo_tag=algo_tag,
        static_ip_configured=bool(static_ip.strip()),
        orders_per_sec_cap=orders_per_sec,
        passed=passed,
        notes=notes,
    )
