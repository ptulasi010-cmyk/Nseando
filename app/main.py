from __future__ import annotations

import hashlib
import hmac
import json
import os
from contextlib import asynccontextmanager
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from angel_one_adapter import AngelOneChainAdapter
from alpha_screener import evaluate_clean_block_absorption
from options_strategy_builder import (
    OptionLegSpec,
    analyze_multi_leg_strategy,
    build_strategy_preset,
    compute_chain_analytics,
    load_option_chain_csv,
)
from sensibull_features import iv_profile, oi_profile, payoff_table, probability_of_profit

from cost_and_tca import compute_nse_tca
from equity_exit_hook import close_equity_position
from lifecycle_and_indicators import TradeLifecycleManager
from daily_summary import ClosedPaperTrade, summarize_day_wise
from database import PaperTradeRecord, SystemAuditEvent, init_db
from risk_engine import evaluate_market_regime
from smart_paper_desk import (
    INDEX_LOT_SIZES,
    INDEX_STRIKE_STEPS,
    SmartPaperDesk,
    evaluate_option_bar,
)
from strategies_registry import (
    STRATEGY_REGISTRY,
    STRATEGY_VERSION,
    get_strategy_source_code,
    scan_all_19_strategies,
    resolve_authoritative_sector,
)
from dataclasses import asdict
from smartapi_scanner import (
    Nifty200ScanConfig,
    SmartApiNifty200Scanner,
    build_nifty200_scheduler,
)
from telegram_notifier import TelegramPaperNotifier
from version import APP_VERSION, SEMVER

IST = ZoneInfo("Asia/Kolkata")
INSECURE_DEFAULTS = {"", "changeme", "secret", "nifty200-paper-v5-secret"}
# Routes that do not need the admin token. The webhook is protected by its own secret.
PUBLIC_PATHS = frozenset({"/", "/health", "/manifest.json", "/sw.js", "/icon-192.png", "/icon-512.png", "/api/v5/webhooks/tradingview"})
MAX_CSV_UPLOAD_BYTES = 2_000_000


def resolve_admin_token(token: str | None = None) -> str:
    val = (token if token is not None else os.getenv("PAPER_ADMIN_TOKEN", "")).strip()
    if len(val) < 24 or val.lower() in INSECURE_DEFAULTS:
        raise RuntimeError(
            "FATAL: PAPER_ADMIN_TOKEN must be set to a random value of at least 24 characters before starting."
        )
    return val


def require_admin_token(request: Request, x_admin_token: str | None = Header(default=None)) -> None:
    """Applied to every route. Fails closed: missing or wrong token gets 401."""
    if request.url.path in PUBLIC_PATHS:
        return
    try:
        expected = resolve_admin_token()
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="ADMIN_TOKEN_NOT_CONFIGURED") from exc
    if not x_admin_token or not hmac.compare_digest(x_admin_token, expected):
        raise HTTPException(status_code=401, detail="UNAUTHORIZED")


def resolve_webhook_secret(secret: str | None = None) -> str:
    val = (secret if secret is not None else os.getenv("PAPER_WEBHOOK_SECRET", "")).strip()
    if len(val) < 12 or val.lower() in INSECURE_DEFAULTS:
        raise RuntimeError(
            "FATAL: PAPER_WEBHOOK_SECRET must be set to a strong non-default secret (>=12 chars) before starting."
        )
    return val


class _DefaultNoOpSmartClient:
    def getCandleData(self, payload: dict) -> dict:
        return {"status": True, "data": []}


desk = SmartPaperDesk()
notifier = TelegramPaperNotifier()

try:
    from auto_premarket_tg_poller import (
        Node709AutomationEngine,
        bind_engine as _bind_automation_engine,
        router as _automation_router,
        run_automation_loop as _run_automation_loop,
    )
    from screener_auto_paper_executor import (
        ScreenerAutoPaperExecutor,
        bind_executor as _bind_auto_paper_executor,
        router as _auto_paper_router,
    )

    _auto_paper_executor = ScreenerAutoPaperExecutor(desk=desk, notifier=notifier)
    _bind_auto_paper_executor(_auto_paper_executor)
    _automation_engine = Node709AutomationEngine(
        scanner=scanner,
        desk=desk,
        notifier=notifier,
        auto_executor=_auto_paper_executor,
    )
    _bind_automation_engine(_automation_engine)
except Exception:
    _automation_engine = None
    _auto_paper_executor = None
open_option_plans: dict[str, object] = {}
_session_factory = None


@asynccontextmanager
async def lifespan(_: FastAPI):
    resolve_webhook_secret()
    resolve_admin_token()
    _load_lifecycle_state()
    if os.getenv("ENABLE_SCANNER_SCHEDULER", "0") == "1" and not scanner_scheduler.running:
        scanner_scheduler.start()
    _auto_bg_task = None
    if _automation_engine is not None and os.getenv("ENABLE_AUTO_PREMARKET_TG", "1") == "1":
        _auto_bg_task = asyncio.create_task(_run_automation_loop(_automation_engine))
    try:
        yield
    finally:
        if _auto_bg_task is not None:
            _auto_bg_task.cancel()
            try:
                await _auto_bg_task
            except asyncio.CancelledError:
                pass
        _persist_lifecycle()
        if scanner_scheduler.running:
            scanner_scheduler.shutdown(wait=False)


app = FastAPI(
    title="Nifty 200 Paper Trader v7.0 Institutional",
    version=SEMVER,
    lifespan=lifespan,
    dependencies=[Depends(require_admin_token)],
)


def _cors_origins() -> list[str]:
    """Origins allowed to call the API from a WebView.

    A bundled Android build (no `server.url`) loads the dashboard from `capacitor://localhost`,
    so every `/api/...` call is cross-origin and the browser sends a preflight. Without this the
    app's requests are refused before they reach a route. Override with CORS_ALLOW_ORIGINS
    (comma separated) if you serve the UI from somewhere else.
    """
    raw = os.getenv("CORS_ALLOW_ORIGINS", "").strip()
    if raw:
        return [origin.strip() for origin in raw.split(",") if origin.strip()]
    return ["capacitor://localhost", "http://localhost", "https://localhost"]


app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins(),
    # Auth is an explicit header, not a cookie, so credentials stay off.
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=[
        "Content-Type",
        "X-Admin-Token",
        "X-Webhook-Secret",
        "X-Webhook-Signature",
        "X-Webhook-Timestamp",
    ],
    max_age=600,
)


def _get_session_factory():
    global _session_factory
    if _session_factory is None:
        db_url = (
            os.getenv("DATABASE_URL", "").strip()
            or os.getenv("PAPER_DB_URL", "").strip()
            or "sqlite:///./paper_desk.db"
        )
        _session_factory = init_db(db_url)
    return _session_factory


def _is_duplicate_in_db(dedupe_key: str) -> bool:
    Session = _get_session_factory()
    db = Session()
    try:
        existing = db.query(PaperTradeRecord).filter_by(signal_id=dedupe_key).first()
        return existing is not None
    finally:
        db.close()


def _persist_trade_record(
    *,
    dedupe_key: str,
    trade_date_str: str,
    bucket: str,
    strategy_id: str,
    symbol: str,
    sector: str,
    side: str,
    quantity: int,
    entry_price: Decimal,
    stop_price: Decimal,
    target_rr4: Decimal,
    regime_at_entry: str,
    data_source: str,
) -> None:
    Session = _get_session_factory()
    db = Session()
    try:
        db.add(
            PaperTradeRecord(
                signal_id=dedupe_key,
                trade_date=trade_date_str,
                bucket=bucket,
                strategy_id=strategy_id,
                strategy_version=STRATEGY_VERSION,
                config_hash=hashlib.sha256(f"{STRATEGY_VERSION}:{bucket}:{strategy_id}".encode()).hexdigest()[:16],
                data_source=data_source,
                regime_at_entry=regime_at_entry,
                symbol=symbol,
                sector=sector,
                side=side,
                quantity=quantity,
                entry_price=entry_price,
                stop_price=stop_price,
                target_rr4=target_rr4,
            )
        )
        db.commit()
    finally:
        db.close()


class EquityTradeReq(BaseModel):
    signal_id: str | None = None
    bucket: Literal["INTRADAY", "SWING"]
    strategy_id: str
    symbol: str
    sector: str | None = None
    side: Literal["BUY", "SELL"]
    entry_price: str
    stop_price: str
    atr_pct: str = "1.50"
    india_vix: str = "14.00"
    nifty_drawdown_pct: str = "0.20"
    data_source: str = "TRADINGVIEW_WEBHOOK"


