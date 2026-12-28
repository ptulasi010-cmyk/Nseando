"""Run all 19 registered strategies against the live feed and hand the survivors to the desk.

Before this module the 19 strategies were only reachable from the manual
`/api/v7/ultimate/evaluate` endpoint, the backtester and the liquidity-sweep pipeline: the
desk's own feed loop never evaluated them. This is the missing wiring.

The flow, per cycle:

1. build a `MarketBarContext` for each symbol from the feed's candles — the same builder the
   backtester uses, so live and simulated results are computed from one definition;
2. ask every registered strategy for a verdict on that bar;
3. turn a verdict into a concrete plan (entry, stop, targets) with the shared trade-plan
   builders;
4. refuse it if the bar was already traded, if the cluster is full, or if the book is full;
5. otherwise place it through `desk_main.record_paper_order`, which applies the risk guard,
   sizing caps, sector resolution and the daily trade limit.

Every trigger is written to `strategy_bar_decisions`, approved or not, so the reason a
strategy did nothing is answerable after the fact.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Iterable

from band_screener import build_market_bar_context
from nse_desk.guards import IST, is_trading_holiday
from nse_desk.stabilizer import dec
from strategies_registry import STRATEGY_REGISTRY, cluster_of, scan_all_19_strategies
from strategy_trade_plan import build_equity_trade_plan, build_index_option_trade_plan

# Bucket -> desk product type. SWING holds overnight, so it must not be charged or
# squared off as intraday.
PRODUCT_BY_BUCKET: dict[str, str] = {
    "INTRADAY": "INTRADAY_EQ",
    "SWING": "DELIVERY_EQ",
    "OPTIONS": "MONTHLY_SWING_OPT",
}

MIN_CANDLES = 20

# Index spot is not tradable here; only the OPTIONS bucket applies to these symbols.
INDEX_SYMBOLS = frozenset({"NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "SENSEX"})

# Feed symbols that are indicators, not instruments. The default feed publishes INDIA_VIX,
# which must never reach a strategy.
NON_TRADABLE_SYMBOLS = frozenset({"INDIA_VIX", "^INDIAVIX", "VIX"})


@dataclass(frozen=True)
class StrategyTrigger:
    """One strategy's verdict on one symbol's bar, with the plan it implies."""

    strategy_id: str
    cluster: str
    bucket: str
    symbol: str
    side: str
    reason: str
    entry_price: Decimal
    stop_loss: Decimal
    target_price: Decimal
    bar_ts: str
    product_type: str


def _last_bar_ts(candles: list[dict[str, Any]]) -> str:
    """Bar timestamp used for de-duplication.

    Falls back to the cycle minute when the feed does not stamp its candles, so a strategy
    can still trade once per cycle rather than once ever.
    """
    for candle in reversed(candles):
        stamp = candle.get("ts") or candle.get("timestamp")
        if stamp:
            return str(stamp)
    return datetime.now(IST).strftime("%Y-%m-%dT%H:%M")


def build_trigger(
    *,
    strategy_id: str,
    bucket: str,
    symbol: str,
    side: str,
    reason: str,
    ltp: Decimal,
    atr_14: Decimal,
    bar_ts: str,
    option_premium: Decimal | None = None,
    signal_plan: tuple[Decimal, Decimal, Decimal] | None = None,
) -> StrategyTrigger | None:
    """Map a strategy verdict onto a concrete, risk-defined plan.

    Returns None when the strategy cannot be expressed as an order — an index option
    strategy with no premium available, or a bar with no usable ATR.
    """
    if bucket == "OPTIONS":
        right = "PE" if "PE" in strategy_id else "CE"
        plan = build_index_option_trade_plan(
            strategy_id=strategy_id,
            underlying_symbol=symbol,
            spot_ltp=ltp,
            option_right=right,
            market_option_ltp=option_premium,
        )
        if plan.market_premium_inr is None:
            return None
        stop = plan.est_option_sl_inr or plan.market_premium_inr
        target = plan.est_option_t1r2_inr or plan.market_premium_inr
        return StrategyTrigger(
            strategy_id=strategy_id,
            cluster=cluster_of(strategy_id),
            bucket=bucket,
            symbol=symbol,
            side="BUY",  # index strategies buy the option, never sell it
            reason=reason,
            entry_price=dec(plan.market_premium_inr),
            stop_loss=dec(stop),
            target_price=dec(target),
            bar_ts=bar_ts,
            product_type=PRODUCT_BY_BUCKET["OPTIONS"],
        )

    if signal_plan is not None:
        # The strategy carries its own entry, stop and first target; use them rather than
        # wrapping it in the generic ATR plan, or its risk definition would be discarded.
        entry_price, stop_loss, target_price = signal_plan
        side_norm = "SELL" if str(side).upper() in ("SELL", "SHORT") else "BUY"
        if entry_price <= Decimal("0") or stop_loss <= Decimal("0") or target_price <= Decimal("0"):
            return None
        return StrategyTrigger(
            strategy_id=strategy_id,
            cluster=cluster_of(strategy_id),
            bucket=bucket,
            symbol=symbol,
            side=side_norm,
            reason=reason,
            entry_price=dec(entry_price),
            stop_loss=dec(stop_loss),
            target_price=dec(target_price),
            bar_ts=bar_ts,
            product_type=PRODUCT_BY_BUCKET.get(bucket, "INTRADAY_EQ"),
        )

    if atr_14 <= Decimal("0"):
        return None
    plan = build_equity_trade_plan(
        strategy_id=strategy_id,
        side="SELL" if str(side).upper() in ("SELL", "SHORT") else "BUY",
        entry_price=ltp,
        atr_14=atr_14,
    )
    return StrategyTrigger(
        strategy_id=strategy_id,
        cluster=cluster_of(strategy_id),
        bucket=bucket,
        symbol=symbol,
        side="SELL" if str(side).upper() in ("SELL", "SHORT") else "BUY",
        reason=reason,
        entry_price=dec(plan.entry_price),
        stop_loss=dec(plan.stop_loss),
        target_price=dec(plan.target_1r2),
        bar_ts=bar_ts,
        product_type=PRODUCT_BY_BUCKET.get(bucket, "INTRADAY_EQ"),
    )


def evaluate_symbol(
    symbol: str,
    candles: list[dict[str, Any]],
    *,
    option_premiums: dict[str, Decimal] | None = None,
    breadth_adv_dec_ratio: Decimal = Decimal("1.50"),
) -> tuple[list[StrategyTrigger], list[tuple[str, str]]]:
    """Run all 19 strategies on one symbol's candles.

    Returns (triggers, refusals) where refusals are (strategy_id, reason) pairs for
    strategies that fired but could not be turned into an order.
    """
    if not candles or len(candles) < MIN_CANDLES:
        return [], []

    ctx = build_market_bar_context(symbol, candles, breadth_adv_dec_ratio=breadth_adv_dec_ratio)
    bar_ts = _last_bar_ts(candles)
    premium = (option_premiums or {}).get(symbol.strip().upper())

    triggers: list[StrategyTrigger] = []
    refusals: list[tuple[str, str]] = []
    hits = scan_all_19_strategies(ctx)
    if symbol.strip().upper() in INDEX_SYMBOLS:
        # An index has no spot instrument here, so an equity verdict on it is not a missed
        # trade — the strategy simply does not apply. Filtering before the loop keeps the
        # decision log about decisions instead of filling it with non-events.
        hits = [h for h in hits if h["bucket"] == "OPTIONS"]
    for hit in hits:
        sid = hit["strategy_id"]
        bucket = hit["bucket"]
        if symbol.strip().upper() in INDEX_SYMBOLS and bucket != "OPTIONS":
            # No spot index instrument exists on the desk; the derivative branch handles it.
            refusals.append((sid, "INDEX_SPOT_SKIPPED_USE_DERIVATIVE_BRANCH"))
            continue
        if bucket == "OPTIONS" and premium is None:
            refusals.append((sid, "MISSING_MARKET_OPTION_QUOTE"))
            continue
        supplied = None
        if hit.get("entry_price") and hit.get("stop_loss") and hit.get("target_price"):
            supplied = (Decimal(hit["entry_price"]), Decimal(hit["stop_loss"]), Decimal(hit["target_price"]))
        trigger = build_trigger(
            strategy_id=sid,
            bucket=bucket,
            symbol=symbol.strip().upper(),
            side=hit["side"],
            reason=hit["reason"],
            ltp=ctx.ltp,
            atr_14=ctx.atr_14,
            bar_ts=bar_ts,
            option_premium=premium,
            signal_plan=supplied,
        )
        if trigger is None:
            refusals.append((sid, "NO_PLAN (bar has no usable ATR or premium)"))
            continue
        triggers.append(trigger)
    return triggers, refusals


def symbols_to_scan(ohlcv_by_symbol: dict[str, list[dict[str, Any]]], configured: str) -> list[str]:
    """Symbols for this cycle: the configured list if set, else everything the feed has."""
    wanted = [s.strip().upper() for s in (configured or "").split(",") if s.strip()]
    # A symbol with no candles is not scannable; dropping it here means an empty feed
    # reports NO_FEED_DATA instead of a cheerful "OK" with nothing evaluated.
    available = {
        s.strip().upper(): v
        for s, v in ohlcv_by_symbol.items()
        if v and s.strip().upper() not in NON_TRADABLE_SYMBOLS
    }
    if not wanted:
        return sorted(available)
    return [s for s in wanted if s in available]


def _open_positions_for(db: Any, today: date, product_types: Iterable[str]) -> list[Any]:
    from nse_desk.desk_main import PaperPosition

    return (
        db.query(PaperPosition)
        .filter(
            PaperPosition.trade_date == today,
            PaperPosition.status == "OPEN",
            PaperPosition.product_type.in_(list(product_types)),
        )
        .all()
    )


def open_cluster_counts(db: Any, today: date) -> dict[str, int]:
    """Open positions per trigger cluster, so correlated strategies cannot stack up."""
    counts: dict[str, int] = {}
    for pos in _open_positions_for(db, today, PRODUCT_BY_BUCKET.values()):
        cluster = cluster_of(pos.strategy_name)
        counts[cluster] = counts.get(cluster, 0) + 1
    return counts


def run_strategy_cycle(
    db: Any,
    ohlcv_by_symbol: dict[str, list[dict[str, Any]]],
    *,
    now_ist: datetime | None = None,
    option_premiums: dict[str, Decimal] | None = None,
    configured_symbols: str = "",
    max_open_per_cluster: int = 2,
    max_new_signals_per_cycle: int = 3,
    max_open_delivery: int = 10,
    breadth_adv_dec_ratio: Decimal = Decimal("1.50"),
) -> dict[str, Any]:
    """One full pass of all 19 strategies over the live feed."""
    from nse_desk.desk_main import (
        StrategyBarDecision,
        SignalOrderReq,
        record_paper_order,
        settings,
    )

    now = now_ist or datetime.now(IST)
    today = now.date()
    result: dict[str, Any] = {
        "status": "OK",
        "cycle_at": now.isoformat(),
        "symbols_scanned": 0,
        "strategies_evaluated": len(STRATEGY_REGISTRY),
        "triggers": 0,
        "executed": 0,
        "skipped": 0,
        "decisions": [],
    }

    if is_trading_holiday(today):
        return {**result, "status": "SKIPPED_NON_TRADING_DAY"}

    symbols = symbols_to_scan(ohlcv_by_symbol, configured_symbols)
    result["symbols_scanned"] = len(symbols)
    if not symbols:
        return {**result, "status": "NO_FEED_DATA"}

    cluster_counts = open_cluster_counts(db, today)
    open_delivery = len(_open_positions_for(db, today, ["DELIVERY_EQ"]))
    placed_this_cycle = 0

    for symbol in symbols:
        triggers, refusals = evaluate_symbol(
            symbol,
            ohlcv_by_symbol.get(symbol) or [],
            option_premiums=option_premiums,
            breadth_adv_dec_ratio=breadth_adv_dec_ratio,
        )
        for strategy_id, reason in refusals:
            result["skipped"] += 1
            result["decisions"].append(
                {"symbol": symbol, "strategy_id": strategy_id, "decision": "SKIPPED", "reason": reason}
            )
            _record(db, StrategyBarDecision, symbol=symbol, strategy_id=strategy_id,
                    cluster=cluster_of(strategy_id), bucket=STRATEGY_REGISTRY[strategy_id].default_bucket,
                    side="", bar_ts="", decision="SKIPPED", reason=reason)

        for trigger in triggers:
            result["triggers"] += 1

            if _already_decided(db, StrategyBarDecision, trigger):
                result["skipped"] += 1
                result["decisions"].append(
                    {"symbol": trigger.symbol, "strategy_id": trigger.strategy_id,
                     "decision": "SKIPPED", "reason": "ALREADY_DECIDED_FOR_THIS_BAR"}
                )
                _record(db, StrategyBarDecision, symbol=trigger.symbol, strategy_id=trigger.strategy_id,
                        cluster=trigger.cluster, bucket=trigger.bucket, side=trigger.side,
                        bar_ts=trigger.bar_ts, decision="SKIPPED", reason="ALREADY_DECIDED_FOR_THIS_BAR")
                continue

            block = None
            if placed_this_cycle >= max_new_signals_per_cycle:
                block = "CYCLE_LIMIT"
            elif cluster_counts.get(trigger.cluster, 0) >= max_open_per_cluster:
                block = f"CLUSTER_CAP ({trigger.cluster} already at {cluster_counts.get(trigger.cluster, 0)})"
            elif trigger.product_type == "DELIVERY_EQ" and open_delivery >= max_open_delivery:
                block = "DELIVERY_BOOK_FULL"
            if block:
                result["skipped"] += 1
                result["decisions"].append(
                    {"symbol": trigger.symbol, "strategy_id": trigger.strategy_id,
                     "decision": "SKIPPED", "reason": block}
                )
                _record(db, StrategyBarDecision, symbol=trigger.symbol, strategy_id=trigger.strategy_id,
                        cluster=trigger.cluster, bucket=trigger.bucket, side=trigger.side,
                        bar_ts=trigger.bar_ts, decision="SKIPPED", reason=block)
                continue

            outcome = record_paper_order(
                SignalOrderReq(
                    secret="",  # internal call: no webhook involved
                    symbol=trigger.symbol,
                    sector="",  # resolved server-side from the symbol
                    product_type=trigger.product_type,
                    side=trigger.side,
                    strategy_name=trigger.strategy_id,
                    regime="STRATEGY_19",
                    entry_price=trigger.entry_price,
                    stop_loss=trigger.stop_loss,
                    target_price=trigger.target_price,
                    reason=trigger.reason,
                ),
                db=db,
            )
            executed = outcome.get("status") == "EXECUTED"
            reason = "PLACED" if executed else f"{outcome.get('status')}: {outcome.get('reason', '')}"
            _record(db, StrategyBarDecision, symbol=trigger.symbol, strategy_id=trigger.strategy_id,
                    cluster=trigger.cluster, bucket=trigger.bucket, side=trigger.side,
                    bar_ts=trigger.bar_ts, decision="EXECUTED" if executed else "SKIPPED", reason=reason)
            result["decisions"].append(
                {"symbol": trigger.symbol, "strategy_id": trigger.strategy_id,
                 "decision": "EXECUTED" if executed else "SKIPPED", "reason": reason}
            )
            if executed:
                result["executed"] += 1
                placed_this_cycle += 1
                cluster_counts[trigger.cluster] = cluster_counts.get(trigger.cluster, 0) + 1
                if trigger.product_type == "DELIVERY_EQ":
                    open_delivery += 1
            else:
                result["skipped"] += 1

    return result


def _already_decided(db: Any, model: Any, trigger: StrategyTrigger) -> bool:
    return (
        db.query(model.id)
        .filter(
            model.strategy_id == trigger.strategy_id,
            model.symbol == trigger.symbol,
            model.bar_ts == trigger.bar_ts,
            model.decision == "EXECUTED",
        )
        .first()
        is not None
    )


def _record(db: Any, model: Any, **fields: Any) -> None:
    """Write one decision row. Duplicate (strategy, symbol, bar) rows are ignored."""
    try:
        db.add(model(**fields))
        db.commit()
    except Exception:
        # A duplicate key is expected on a re-run of the same bar; anything else must not
        # take the whole cycle down, so it is rolled back and the cycle continues.
        db.rollback()
