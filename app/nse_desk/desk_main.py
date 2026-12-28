from contextlib import asynccontextmanager
from datetime import date, datetime
from decimal import Decimal
import hashlib
import hmac
import xml.etree.ElementTree as ET
try:
    import feedparser
except ImportError:
    class _StdlibFeedEntry(dict):
        pass

    class _StdlibFeedResult:
        def __init__(self, entries):
            self.entries = entries

    class _StdlibFeedParser:
        @staticmethod
        def parse(xml_text: str):
            entries = []
            try:
                root = ET.fromstring(xml_text)
                for item in root.findall(".//item"):
                    title = (item.findtext("title") or "").strip()
                    link = (item.findtext("link") or "").strip()
                    if title or link:
                        entries.append(_StdlibFeedEntry(title=title, link=link))
            except Exception:
                pass
            return _StdlibFeedResult(entries)

    feedparser = _StdlibFeedParser()
import httpx
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from sqlalchemy import Date, DateTime, Float, Integer, String, Text, UniqueConstraint, create_engine, func
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker
from sqlalchemy.pool import StaticPool

from nse_desk.config import get_settings
from nse_desk.market_data import AngelOneMarketFeed, YahooNseMarketFeed
from nse_desk.rotation_bridge import run_sector_rotation_cycle
from nse_desk.strategy_desk import run_strategy_cycle
from nse_desk.regime_filter import evaluate_daily_regime
from nse_desk.ws_router import LatencyProfiler, PostTradeTcaAuditor
from nse_desk.guards import is_trading_holiday, calendar_status
from nse_desk.sector_rotation import NIFTY200_SECTORS
from nse_desk.stabilizer import (
    FeedHeartbeatGuard,
    vix_slippage_multiplier,
    NSE_LOT_SIZES,
    PortfolioStabilizer,
    calc_nse_charges_decimal,
    dec,
    get_nse_monthly_expiry,
    is_physical_delivery_cutoff,
    resolve_lot_size,
)
from risk_limits import MAX_SINGLE_TRADE_NOTIONAL_PCT