class BlockDealReq(BaseModel):
    symbol: str
    block_price: str
    stake_cleared_cleanly: bool
    ltp: str
    orb_15m_high: str
    vwap: str
    rvol: str
    atr_pct: str = "1.50"
    india_vix: str = "14.00"
    nifty_drawdown_pct: str = "0.20"


class OptionEntryReq(BaseModel):
    underlying: Literal["NIFTY", "BANKNIFTY"]
    spot_price: str
    signal_side: Literal["BUY", "SELL"]
    expiry_date: str
    expiry_code: str
    is_expiry_day: bool = False
    bid_premium: str
    ask_premium: str
    iv_pct: str
    india_vix: str = "14.00"
    nifty_drawdown_pct: str = "0.20"


class OptionBarReq(BaseModel):
    option_symbol: str
    bar_ts_iso: str
    low_prem: str
    high_prem: str
    close_prem: str
    exit_slippage_bps: str = "25.0"


class DailySummaryReq(BaseModel):
    trades: list[dict[str, str]]
    send_telegram: bool = True


@app.get("/sw.js")
def pwa_service_worker() -> Response:
    sw_path = Path(__file__).resolve().parent / "frontend" / "sw.js"
    return Response(content=sw_path.read_text(encoding="utf-8"), media_type="application/javascript")


@app.get("/icon-192.png")
def pwa_icon_192() -> Response:
    icon_path = Path(__file__).resolve().parent / "frontend" / "icon-192.png"
    return Response(content=icon_path.read_bytes(), media_type="image/png")


@app.get("/icon-512.png")
def pwa_icon_512() -> Response:
    icon_path = Path(__file__).resolve().parent / "frontend" / "icon-512.png"
    return Response(content=icon_path.read_bytes(), media_type="image/png")


_ULTIMATE_RUNTIME = None


def _get_ultimate_runtime():
    global _ULTIMATE_RUNTIME
    if _ULTIMATE_RUNTIME is None:
        from ultimate_runtime import UltimatePaperRuntime
        _ULTIMATE_RUNTIME = UltimatePaperRuntime(
            db_path=Path(os.getenv("ULTIMATE_DB_PATH", "./data/node709_ultimate.db"))
        )
    return _ULTIMATE_RUNTIME



def _extract_client_ip(request: Any) -> str:
    client = getattr(request, "client", None)
    host = getattr(client, "host", None) if client is not None else None
    return str(host).strip() if host else "unknown"


def _enforce_webhook_and_rate_limit(
    *,
    client_key: str,
    raw_body: bytes,
    secret_env_var: str = "PAPER_WEBHOOK_SECRET",
    signature_header: str = "",
    timestamp_header: str = "",
    limiter_kind: str = "webhook",
) -> None:
    from security_hardening import verify_timestamped_webhook_signature

    rt = _get_ultimate_runtime()
    limiter = rt.scanner_limiter if limiter_kind == "scanner" else rt.webhook_limiter
    if not limiter.allow(client_key):
        raise HTTPException(status_code=429, detail="RATE_LIMIT_EXCEEDED")

    secret = os.environ.get(secret_env_var, "").strip() or resolve_webhook_secret()
    ok, code = verify_timestamped_webhook_signature(
        raw_body=raw_body,
        secret=secret,
        signature_hex=signature_header,
        timestamp_header=timestamp_header,
    )
    if not ok:
        raise HTTPException(status_code=401, detail=code)

class BarContextReq(BaseModel):
    """Indicator set for one bar. Every indicator is REQUIRED.

    The endpoint used to fill missing fields with bullish constants (ltp 1015, adx 28,
    rvol 2.10), so an empty body fired nine of the nineteen strategies on invented data.
    """

    model_config = {"extra": "forbid"}

    symbol: str = Field(min_length=1, max_length=32)
    sector: str = Field(min_length=1, max_length=40)
    ltp: Decimal = Field(gt=0)
    open_price: Decimal = Field(gt=0)
    high_price: Decimal = Field(gt=0)
    low_price: Decimal = Field(gt=0)
    prev_close: Decimal = Field(gt=0)
    ema_20: Decimal = Field(gt=0)
    ema_50: Decimal = Field(gt=0)
    sma_25: Decimal = Field(gt=0)
    vwap: Decimal = Field(gt=0)
    orb_15m_high: Decimal = Field(gt=0)
    orb_15m_low: Decimal = Field(gt=0)
    adx_14: Decimal = Field(ge=0)
    rsi_14: Decimal = Field(ge=0, le=100)
    atr_14: Decimal = Field(gt=0)
    rvol: Decimal = Field(ge=0)
    alpha_score: Decimal = Field(ge=0)
    breadth_adv_dec_ratio: Decimal = Field(ge=0)
    plus_di_14: Decimal = Field(default=Decimal("0"), ge=0)
    minus_di_14: Decimal = Field(default=Decimal("0"), ge=0)
    auto_open_paper: bool = False


@app.post("/api/v7/ultimate/evaluate")
def ultimate_evaluate(payload: BarContextReq) -> dict[str, Any]:
    from datetime import datetime
    from strategies_registry import MarketBarContext

    ist = ZoneInfo("Asia/Kolkata")
    ctx = MarketBarContext(
        symbol=payload.symbol.upper(),
        sector=payload.sector.upper(),
        timestamp=datetime.now(ist),
        ltp=payload.ltp,
        open_price=payload.open_price,
        high_price=payload.high_price,
        low_price=payload.low_price,
        prev_close=payload.prev_close,
        ema_20=payload.ema_20,
        ema_50=payload.ema_50,
        sma_25=payload.sma_25,
        vwap=payload.vwap,
        orb_15m_high=payload.orb_15m_high,
        orb_15m_low=payload.orb_15m_low,
        adx_14=payload.adx_14,
        rsi_14=payload.rsi_14,
        atr_14=payload.atr_14,
        rvol=payload.rvol,
        alpha_score=payload.alpha_score,
        breadth_adv_dec_ratio=payload.breadth_adv_dec_ratio,
        plus_di_14=payload.plus_di_14,
        minus_di_14=payload.minus_di_14,
    )
    rt = _get_ultimate_runtime()
    out = rt.evaluate_bar_across_all_strategies(ctx, auto_open_paper=payload.auto_open_paper)
    out["accounts"] = rt.registry.leaderboard()
    return out


@app.post("/api/v7/assistant/chat")
def assistant_chat(payload: dict[str, Any]) -> dict[str, Any]:
    from assistant_tool_router import format_sse_event, run_assistant_turn

    prompt = str(payload.get("prompt", "")).strip()
    if not prompt:
        raise HTTPException(status_code=400, detail="prompt is required")
    raw_tools = payload.get("tools")
    tools_list = raw_tools if isinstance(raw_tools, list) else None
    result = run_assistant_turn(prompt, requested_tools=tools_list)
    return {
        "mode": result.mode,
        "provider_mode": result.provider_mode,
        "reply": result.reply,
        "tool_calls_executed": result.tool_calls_executed,
        "sse_preview": format_sse_event("done", {"reply": result.reply}),
    }


@app.get("/api/v7/vision2050/status")
def vision_2050_status() -> dict[str, object]:
    from datetime import date
    from vision_2050_engine import (
        audit_sebi_nse_api_readiness,
        build_equal_weight_nifty200_snapshot,
    )
    snap = build_equal_weight_nifty200_snapshot(date.today(), sector_lookup=SECTOR_MAP)
    compliance = audit_sebi_nse_api_readiness(paper_only=True, orders_per_sec=2, algo_tag="99999")
    return {
        "mode": "PAPER_ONLY",
        "version": APP_VERSION,
        "horizon": "VISION_2050",
        "universe_count": len(snap.active_symbols),
        "review_cutoff": snap.review_cutoff,
        "cycle_label": snap.cycle_label,
        "total_weight_pct": str(snap.total_weight_pct()),
        "compliance": {
            "passed": compliance.passed,
            "algo_tag": compliance.algo_tag,
            "orders_per_sec_cap": compliance.orders_per_sec_cap,
            "notes": compliance.notes,
        },
    }


@app.get("/health")
def health_check() -> dict:
    return {
        "status": "ok",
        "mode": "PAPER_ONLY",
        "version": APP_VERSION,
        "timestamp_ist": datetime.now(IST).isoformat(),
    }


@app.get("/")
def serve_pwa() -> FileResponse:
    html_path = Path(__file__).resolve().parent / "frontend" / "index.html"
    return FileResponse(html_path)


@app.get("/manifest.json")
def serve_manifest() -> FileResponse:
    manifest_path = Path(__file__).resolve().parent / "frontend" / "manifest.json"
    return FileResponse(manifest_path)


