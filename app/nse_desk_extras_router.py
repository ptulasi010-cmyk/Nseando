from __future__ import annotations

import hmac
import os
from datetime import datetime
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd
from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field

from nse_desk.config import get_settings
from nse_desk.market_data import AngelOneMarketFeed, YahooNseMarketFeed
from nse_desk.regime_filter import evaluate_daily_regime
from nse_desk.ws_router import FeedHeartbeatGuard, LatencyProfiler, PostTradeTcaAuditor

IST = ZoneInfo("Asia/Kolkata")

router = APIRouter(prefix="/api/v7/nse-desk", tags=["nse-desk-extras"])

_settings = get_settings()
_feed_symbols = [
    s.strip().upper()
    for s in str(getattr(_settings, "live_feed_symbols", "") or "").split(",")
    if s.strip()
]
_provider = str(getattr(_settings, "market_data_provider", "") or "").lower()

if _provider == "angelone":
    live_feed: Any = AngelOneMarketFeed(
        symbols=_feed_symbols,
        poll_seconds=int(getattr(_settings, "live_feed_poll_seconds", 5) or 5),
        api_key=getattr(_settings, "angel_api_key", None),
        client_code=getattr(_settings, "angel_client_code", None),
        pin=getattr(_settings, "angel_pin", None),
        totp_secret=getattr(_settings, "angel_totp_secret", None),
        client_public_ip=getattr(_settings, "angel_client_public_ip", None),
    )
elif _provider == "yahoo":
    live_feed = YahooNseMarketFeed(
        symbols=_feed_symbols,
        poll_seconds=int(getattr(_settings, "live_feed_poll_seconds", 5) or 5),
    )
else:
    live_feed = None

heartbeat_guard = FeedHeartbeatGuard(max_stale_seconds=5.0)
latency_profiler = LatencyProfiler()
tca_auditor = PostTradeTcaAuditor()


def verify_admin(x_admin_token: str = Header(default="")) -> None:
    expected = os.getenv("PAPER_ADMIN_TOKEN", "")
    if not expected or not hmac.compare_digest(x_admin_token, expected):
        raise HTTPException(status_code=401, detail="Unauthorized")


class FeedTelemetryIn(BaseModel):
    symbol: str
    tick_ts_ist: str
    latency_ms: float = Field(ge=0.0)


class DailyBarIn(BaseModel):
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0


class RegimeCheckIn(BaseModel):
    symbol: str
    side: str = "BUY"
    min_adx: Decimal = Decimal("20.0")
    bars: list[DailyBarIn] = Field(default_factory=list)


class ReplayBarIn(BaseModel):
    ts: str
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int = 0


class ReplayStressIn(BaseModel):
    symbol: str = "NIFTY"
    side: str = "LONG"
    entry_price: Decimal
    stop_loss: Decimal
    target_1r2: Decimal
    bars: list[ReplayBarIn] = Field(default_factory=list)


@router.get("/market-data/status", dependencies=[Depends(verify_admin)])
def market_data_status() -> dict[str, Any]:
    status_fn = getattr(live_feed, "status", None) if live_feed is not None else None
    return {
        "mode": "PAPER_ONLY",
        "provider": _provider or "none",
        "symbols": _feed_symbols,
        "feed_status": status_fn() if callable(status_fn) else {"configured": live_feed is not None},
    }


@router.get("/market-data/quotes", dependencies=[Depends(verify_admin)])
def market_data_quotes() -> dict[str, Any]:
    quotes_fn = getattr(live_feed, "get_quotes", None) if live_feed is not None else None
    quotes = quotes_fn() if callable(quotes_fn) else {}
    return {"mode": "PAPER_ONLY", "quotes": quotes}


@router.post("/market-data/poll", dependencies=[Depends(verify_admin)])
def market_data_poll() -> dict[str, Any]:
    poll_fn = getattr(live_feed, "poll_once", None) if live_feed is not None else None
    if not callable(poll_fn):
        return {"mode": "PAPER_ONLY", "polled": False, "reason": "No live feed configured"}
    data = poll_fn()
    return {"mode": "PAPER_ONLY", "polled": True, "result": data}


@router.post("/telemetry/feed", dependencies=[Depends(verify_admin)])
def record_feed_telemetry(req: FeedTelemetryIn) -> dict[str, Any]:
    latency_profiler.record(req.latency_ms)
    dt = datetime.fromisoformat(req.tick_ts_ist)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=IST)
    stale_check = getattr(heartbeat_guard, "check", None)
    is_fresh = bool(stale_check(dt)) if callable(stale_check) else True
    return {
        "mode": "PAPER_ONLY",
        "symbol": req.symbol.upper(),
        "is_fresh": is_fresh,
        "latency_p50_p95": latency_profiler.summary() if hasattr(latency_profiler, "summary") else {},
    }


@router.get("/telemetry/tca", dependencies=[Depends(verify_admin)])
def tca_summary() -> dict[str, Any]:
    summary_fn = getattr(tca_auditor, "summary", None)
    return {
        "mode": "PAPER_ONLY",
        "tca": summary_fn() if callable(summary_fn) else {"records_count": len(getattr(tca_auditor, "records", []))},
    }


@router.post("/regime", dependencies=[Depends(verify_admin)])
def check_regime(req: RegimeCheckIn) -> dict[str, Any]:
    df = pd.DataFrame([b.model_dump() for b in req.bars])
    res = evaluate_daily_regime(df, side=req.side, min_adx=req.min_adx)
    return {
        "mode": "PAPER_ONLY",
        "symbol": req.symbol.upper(),
        "regime": res.regime,
        "adx14": str(res.adx14),
        "ema20": str(res.ema20),
        "ema50": str(res.ema50),
        "aligned": res.aligned,
        "reason": res.reason,
    }


@router.post("/replay", dependencies=[Depends(verify_admin)])
def run_replay(req: ReplayStressIn) -> dict[str, Any]:
    is_short = req.side.upper() == "SHORT"
    exit_price: Decimal | None = None
    exit_reason = "OPEN_AT_END"

    for bar in req.bars:
        if not is_short:
            if bar.low <= req.stop_loss:
                exit_price = req.stop_loss
                exit_reason = "STOP_LOSS_HIT"
                break
            if bar.high >= req.target_1r2:
                exit_price = req.target_1r2
                exit_reason = "TARGET_1R2_HIT"
                break
        else:
            if bar.high >= req.stop_loss:
                exit_price = req.stop_loss
                exit_reason = "STOP_LOSS_HIT"
                break
            if bar.low <= req.target_1r2:
                exit_price = req.target_1r2
                exit_reason = "TARGET_1R2_HIT"
                break

    if exit_price is None and req.bars:
        exit_price = req.bars[-1].close
        exit_reason = "SESSION_END_CLOSE"

    pnl = Decimal("0.00")
    if exit_price is not None:
        raw = (req.entry_price - exit_price) if is_short else (exit_price - req.entry_price)
        pnl = raw.quantize(Decimal("0.01"))

    return {
        "mode": "PAPER_ONLY",
        "symbol": req.symbol.upper(),
        "side": req.side.upper(),
        "entry_price": str(req.entry_price),
        "exit_price": str(exit_price) if exit_price is not None else None,
        "gross_pnl_per_unit": str(pnl),
        "exit_reason": exit_reason,
        "bars_evaluated": len(req.bars),
    }
