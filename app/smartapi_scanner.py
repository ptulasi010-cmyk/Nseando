from __future__ import annotations

import hashlib
import logging
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Any
from zoneinfo import ZoneInfo

try:
    from apscheduler.schedulers.background import BackgroundScheduler
    from apscheduler.triggers.cron import CronTrigger
except ImportError:  # pragma: no cover - fallback when optional scheduler pkg is absent
    BackgroundScheduler = None  # type: ignore[assignment,misc]
    CronTrigger = None  # type: ignore[assignment,misc]

from band_screener import (
    BandMover,
    build_market_bar_context,
    scan_3_to_6_pct_movers,
    scan_bearish_3_to_6_pct,
    scan_bullish_3_to_6_pct,
)
from risk_engine import evaluate_market_regime
from smart_paper_desk import SmartPaperDesk
from strategies_registry import STRATEGY_REGISTRY, scan_all_19_strategies
from telegram_notifier import TelegramPaperNotifier

IST = ZoneInfo("Asia/Kolkata")
logger = logging.getLogger("nifty200.smartapi_scanner")


class PacedRateLimiter:
    """Thread-safe pacing limiter with backoff for Angel One SmartAPI endpoints."""

    def __init__(self, min_interval_seconds: float = 0.50) -> None:
        self._min_interval = Decimal(str(min_interval_seconds))
        self._lock = threading.Lock()
        self._next_allowed_ts = Decimal("0")
        self._backoff_until_ts = Decimal("0")

    def acquire(self) -> None:
        while True:
            now = Decimal(str(time.monotonic()))
            with self._lock:
                target = max(now, self._next_allowed_ts, self._backoff_until_ts)
                wait_sec = float(target - now)
                if wait_sec <= 0:
                    self._next_allowed_ts = target + self._min_interval
                    return
            time.sleep(min(wait_sec, 1.0))

    def penalize(self, seconds: float = 6.0) -> None:
        now = Decimal(str(time.monotonic()))
        with self._lock:
            self._backoff_until_ts = max(
                self._backoff_until_ts, now + Decimal(str(seconds))
            )


@dataclass(frozen=True)
class Nifty200ScanConfig:
    symbols: tuple[str, ...]
    token_map: dict[str, str]
    interval: str = "FIVE_MINUTE"
    lookback_days: int = 5
    min_request_gap_sec: float = 0.50
    scan_every_minutes: int = 5
    ref_mode: str = "prev_close"
    min_pct: Decimal = Decimal("3.00")
    max_pct: Decimal = Decimal("6.00")
    min_session_volume: int = 100_000
    paper_mode: bool = True