@app.get("/api/v5/strategies")
def list_strategies() -> dict:
    return {
        "mode": "PAPER_ONLY",
        "strategy_version": STRATEGY_VERSION,
        "count": len(STRATEGY_REGISTRY),
        "strategies": [
            {"id": s.strategy_id, "name": s.name, "bucket": s.default_bucket, "module": s.module_path}
            for s in STRATEGY_REGISTRY.values()
        ],
    }


@app.post("/api/v5/paper-trades/equity")
def create_equity_paper_trade(req: EquityTradeReq, background_tasks: BackgroundTasks) -> dict:
    if req.strategy_id not in STRATEGY_REGISTRY:
        raise HTTPException(status_code=400, detail=f"Unknown strategy_id: {req.strategy_id}")

    now_ist = datetime.now(IST)
    dedupe_key = req.signal_id or hashlib.sha256(
        f"{now_ist.date()}:{req.strategy_id}:{req.symbol.upper()}:{req.side}".encode()
    ).hexdigest()
    if _is_duplicate_in_db(dedupe_key) or dedupe_key in lifecycle_manager.signal_to_trade_id:
        background_tasks.add_task(
            notifier.notify_guard_or_halt,
            event_type="DUPLICATE_SIGNAL_BLOCKED",
            detail=f"{req.symbol.upper()} ({req.strategy_id}) key={dedupe_key[:12]}",
        )
        raise HTTPException(status_code=409, detail="DUPLICATE_SIGNAL_BLOCKED")

    vix_dec = _parse_finite_decimal(req.india_vix, "india_vix", min_val=Decimal("0"))
    dd_dec = _parse_finite_decimal(req.nifty_drawdown_pct, "nifty_drawdown_pct", min_val=Decimal("0"))
    regime = evaluate_market_regime(india_vix=vix_dec, nifty_intraday_drawdown_pct=dd_dec)
    if regime.state == "DISLOCATION_HALT":
        background_tasks.add_task(
            notifier.notify_guard_or_halt,
            event_type="DISLOCATION_HALT",
            detail=regime.reason,
            vix=vix_dec,
            drawdown_pct=dd_dec,
        )
        raise HTTPException(status_code=423, detail=regime.reason)

    plan = desk.enter_equity_or_swing(
        bucket=req.bucket,
        strategy_id=req.strategy_id,
        symbol=req.symbol,
        side=req.side,
        entry_price=_parse_finite_decimal(req.entry_price, "entry_price"),
        stop_price=_parse_finite_decimal(req.stop_price, "stop_price"),
        timestamp=now_ist,
        atr_pct=_parse_finite_decimal(req.atr_pct, "atr_pct"),
        regime=regime,
        sector=req.sector,
    )
    if plan is None:
        background_tasks.add_task(
            notifier.notify_guard_or_halt,
            event_type="QUOTA_OR_RISK_GUARD_BLOCKED",
            detail=f"{req.symbol.upper()} bucket={req.bucket} strategy={req.strategy_id}",
        )
        raise HTTPException(status_code=429, detail="QUOTA_SECTOR_OR_RISK_GUARD_BLOCKED")

    _persist_trade_record(
        dedupe_key=dedupe_key,
        trade_date_str=now_ist.date().isoformat(),
        bucket=req.bucket,
        strategy_id=plan.strategy_id,
        symbol=plan.symbol,
        sector=plan.sector,
        side=plan.side,
        quantity=plan.quantity,
        entry_price=plan.entry_price,
        stop_price=plan.stop_price,
        target_rr4=plan.rr_targets[4],
        regime_at_entry=plan.regime_state,
        data_source=req.data_source,
    )
    trade_id = f"TRD-{dedupe_key[:10].upper()}"
    lifecycle_manager.open_trade(
        trade_id=trade_id,
        signal_id=dedupe_key,
        symbol=plan.symbol,
        sector=plan.sector,
        bucket=req.bucket,
        strategy_id=plan.strategy_id,
        side=plan.side,
        entry_price=plan.entry_price,
        stop_price=plan.stop_price,
        target_price=plan.rr_targets[4],
        quantity=plan.quantity,
        entry_timestamp=now_ist,
    )
    _persist_lifecycle()
    quota = desk.snapshot(now_ist.date())
    background_tasks.add_task(
        notifier.notify_equity_entry,
        bucket=req.bucket,
        strategy_id=plan.strategy_id,
        symbol=plan.symbol,
        sector=plan.sector,
        side=plan.side,
        regime=plan.regime_state,
        quantity=plan.quantity,
        notional_value=plan.notional_value,
        entry_price=plan.entry_price,
        stop_price=plan.stop_price,
        rr_targets={k: v.target_price if hasattr(v, "target_price") else v for k, v in plan.rr_targets.items()},
        quota=quota,
    )
    return {
        "mode": "PAPER_ONLY",
        "signal_id": dedupe_key,
        "trade_id": trade_id,
        "symbol": plan.symbol,
        "sector": plan.sector,
        "strategy_id": plan.strategy_id,
        "strategy_version": STRATEGY_VERSION,
        "data_source": req.data_source,
        "bucket": req.bucket,
        "regime": plan.regime_state,
        "quantity": plan.quantity,
        "notional_value": str(plan.notional_value),
        "rr_targets": {str(k): str(v) for k, v in plan.rr_targets.items()},
        "quota": quota,
    }


class EquityExitReq(BaseModel):
    trade_id: str
    symbol: str
    strategy_id: str
    segment: Literal["EQUITY_INTRADAY", "EQUITY_DELIVERY"] = "EQUITY_INTRADAY"
    side: Literal["BUY", "SELL"] = "BUY"
    quantity: int
    entry_price: str
    exit_price: str
    exit_reason: str = "STOP_LOSS"


@app.post("/api/v5/paper-trades/equity/exit")
def exit_equity_paper_trade(req: EquityExitReq, background_tasks: BackgroundTasks) -> dict:
    now_ist = datetime.now(IST)
    if req.trade_id in lifecycle_manager.trades:
        # Tracked trade: the lifecycle manager releases sector exposure, applies charges once,
        # and records the strategy outcome once, at final close.
        tr = lifecycle_manager.transition_trade(
            trade_id=req.trade_id,
            new_status="CLOSED",
            exit_price=_parse_finite_decimal(req.exit_price, "exit_price"),
            exit_timestamp=now_ist,
            exit_reason=req.exit_reason,
            close_quantity=req.quantity,
        )
        net = tr.realized_net_pnl_inr
        res = {
            "trade_id": req.trade_id,
            "symbol": req.symbol.upper(),
            "strategy_id": req.strategy_id,
            "gross_pnl_inr": str(tr.realized_gross_pnl_inr),
            "charges_and_slippage_inr": str(tr.realized_gross_pnl_inr - tr.realized_net_pnl_inr),
            "net_pnl_inr": str(net),
            "is_win": net > Decimal("0.00"),
            "exit_reason": req.exit_reason,
            "consecutive_losses": desk.stabilizer.consecutive_losses,
            "kill_switch_triggered": bool(desk.stabilizer.kill_switch_triggered),
            "callback": None,
        }
    else:
        res = close_equity_position(
            trade_id=req.trade_id,
            symbol=req.symbol.upper(),
            strategy_id=req.strategy_id,
            segment=req.segment,
            side=req.side,
            quantity=req.quantity,
            entry_price=_parse_finite_decimal(req.entry_price, "entry_price"),
            exit_price=_parse_finite_decimal(req.exit_price, "exit_price"),
            exit_reason=req.exit_reason,
            exit_timestamp=now_ist,
            stabilizer=desk.stabilizer,
        )
    _persist_lifecycle()
    if res["kill_switch_triggered"]:
        background_tasks.add_task(
            notifier.notify_guard_or_halt,
            event_type="PORTFOLIO_KILL_SWITCH_TRIGGERED",
            detail=(
                f"daily_pnl={desk.stabilizer.daily_realized_pnl_inr}, "
                f"loss_streak={desk.stabilizer.consecutive_losses}"
            ),
        )
    return {
        "mode": "PAPER_ONLY",
        **res,
        "daily_realized_pnl_inr": str(desk.stabilizer.daily_realized_pnl_inr),
    }