settings = get_settings()
connect_args = {"check_same_thread": False} if settings.database_url.startswith("sqlite") else {}
engine = create_engine(settings.database_url, connect_args=connect_args, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
stabilizer = PortfolioStabilizer(
    initial_capital=settings.initial_capital,
    base_risk_pct=settings.base_risk_per_trade_pct,
    max_per_sector=settings.max_per_sector,
    max_per_underlying=settings.max_per_underlying,
)
heartbeat_guard = FeedHeartbeatGuard(max_stale_seconds=5.0)
latency_profiler = LatencyProfiler()
tca_auditor = PostTradeTcaAuditor()
current_india_vix: Decimal = Decimal("13.50")

feed_symbols = [x.strip() for x in settings.live_feed_symbols.split(",") if x.strip()]
if settings.market_data_provider.lower() == "angelone":
    live_feed = AngelOneMarketFeed(
        symbols=feed_symbols,
        poll_seconds=settings.live_feed_poll_seconds,
        api_key=settings.angel_api_key,
        client_code=settings.angel_client_code,
        pin=settings.angel_pin,
        totp_secret=settings.angel_totp_secret,
        client_public_ip=settings.angel_client_public_ip,
    )
elif settings.market_data_provider.lower() == "yahoo":
    live_feed = YahooNseMarketFeed(
        symbols=feed_symbols,
        poll_seconds=settings.live_feed_poll_seconds,
    )
else:
    raise ValueError("MARKET_DATA_PROVIDER must be 'yahoo' or 'angelone'")


class Base(DeclarativeBase):
    pass


class RawNews(Base):
    __tablename__ = "raw_news"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    url_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    source: Mapped[str] = mapped_column(String(64))
    title: Mapped[str] = mapped_column(Text)
    scan_date: Mapped[date] = mapped_column(Date, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class DailyBrief(Base):
    __tablename__ = "daily_briefs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    brief_date: Mapped[date] = mapped_column(Date, unique=True, index=True)
    headline_count: Mapped[int] = mapped_column(Integer, default=0)
    summary_markdown: Mapped[str] = mapped_column(Text)


class PaperPosition(Base):
    __tablename__ = "paper_positions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    trade_date: Mapped[date] = mapped_column(Date, index=True)
    base_symbol: Mapped[str] = mapped_column(String(32), index=True)
    contract_symbol: Mapped[str] = mapped_column(String(64), index=True)
    sector: Mapped[str] = mapped_column(String(40), default="NIFTY200")
    product_type: Mapped[str] = mapped_column(String(24), default="INTRADAY_EQ")
    direction: Mapped[str] = mapped_column(String(8))
    strategy_name: Mapped[str] = mapped_column(String(64))
    regime: Mapped[str] = mapped_column(String(24))
    quantity: Mapped[int] = mapped_column(Integer)
    entry_price: Mapped[float] = mapped_column(Float)
    stop_loss: Mapped[float] = mapped_column(Float)
    target_price: Mapped[float] = mapped_column(Float)
    risk_amount: Mapped[float] = mapped_column(Float)
    expiry_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    exit_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    exit_reason: Mapped[str | None] = mapped_column(String(48), nullable=True)
    gross_pnl: Mapped[float] = mapped_column(Float, default=0.0)
    total_charges: Mapped[float] = mapped_column(Float, default=0.0)
    net_pnl: Mapped[float] = mapped_column(Float, default=0.0)
    r_multiple: Mapped[float] = mapped_column(Float, default=0.0)
    status: Mapped[str] = mapped_column(String(16), default="OPEN", index=True)
    entry_reasoning: Mapped[str] = mapped_column(Text)
    exit_reasoning: Mapped[str | None] = mapped_column(Text, nullable=True)


class StrategyBarDecision(Base):
    """One row per (strategy, symbol, bar): what the desk did and why.

    Written for every trigger, executed or not, so "why did this strategy not trade" has
    an answer after the fact. The unique key makes a cycle re-run idempotent.
    """

    __tablename__ = "strategy_bar_decisions"
    __table_args__ = (UniqueConstraint("strategy_id", "symbol", "bar_ts", name="uq_strategy_bar_decision"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    trade_date: Mapped[date] = mapped_column(Date, index=True, default=lambda: settings.now_ist().date())
    symbol: Mapped[str] = mapped_column(String(32), index=True)
    strategy_id: Mapped[str] = mapped_column(String(64), index=True)
    cluster: Mapped[str] = mapped_column(String(40), default="")
    bucket: Mapped[str] = mapped_column(String(16), default="")
    side: Mapped[str] = mapped_column(String(8), default="")
    bar_ts: Mapped[str] = mapped_column(String(48), default="")
    decision: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def send_telegram_alert(message: str) -> None:
    if not settings.telegram_bot_token or not settings.telegram_chat_id:
        return
    try:
        with httpx.Client(timeout=5.0) as client:
            client.post(
                f"https://api.telegram.org/bot{settings.telegram_bot_token}/sendMessage",
                json={"chat_id": settings.telegram_chat_id, "text": message},
            )
    except Exception:
        pass


FEEDS = {
    "ET Markets": "https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms",
    "Moneycontrol": "https://www.moneycontrol.com/rss/MCtopnews.xml",
    "LiveMint": "https://www.livemint.com/rss/markets",
}


def run_news_scan(force: bool = False) -> dict:
    now_ist = settings.now_ist()
    in_window = now_ist.weekday() in settings.news_scan_days and (settings.news_scan_start <= now_ist.time() <= settings.news_scan_end)
    if not force and not in_window:
        return {"status": "SKIPPED_OUTSIDE_7_TO_9_AM_IST"}

    db = SessionLocal()
    today = now_ist.date()
    added = 0
    try:
        with httpx.Client(timeout=10.0, follow_redirects=True) as client:
            for src, url in FEEDS.items():
                try:
                    r = client.get(url, headers={"User-Agent": "NSEPaperDeskV2/2.0"})
                    parsed = feedparser.parse(r.text)
                    for e in parsed.entries[:15]:
                        link = (e.get("link") or "").strip()
                        title = (e.get("title") or "").strip()
                        if not link or not title:
                            continue
                        h = hashlib.sha256(link.encode()).hexdigest()
                        if not db.query(RawNews.id).filter(RawNews.url_hash == h).first():
                            db.add(RawNews(url_hash=h, source=src, title=title, scan_date=today))
                            added += 1
                except Exception:
                    continue
        db.commit()
        all_today = db.query(RawNews).filter(RawNews.scan_date == today).order_by(RawNews.id.desc()).all()
        md = f"Pre-Market & Intraday Catalyst Brief ({today}) | Headlines: {len(all_today)}\n\n" + "\n".join(
            f"• [{x.source}] {x.title}" for x in all_today[:12]
        )
        brief = db.query(DailyBrief).filter(DailyBrief.brief_date == today).first()
        if brief:
            brief.headline_count = len(all_today)
            brief.summary_markdown = md
        else:
            db.add(DailyBrief(brief_date=today, headline_count=len(all_today), summary_markdown=md))
        db.commit()
        return {"status": "OK", "new_headlines": added, "total_today": len(all_today)}
    finally:
        db.close()


def current_equity_inr(db: Session) -> Decimal:
    """Capital plus every realized net P&L so far. Sizing runs on this, not on the
    opening capital, so a shrinking account risks less per trade."""
    realized = db.query(func.coalesce(func.sum(PaperPosition.net_pnl), 0.0)).filter(
        PaperPosition.status == "CLOSED"
    ).scalar()
    return dec(dec(settings.initial_capital) + dec(realized or 0.0))


def last_traded_price(base_symbol: str) -> Decimal | None:
    """Latest traded price for a symbol, or None when the feed has nothing.

    Used by square-off. Returning None rather than substituting the entry price is the
    point: a position must not be closed at its own entry price and booked as a
    zero-P&L trade.
    """
    sym = base_symbol.strip().upper()
    quote = live_feed.get_quote(sym)
    if quote and quote.get("ltp") is not None:
        try:
            px = dec(quote["ltp"])
            if px > Decimal("0.00"):
                return px
        except (TypeError, ValueError, ArithmeticError):
            pass
    candles = live_feed.ohlcv.get(sym) or []
    if candles:
        last = candles[-1]
        for key in ("close", "c"):
            if isinstance(last, dict) and last.get(key) is not None:
                try:
                    px = dec(last[key])
                    if px > Decimal("0.00"):
                        return px
                except (TypeError, ValueError, ArithmeticError):
                    continue
    return None


def normalise_sector(caller_sector: str | None, base_symbol: str) -> str:
    """Server-authoritative sector for concentration limits.

    The webhook schema defaults `sector` to the literal string "NIFTY200", which put every
    default-path trade into one bucket and silently turned the 2-per-sector cap into a
    2-position global cap. Placeholders are now resolved from the symbol instead.
    """
    sym = base_symbol.strip().upper()
    candidate = (caller_sector or "").strip().upper()
    if candidate and candidate not in ("NIFTY200", "NIFTY_200", "INDEX", "UNKNOWN", ""):
        return candidate
    for sector, members in NIFTY200_SECTORS.items():
        if sym in members:
            return sector
    from strategies_registry import SECTOR_MAP

    return SECTOR_MAP.get(sym, "UNMAPPED_OTHER")


def close_position_record(db: Session, p: PaperPosition, exit_px: float, reason: str) -> None:
    exit_side = "SELL" if p.direction == "LONG" else "BUY"
    exit_chg = calc_nse_charges_decimal(p.product_type, exit_side, p.quantity, dec(exit_px))
    gross = (dec(exit_px) - dec(p.entry_price)) * Decimal(p.quantity) if p.direction == "LONG" else (dec(p.entry_price) - dec(exit_px)) * Decimal(p.quantity)
    total_chg = dec(dec(p.total_charges) + exit_chg)
    net = dec(gross - total_chg)
    r_mult = float((net / dec(p.risk_amount)).quantize(Decimal("0.01"))) if p.risk_amount > 0 else 0.0

    p.exit_price = exit_px
    p.exit_reason = reason
    p.gross_pnl = float(dec(gross))
    p.total_charges = float(total_chg)
    p.net_pnl = float(net)
    p.r_multiple = r_mult
    p.status = "CLOSED"
    p.exit_reasoning = f"Exited @ Rs {exit_px:.2f} ({reason}). Net P&L: Rs {float(net):+.2f} ({r_mult:+.2f}R) after Rs {float(total_chg):.2f} charges."


def job_eod_lifecycle_check() -> None:
    """Square off intraday positions at the last traded price, and roll stock options
    out before physical delivery.

    Positions with no price available are left OPEN and reported, never closed at their
    entry price: doing that forced gross P&L to zero and fed a fabricated loss into the
    strategy health gate.
    """
    db = SessionLocal()
    today = settings.now_ist().date()
    unpxable: list[str] = []
    try:
        for p in db.query(PaperPosition).filter(PaperPosition.status == "OPEN").all():
            reason = None
            if p.product_type == "INTRADAY_EQ":
                reason = "EOD_SQUAREOFF_1529"
            elif p.expiry_date and is_physical_delivery_cutoff(
                today, p.expiry_date, is_index=(p.base_symbol in ("NIFTY", "BANKNIFTY"))
            ):
                reason = "T2_PHYSICAL_DELIVERY_CUTOFF"
            if reason is None:
                continue
            px = last_traded_price(p.base_symbol)
            if px is None:
                unpxable.append(f"{p.base_symbol}#{p.id}")
                continue
            close_position_record(db, p, float(px), reason)
        db.commit()
        if unpxable:
            send_telegram_alert(
                "SQUARE-OFF DEFERRED, no price available for: " + ", ".join(unpxable)
                + ". Positions left OPEN; close them manually with a real exit price."
            )
    finally:
        db.close()


# Documented window for the rotation job. The cron fires every 5 minutes; the job
# itself enforces the window so pre-open bars cannot produce signals.
ROTATION_WINDOW_START = datetime.strptime("09:30", "%H:%M").time()
ROTATION_WINDOW_END = datetime.strptime("14:45", "%H:%M").time()


def job_scheduled_sector_rotation() -> None:
    """Runs every 5 minutes inside 09:30-14:45 IST on trading days only."""
    now_ist = settings.now_ist()
    if is_trading_holiday(now_ist.date()):
        return
    if not (ROTATION_WINDOW_START <= now_ist.time() <= ROTATION_WINDOW_END):
        return
    db = SessionLocal()
    today = now_ist.date()
    try:
        headlines = [r.title for r in db.query(RawNews).filter(RawNews.scan_date == today).all()]
        # Preserve each source candle timestamp. Do not stamp every historical bar
        # with the scheduler run time or truncate the history needed for ATR/rel-vol.
        live_ohlcv = {symbol: list(candles) for symbol, candles in live_feed.ohlcv.items()}
        if live_ohlcv:
            run_sector_rotation_cycle(db, ohlcv_by_symbol=live_ohlcv, headlines=headlines)
    finally:
        db.close()


def job_strategy_scan() -> None:
    """Run all 19 registered strategies against the live feed.

    Every 5 minutes inside 09:30-14:45 on a trading day, when the feed has candles and the
    scan is enabled. Positions are sized, capped and recorded by the desk, so this job only
    decides *whether* a strategy may act.
    """
    if not settings.strategy_scan_enabled:
        return
    now_ist = settings.now_ist()
    if is_trading_holiday(now_ist.date()):
        return
    if not (ROTATION_WINDOW_START <= now_ist.time() <= ROTATION_WINDOW_END):
        return
    ohlcv = {symbol: list(candles) for symbol, candles in live_feed.ohlcv.items() if candles}
    if not ohlcv:
        return
    db = SessionLocal()
    try:
        result = run_strategy_cycle(
            db,
            ohlcv,
            now_ist=now_ist,
            configured_symbols=settings.strategy_scan_symbols,
            max_open_per_cluster=settings.max_open_per_cluster,
            max_new_signals_per_cycle=settings.max_new_signals_per_cycle,
            max_open_delivery=settings.max_open_delivery_positions,
        )
        if result.get("executed"):
            send_telegram_alert(
                f"STRATEGY SCAN: {result['executed']} placed, {result['skipped']} skipped "
                f"from {result['triggers']} triggers across {result['symbols_scanned']} symbols"
            )
    finally:
        db.close()


def refresh_live_market_data() -> dict:
    global current_india_vix
    if not settings.live_feed_enabled:
        return {"status": "DISABLED"}

    status = live_feed.poll()
    vix = live_feed.get_quote("INDIA_VIX")
    if vix:
        current_india_vix = dec(vix["ltp"])
        heartbeat_guard.beat(settings.now_ist())
    return status


scheduler = BackgroundScheduler(timezone=settings.tz)


@asynccontextmanager
async def lifespan(app: FastAPI):
    Base.metadata.create_all(bind=engine)
    # Say out loud which calendar the desk is running on. A provisional or missing year is
    # the difference between trading on a holiday and not trading at all.
    print(f"[NSE DESK] trading calendar: {calendar_status()}")
    from strategies_registry import STRATEGY_REGISTRY

    print(
        f"[NSE DESK] strategies wired: {len(STRATEGY_REGISTRY)} "
        f"({'scanning every ' + str(settings.strategy_scan_interval_minutes) + ' min' if settings.strategy_scan_enabled else 'scan DISABLED'})"
    )
    scheduler.add_job(run_news_scan, CronTrigger(day_of_week="sun,mon,tue,wed,thu,fri", hour="7-14", minute="0,15,30,45", timezone=settings.tz), id="news_poller", replace_existing=True)
    scheduler.add_job(job_scheduled_sector_rotation, CronTrigger(day_of_week="mon,tue,wed,thu,fri", hour="9-14", minute="*/5", timezone=settings.tz), id="sector_rotation_5m", replace_existing=True)
    scheduler.add_job(job_eod_lifecycle_check, CronTrigger(day_of_week="mon,tue,wed,thu,fri", hour=15, minute=29, timezone=settings.tz), id="eod_1529", replace_existing=True)
    if settings.strategy_scan_enabled:
        scheduler.add_job(
            job_strategy_scan,
            IntervalTrigger(minutes=max(1, settings.strategy_scan_interval_minutes)),
            id="strategy_19_scan",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
    if settings.live_feed_enabled:
        scheduler.add_job(
            refresh_live_market_data,
            IntervalTrigger(seconds=live_feed.poll_seconds),
            id="live_market_feed",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
    scheduler.start()
    try:
        yield
    finally:
        # Always release scheduler threads and pooled database connections, including
        # when application startup/shutdown is interrupted or the ASGI lifespan exits
        # because of an exception.
        if scheduler.running:
            scheduler.shutdown(wait=False)
        engine.dispose()


app = FastAPI(title=settings.app_name, lifespan=lifespan)


class SignalOrderReq(BaseModel):
    secret: str
    symbol: str
    contract_symbol: str | None = None
    sector: str = "NIFTY200"
    product_type: str = Field(
        default="INTRADAY_EQ", pattern="^(INTRADAY_EQ|DELIVERY_EQ|MONTHLY_SWING_OPT|CREDIT_SPREAD_OPT)$"
    )
    side: str = Field(pattern="^(BUY|SELL)$")
    strategy_name: str = "ORB_MOMENTUM_V1"
    regime: str = "TREND"
    entry_price: Decimal = Field(gt=Decimal("0"))
    stop_loss: Decimal = Field(gt=Decimal("0"))
    target_price: Decimal = Field(gt=Decimal("0"))
    lots: int = 1
    india_vix: float | None = None
    enforce_heartbeat: bool = False
    reason: str = "Strategy Signal"


class CloseTradeReq(BaseModel):
    exit_price: float = Field(gt=0)
    exit_reason: str = "TARGET_OR_MANUAL"



class FeedTelemetryReq(BaseModel):
    secret: str
    india_vix: float | None = Field(default=None, gt=0)
    heartbeat: bool = True


@app.post("/telemetry/feed")
def update_feed_telemetry(req: FeedTelemetryReq):
    global current_india_vix
    if len(settings.tradingview_webhook_secret) < 32:
        raise HTTPException(status_code=503, detail="Webhook secret must be configured with at least 32 characters")
    if not hmac.compare_digest(str(req.secret), str(settings.tradingview_webhook_secret)):
        raise HTTPException(status_code=401, detail="Invalid secret")
    now_ist = settings.now_ist()
    if req.heartbeat:
        heartbeat_guard.beat(now_ist)
    if req.india_vix is not None:
        current_india_vix = dec(req.india_vix)
    return {
        "status": "OK",
        "india_vix": float(current_india_vix),
        "vix_slippage_mult": float(vix_slippage_multiplier(current_india_vix)),
        "latency": latency_profiler.summary(),
        "tca": tca_auditor.summary(),
    }


@app.get("/telemetry/tca")
def get_tca_summary():
    return {
        "india_vix": float(current_india_vix),
        "latency": latency_profiler.summary(),
        "tca": tca_auditor.summary(),
    }


@app.get("/market-data/status")
def get_market_data_status():
    status = live_feed.status()
    status["heartbeat"] = heartbeat_guard.is_healthy(settings.now_ist())[1]
    return status


@app.get("/market-data/quotes")
def get_market_data_quotes():
    return {"quotes": live_feed.get_quotes(), "status": live_feed.status()}


@app.post("/market-data/poll")
def poll_market_data_now():
    if not settings.live_feed_enabled:
        return {"status": "DISABLED"}
    return refresh_live_market_data()


@app.post("/runs/news-scan")
def trigger_news():
    return run_news_scan(force=True)


@app.post("/webhooks/tradingview")
def submit_trade(req: SignalOrderReq, db: Session = Depends(get_db)):
    """Authenticated webhook entry point. All order logic lives in record_paper_order()."""
    if len(settings.tradingview_webhook_secret) < 32:
        raise HTTPException(status_code=503, detail="Webhook secret must be configured with at least 32 characters")
    if not hmac.compare_digest(str(req.secret), str(settings.tradingview_webhook_secret)):
        raise HTTPException(status_code=401, detail="Invalid secret")
    return record_paper_order(req, db=db)


def record_paper_order(req: SignalOrderReq, db: Session) -> dict:
    """Order entry, no authentication.

    Internal callers (the scheduled rotation job, the replay harness) call this directly.
    They previously called the HTTP handler and were rejected when the webhook secret was
    short or absent, which is a transport concern, not an order concern.
    """
    today = settings.now_ist().date()
    today_trades = db.query(PaperPosition).filter(PaperPosition.trade_date == today).order_by(PaperPosition.id).all()
    if len(today_trades) >= settings.max_trades_per_day:
        return {"status": "SKIPPED", "reason": f"Daily limit ({settings.max_trades_per_day}) reached"}

    closed_today = [p for p in today_trades if p.status == "CLOSED"]
    day_pnl = dec(sum(p.net_pnl for p in closed_today))
    consec_losses = 0
    # closed_today is ordered by id ascending, so iterating in reverse is newest first.
    for p in reversed(closed_today):
        if p.net_pnl < 0:
            consec_losses += 1
        else:
            break

    if req.enforce_heartbeat:
        hb_ok, hb_msg = heartbeat_guard.is_healthy(settings.now_ist())
        if not hb_ok:
            return {"status": "BLOCKED", "reason": hb_msg}
    eff_vix = dec(req.india_vix) if req.india_vix is not None else current_india_vix
    guard = stabilizer.evaluate(day_pnl, consec_losses, india_vix=eff_vix, session_date=today)
    if guard.halted:
        send_telegram_alert(f"NSE Paper Desk HALTED: {guard.reason}")
        return {"status": "BLOCKED", "reason": guard.reason}

    base_sym = req.symbol.upper().replace("NSE:", "")
    open_list = [{"base_symbol": p.base_symbol, "sector": p.sector} for p in today_trades if p.status == "OPEN"]
    sector = normalise_sector(req.sector, base_sym)
    ok_conc, conc_msg = stabilizer.check_concentration(base_sym, sector, open_list)
    if not ok_conc:
        return {"status": "SKIPPED", "reason": conc_msg}

    # Size on CURRENT equity, not the opening capital.
    equity = current_equity_inr(db)
    risk_budget = dec(equity * (guard.active_risk_pct / Decimal("100")))
    per_unit_risk = abs(dec(req.entry_price) - dec(req.stop_loss))
    if per_unit_risk <= 0:
        raise HTTPException(status_code=400, detail="Invalid stop-loss")

    expiry_dt = None
    if req.product_type in ("INTRADAY_EQ", "DELIVERY_EQ"):
        qty = int(risk_budget // per_unit_risk)
        max_notional = dec(equity * MAX_SINGLE_TRADE_NOTIONAL_PCT)
        if Decimal(qty) * dec(req.entry_price) > max_notional:
            qty = int(max_notional // dec(req.entry_price))
        if qty < 1:
            # The old code used max(1, qty) here, which overrode the risk budget and
            # could risk several times the intended amount on a wide stop.
            return {
                "status": "SKIPPED",
                "reason": f"RISK_BUDGET_TOO_SMALL (budget Rs {risk_budget}, risk/unit Rs {per_unit_risk})",
            }
        contract = base_sym
    else:
        lot_sz = resolve_lot_size(base_sym)
        if lot_sz is None:
            return {
                "status": "SKIPPED",
                "reason": f"UNKNOWN_LOT_SIZE for {base_sym}; add it to NSE_LOT_SIZES from the contract master",
            }
        lots = max(1, int(req.lots))
        qty = lots * lot_sz
        # Options are sized by lots, so the risk budget must still be enforced explicitly.
        while lots > 1 and Decimal(qty) * per_unit_risk > risk_budget:
            lots -= 1
            qty = lots * lot_sz
        if Decimal(qty) * per_unit_risk > risk_budget:
            return {
                "status": "SKIPPED",
                "reason": f"RISK_BUDGET_TOO_SMALL (1 lot risks Rs {Decimal(qty) * per_unit_risk}, budget Rs {risk_budget})",
            }
        max_premium = dec(equity * MAX_SINGLE_TRADE_NOTIONAL_PCT)
        if Decimal(qty) * dec(req.entry_price) > max_premium:
            return {
                "status": "SKIPPED",
                "reason": f"NOTIONAL_CAP (premium Rs {Decimal(qty) * dec(req.entry_price)} > Rs {max_premium})",
            }
        expiry_dt = get_nse_monthly_expiry(today.year, today.month, today=today)
        contract = req.contract_symbol or f"{base_sym} {expiry_dt.strftime('%d%b%Y').upper()} OPT"

    charges = calc_nse_charges_decimal(req.product_type, req.side, qty, dec(req.entry_price))
    pos = PaperPosition(
        trade_date=today,
        base_symbol=base_sym,
        contract_symbol=contract,
        sector=sector,
        product_type=req.product_type,
        direction="LONG" if req.side == "BUY" else "SHORT",
        strategy_name=req.strategy_name,
        regime=req.regime,
        quantity=qty,
        entry_price=req.entry_price,
        stop_loss=req.stop_loss,
        target_price=req.target_price,
        risk_amount=float(dec(per_unit_risk * Decimal(qty))),
        expiry_date=expiry_dt,
        total_charges=float(charges),
        entry_reasoning=f"[{req.strategy_name} | {req.regime} | Risk {guard.active_risk_pct}%] {req.reason}",
    )
    db.add(pos)
    db.commit()
    db.refresh(pos)
    send_telegram_alert(f"NEW TRADE #{pos.id}: {pos.direction} {contract} ({qty}) @ Rs {req.entry_price} | {req.strategy_name}")
    return {"status": "EXECUTED", "trade_id": pos.id, "active_risk_pct": float(guard.active_risk_pct)}


@app.post("/trades/{trade_id}/close")
def close_trade(trade_id: int, req: CloseTradeReq, db: Session = Depends(get_db)):
    p = db.query(PaperPosition).filter(PaperPosition.id == trade_id, PaperPosition.status == "OPEN").first()
    if not p:
        raise HTTPException(status_code=404, detail="Open position not found")
    close_position_record(db, p, req.exit_price, req.exit_reason)
    db.commit()
    return {"status": "CLOSED", "net_pnl": p.net_pnl}



class StrategyScanReq(BaseModel):
    secret: str
    symbols: str | None = None


@app.post("/runs/strategies")
def run_strategies_now(req: StrategyScanReq, db: Session = Depends(get_db)):
    """Evaluate all 19 strategies on the current feed, now, without waiting for the cron."""
    if len(settings.tradingview_webhook_secret) < 32:
        raise HTTPException(status_code=503, detail="Webhook secret must be configured with at least 32 characters")
    if not hmac.compare_digest(str(req.secret), str(settings.tradingview_webhook_secret)):
        raise HTTPException(status_code=401, detail="Invalid secret")
    ohlcv = {symbol: list(candles) for symbol, candles in live_feed.ohlcv.items() if candles}
    if not ohlcv:
        return {"status": "NO_FEED_DATA", "hint": "Enable the live feed or POST /market-data/poll first"}
    return run_strategy_cycle(
        db,
        ohlcv,
        configured_symbols=req.symbols if req.symbols is not None else settings.strategy_scan_symbols,
        max_open_per_cluster=settings.max_open_per_cluster,
        max_new_signals_per_cycle=settings.max_new_signals_per_cycle,
        max_open_delivery=settings.max_open_delivery_positions,
    )


class RiskResetReq(BaseModel):
    secret: str
    reason: str = Field(min_length=8, max_length=200)


@app.post("/risk/reset-profit-lock")
def reset_profit_lock(req: RiskResetReq):
    """Clear the intraday profit-lock floor deliberately.

    The NSE desk's guard has no latching kill switch: it is recomputed every cycle from
    realized P&L. The one state that survives within a session is the protected floor, so
    that is what an operator can clear here — and it is recorded.
    """
    if len(settings.tradingview_webhook_secret) < 32:
        raise HTTPException(status_code=503, detail="Webhook secret must be configured with at least 32 characters")
    if not hmac.compare_digest(str(req.secret), str(settings.tradingview_webhook_secret)):
        raise HTTPException(status_code=401, detail="Invalid secret")
    today = settings.now_ist().date()
    before = {"mtm_peak": str(stabilizer.mtm_peak), "mtm_floor": str(stabilizer.mtm_floor)}
    stabilizer.reset_session(today)
    after = {"mtm_peak": str(stabilizer.mtm_peak), "mtm_floor": str(stabilizer.mtm_floor)}
    print(f"[NSE DESK] profit lock reset by operator: {req.reason} | before={before} after={after}")
    send_telegram_alert(f"PROFIT LOCK RESET by operator: {req.reason} (was {before['mtm_floor']})")
    return {"status": "RESET", "session_date": today.isoformat(), "before": before, "after": after, "reason": req.reason}


@app.get("/risk/state")
def risk_state():
    """Current guard state: profit lock, cluster occupancy and today's decision counts."""
    from strategies_registry import STRATEGY_REGISTRY, cluster_of

    today = settings.now_ist().date()
    db = SessionLocal()
    try:
        open_positions = db.query(PaperPosition).filter(
            PaperPosition.trade_date == today, PaperPosition.status == "OPEN"
        ).all()
        clusters: dict[str, int] = {}
        for pos in open_positions:
            c = cluster_of(pos.strategy_name)
            clusters[c] = clusters.get(c, 0) + 1
        return {
            "session_date": today.isoformat(),
            "calendar": calendar_status(today),
            "mtm_peak": str(stabilizer.mtm_peak),
            "mtm_floor": str(stabilizer.mtm_floor),
            "open_positions": len(open_positions),
            "open_by_cluster": clusters,
            "max_open_per_cluster": settings.max_open_per_cluster,
            "strategies_registered": len(STRATEGY_REGISTRY),
            "strategy_scan_enabled": settings.strategy_scan_enabled,
        }
    finally:
        db.close()


@app.get("/strategies")
def list_strategies():
    """The 19 registered strategies, their bucket and their trigger cluster."""
    from strategies_registry import STRATEGY_REGISTRY, cluster_of

    rows = [
        {
            "strategy_id": sid,
            "name": spec.name,
            "bucket": spec.default_bucket,
            "cluster": cluster_of(sid),
            "module": spec.module_path,
        }
        for sid, spec in sorted(STRATEGY_REGISTRY.items())
    ]
    clusters: dict[str, int] = {}
    for row in rows:
        clusters[row["cluster"]] = clusters.get(row["cluster"], 0) + 1
    return {
        "count": len(rows),
        "scan_enabled": settings.strategy_scan_enabled,
        "interval_minutes": settings.strategy_scan_interval_minutes,
        "max_open_per_cluster": settings.max_open_per_cluster,
        "clusters": clusters,
        "strategies": rows,
    }


@app.get("/strategies/decisions")
def recent_strategy_decisions(limit: int = 50, db: Session = Depends(get_db)):
    """The most recent strategy decisions, executed or skipped, with the reason."""
    limit = max(1, min(500, limit))
    rows = (
        db.query(StrategyBarDecision)
        .order_by(StrategyBarDecision.id.desc())
        .limit(limit)
        .all()
    )
    return {
        "count": len(rows),
        "decisions": [
            {
                "at": r.created_at.isoformat() if r.created_at else None,
                "symbol": r.symbol,
                "strategy_id": r.strategy_id,
                "cluster": r.cluster,
                "bucket": r.bucket,
                "side": r.side,
                "bar_ts": r.bar_ts,
                "decision": r.decision,
                "reason": r.reason,
            }
            for r in rows
        ],
    }


@app.post("/runs/sector-rotation")
def trigger_sector_rotation_demo(db: Session = Depends(get_db)):
    """Runs SectorRotationDetector across sample Nifty 200 IT sympathy & Paints macro-drag bars."""
    import pandas as pd

    today_str = settings.now_ist().date().isoformat()
    headlines = [r.title for r in db.query(RawNews).filter(RawNews.scan_date == settings.now_ist().date()).all()]
    if not headlines:
        headlines = ["Wipro posts strong deal wins; Brent crude spikes 1.8% on supply concerns"]

    def _bars(rows):
        return pd.DataFrame([
            {"session_date": today_str, "ts": f"{today_str}T09:{15+i*5:02d}:00+05:30",
             "open": o, "high": h, "low": l, "close": c, "vwap": v, "atr14": 12.0, "rel_vol": rv}
            for i, (o, h, l, c, v, rv) in enumerate(rows)
        ])

    sample_ohlcv = {
        "HCLTECH": _bars([
            (1500, 1510, 1495, 1505, 1502, 1.1),
            (1505, 1514, 1500, 1512, 1506, 1.2),
            (1512, 1515, 1504, 1510, 1508, 1.1),
            (1510, 1532, 1509, 1530, 1514, 1.9),
        ]),
        "ASIANPAINT": _bars([
            (2800, 2805, 2785, 2790, 2795, 1.1),
            (2790, 2792, 2778, 2780, 2788, 1.2),
            (2780, 2784, 2775, 2777, 2784, 1.1),
            (2777, 2778, 2745, 2748, 2775, 1.8),
        ]),
    }
    return run_sector_rotation_cycle(db, ohlcv_by_symbol=sample_ohlcv, headlines=headlines)


@app.post("/runs/replay")
def run_replay_stress_test():
    samples = [
        ("TITAN", "CONSUMER_DURABLES", "INTRADAY_EQ", "BUY", "ORB_MOMENTUM_V1", "TREND", 3420.0, 3385.0, 3495.0, 3490.0, "Bullion surge ORB breakout"),
        ("JSWSTEEL", "METALS", "INTRADAY_EQ", "BUY", "VWAP_PULLBACK_V1", "TREND", 1018.0, 1006.0, 1045.0, 1042.0, "Metal sector VWAP reclaim"),
        ("TCS", "IT", "INTRADAY_EQ", "SELL", "MACRO_VWAP_BREAKDOWN", "HIGH_VOL", 2575.0, 2605.0, 2510.0, 2515.0, "Post-rally IT profit booking breakdown"),
        ("ASIANPAINT", "PAINTS", "INTRADAY_EQ", "SELL", "MACRO_VWAP_BREAKDOWN", "TREND", 2480.0, 2508.0, 2420.0, 2425.0, "Brent crude spike breakdown"),
        ("NIFTY", "INDEX", "CREDIT_SPREAD_OPT", "SELL", "OPTION_SELL_CREDIT_SPREAD", "CHOP", 185.0, 260.0, 75.0, 82.0, "Defined-risk Bull Put Credit Spread"),
    ]
    # Replay must never touch the configured paper-trading database.
    replay_engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(replay_engine)
    replay_session_factory = sessionmaker(bind=replay_engine, autoflush=False, autocommit=False)
    db = replay_session_factory()
    today = settings.now_ist().date()
    created = 0
    skipped: list[dict] = []
    try:
        for sym, sec, prod, side, strat, reg, entry, sl, tgt, exit_px, rsn in samples:
            res = record_paper_order(
                SignalOrderReq(
                    secret=settings.tradingview_webhook_secret,
                    symbol=sym, sector=sec, product_type=prod, side=side,
                    strategy_name=strat, regime=reg, entry_price=entry, stop_loss=sl, target_price=tgt, reason=rsn,
                ),
                db=db,
            )
            if res.get("status") == "EXECUTED":
                close_trade(res["trade_id"], CloseTradeReq(exit_price=exit_px, exit_reason="REPLAY_TARGET_HIT"), db=db)
                created += 1
            else:
                # A sample the risk gate refuses is reported, not silently dropped.
                skipped.append({"symbol": sym, "status": res.get("status"), "reason": res.get("reason")})
        return {"status": "REPLAY_COMPLETE", "trades_simulated": created, "skipped": skipped}
    finally:
        db.close()
        replay_engine.dispose()


@app.get("/", response_class=HTMLResponse)
@app.get("/dashboard", response_class=HTMLResponse)
def dashboard(db: Session = Depends(get_db)):
    today = settings.now_ist().date()
    brief = db.query(DailyBrief).filter(DailyBrief.brief_date == today).first()
    positions = [
        position
        for position in db.query(PaperPosition).filter(PaperPosition.trade_date == today).order_by(PaperPosition.id.desc()).all()
    ]
    market_status = live_feed.status()
    market_quotes = live_feed.get_quotes()
    market_rows = "".join(
        f"<div class='bg-slate-950/70 border border-slate-800 rounded-lg px-2.5 py-2'>"
        f"<div class='text-[11px] text-slate-400'>{symbol}</div>"
        f"<div class='text-sm font-mono font-bold'>Rs {quote['ltp']:,.2f}</div>"
        f"<div class='text-[10px] {'text-emerald-400' if quote['change_pct'] >= 0 else 'text-rose-400'}'>{quote['change_pct']:+.2f}%</div>"
        f"</div>"
        for symbol, quote in market_quotes.items()
    ) or "<div class='text-xs text-slate-500'>No live quotes yet. Use 'Refresh Live Data'.</div>"
    closed = [p for p in positions if p.status == "CLOSED"]
    wins = [p for p in closed if p.net_pnl > 0]
    net_pnl = dec(sum(p.net_pnl for p in closed))
    charges = dec(sum(p.total_charges for p in positions))
    # Read-only: rendering the dashboard must not advance the profit-lock state.
    guard = stabilizer.state(net_pnl, 0, session_date=today)
    top = max(wins, key=lambda p: (p.net_pnl, p.r_multiple)) if wins else None

    top_card = (
        f"<div class='bg-emerald-950/70 border border-emerald-500/40 rounded-2xl p-4 mb-5'>"
        f"<div class='flex flex-wrap justify-between gap-2 text-xs uppercase text-emerald-400 font-bold'>"
        f"<span>Top Winning Trade Today</span><span>+Rs {top.net_pnl:,.2f} ({top.r_multiple:+.2f}R)</span></div>"
        f"<div class='text-lg font-bold mt-1'>{top.contract_symbol} ({top.direction}) · {top.strategy_name}</div>"
        f"<p class='text-xs text-slate-300 mt-1'><strong>Why Taken:</strong> {top.entry_reasoning}</p>"
        f"<p class='text-xs text-slate-400 mt-1'><strong>Result:</strong> {top.exit_reasoning}</p></div>"
        if top else "<div class='bg-slate-900 border border-slate-800 rounded-2xl p-4 mb-5 text-xs text-slate-400'>No winning closed trades yet today.</div>"
    )

    cards_html = "".join(
        f"<div class='bg-slate-900 border border-slate-800 rounded-xl p-3 mb-2.5'>"
        f"<div class='flex justify-between items-center'>"
        f"<span class='font-bold text-sm'>{p.contract_symbol} <span class='text-xs text-sky-400'>[{p.product_type} · {p.strategy_name}]</span></span>"
        f"<span class='text-xs px-2 py-0.5 rounded bg-slate-800'>{p.status}</span></div>"
        f"<div class='text-xs text-slate-400 mt-1'>Sector: {p.sector} · Qty {p.quantity} · Entry Rs {p.entry_price:.2f} · SL Rs {p.stop_loss:.2f} · Tgt Rs {p.target_price:.2f}</div>"
        f"<div class='text-xs text-slate-300 mt-1'>{p.entry_reasoning}</div>"
        f"<div class='text-xs font-mono mt-1 {'text-emerald-400' if p.net_pnl >= 0 else 'text-rose-400'}'>Net P&L: Rs {p.net_pnl:+.2f} (Charges: Rs {p.total_charges:.2f})</div></div>"
        for p in positions
    ) or "<div class='text-xs text-slate-500 py-4'>No trades executed yet today. Run the five-scenario paper replay to verify the engines.</div>"

    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1" />
  <meta name="apple-mobile-web-app-capable" content="yes" />
  <title>NSE Nifty 200 Institutional Paper Desk v2.0</title>
  <script src="https://cdn.tailwindcss.com"></script>
</head>
<body class="bg-slate-950 text-slate-100 p-4 sm:p-6 max-w-6xl mx-auto">
  <div class="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 mb-5">
    <div>
      <h1 class="text-xl sm:text-2xl font-bold">NSE Nifty 200 Paper Desk v2.0</h1>
      <p class="text-xs text-slate-400">Guard: <span class="text-emerald-400 font-semibold">{guard.reason}</span> · Risk/Trade: {guard.active_risk_pct}% · Sector Cap: {settings.max_per_sector}</p>
    </div>
    <div class="flex gap-2">
      <button id="market-refresh-button"
        onclick="refreshMarketData()"
        class="bg-emerald-700 hover:bg-emerald-600 disabled:opacity-60 disabled:cursor-not-allowed px-3.5 py-2 rounded-xl text-xs sm:text-sm font-semibold inline-flex items-center gap-2">
        <span id="market-refresh-label">Refresh Live Data</span>
      </button>
      <button id="news-scan-button"
        onclick="scanNews()"
        class="bg-sky-600 hover:bg-sky-500 disabled:opacity-60 disabled:cursor-not-allowed px-3.5 py-2 rounded-xl text-xs sm:text-sm font-semibold inline-flex items-center gap-2">
        <span id="news-scan-label">Scan News</span>
      </button>
      <button id="replay-button"
        onclick="runReplay()"
        class="bg-indigo-600 hover:bg-indigo-500 disabled:opacity-60 disabled:cursor-not-allowed px-3.5 py-2 rounded-xl text-xs sm:text-sm font-semibold inline-flex items-center gap-2">
        <span id="replay-label">Run 5-Scenario Replay</span>
      </button>
    </div>
  </div>

  <div class="grid grid-cols-2 sm:grid-cols-5 gap-3 mb-5">
    <div class="bg-slate-900 p-3.5 rounded-xl border border-slate-800"><div class="text-[11px] text-slate-400">Net P&L</div><div class="text-base font-bold font-mono {'text-emerald-400' if net_pnl>=0 else 'text-rose-400'}">Rs {float(net_pnl):+,.2f}</div></div>
    <div class="bg-slate-900 p-3.5 rounded-xl border border-slate-800"><div class="text-[11px] text-slate-400">Trades Used</div><div class="text-base font-bold font-mono">{len(positions)} / {settings.max_trades_per_day}</div></div>
    <div class="bg-slate-900 p-3.5 rounded-xl border border-slate-800"><div class="text-[11px] text-slate-400">MTM Profit Lock</div><div class="text-base font-bold font-mono text-sky-400">{f'Rs {float(guard.mtm_floor):,.0f}' if guard.mtm_floor else 'Armed @ +1.5%'}</div></div>
    <div class="bg-slate-900 p-3.5 rounded-xl border border-slate-800"><div class="text-[11px] text-slate-400">Win Rate</div><div class="text-base font-bold font-mono">{(len(wins)/len(closed)*100 if closed else 0):.0f}%</div></div>
    <div class="bg-slate-900 p-3.5 rounded-xl border border-slate-800"><div class="text-[11px] text-slate-400">NSE/SEBI Charges</div><div class="text-base font-bold font-mono text-amber-400">Rs {float(charges):,.2f}</div></div>
  </div>

  <div class="bg-slate-900/60 p-4 rounded-2xl border border-slate-800 mb-5">
    <div class="flex flex-wrap items-center justify-between gap-2 mb-3">
      <h2 class="font-bold text-sm">Live Market Data</h2>
      <div class="text-[11px] text-slate-400">
        Provider: {market_status['provider']} ·
        <span class="{'text-emerald-400' if market_status['connected'] else 'text-rose-400'} font-semibold">{market_status['symbols_with_quotes']}/{market_status['symbols_configured']} symbols connected</span>
        · {market_status['last_success'] or 'Not refreshed'}
      </div>
    </div>
    <div class="grid grid-cols-2 sm:grid-cols-5 gap-2">{market_rows}</div>
  </div>

  {top_card}

  <div class="grid grid-cols-1 lg:grid-cols-3 gap-5">
    <div class="lg:col-span-2 bg-slate-900/60 p-4 rounded-2xl border border-slate-800">
      <h2 class="font-bold text-sm mb-3">Today's Trades & Stabilizer Reasoning</h2>
      {cards_html}
    </div>
    <div class="bg-slate-900/60 p-4 rounded-2xl border border-slate-800">
      <h2 class="font-bold text-sm mb-2">Pre-Market & Intraday Catalyst Brief</h2>
      <pre class="whitespace-pre-wrap text-xs text-slate-300 font-sans leading-relaxed">{brief.summary_markdown if brief else 'Tap "Scan News" or wait for the automatic 7:00 AM IST scan.'}</pre>
    </div>
  </div>
  <script>
    function setButtonLoading(buttonId, labelId, loadingText) {{
      const button = document.getElementById(buttonId);
      const label = document.getElementById(labelId);
      button.disabled = true;
      label.innerHTML = '<span class="inline-block h-3.5 w-3.5 rounded-full border-2 border-white/40 border-t-white animate-spin" aria-hidden="true"></span> ' + loadingText;
      return {{ button, label }};
    }}

    async function runPostAndReload(url, buttonId, labelId, loadingText, defaultText) {{
      const {{ button, label }} = setButtonLoading(buttonId, labelId, loadingText);
      try {{
        const response = await fetch(url, {{ method: 'POST' }});
        if (!response.ok) {{
          throw new Error('Request failed');
        }}
        location.reload();
      }} catch (error) {{
        button.disabled = false;
        label.textContent = defaultText;
        alert(error.message || 'Unable to complete request');
      }}
    }}

    function refreshMarketData() {{
      runPostAndReload('/market-data/poll', 'market-refresh-button', 'market-refresh-label', 'Refreshing...', 'Refresh Live Data');
    }}

    function scanNews() {{
      runPostAndReload('/runs/news-scan', 'news-scan-button', 'news-scan-label', 'Scanning...', 'Scan News');
    }}

    async function runReplay() {{
      const button = document.getElementById('replay-button');
      const label = document.getElementById('replay-label');
      button.disabled = true;
      label.innerHTML = '<span class="inline-block h-3.5 w-3.5 rounded-full border-2 border-white/40 border-t-white animate-spin" aria-hidden="true"></span> Running scenarios...';

      try {{
        const response = await fetch('/runs/replay', {{ method: 'POST' }});
        if (!response.ok) {{
          throw new Error('Replay failed');
        }}
        location.reload();
      }} catch (error) {{
        button.disabled = false;
        label.textContent = 'Run 5-Scenario Replay';
        alert(error.message || 'Unable to run replay');
      }}
    }}
  </script>
</body>
</html>"""
