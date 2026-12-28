"""Registry of every strategy the desk can run.

Two generations live here, and both are first-class:

* the **library** (`strategies/library.py`) — 19 strategies, each of which returns a `Signal`
  carrying its own entry, stop and target. Six of them keep the ids the desk has always used
  (`LIB_ID_MAP`), so trade history, cluster caps and the decision log keep working.
* the **index option** strategies — three modules that act on the index through options and
  have no library equivalent.

22 in total. `scan_all_19_strategies` keeps its historical name for callers; the count is
`len(STRATEGY_REGISTRY)`.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Callable

from strategies.index_orb_ce_option import IndexOrbCeOptionStrategy
from strategies.index_orb_pe_option import IndexOrbPeOptionStrategy
from strategies.library import ALL_LIBRARY_CLASSES, BaseStrategy, Category, MarketContext
from strategies.vwap_momentum_option import VwapMomentumOptionStrategy

from version import APP_VERSION

STRATEGY_VERSION = APP_VERSION

SECTOR_MAP: dict[str, str] = {
    "RELIANCE": "ENERGY",
    "ONGC": "ENERGY",
    "BPCL": "ENERGY",
    "IOC": "ENERGY",
    "ITCHOTELS": "HOSPITALITY",
    "INDHOTEL": "HOSPITALITY",
    "HDFCBANK": "BANKING",
    "ICICIBANK": "BANKING",
    "SBIN": "BANKING",
    "AXISBANK": "BANKING",
    "KOTAKBANK": "BANKING",
    "TCS": "IT",
    "INFY": "IT",
    "WIPRO": "IT",
    "HCLTECH": "IT",
    "TECHM": "IT",
    "SUNPHARMA": "PHARMA",
    "CIPLA": "PHARMA",
    "DRREDDY": "PHARMA",
    "LUPIN": "PHARMA",
    "TATAMOTORS": "AUTO",
    "M&M": "AUTO",
    "MARUTI": "AUTO",
    "BAJAJ-AUTO": "AUTO",
}


def resolve_authoritative_sector(symbol: str, caller_sector: str | None = None) -> str:
    """Server-authoritative sector resolver.

    Mapped symbols always return their canonical SECTOR_MAP sector.
    Unmapped symbols are placed into a dedicated 'UNMAPPED_OTHER' bucket so callers
    cannot arbitrarily assign an unlisted symbol into a sector bucket.
    """
    _ = caller_sector
    sym = symbol.strip().upper()
    if sym in SECTOR_MAP:
        return SECTOR_MAP[sym]
    return "UNMAPPED_OTHER"


@dataclass(frozen=True, slots=True)
class MarketBarContext:
    symbol: str
    sector: str
    timestamp: datetime
    ltp: Decimal
    open_price: Decimal
    high_price: Decimal
    low_price: Decimal
    prev_close: Decimal
    ema_20: Decimal
    ema_50: Decimal
    sma_25: Decimal
    vwap: Decimal
    orb_15m_high: Decimal
    orb_15m_low: Decimal
    adx_14: Decimal
    rsi_14: Decimal
    atr_14: Decimal
    rvol: Decimal
    alpha_score: Decimal
    breadth_adv_dec_ratio: Decimal
    plus_di_14: Decimal = Decimal("0")
    minus_di_14: Decimal = Decimal("0")
    # Added in v7.1.6 for the strategy library. Zero means "not available": the adapter
    # refuses a strategy that needs a value it cannot get rather than comparing against 0.
    ema_9: Decimal = Decimal("0")
    sma_50: Decimal = Decimal("0")
    bb_upper: Decimal = Decimal("0")
    bb_lower: Decimal = Decimal("0")
    avg_volume_20: Decimal = Decimal("0")
    iv_rank: Decimal = Decimal("50")


@dataclass(frozen=True, slots=True)
class StrategyDefinition:
    strategy_id: str
    name: str
    default_bucket: str
    evaluator: Callable[[MarketBarContext], tuple[bool, str, str]]
    module_path: str = ""
    # Library strategies supply a full plan; the desk uses it instead of the generic one.
    signal_evaluator: Callable[[MarketBarContext], Any] | None = None


# The six concepts the desk already traded keep their historical ids.
LIB_ID_MAP: dict[str, str] = {
    "KULLAMAGGI_ORB_V1": "KULLAMAGI_ORB",
    "RASCHKE_ADX_PB_V1": "RASCHKE_ADX_PULLBACK",
    "KOTEGAWA_25MA_MR_V4": "KOTEGAWA_25MA_MR",
    "AZIZ_VWAP_SETUP_V1": "AZIZ_VWAP_RECLAIM",
    "SCHWARTZ_BREADTH_MOM_V1": "SCHWARTZ_BREADTH_MOMENTUM",
    "GAP_AND_GO_V1": "GAP_AND_GO_MOMENTUM",
}

# The two "options" strategies in the library price themselves off the underlying's spot
# (entry = close, stop = close + n x ATR). They are volatility-regime trades expressed on the
# stock, not option structures, so they run on the equity book. Sending them down the options
# path would size a Rs 2,550 stock price as if it were a premium.
SPOT_PRICED_LIBRARY_IDS = frozenset({"OPT_HIGH_IV_CONDOR_V1", "OPT_LOW_IV_BREAKOUT_V1"})

BUCKET_BY_CATEGORY: dict[Category, str] = {
    Category.INTRADAY: "INTRADAY",
    Category.SWING: "SWING",
    Category.OPTIONS: "OPTIONS",
}

# Fields a library strategy needs; if any is zero the bar cannot support it.
_REQUIRED_FOR_LIBRARY = ("ema_9", "sma_50", "bb_upper", "bb_lower", "avg_volume_20")


def to_market_context(ctx: MarketBarContext) -> MarketContext | None:
    """Adapt the desk's bar to the library's context, or None when the bar lacks inputs."""
    for field_name in _REQUIRED_FOR_LIBRARY:
        # getattr with a default: a caller passing a duck-typed bar must make this strategy
        # decline, not take the whole scan down with an AttributeError.
        if getattr(ctx, field_name, Decimal("0")) <= Decimal("0"):
            return None
    return MarketContext(
        symbol=ctx.symbol,
        open=ctx.open_price,
        high=ctx.high_price,
        low=ctx.low_price,
        close=ctx.ltp,
        prev_close=ctx.prev_close,
        volume=ctx.rvol * ctx.avg_volume_20 if ctx.rvol > Decimal("0") else ctx.avg_volume_20,
        avg_volume_20=ctx.avg_volume_20,
        vwap=ctx.vwap,
        ema_9=ctx.ema_9,
        ema_20=ctx.ema_20,
        sma_25=ctx.sma_25,
        sma_50=ctx.sma_50,
        atr_14=ctx.atr_14,
        adx_14=ctx.adx_14,
        rsi_14=ctx.rsi_14,
        orb_high=ctx.orb_15m_high,
        orb_low=ctx.orb_15m_low,
        bb_upper=ctx.bb_upper,
        bb_lower=ctx.bb_lower,
        iv_rank=ctx.iv_rank,
        breadth_adv_dec=ctx.breadth_adv_dec_ratio,
    )


def _library_signal(strategy: BaseStrategy) -> Callable[[MarketBarContext], Any]:
    def signal(ctx: MarketBarContext) -> Any:
        market = to_market_context(ctx)
        if market is None:
            return None
        return strategy.evaluate(market)

    return signal


def _verdict(signal_evaluator: Callable[[MarketBarContext], Any]) -> Callable[[MarketBarContext], tuple[bool, str, str]]:
    def evaluate(ctx: MarketBarContext) -> tuple[bool, str, str]:
        sig = signal_evaluator(ctx)
        if sig is None:
            return False, "", ""
        return True, str(getattr(sig.side, "value", sig.side)), sig.reason

    return evaluate


def _legacy_verdict(strategy: Any) -> Callable[[MarketBarContext], tuple[bool, str, str]]:
    def evaluate(ctx: MarketBarContext) -> tuple[bool, str, str]:
        ok, side, reason = strategy.evaluate(ctx)
        return ok, side, reason

    return evaluate


def _bucket_for(strategy: BaseStrategy) -> str:
    if strategy.strategy_id in SPOT_PRICED_LIBRARY_IDS:
        return "INTRADAY"
    return BUCKET_BY_CATEGORY.get(strategy.category, "INTRADAY")


STRATEGY_REGISTRY: dict[str, StrategyDefinition] = {}

for _cls in ALL_LIBRARY_CLASSES:
    # The class carries the id it was published under; where the desk already traded that
    # concept, the historical id wins, so history, cluster caps and the decision log line up.
    # Assigning it on the class keeps `cls.strategy_id` and `Signal.strategy_id` consistent
    # with the registry key.
    _cls.strategy_id = LIB_ID_MAP.get(_cls.strategy_id, _cls.strategy_id)
    _inst = _cls()
    _sid = _inst.strategy_id
    _signal = _library_signal(_inst)
    STRATEGY_REGISTRY[_sid] = StrategyDefinition(
        strategy_id=_sid,
        name=_inst.display_name,
        default_bucket=_bucket_for(_inst),
        evaluator=_verdict(_signal),
        module_path=f"{_cls.__module__}.{_cls.__name__}",
        signal_evaluator=_signal,
    )

for _cls in (IndexOrbCeOptionStrategy, IndexOrbPeOptionStrategy, VwapMomentumOptionStrategy):
    _inst = _cls()
    STRATEGY_REGISTRY[_inst.strategy_id] = StrategyDefinition(
        strategy_id=_inst.strategy_id,
        name=_inst.name,
        default_bucket=_inst.default_bucket,
        evaluator=_legacy_verdict(_inst),
        module_path=f"{_cls.__module__}.{_cls.__name__}",
    )


# Strategies grouped by the condition that actually triggers them, so correlated ideas cannot
# stack into one position each. Exposure is capped per cluster and P&L reported per cluster.
STRATEGY_CLUSTERS: dict[str, str] = {
    # intraday breakout
    "KULLAMAGI_ORB": "INTRADAY_BREAKOUT",
    "AZIZ_VWAP_RECLAIM": "INTRADAY_BREAKOUT",
    "VWAP_BREAKDOWN_SHORT_V1": "INTRADAY_BREAKOUT",
    "BAND_BULL_3TO6_V1": "INTRADAY_BREAKOUT",
    "BAND_BEAR_3TO6_V1": "INTRADAY_BREAKOUT",
    # gap and volatility expansion
    "GAP_AND_GO_MOMENTUM": "VOLATILITY_EXPANSION",
    "GAP_FADE_SHORT_V1": "VOLATILITY_EXPANSION",
    "OPT_LOW_IV_BREAKOUT_V1": "VOLATILITY_EXPANSION",
    # trend continuation
    "EMA_9_20_CROSS_SWING_V1": "TREND_CONTINUATION",
    "SMA50_TREND_CONT_V1": "TREND_CONTINUATION",
    "SMA50_PULLBACK_V1": "TREND_CONTINUATION",
    "BB_BREAKOUT_SWING_V1": "TREND_CONTINUATION",
    "SWING_BREAKDOWN_SHORT_V1": "TREND_CONTINUATION",
    # mean reversion
    "KOTEGAWA_25MA_MR": "MEAN_REVERSION",
    "RASCHKE_ADX_PULLBACK": "MEAN_REVERSION",
    "BB_MEAN_REV_V1": "MEAN_REVERSION",
    "RSI_OB_SHORT_V1": "MEAN_REVERSION",
    "OPT_HIGH_IV_CONDOR_V1": "MEAN_REVERSION",
    # breadth and rotation
    "SCHWARTZ_BREADTH_MOMENTUM": "BREADTH_ROTATION",
    # index options
    "INDEX_ORB_CE_OPTION": "INDEX_OPTIONS",
    "INDEX_ORB_PE_OPTION": "INDEX_OPTIONS",
    "VWAP_MOMENTUM_OPTION": "INDEX_OPTIONS",
}


def cluster_of(strategy_id: str) -> str:
    """Trigger cluster for a strategy; unknown strategies are their own cluster."""
    return STRATEGY_CLUSTERS.get(str(strategy_id).strip().upper(), str(strategy_id).strip().upper())


def get_strategy_source_code(strategy_id: str) -> str:
    """Return the Python source file contents for a registered strategy."""
    sid = strategy_id.strip().upper()
    sdef = STRATEGY_REGISTRY.get(sid)
    if sdef is None or not sdef.module_path:
        raise KeyError(f"Unknown strategy_id: {strategy_id}")
    mod_name = sdef.module_path.rsplit(".", 1)[0]
    mod = __import__(mod_name, fromlist=["__file__"])
    with open(mod.__file__, "r", encoding="utf-8") as fh:
        return fh.read()


def scan_all_19_strategies(ctx: MarketBarContext) -> list[dict[str, str]]:
    """Every registered strategy's verdict on one bar.

    Kept under its historical name for existing callers; the registry is the source of truth
    for how many strategies there are. A library strategy contributes its own plan fields
    (`entry_price`, `stop_loss`, `target_price`), which the desk uses instead of the generic
    ATR plan.
    """
    triggered: list[dict[str, str]] = []
    for s in STRATEGY_REGISTRY.values():
        entry: dict[str, Any] = {
            "strategy_id": s.strategy_id,
            "name": s.name,
            "bucket": s.default_bucket,
            "module": s.module_path,
        }
        if s.signal_evaluator is not None:
            sig = s.signal_evaluator(ctx)
            if sig is None:
                continue
            entry.update(
                {
                    "side": str(getattr(sig.side, "value", sig.side)),
                    "reason": sig.reason,
                    "entry_price": str(sig.entry_price),
                    "stop_loss": str(sig.stop_loss),
                    "target_price": str(sig.target_price),
                    "confidence": str(sig.confidence),
                }
            )
            triggered.append(entry)
            continue

        ok, side, reason = s.evaluator(ctx)
        if not ok:
            continue
        entry.update({"side": side, "reason": reason})
        triggered.append(entry)
    return triggered


# Historical name, kept because callers and tests use it. The registry decides the count.
scan_all_registered_strategies = scan_all_19_strategies