@app.post("/api/v5/paper-trades/block-deal-override")
def enter_block_deal_override(req: BlockDealReq, background_tasks: BackgroundTasks) -> dict:
    now_ist = datetime.now(IST)
    res = evaluate_clean_block_absorption(
        symbol=req.symbol,
        timestamp=now_ist,
        block_price=_parse_finite_decimal(req.block_price, "block_price"),
        stake_cleared_cleanly=req.stake_cleared_cleanly,
        ltp=_parse_finite_decimal(req.ltp, "ltp"),
        orb_15m_high=_parse_finite_decimal(req.orb_15m_high, "orb_15m_high"),
        vwap=_parse_finite_decimal(req.vwap, "vwap"),
        rvol=_parse_finite_decimal(req.rvol, "rvol"),
    )
    if not res.allow_trade:
        raise HTTPException(status_code=422, detail=res.reason)

    regime = evaluate_market_regime(
        india_vix=_parse_finite_decimal(req.india_vix, "india_vix"),
        nifty_intraday_drawdown_pct=_parse_finite_decimal(req.nifty_drawdown_pct, "nifty_drawdown_pct"),
    )
    plan = desk.enter_equity_or_swing(
        bucket="INTRADAY",
        strategy_id="CLEAN_BLOCK_ABSORPTION",
        symbol=res.symbol,
        side="BUY",
        entry_price=res.entry_price,
        stop_price=res.stop_price,
        timestamp=now_ist,
        atr_pct=_parse_finite_decimal(req.atr_pct, "atr_pct"),
        regime=regime,
    )
    if plan is None:
        raise HTTPException(status_code=429, detail="QUOTA_SECTOR_OR_RISK_GUARD_BLOCKED")

    background_tasks.add_task(
        notifier.notify_block_deal_override,
        symbol=res.symbol,
        block_price=_parse_finite_decimal(req.block_price, "block_price"),
        entry_price=res.entry_price,
        stop_price=res.stop_price,
        rvol=_parse_finite_decimal(req.rvol, "rvol"),
        reason=res.reason,
    )
    return {
        "mode": "PAPER_ONLY",
        "symbol": res.symbol,
        "reason": res.reason,
        "quantity": plan.quantity,
        "rr_targets": {str(k): str(v) for k, v in plan.rr_targets.items()},
        "quota": desk.snapshot(now_ist.date()),
    }


@app.post("/api/v5/paper-trades/options/enter")
def enter_option_paper_trade(req: OptionEntryReq, background_tasks: BackgroundTasks) -> dict:
    now_ist = datetime.now(IST)
    regime = evaluate_market_regime(
        india_vix=_parse_finite_decimal(req.india_vix, "india_vix"),
        nifty_intraday_drawdown_pct=_parse_finite_decimal(req.nifty_drawdown_pct, "nifty_drawdown_pct"),
    )
    plan = desk.enter_option_buy(
        underlying=req.underlying,
        spot_price=_parse_finite_decimal(req.spot_price, "spot_price"),
        signal_side=req.signal_side,
        expiry_date=req.expiry_date,
        expiry_code=req.expiry_code,
        is_expiry_day=req.is_expiry_day,
        bid_premium=_parse_finite_decimal(req.bid_premium, "bid_premium"),
        ask_premium=_parse_finite_decimal(req.ask_premium, "ask_premium"),
        iv_pct=_parse_finite_decimal(req.iv_pct, "iv_pct"),
        timestamp=now_ist,
        regime=regime,
    )
    if plan is None:
        raise HTTPException(status_code=429, detail="OPTION_FILTER_CUTOFF_OR_QUOTA_BLOCKED")

    open_option_plans[plan.option_symbol] = plan
    quota = desk.snapshot(now_ist.date())
    background_tasks.add_task(
        notifier.notify_option_entry,
        option_symbol=plan.option_symbol,
        lots=plan.lots,
        quantity=plan.quantity,
        entry_premium=plan.entry_premium,
        stop_premium=plan.stop_premium,
        target_premium=plan.target_premium,
        spread_pct=plan.spread_pct,
        iv_pct=plan.iv_pct,
        quota=quota,
    )
    return {
        "mode": "PAPER_ONLY",
        "option_symbol": plan.option_symbol,
        "lots": plan.lots,
        "quantity": plan.quantity,
        "entry_premium": str(plan.entry_premium),
        "stop_premium": str(plan.stop_premium),
        "target_premium": str(plan.target_premium),
        "quota": quota,
    }


@app.post("/api/v5/paper-trades/options/monitor-bar")
def monitor_option_bar(req: OptionBarReq, background_tasks: BackgroundTasks) -> dict:
    sym = req.option_symbol.upper()
    plan = open_option_plans.get(sym)
    if plan is None:
        raise HTTPException(status_code=404, detail="Open option plan not found")

    ev = evaluate_option_bar(
        plan,  # type: ignore[arg-type]
        bar_ts=datetime.fromisoformat(req.bar_ts_iso),
        low_prem=_parse_finite_decimal(req.low_prem, "low_prem"),
        high_prem=_parse_finite_decimal(req.high_prem, "high_prem"),
        close_prem=_parse_finite_decimal(req.close_prem, "close_prem"),
        exit_slippage_bps=_parse_finite_decimal(req.exit_slippage_bps, "exit_slippage_bps"),
    )
    if ev.status == "OPEN" or ev.effective_exit_price is None:
        return {"mode": "PAPER_ONLY", "option_symbol": sym, "status": "OPEN"}

    tca = compute_nse_tca(
        segment="NFO_OPTIONS",
        side="BUY",
        entry_price=plan.entry_premium,  # type: ignore[attr-defined]
        exit_price=ev.effective_exit_price,
        quantity=plan.quantity,  # type: ignore[attr-defined]
        slippage_bps=Decimal("0.0"),
    )
    open_option_plans.pop(sym, None)
    desk.record_closed_outcome(strategy_id=getattr(plan, 'strategy_id', 'INDEX_ORB_CE_OPTION'), net_pnl_inr=tca.net_pnl_inr)
    background_tasks.add_task(
        notifier.notify_trade_exit,
        symbol_or_contract=sym,
        exit_reason=ev.status,
        entry_price=plan.entry_premium,  # type: ignore[attr-defined]
        effective_exit_price=ev.effective_exit_price,
        gross_pnl_inr=tca.gross_pnl_inr,
        charges_and_slippage_inr=tca.total_charges_and_slippage_inr,
        net_pnl_inr=tca.net_pnl_inr,
    )
    return {
        "mode": "PAPER_ONLY",
        "option_symbol": sym,
        "status": ev.status,
        "effective_exit_price": str(ev.effective_exit_price),
        "gross_pnl_inr": str(tca.gross_pnl_inr),
        "stt_inr": str(tca.stt_inr),
        "net_pnl_inr": str(tca.net_pnl_inr),
    }


@app.post("/api/v5/webhooks/tradingview")
async def tradingview_webhook(
    req: EquityTradeReq,
    background_tasks: BackgroundTasks,
    request: Request,
    x_webhook_secret: str | None = Header(default=None),
    x_webhook_signature: str | None = Header(default=None),
    x_webhook_timestamp: str | None = Header(default=None),
) -> dict:
    expected_secret = resolve_webhook_secret()
    if not x_webhook_secret or not hmac.compare_digest(x_webhook_secret, expected_secret):
        raise HTTPException(status_code=401, detail="INVALID_WEBHOOK_SECRET")
    raw_body = await request.body() if hasattr(request, "body") else b""
    _enforce_webhook_and_rate_limit(
        client_key=_extract_client_ip(request),
        raw_body=raw_body,
        signature_header=x_webhook_signature or "",
        timestamp_header=x_webhook_timestamp or "",
        limiter_kind="webhook",
    )
    return create_equity_paper_trade(req, background_tasks)