class SmartApiNifty200Scanner:
    """
    Paced Angel One SmartAPI Nifty 200 scanner wired directly into:
      1. +/-3% to +/-6% band screener (band_screener.py)
      2. All 19 strategies in STRATEGY_REGISTRY (strategies_registry.py)
      3. SmartPaperDesk risk/quota/sector engine (smart_paper_desk.py)
      4. SQLite persistence & TelegramPaperNotifier alerts
    """

    def __init__(
        self,
        smart_client: Any,
        config: Nifty200ScanConfig,
        *,
        desk: SmartPaperDesk,
        notifier: TelegramPaperNotifier | None = None,
        is_duplicate_fn: Callable[[str], bool] | None = None,
        persist_trade_fn: Callable[..., None] | None = None,
    ) -> None:
        if not config.paper_mode:
            raise ValueError("PAPER_ONLY violation: config.paper_mode must be True.")
        self.client = smart_client
        self.config = config
        self.desk = desk
        self.notifier = notifier or TelegramPaperNotifier()
        self._is_duplicate_fn = is_duplicate_fn or (lambda _: False)
        self._persist_trade_fn = persist_trade_fn
        self.limiter = PacedRateLimiter(min_interval_seconds=config.min_request_gap_sec)
        self._scan_lock = threading.Lock()

        self.candles_by_symbol: dict[str, list[dict[str, Any]]] = {}
        self.latest_movers: dict[str, list[BandMover]] = {"bullish": [], "bearish": []}
        self.latest_bullish_movers: list[BandMover] = []
        self.latest_bearish_movers: list[BandMover] = []
        self.latest_signals: list[dict[str, Any]] = []
        self.executed_plans: list[dict[str, Any]] = []

    def fetch_candles(
        self,
        symbol: str,
        token: str,
        from_dt: datetime,
        to_dt: datetime,
        max_retries: int = 3,
    ) -> list[dict[str, Any]]:
        payload = {
            "exchange": "NSE",
            "symboltoken": token,
            "interval": self.config.interval,
            "fromdate": from_dt.strftime("%Y-%m-%d %H:%M"),
            "todate": to_dt.strftime("%Y-%m-%d %H:%M"),
        }

        for attempt in range(1, max_retries + 1):
            self.limiter.acquire()
            try:
                resp = self.client.getCandleData(payload)
                rows = resp.get("data") if isinstance(resp, dict) else None
                if not rows:
                    msg = str(resp.get("message", "")) if isinstance(resp, dict) else ""
                    if any(k in msg.lower() for k in ("rate", "exceed", "429", "ab1021")):
                        self.limiter.penalize(seconds=6.0 * attempt)
                        continue
                    return []

                parsed: list[dict[str, Any]] = []
                for row in rows:
                    if len(row) >= 6:
                        parsed.append(
                            {
                                "symbol": symbol,
                                "ts": row[0],
                                "open": Decimal(str(row[1])),
                                "high": Decimal(str(row[2])),
                                "low": Decimal(str(row[3])),
                                "close": Decimal(str(row[4])),
                                "volume": int(row[5]),
                            }
                        )
                return parsed
            except Exception as exc:
                err = str(exc).lower()
                if any(k in err for k in ("429", "rate", "too many", "exceed", "ab1021")):
                    backoff = 6.0 * attempt
                    logger.warning("Throttled on %s (attempt %d/%d); backing off %.1fs", symbol, attempt, max_retries, backoff)
                    self.limiter.penalize(seconds=backoff)
                else:
                    logger.error("Candle fetch failed for %s: %s", symbol, exc)
                    time.sleep(0.5 * attempt)

        return []


    def run_bullish_3_to_6_screener(self, *, notify: bool = False) -> list[BandMover]:
        hits = scan_bullish_3_to_6_pct(
            self.candles_by_symbol,
            ref_mode=self.config.ref_mode,
            min_pct=self.config.min_pct,
            max_pct=self.config.max_pct,
            min_session_volume=self.config.min_session_volume,
        )
        self.latest_bullish_movers = hits
        self.latest_movers["bullish"] = hits
        if notify and hits:
            self.notifier.notify_band_screener_hits(direction="BULLISH +3% TO +6%", movers=hits)
        return hits

    def run_bearish_3_to_6_screener(self, *, notify: bool = False) -> list[BandMover]:
        hits = scan_bearish_3_to_6_pct(
            self.candles_by_symbol,
            ref_mode=self.config.ref_mode,
            min_pct=self.config.min_pct,
            max_pct=self.config.max_pct,
            min_session_volume=self.config.min_session_volume,
        )
        self.latest_bearish_movers = hits
        self.latest_movers["bearish"] = hits
        if notify and hits:
            self.notifier.notify_band_screener_hits(direction="BEARISH -6% TO -3%", movers=hits)
        return hits

    def evaluate_band_movers_and_dispatch(
        self,
        *,
        india_vix: Decimal = Decimal("14.00"),
        nifty_drawdown_pct: Decimal = Decimal("0.20"),
    ) -> dict[str, Any]:
        now_ist = datetime.now(IST)
        movers = scan_3_to_6_pct_movers(
            self.candles_by_symbol,
            ref_mode=self.config.ref_mode,
            min_pct=self.config.min_pct,
            max_pct=self.config.max_pct,
            min_session_volume=self.config.min_session_volume,
        )
        self.latest_movers = movers
        self.latest_bullish_movers = list(movers.get("bullish", []))
        self.latest_bearish_movers = list(movers.get("bearish", []))

        regime = evaluate_market_regime(
            india_vix=india_vix,
            nifty_intraday_drawdown_pct=nifty_drawdown_pct,
        )
        if regime.state == "DISLOCATION_HALT":
            return {
                "mode": "PAPER_ONLY",
                "halted": True,
                "reason": regime.reason,
                "bullish_count": len(movers["bullish"]),
                "bearish_count": len(movers["bearish"]),
                "signals_matched": 0,
                "plans_executed": 0,
            }

        adv_count = max(1, len(movers["bullish"]))
        dec_count = max(1, len(movers["bearish"]))
        breadth_ratio = (Decimal(adv_count) / Decimal(dec_count)).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )

        matched_all: list[dict[str, Any]] = []
        opened_this_run: list[dict[str, Any]] = []

        for side_key, expected_side in (("bullish", "BUY"), ("bearish", "SELL")):
            for mover in movers[side_key]:
                rows = self.candles_by_symbol.get(mover.symbol, [])
                if not rows:
                    continue
                ctx = build_market_bar_context(
                    mover.symbol,
                    rows,
                    breadth_adv_dec_ratio=breadth_ratio,
                )
                triggered = scan_all_19_strategies(ctx)
                for trig in triggered:
                    strat_id = trig["strategy_id"]
                    sdef = STRATEGY_REGISTRY.get(strat_id)
                    bucket = sdef.default_bucket if sdef else trig["bucket"]
                    if bucket == "OPTIONS":
                        continue

                    dedupe_key = hashlib.sha256(
                        f"{now_ist.date().isoformat()}:{strat_id}:{mover.symbol}:{expected_side}".encode()
                    ).hexdigest()

                    sig_record = {
                        "symbol": mover.symbol,
                        "band_direction": mover.direction,
                        "pct_change": str(mover.pct_change),
                        "strategy_id": strat_id,
                        "bucket": bucket,
                        "side": expected_side,
                        "reason": trig["reason"],
                        "dedupe_key": dedupe_key,
                    }
                    matched_all.append(sig_record)

                    if self._is_duplicate_fn(dedupe_key):
                        continue

                    atr_pct = (
                        ((ctx.atr_14 / ctx.ltp) * Decimal("100")).quantize(
                            Decimal("0.01"), rounding=ROUND_HALF_UP
                        )
                        if ctx.ltp > 0
                        else Decimal("1.50")
                    )

                    if expected_side == "BUY":
                        stop_px = min(ctx.vwap, (ctx.ltp * Decimal("0.990")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
                        if stop_px >= ctx.ltp:
                            stop_px = (ctx.ltp * Decimal("0.990")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                    else:
                        stop_px = max(ctx.vwap, (ctx.ltp * Decimal("1.010")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
                        if stop_px <= ctx.ltp:
                            stop_px = (ctx.ltp * Decimal("1.010")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

                    plan = self.desk.enter_equity_or_swing(
                        bucket=bucket,  # type: ignore[arg-type]
                        strategy_id=strat_id,
                        symbol=mover.symbol,
                        side=expected_side,  # type: ignore[arg-type]
                        entry_price=ctx.ltp,
                        stop_price=stop_px,
                        timestamp=now_ist,
                        atr_pct=atr_pct,
                        regime=regime,
                        sector=ctx.sector,
                    )
                    if plan is None:
                        continue

                    if self._persist_trade_fn is not None:
                        self._persist_trade_fn(
                            dedupe_key=dedupe_key,
                            trade_date_str=now_ist.date().isoformat(),
                            bucket=bucket,
                            strategy_id=plan.strategy_id,
                            symbol=plan.symbol,
                            sector=plan.sector,
                            side=plan.side,
                            quantity=plan.quantity,
                            entry_price=plan.entry_price,
                            stop_price=plan.stop_price,
                            target_rr4=plan.rr_targets[4],
                            regime_at_entry=plan.regime_state,
                            data_source="SMARTAPI_3_TO_6_SCANNER",
                        )

                    quota = self.desk.snapshot(now_ist.date())
                    self.notifier.notify_equity_entry(
                        bucket=bucket,
                        strategy_id=plan.strategy_id,
                        symbol=plan.symbol,
                        sector=plan.sector,
                        side=plan.side,
                        regime=plan.regime_state,
                        quantity=plan.quantity,
                        notional_value=plan.notional_value,
                        entry_price=plan.entry_price,
                        stop_price=plan.stop_price,
                        rr_targets=plan.rr_targets,
                        quota=quota,
                    )

                    plan_summary = {
                        "signal_id": dedupe_key,
                        "symbol": plan.symbol,
                        "sector": plan.sector,
                        "bucket": plan.bucket,
                        "strategy_id": plan.strategy_id,
                        "side": plan.side,
                        "quantity": plan.quantity,
                        "entry_price": str(plan.entry_price),
                        "stop_price": str(plan.stop_price),
                        "notional_value": str(plan.notional_value),
                        "rr_targets": {str(k): str(v) for k, v in plan.rr_targets.items()},
                        "band_direction": mover.direction,
                        "pct_change": str(mover.pct_change),
                    }
                    self.executed_plans.append(plan_summary)
                    opened_this_run.append(plan_summary)

        self.latest_signals = matched_all
        return {
            "mode": "PAPER_ONLY",
            "bullish_count": len(movers["bullish"]),
            "bearish_count": len(movers["bearish"]),
            "signals_matched": len(matched_all),
            "plans_executed": len(opened_this_run),
            "executed": opened_this_run,
        }

    def scan_universe(
        self,
        symbols: Iterable[str] | None = None,
        *,
        india_vix: Decimal = Decimal("14.00"),
        nifty_drawdown_pct: Decimal = Decimal("0.20"),
    ) -> dict[str, Any]:
        if not self._scan_lock.acquire(blocking=False):
            return {"mode": "PAPER_ONLY", "status": "SCAN_ALREADY_RUNNING"}

        started = datetime.now(IST)
        targets = list(symbols) if symbols is not None else list(self.config.symbols)
        from_dt = started - timedelta(days=self.config.lookback_days)
        fetched_counts: dict[str, int] = {}

        try:
            for sym in targets:
                token = self.config.token_map.get(sym)
                if not token:
                    continue
                candles = self.fetch_candles(sym, token, from_dt, started)
                fetched_counts[sym] = len(candles)
                if candles:
                    self.candles_by_symbol[sym.strip().upper()] = candles

            dispatch_summary = self.evaluate_band_movers_and_dispatch(
                india_vix=india_vix,
                nifty_drawdown_pct=nifty_drawdown_pct,
            )
            return {
                "mode": "PAPER_ONLY",
                "scanned_symbols": len(fetched_counts),
                **dispatch_summary,
            }
        finally:
            self._scan_lock.release()


class _NoOpScheduler:
    running = False

    def start(self) -> None:
        self.running = True

    def shutdown(self, wait: bool = False) -> None:
        self.running = False


def build_nifty200_scheduler(scanner: SmartApiNifty200Scanner):
    """Build APScheduler 3.x for NSE market hours in Asia/Kolkata."""
    if BackgroundScheduler is None or CronTrigger is None:
        return _NoOpScheduler()
    scheduler = BackgroundScheduler(
        timezone=IST,
        job_defaults={
            "coalesce": True,
            "max_instances": 1,
            "misfire_grace_time": 120,
        },
    )
    scheduler.add_job(
        scanner.scan_universe,
        trigger=CronTrigger(
            day_of_week="mon-fri",
            hour="9-15",
            minute=f"*/{scanner.config.scan_every_minutes}",
            timezone=IST,
        ),
        id="nifty200_smartapi_3_to_6_scan",
        replace_existing=True,
    )
    return scheduler


def scan_all_with_extended(ctx) -> list[dict[str, str]]:
    from extra_strategies import scan_extended_strategies
    hits = list(scan_all_19_strategies(ctx))
    hits.extend(scan_extended_strategies(ctx))
    return hits