@app.get("/api/v5/options/chain/{underlying}")
def get_synthetic_option_chain(underlying: str, spot: str = "24500.00") -> dict:
    sym = underlying.upper()
    if sym not in INDEX_LOT_SIZES:
        raise HTTPException(status_code=404, detail="Unsupported index underlying")
    step = INDEX_STRIKE_STEPS[sym]
    spot_dec = _parse_finite_decimal(spot, "spot")
    atm = (spot_dec / step).quantize(Decimal("1"), rounding=ROUND_HALF_UP) * step

    # Check if an Angel One normalized CSV snapshot was exported into data_feeds/
    angel_csv = Path(__file__).resolve().parent / "data_feeds" / f"angel_one_{sym.lower()}_option_chain.csv"
    if angel_csv.exists():
        rows = load_option_chain_csv(angel_csv)
        analytics = compute_chain_analytics(rows)
        return {
            "mode": "PAPER_ONLY",
            "data_source": "ANGEL_ONE_CHAIN_CSV",
            "underlying": sym,
            "lot_size": INDEX_LOT_SIZES[sym],
            "atm_strike": str(atm),
            "analytics": analytics,
            "chain": [
                {
                    "strike": str(r.strike),
                    "ce_oi": r.ce_oi,
                    "ce_change_oi": r.ce_change_oi,
                    "ce_iv_pct": str(r.ce_iv_pct),
                    "ce_bid": str(r.ce_bid),
                    "ce_ask": str(r.ce_ask),
                    "pe_bid": str(r.pe_bid),
                    "pe_ask": str(r.pe_ask),
                    "pe_iv_pct": str(r.pe_iv_pct),
                    "pe_change_oi": r.pe_change_oi,
                    "pe_oi": r.pe_oi,
                }
                for r in rows
            ],
        }

    chain_path = Path(__file__).resolve().parent / "data_feeds" / "sample_nifty_option_chain.csv"
    if sym == "NIFTY" and chain_path.exists():
        rows = load_option_chain_csv(chain_path)
        analytics = compute_chain_analytics(rows)
        return {
            "mode": "PAPER_ONLY",
            "data_source": "OPTION_CHAIN_CSV",
            "underlying": sym,
            "lot_size": INDEX_LOT_SIZES[sym],
            "atm_strike": str(atm),
            "analytics": analytics,
            "chain": [
                {
                    "strike": str(r.strike),
                    "ce_oi": r.ce_oi,
                    "ce_change_oi": r.ce_change_oi,
                    "ce_iv_pct": str(r.ce_iv_pct),
                    "ce_bid": str(r.ce_bid),
                    "ce_ask": str(r.ce_ask),
                    "pe_bid": str(r.pe_bid),
                    "pe_ask": str(r.pe_ask),
                    "pe_iv_pct": str(r.pe_iv_pct),
                    "pe_change_oi": r.pe_change_oi,
                    "pe_oi": r.pe_oi,
                }
                for r in rows
            ],
        }
    strikes = [atm + (step * Decimal(i)) for i in range(-3, 4)]
    return {
        "mode": "PAPER_ONLY",
        "data_source": "SYNTHETIC_CHAIN",
        "underlying": sym,
        "lot_size": INDEX_LOT_SIZES[sym],
        "atm_strike": str(atm),
        "analytics": {"total_ce_oi": 0, "total_pe_oi": 0, "pcr_oi": "1.00", "max_pain_strike": str(atm)},
        "chain": [
            {
                "strike": str(k),
                "ce_oi": 150000,
                "ce_change_oi": 10000,
                "ce_iv_pct": "14.80",
                "ce_bid": "119.50",
                "ce_ask": "120.00",
                "pe_bid": "114.50",
                "pe_ask": "115.00",
                "pe_iv_pct": "14.80",
                "pe_change_oi": 10000,
                "pe_oi": 150000,
            }
            for k in strikes
        ],
    }


class MultiLegItemReq(BaseModel):
    option_type: Literal["CE", "PE"]
    action: Literal["BUY", "SELL"]
    strike: str
    lots: int = 1
    premium: str
    iv_pct: str = "14.80"


class StrategyBuilderReq(BaseModel):
    strategy_name: str = "CUSTOM_MULTI_LEG"
    underlying: Literal["NIFTY", "BANKNIFTY"] = "NIFTY"
    spot_price: str = "24500.00"
    days_to_expiry: str = "2.0"
    preset: Literal[
        "BULL_CALL_SPREAD",
        "BEAR_PUT_SPREAD",
        "LONG_STRADDLE",
        "SHORT_STRADDLE",
        "IRON_CONDOR",
        "CALL_RATIO_SPREAD",
        "JADE_LIZARD",
    ] | None = None
    lots: int = 1
    legs: list[MultiLegItemReq] = []



class OptionChainCsvUploadReq(BaseModel):
    csv_content: str
    source_tag: str = "UPLOADED_CHAIN_CSV"


@app.post("/api/v5/options/chain/{underlying}/upload-csv")
def upload_option_chain_csv_endpoint(underlying: str, req: OptionChainCsvUploadReq) -> dict:
    sym = underlying.upper()
    if sym not in INDEX_LOT_SIZES:
        raise HTTPException(status_code=404, detail="Unsupported index underlying")

    data_feeds_dir = Path(__file__).resolve().parent / "data_feeds"
    data_feeds_dir.mkdir(parents=True, exist_ok=True)
    target_csv = data_feeds_dir / f"angel_one_{sym.lower()}_option_chain.csv"
    content = req.csv_content.strip() + "\n"
    if len(content.encode("utf-8")) > MAX_CSV_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="CSV_TOO_LARGE")
    # Validate a temporary file first, so a bad upload never replaces the existing chain.
    staged = target_csv.with_suffix(".upload.tmp")
    staged.write_text(content, encoding="utf-8")
    try:
        rows = load_option_chain_csv(staged)
    except Exception as exc:
        staged.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail="CSV_PARSE_FAILED") from exc
    os.replace(staged, target_csv)
    analytics = compute_chain_analytics(rows)
    return {
        "mode": "PAPER_ONLY",
        "status": "CHAIN_CSV_LOADED",
        "source_tag": req.source_tag,
        "underlying": sym,
        "rows_loaded": len(rows),
        "saved_path": str(target_csv),
        "analytics": analytics,
    }


@app.post("/api/v5/options/strategy-builder/analyze")
def analyze_options_strategy_endpoint(req: StrategyBuilderReq) -> dict:
    spot_dec = _parse_finite_decimal(req.spot_price, "spot_price")
    dte_dec = _parse_finite_decimal(req.days_to_expiry, "days_to_expiry")
    data_dir = Path(__file__).resolve().parent / "data_feeds"
    real_chain = data_dir / f"angel_one_{req.underlying.lower()}_option_chain.csv"
    sample_chain = data_dir / "sample_nifty_option_chain.csv"
    if real_chain.exists():
        chain_rows, chain_source = load_option_chain_csv(real_chain), "CHAIN"
    elif req.underlying == "NIFTY" and sample_chain.exists():
        # Sample rows are not market data. Every premium taken from them is labelled SAMPLE_CHAIN.
        chain_rows, chain_source = load_option_chain_csv(sample_chain), "SAMPLE_CHAIN"
    else:
        chain_rows, chain_source = [], "CHAIN"

    if req.preset is not None:
        legs = build_strategy_preset(
            preset=req.preset,
            underlying=req.underlying,
            spot_price=spot_dec,
            lots=req.lots,
            chain_rows=chain_rows,
            chain_source=chain_source,
            days_to_expiry=dte_dec,
        )
        name = req.preset
    else:
        if not req.legs:
            raise HTTPException(status_code=400, detail="Provide either preset or at least one option leg")
        legs = [
            OptionLegSpec(
                option_type=l.option_type,
                action=l.action,
                strike=_parse_finite_decimal(l.strike, "strike"),
                lots=l.lots,
                premium=_parse_finite_decimal(l.premium, "premium"),
                iv_pct=_parse_finite_decimal(l.iv_pct, "iv_pct"),
                premium_source="USER_INPUT",
            )
            for l in req.legs
        ]
        name = req.strategy_name

    summary = analyze_multi_leg_strategy(
        strategy_name=name,
        underlying=req.underlying,
        spot_price=spot_dec,
        days_to_expiry=dte_dec,
        legs=legs,
    )
    return {
        "mode": "PAPER_ONLY",
        "strategy_name": summary.strategy_name,
        "underlying": summary.underlying,
        "lot_size": summary.lot_size,
        "net_premium_per_unit": str(summary.net_premium_per_unit),
        "net_cashflow_inr": str(summary.net_cashflow_inr),
        "estimated_charges_inr": str(summary.estimated_charges_inr),
        "max_profit_inr": summary.max_profit_inr,
        "max_loss_inr": summary.max_loss_inr,
        "breakevens": [str(b) for b in summary.breakevens],
        "greeks": {
            "delta": str(summary.net_greeks.delta),
            "gamma": str(summary.net_greeks.gamma),
            "theta_per_day": str(summary.net_greeks.theta_per_day),
            "vega_per_1pct_iv": str(summary.net_greeks.vega_per_1pct_iv),
        },
        "legs": [
            {
                "option_type": l.option_type,
                "action": l.action,
                "strike": str(l.strike),
                "lots": l.lots,
                "premium": str(l.premium),
                "iv_pct": str(l.iv_pct),
            }
            for l in legs
        ],
        "payoff_curve": summary.payoff_curve,
        "pricing_basis": summary.pricing_basis,
        "probability_of_profit": probability_of_profit(
            legs=legs,
            spot=spot_dec,
            days_to_expiry=dte_dec,
            lot_size=summary.lot_size,
            total_charges=summary.estimated_charges_inr,
        ),
        "payoff_table": payoff_table(
            legs=legs,
            spot=spot_dec,
            lot_size=summary.lot_size,
            total_charges=summary.estimated_charges_inr,
        ),
    }


def _load_real_chain(underlying: str) -> list:
    sym = underlying.upper()
    if sym not in INDEX_LOT_SIZES:
        raise HTTPException(status_code=404, detail="Unsupported index underlying")
    real = Path(__file__).resolve().parent / "data_feeds" / f"angel_one_{sym.lower()}_option_chain.csv"
    if not real.exists():
        # No real snapshot: return nothing rather than a synthetic chain.
        raise HTTPException(status_code=404, detail="NO_REAL_CHAIN_SNAPSHOT")
    return load_option_chain_csv(real)


@app.get("/api/v5/options/chain/{underlying}/oi-profile")
def get_oi_profile(underlying: str) -> dict:
    rows = _load_real_chain(underlying)
    return {"mode": "PAPER_ONLY", "underlying": underlying.upper(), "data_source": "ANGEL_ONE_CHAIN_CSV",
            **oi_profile(rows)}


@app.get("/api/v5/options/chain/{underlying}/iv-profile")
def get_iv_profile(underlying: str, spot: str) -> dict:
    rows = _load_real_chain(underlying)
    return {"mode": "PAPER_ONLY", "underlying": underlying.upper(), "data_source": "ANGEL_ONE_CHAIN_CSV",
            **iv_profile(rows, spot=_parse_finite_decimal(spot, "spot"), underlying=underlying.upper())}




@app.post("/api/v5/options/strategy-builder/paper-execute")
def paper_execute_options_strategy_endpoint(req: StrategyBuilderReq, background_tasks: BackgroundTasks) -> dict:
    now_ist = datetime.now(IST)
    if not desk._can_take_bucket(now_ist.date(), "OPTIONS"):
        raise HTTPException(status_code=429, detail="OPTIONS_QUOTA_OR_KILL_SWITCH_BLOCKED")

    analysis = analyze_options_strategy_endpoint(req)
    if any(str(leg.get("action", "")).upper() != "BUY" for leg in analysis.get("legs", [])):
        raise HTTPException(
            status_code=400,
            detail="COMPULSORY_OPTION_BUYING_ONLY: Only BUY option legs are permitted in the 8-trade options quota",
        )
    desk._bump(now_ist.date(), "OPTIONS")
    quota = desk.snapshot(now_ist.date())

    legs_summary = ", ".join(
        f"{l['action']} {l['lots']}x {l['strike']}{l['option_type']}@₹{l['premium']}"
        for l in analysis["legs"]
    )
    msg = (
        f"*[PAPER_ONLY] MULTI-LEG BASKET ({analysis['strategy_name']})*\n"
        f"*Underlying:* `{analysis['underlying']}` (Lot `{analysis['lot_size']}`) | *Spot:* `₹{req.spot_price}`\n"
        f"*Legs:* `{legs_summary}`\n"
        f"*Cashflow:* `₹{analysis['net_cashflow_inr']}` | *Est. Charges:* `₹{analysis['estimated_charges_inr']}`\n"
        f"*Max Profit:* `₹{analysis['max_profit_inr']}` | *Max Loss:* `₹{analysis['max_loss_inr']}`\n"
        f"*Breakevens:* `{', '.join(analysis['breakevens']) or 'None'}`\n"
        f"*Daily Quota:* `{quota['total_used']}/{quota['total_cap']}` (O:{quota['options_used']}/{quota['options_cap']})"
    )
    background_tasks.add_task(notifier.send_markdown, msg)

    return {
        "mode": "PAPER_ONLY",
        "status": "EXECUTED_PAPER_BASKET",
        "analysis": analysis,
        "quota": quota,
    }


@app.get("/api/v5/paper-trades/quotas")
def get_quotas(trade_date: date | None = None) -> dict:
    d = trade_date or datetime.now(IST).date()
    return {"mode": "PAPER_ONLY", "trade_date": d.isoformat(), "quota": desk.snapshot(d)}


@app.post("/api/v5/reports/daily-summary")
def post_daily_summary(req: DailySummaryReq, background_tasks: BackgroundTasks) -> dict:
    parsed = [
        ClosedPaperTrade(
            trade_date=t["trade_date"],
            bucket=t["bucket"],
            strategy_id=t["strategy_id"],
            gross_pnl_inr=_parse_finite_decimal(t["gross_pnl_inr"], "gross_pnl_inr"),
            drag_inr=_parse_finite_decimal(t["drag_inr"], "drag_inr"),
            net_pnl_inr=_parse_finite_decimal(t["net_pnl_inr"], "net_pnl_inr"),
        )
        for t in req.trades
    ]
    rows = summarize_day_wise(parsed)
    if req.send_telegram:
        for r in rows:
            background_tasks.add_task(
                notifier.notify_daily_summary,
                trade_date=r["trade_date"],
                buckets=r["buckets"],
                gross_pnl_inr=r["gross_pnl_inr"],
                drag_inr=r["drag_inr"],
                net_pnl_inr=r["net_pnl_inr"],
                cum_net_pnl_inr=r["cum_net_pnl_inr"],
            )
    return {"mode": "PAPER_ONLY", "days": rows}


class TradeOutcomeReq(BaseModel):
    strategy_id: str
    net_pnl_inr: str


@app.post("/api/v5/paper-trades/outcomes")
def record_trade_outcome_endpoint(req: TradeOutcomeReq, background_tasks: BackgroundTasks) -> dict:
    net_dec = _parse_finite_decimal(req.net_pnl_inr, "net_pnl_inr")
    desk.record_closed_outcome(strategy_id=req.strategy_id, net_pnl_inr=net_dec)
    if desk.stabilizer.kill_switch_triggered:
        background_tasks.add_task(
            notifier.notify_guard_or_halt,
            event_type="PORTFOLIO_KILL_SWITCH_TRIGGERED",
            detail=f"daily_pnl={desk.stabilizer.daily_realized_pnl_inr}, loss_streak={desk.stabilizer.consecutive_losses}",
        )
    return {
        "mode": "PAPER_ONLY",
        "strategy_id": req.strategy_id,
        "daily_realized_pnl_inr": str(desk.stabilizer.daily_realized_pnl_inr),
        "consecutive_losses": desk.stabilizer.consecutive_losses,
        "kill_switch_triggered": desk.stabilizer.kill_switch_triggered,
    }


scanner = SmartApiNifty200Scanner(
    smart_client=_DefaultNoOpSmartClient(),
    config=Nifty200ScanConfig(symbols=(), token_map={}, paper_mode=True),
    desk=desk,
    notifier=notifier,
    is_duplicate_fn=_is_duplicate_in_db,
    persist_trade_fn=_persist_trade_record,
)
scanner_scheduler = build_nifty200_scheduler(scanner)
lifecycle_manager = TradeLifecycleManager(desk=desk)
LIFECYCLE_STATE_PATH = Path(os.getenv("LIFECYCLE_STATE_PATH", "./data/lifecycle_state.json"))


def _load_lifecycle_state() -> None:
    """Restore open trades and risk state after a restart. Missing file means a clean start."""
    if LIFECYCLE_STATE_PATH.exists():
        lifecycle_manager.load_state(LIFECYCLE_STATE_PATH)


def _persist_lifecycle() -> None:
    """Atomically save trades and risk state after any change to them."""
    lifecycle_manager.save_state(LIFECYCLE_STATE_PATH)


def _record_risk_audit(event_type: str, detail: dict[str, Any], actor: str = "OPERATOR") -> None:
    """Append an operator action to system_audit_events.

    A manual reset of a risk control is the most important thing in this system to be able
    to explain afterwards, so it is written to the audit table, not just to a log line.
    """
    try:
        session_factory = init_db(os.getenv("DATABASE_URL", "sqlite:///./paper_desk.db"))
        with session_factory() as session:
            session.add(
                SystemAuditEvent(
                    event_type=event_type,
                    actor=actor,
                    detail_json=json.dumps(detail, default=str),
                )
            )
            session.commit()
    except Exception as exc:  # never let an audit failure block the operator
        print(f"[RISK AUDIT FAILED] {event_type}: {exc}")


class RiskResetReq(BaseModel):
    reason: str = Field(min_length=8, max_length=200)


@app.post("/api/v5/risk/reset-kill-switch")
def reset_kill_switch(req: RiskResetReq) -> dict[str, Any]:
    """Clear a latched risk halt deliberately, with a reason that is recorded.

    The losing-streak halt clears itself at the next session. The peak-drawdown halt and a
    manual halt do not: this is the only way to clear them, and it is audited.
    """
    before = {
        "kill_switch_triggered": bool(desk.stabilizer.kill_switch_triggered),
        "reason": desk.stabilizer.kill_switch_reason(),
        "drawdown_pct": str(desk.stabilizer.drawdown_pct),
        "consecutive_losses": desk.stabilizer.consecutive_losses,
    }
    desk.stabilizer.reset_kill_switch(req.reason)
    _persist_lifecycle()
    after = {
        "kill_switch_triggered": bool(desk.stabilizer.kill_switch_triggered),
        "reason": desk.stabilizer.kill_switch_reason(),
    }
    _record_risk_audit("RISK_KILL_SWITCH_RESET", {"before": before, "after": after, "reason": req.reason})
    notifier.notify_guard_or_halt(event_type="KILL_SWITCH_RESET", detail=req.reason)
    return {"status": "RESET", "before": before, "after": after}


@app.post("/api/v5/risk/strategies/{strategy_id}/unpause")
def unpause_strategy(strategy_id: str, req: RiskResetReq) -> dict[str, Any]:
    """Return a paused strategy to live trading, with a reason that is recorded."""
    sid = strategy_id.strip().upper()
    was_paused = desk.stabilizer.is_strategy_paused(sid)
    desk.stabilizer.clear_strategy_pause(sid)
    _persist_lifecycle()
    _record_risk_audit(
        "STRATEGY_UNPAUSED",
        {"strategy_id": sid, "was_paused": was_paused, "reason": req.reason},
    )
    return {
        "status": "UNPAUSED",
        "strategy_id": sid,
        "was_paused": was_paused,
        "paused_strategies": sorted(desk.stabilizer.paused_strategies),
    }


def _parse_finite_decimal(raw: str, field_name: str, *, min_val: Decimal | None = None) -> Decimal:
    try:
        val = Decimal(str(raw).strip())
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise HTTPException(status_code=400, detail=f"INVALID_{field_name.upper()}: {raw!r}") from exc
    if not val.is_finite():
        raise HTTPException(status_code=400, detail=f"NON_FINITE_{field_name.upper()}: {raw!r}")
    if min_val is not None and val < min_val:
        raise HTTPException(status_code=400, detail=f"OUT_OF_RANGE_{field_name.upper()}: {raw!r} < {min_val}")
    return val


class ScannerRunReq(BaseModel):
    symbols: list[str] | None = None
    india_vix: str = "14.00"
    nifty_drawdown_pct: str = "0.20"


@app.post("/api/v5/scanner/run-now")
async def run_smartapi_band_scan(
    req: ScannerRunReq | None = None,
    request: Request = None,
    x_webhook_secret: str | None = Header(default=None),
    x_webhook_signature: str | None = Header(default=None),
    x_webhook_timestamp: str | None = Header(default=None),
) -> dict:
    expected_secret = resolve_webhook_secret()
    if not x_webhook_secret or not hmac.compare_digest(x_webhook_secret, expected_secret):
        raise HTTPException(status_code=401, detail="INVALID_WEBHOOK_SECRET")
    raw_body = await request.body() if (request is not None and hasattr(request, "body")) else b""
    _enforce_webhook_and_rate_limit(
        client_key=_extract_client_ip(request),
        raw_body=raw_body,
        signature_header=x_webhook_signature or "",
        timestamp_header=x_webhook_timestamp or "",
        limiter_kind="scanner",
    )
    body = req or ScannerRunReq()
    vix_dec = _parse_finite_decimal(body.india_vix, "india_vix", min_val=Decimal("0"))
    dd_dec = _parse_finite_decimal(body.nifty_drawdown_pct, "nifty_drawdown_pct", min_val=Decimal("0"))
    return scanner.scan_universe(
        symbols=body.symbols,
        india_vix=vix_dec,
        nifty_drawdown_pct=dd_dec,
    )


@app.get("/api/v5/scanner/movers-3-to-6")
def get_scanner_band_movers() -> dict:
    return {
        "mode": "PAPER_ONLY",
        "bullish": [asdict(m) for m in scanner.latest_movers["bullish"]],
        "bearish": [asdict(m) for m in scanner.latest_movers["bearish"]],
        "latest_signals": scanner.latest_signals,
        "executed_plans": scanner.executed_plans,
    }


@app.get("/api/v5/strategies/extended")
def list_extended_strategies() -> dict[str, list[str]]:
    from extra_strategies import EXTRA_STRATEGIES
    return {
        "core_19": sorted(STRATEGY_REGISTRY.keys()),
        "extended": sorted(EXTRA_STRATEGIES.keys()),
    }


class LifecycleExitReq(BaseModel):
    trade_id: str
    status: Literal["PARTIAL_EXIT", "STOP_LOSS", "TARGET_HIT", "TIME_STOP", "CLOSED"] = "CLOSED"
    exit_price: str
    exit_reason: str = "MANUAL_CLOSE"
    close_quantity: int | None = None


@app.post("/api/v5/lifecycle/transition")
def transition_lifecycle_trade(req: LifecycleExitReq) -> dict:
    now_ist = datetime.now(IST)
    try:
        tr = lifecycle_manager.transition_trade(
            trade_id=req.trade_id,
            new_status=req.status,
            exit_price=_parse_finite_decimal(req.exit_price, "exit_price"),
            exit_timestamp=now_ist,
            exit_reason=req.exit_reason,
            close_quantity=req.close_quantity,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _persist_lifecycle()
    return {"mode": "PAPER_ONLY", "trade": tr.to_dict()}


@app.get("/api/v5/lifecycle/state")
def get_lifecycle_state() -> dict:
    return {
        "mode": "PAPER_ONLY",
        "trades": [t.to_dict() for t in lifecycle_manager.trades.values()],
        "sector_notional": {k: str(v) for k, v in getattr(desk.stabilizer, "_sector_notional", {}).items()},
        "kill_switch_triggered": bool(
            desk.stabilizer.kill_switch_triggered()
            if callable(desk.stabilizer.kill_switch_triggered)
            else desk.stabilizer.kill_switch_triggered
        ),
    }


@app.get("/api/v7/screener/bullish-3-to-6")
def get_bullish_3_to_6_screener(notify: bool = False) -> dict:
    hits = scanner.run_bullish_3_to_6_screener(notify=notify)
    return {
        "mode": "PAPER_ONLY",
        "screener": "BULLISH_3_TO_6",
        "count": len(hits),
        "stocks": [asdict(m) for m in hits],
    }


@app.get("/api/v7/screener/bearish-3-to-6")
def get_bearish_3_to_6_screener(notify: bool = False) -> dict:
    hits = scanner.run_bearish_3_to_6_screener(notify=notify)
    return {
        "mode": "PAPER_ONLY",
        "screener": "BEARISH_3_TO_6",
        "count": len(hits),
        "stocks": [asdict(m) for m in hits],
    }


@app.get("/api/v7/screener/alpha")
def get_alpha_momentum_screener(benchmark_pct: str = "0.0", limit: int = 20) -> dict:
    """Alpha I momentum: excess return over the benchmark, on volume and trend.

    New in v7.1.7 — the desk had no relative-strength screener.
    """
    from screener.adapters import alpha_snapshots
    from screener.alpha_screener import AlphaMomentumScreener

    bench = _parse_finite_decimal(benchmark_pct, "benchmark_pct")
    snaps = alpha_snapshots(scanner.candles_by_symbol, benchmark_pct_change=bench)
    candidates = AlphaMomentumScreener().scan(snaps)[: max(1, min(200, limit))]
    return {
        "mode": "PAPER_ONLY",
        "screener": "ALPHA_MOMENTUM",
        "benchmark_pct": str(bench),
        "scanned": len(snaps),
        "count": len(candidates),
        "candidates": [asdict(c) for c in candidates],
    }


@app.get("/api/v7/screener/pipeline")
def get_screener_pipeline(benchmark_pct: str = "0.0", headlines: bool = True) -> dict:
    """Band, alpha and news screening in one pass, over the scanner's current candles."""
    from screener.adapters import band_snapshots, alpha_snapshots, news_items
    from screener.runner import ScreenerPipeline

    bench = _parse_finite_decimal(benchmark_pct, "benchmark_pct")
    band_snaps, _meta = band_snapshots(scanner.candles_by_symbol)
    alpha_snaps = alpha_snapshots(scanner.candles_by_symbol, benchmark_pct_change=bench)
    items = []
    if headlines:
        try:
            from nse_desk.desk_main import RawNews, SessionLocal, settings as desk_settings

            db = SessionLocal()
            try:
                today = desk_settings.now_ist().date()
                items = news_items(
                    [r.title for r in db.query(RawNews).filter(RawNews.scan_date == today).all()]
                )
            finally:
                db.close()
        except Exception:
            items = []

    report = ScreenerPipeline().run(band_snaps, alpha_snaps, items)
    return {
        "mode": "PAPER_ONLY",
        "scanned": len(band_snaps),
        "band_candidates": [asdict(c) for c in report.band_candidates],
        "alpha_candidates": [asdict(c) for c in report.alpha_candidates],
        "news": {
            symbol: [asdict(item) for item in scored]
            for symbol, scored in report.news_by_symbol.items()
        },
    }


@app.get("/api/v5/strategies/{strategy_id}/code")
def get_strategy_code_endpoint(
    strategy_id: str,
    _admin: str = Depends(require_admin_token),
) -> dict:
    try:
        code = get_strategy_source_code(strategy_id)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"Unknown strategy_id: {strategy_id}")
    sdef = STRATEGY_REGISTRY[strategy_id.strip().upper()]
    return {
        "mode": "PAPER_ONLY",
        "strategy_id": sdef.strategy_id,
        "name": sdef.name,
        "bucket": sdef.default_bucket,
        "module": sdef.module_path,
        "source_code": code,
    }


@app.post("/api/v5/strategies/scan-bar")
def scan_19_strategies_bar_endpoint(
    payload: dict,
    _admin: str = Depends(require_admin_token),
) -> dict:
    from band_screener import build_market_bar_context
    from scan_validation import validate_breadth, validate_scan_candles, validate_symbol

    try:
        symbol = validate_symbol(payload.get("symbol", "RELIANCE"))
        candles = validate_scan_candles(payload.get("candles"))
        breadth = validate_breadth(payload.get("breadth_adv_dec_ratio", "1.50"))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"INVALID_SCAN_INPUT: {exc}") from exc
    ctx = build_market_bar_context(symbol, candles, breadth_adv_dec_ratio=breadth)
    hits = scan_all_19_strategies(ctx)
    if payload.get("notify_telegram") and hits:
        notifier.notify_strategy_bar_hits(symbol=symbol, sector=ctx.sector, triggered=hits)
    return {
        "mode": "PAPER_ONLY",
        "symbol": symbol,
        "sector": ctx.sector,
        "triggered_count": len(hits),
        "triggered": hits,
    }


@app.post("/api/v5/telegram/test")
def send_telegram_test_alert(
    payload: dict | None = None,
    _admin: str = Depends(require_admin_token),
) -> dict:
    body = payload or {}
    text = str(body.get("message") or "*[PAPER_ONLY]* NIFTY 200 Paper Trader v7.0.8 Telegram alert test OK")
    sent = notifier.send_markdown(text)
    return {
        "mode": "PAPER_ONLY",
        "telegram_enabled": notifier.enabled,
        "sent": sent,
    }


@app.post("/api/v7/news/stock-picks")
def scan_global_local_news_stock_picks(
    payload: dict | None = None,
    _admin: str = Depends(require_admin_token),
) -> dict:
    from news_stock_scanner import GlobalLocalNewsStockScanner

    body = payload or {}
    min_score = _parse_finite_decimal(body.get("min_score", "20.00"), "min_score")
    limit = int(body.get("limit", 10))
    notify_tg = bool(body.get("notify_telegram", True))
    scanner_obj = GlobalLocalNewsStockScanner(notifier=notifier)
    if notify_tg:
        return scanner_obj.scan_and_notify(min_score=min_score, limit=limit)
    rep = scanner_obj.scan(min_score=min_score, limit=limit)
    return {
        "mode": "PAPER_ONLY",
        "scanned_at_ist": rep.scanned_at_ist,
        "global_headlines": rep.global_count,
        "local_headlines": rep.local_count,
        "stock_picks_count": len(rep.stock_picks),
        "telegram_sent": False,
        "errors": rep.errors,
        "picks": [
            {
                "title": p.title,
                "scope": p.source_scope,
                "symbols": list(p.matched_symbols),
                "sectors": list(p.matched_sectors),
                "bias": p.bias,
                "score": str(p.score),
                "published_ist": p.published_ist,
                "link": p.link,
            }
            for p in rep.stock_picks
        ],
    }


@app.post("/api/v7/stocks/unified-select")
def unified_stock_selection_endpoint(
    payload: dict | None = None,
    _admin: str = Depends(require_admin_token),
) -> dict:
    from unified_stock_selector import UnifiedStockSelector

    body = payload or {}
    candles_map = body.get("candles_by_symbol") or scanner.candles_by_symbol
    if not candles_map:
        raise HTTPException(status_code=400, detail="candles_by_symbol is required (or populate scanner candles first)")

    selector = UnifiedStockSelector(notifier=notifier)
    return selector.select_stocks(
        candles_by_symbol=candles_map,
        news_min_score=_parse_finite_decimal(body.get("news_min_score", "15.00"), "news_min_score"),
        require_news=bool(body.get("require_news", False)),
        require_band_screener=bool(body.get("require_band_screener", False)),
        require_alpha_gate=bool(body.get("require_alpha_gate", False)),
        min_90d_trades=int(body.get("min_90d_trades", 0)),
        min_90d_win_rate=float(body.get("min_90d_win_rate", 0.0)),
        min_90d_profit_factor=float(body.get("min_90d_profit_factor", 0.0)),
        breadth_adv_dec_ratio=_parse_finite_decimal(body.get("breadth_adv_dec_ratio", "1.50"), "breadth_adv_dec_ratio"),
        block_deal_meta=body.get("block_deal_meta"),
        data_source_label=str(body.get("data_source_label", "NON_REAL_SYNTHETIC")),
        notify_telegram=bool(body.get("notify_telegram", False)),
        top_n=int(body.get("top_n", 10)),
    )


@app.post("/api/v7/strategies/90d-win-loss-rating")
def evaluate_90d_strategy_ratings_endpoint(
    payload: dict | None = None,
    _admin: str = Depends(require_admin_token),
) -> dict:
    from backtest_engine import OhlcvBar
    from strategy_90d_evaluator import evaluate_90d_strategy_leaderboard

    body = payload or {}
    symbol = str(body.get("symbol", "RELIANCE")).strip().upper()
    raw_bars = body.get("bars") or []
    if not raw_bars:
        raise HTTPException(status_code=400, detail="bars list is required")
    default_src = str(body.get("data_source", "NON_REAL_SYNTHETIC")).strip()
    bars = [
        OhlcvBar(
            ts=datetime.fromisoformat(str(b["timestamp"])),
            open=_parse_finite_decimal(b["open"], "open"),
            high=_parse_finite_decimal(b["high"], "high"),
            low=_parse_finite_decimal(b["low"], "low"),
            close=_parse_finite_decimal(b["close"], "close"),
            volume=int(float(b.get("volume", 0))),
            data_source=str(b.get("data_source") or default_src),
        )
        for b in raw_bars
    ]
    return evaluate_90d_strategy_leaderboard(
        symbol=symbol,
        bars=bars,
        strategy_ids=body.get("strategy_ids"),
        lookback=int(body.get("lookback", 20)),
        notifier=notifier,
        notify_telegram=bool(body.get("notify_telegram", False)),
    )


@app.post("/api/v7/daily-workflow-report")
def daily_workflow_report_endpoint(
    payload: dict | None = None,
    _admin: str = Depends(require_admin_token),
) -> dict:
    from daily_workflow_reporter import build_full_day_workflow_report

    body = payload or {}
    trade_date_str = str(body.get("trade_date") or datetime.now(IST).date().isoformat())
    return build_full_day_workflow_report(
        desk=desk,
        trade_date=date.fromisoformat(trade_date_str),
        premarket_news=body.get("premarket_news") or [],
        executed_trades=body.get("executed_trades") or [],
        notifier=notifier,
        notify_telegram=bool(body.get("notify_telegram", False)),
    )


# --- Merged NSE Desk v2 Webhook Router (safe optional mount) ---
try:
    from nse_desk.webhook_handler import router as _nse_desk_webhook_router
    app.include_router(_nse_desk_webhook_router, prefix="/nse-desk", tags=["nse-desk-v2"])
    if _automation_engine is not None:
        app.include_router(_automation_router)
    if _auto_paper_executor is not None:
        app.include_router(_auto_paper_router)
    try:
        from nse_desk_extras_router import router as _nse_desk_extras_router
        app.include_router(_nse_desk_extras_router)
    except Exception:
        pass
except Exception:
    pass
