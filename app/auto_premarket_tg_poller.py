from __future__ import annotations

import asyncio
import hmac
import json
import os
import urllib.request
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field

from daily_workflow_reporter import build_full_day_workflow_report
from news_stock_scanner import GlobalLocalNewsStockScanner
from screener_auto_paper_executor import ScreenerAutoPaperExecutor
from telegram_notifier import TelegramPaperNotifier
from unified_stock_selector import UnifiedStockSelector

IST = ZoneInfo("Asia/Kolkata")


def _http_get_json(url: str, timeout_sec: float = 12.0) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (compatible; Node709PaperBot/7.0.9)"},
    )
    with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    return json.loads(raw)


class Node709AutomationEngine:
    def __init__(
        self,
        *,
        scanner: Any,
        desk: Any,
        notifier: TelegramPaperNotifier | None = None,
        auto_executor: ScreenerAutoPaperExecutor | None = None,
        bot_token: str | None = None,
        chat_id: str | None = None,
    ) -> None:
        self.scanner = scanner
        self.desk = desk
        self.notifier = notifier or TelegramPaperNotifier(bot_token=bot_token, chat_id=chat_id)
        self.auto_executor = auto_executor or ScreenerAutoPaperExecutor(desk=desk, notifier=self.notifier)
        self.bot_token = (
            bot_token if bot_token is not None else (self.notifier.bot_token or os.getenv("TELEGRAM_BOT_TOKEN", ""))
        ).strip()
        self.allowed_chat_id = (
            chat_id if chat_id is not None else (self.notifier.chat_id or os.getenv("TELEGRAM_CHAT_ID", ""))
        ).strip()

        self.tg_offset: int = 0
        self.latest_premarket: dict[str, Any] = {
            "mode": "PAPER_ONLY",
            "last_run_ist": None,
            "picks_count": 0,
            "selected_count": 0,
            "picks": [],
            "selected": [],
        }
        self.latest_live: dict[str, Any] = {
            "mode": "PAPER_ONLY",
            "last_run_ist": None,
            "scanned_symbols": 0,
            "bullish_3_to_6": 0,
            "bearish_3_to_6": 0,
            "dispatched_signals": [],
            "auto_paper": {},
        }
        self._last_premarket_summary_date: str | None = None
        self._last_eod_summary_date: str | None = None
        self._alerted_keys: set[str] = set()

    def is_premarket_window(self, now_ist: datetime) -> bool:
        return now_ist.weekday() < 5 and time(7, 0) <= now_ist.time() < time(9, 15)

    def is_live_scan_window(self, now_ist: datetime) -> bool:
        return now_ist.weekday() < 5 and time(9, 15) <= now_ist.time() <= time(15, 25)

    def format_premarket_summary(self, report: dict[str, Any]) -> str:
        lines = [
            "*[PAPER_ONLY] PRE-MARKET SUMMARY (07:00-09:15 IST)*",
            f"*Run:* `{report.get('last_run_ist', '')}`",
            f"*News Picks:* `{report.get('picks_count', 0)}` | *Unified Selected:* `{report.get('selected_count', 0)}`",
        ]
        for row in (report.get("selected") or [])[:6]:
            sym = row.get("symbol", "")
            bias = row.get("bias") or row.get("direction") or "WATCH"
            score = row.get("composite_score") or row.get("score") or ""
            lines.append(f"• *{sym}* (`{bias}`) Score `{score}`")
        if len(lines) == 3:
            for p in (report.get("picks") or [])[:5]:
                syms = ", ".join(p.get("matched_symbols") or []) or "MARKET"
                lines.append(f"• [{p.get('bias', 'NEUTRAL')}] *{syms}*: {str(p.get('title', ''))[:95]}")
        return "\n".join(lines)

    def run_premarket_cycle(
        self,
        *,
        now_ist: datetime | None = None,
        force_telegram: bool = False,
        min_news_score: Decimal = Decimal("15.00"),
        top_n: int = 10,
    ) -> dict[str, Any]:
        now = now_ist or datetime.now(IST)
        news_scanner = GlobalLocalNewsStockScanner(notifier=None)
        news_rep = news_scanner.scan(min_score=min_news_score, limit=top_n)

        picks_data = [
            {
                "title": p.title,
                "link": p.link,
                "scope": p.source_scope,
                "matched_symbols": list(p.matched_symbols),
                "matched_sectors": list(p.matched_sectors),
                "bias": p.bias,
                "score": str(p.score),
                "published_ist": p.published_ist,
            }
            for p in news_rep.stock_picks
        ]

        selected_rows: list[dict[str, Any]] = []
        candles_map = getattr(self.scanner, "candles_by_symbol", None) or {}
        if candles_map:
            try:
                selector = UnifiedStockSelector(notifier=None)
                sel_out = selector.select_stocks(
                    candles_by_symbol=candles_map,
                    news_min_score=min_news_score,
                    require_news=False,
                    top_n=top_n,
                )
                selected_rows = list(sel_out.get("selected") or sel_out.get("stocks") or [])
            except Exception:
                selected_rows = []

        report = {
            "mode": "PAPER_ONLY",
            "last_run_ist": now.isoformat(),
            "global_headlines": news_rep.global_count,
            "local_headlines": news_rep.local_count,
            "picks_count": len(picks_data),
            "selected_count": len(selected_rows),
            "picks": picks_data,
            "selected": selected_rows[:top_n],
            "errors": news_rep.errors,
        }
        self.latest_premarket = report

        day_key = now.date().isoformat()
        should_send = force_telegram or (
            time(8, 45) <= now.time() <= time(9, 15) and self._last_premarket_summary_date != day_key
        )
        if should_send and self.notifier.send_markdown(self.format_premarket_summary(report)):
            self._last_premarket_summary_date = day_key
            report["telegram_sent"] = True
        else:
            report["telegram_sent"] = False
        return report

    def run_live_cycle(
        self,
        *,
        now_ist: datetime | None = None,
        symbols: list[str] | None = None,
        notify_telegram: bool = True,
        auto_execute_paper: bool = True,
    ) -> dict[str, Any]:
        now = now_ist or datetime.now(IST)
        scanned_count = 0
        if symbols and hasattr(self.scanner, "scan_universe"):
            try:
                scanned_count = int(self.scanner.scan_universe(symbols))
            except Exception:
                scanned_count = 0

        bull_hits = self.scanner.run_bullish_3_to_6_screener(notify=False)
        bear_hits = self.scanner.run_bearish_3_to_6_screener(notify=False)
        dispatched = self.scanner.evaluate_band_movers_and_dispatch(notify=False) or []

        market_ticks: dict[str, dict[str, Any]] = {}
        candles_map = getattr(self.scanner, "candles_by_symbol", None) or {}
        for sym, rows in candles_map.items():
            if rows:
                last_bar = rows[-1]
                market_ticks[sym.upper()] = {
                    "ltp": last_bar.get("close") if last_bar.get("close") is not None else last_bar.get("Close"),
                    "vwap": last_bar.get("vwap"),
                    "ema21": last_bar.get("ema21") or last_bar.get("ema_21"),
                    "adx14": last_bar.get("adx14") or last_bar.get("adx_14"),
                }

        auto_paper_res: dict[str, Any] = {}
        if auto_execute_paper and self.auto_executor is not None:
            auto_paper_res = self.auto_executor.process_screener_cycle(
                candidates=[d for d in dispatched if isinstance(d, dict)],
                market_ticks=market_ticks,
                now_ist=now,
                notify_telegram=notify_telegram,
            )

        new_alerts: list[str] = []
        for item in dispatched:
            if isinstance(item, dict):
                sig_key = f"{item.get('symbol')}:{item.get('strategy_id')}:{item.get('side')}:{item.get('entry_price')}"
                if sig_key not in self._alerted_keys:
                    self._alerted_keys.add(sig_key)
                    new_alerts.append(
                        f"• *{item.get('symbol')}* (`{item.get('strategy_id')}` | `{item.get('side')}`) "
                        f"Entry `{item.get('entry_price')}` SL `{item.get('stop_price')}`"
                    )

        if notify_telegram and new_alerts:
            msg = (
                "*[PAPER_ONLY] LIVE SCREENER SIGNALS (3I/5S/11O)*\n"
                f"*Time:* `{now.strftime('%H:%M:%S IST')}` | *New:* `{len(new_alerts)}`\n"
                + "\n".join(new_alerts[:8])
            )
            self.notifier.send_markdown(msg)

        result = {
            "mode": "PAPER_ONLY",
            "last_run_ist": now.isoformat(),
            "scanned_symbols": scanned_count or len(candles_map),
            "bullish_3_to_6": len(bull_hits),
            "bearish_3_to_6": len(bear_hits),
            "dispatched_count": len(dispatched),
            "new_alerts_sent": len(new_alerts) if notify_telegram else 0,
            "dispatched_signals": dispatched[:25],
            "auto_paper": auto_paper_res,
        }
        self.latest_live = result
        return result

    def run_eod_summary_if_due(self, now_ist: datetime | None = None, force: bool = False) -> bool:
        now = now_ist or datetime.now(IST)
        day_key = now.date().isoformat()
        if not force and (now.weekday() >= 5 or now.time() < time(15, 35) or self._last_eod_summary_date == day_key):
            return False
        report = build_full_day_workflow_report(
            desk=self.desk,
            trade_date=date.fromisoformat(day_key),
            premarket_news=self.latest_premarket.get("picks") or [],
            executed_trades=list(getattr(self.auto_executor, "closed_history", []) or []),
            notifier=self.notifier,
            notify_telegram=True,
        )
        self._last_eod_summary_date = day_key
        return bool(report)

    def _handle_command(self, text: str) -> str:
        cmd = text.split()[0].lower().split("@")[0]
        now_str = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")
        if cmd == "/status":
            open_cnt = len(getattr(self.auto_executor, "open_positions", {}) or {})
            closed_cnt = len(getattr(self.auto_executor, "closed_history", []) or [])
            return (
                f"*[PAPER_ONLY] NODE709 STATUS*\n"
                f"*Time:* `{now_str}`\n"
                f"*Premarket Picks:* `{self.latest_premarket.get('picks_count', 0)}`\n"
                f"*Open Paper Positions:* `{open_cnt}` | *Closed Today:* `{closed_cnt}`"
            )
        if cmd == "/premarket":
            rep = self.run_premarket_cycle(force_telegram=False)
            return self.format_premarket_summary(rep)
        if cmd == "/scan":
            res = self.run_live_cycle(notify_telegram=False)
            ap = res.get("auto_paper") or {}
            return (
                f"*[PAPER_ONLY] LIVE SCAN & AUTO-EXEC*\n"
                f"*3-to-6%:* `+{res['bullish_3_to_6']}` / `-{res['bearish_3_to_6']}` | "
                f"*Opened:* `{ap.get('opened_count', 0)}` | *Squared Off:* `{ap.get('squared_off_count', 0)}`"
            )
        if cmd == "/positions":
            positions = (getattr(self.auto_executor, "open_positions", {}) or {}).values()
            rows = [f"• *{p.symbol}* (`{p.side}` `{p.bucket}`) Qty `{p.quantity}` @ `₹{p.entry_price}` SL `₹{p.stop_loss}`" for p in positions]
            return "*[PAPER_ONLY] OPEN POSITIONS*\n" + ("\n".join(rows) if rows else "No open paper positions.")
        if cmd == "/squareoff":
            if self.auto_executor is not None:
                ticks = {
                    sym.upper(): {"ltp": rows[-1].get("close") or rows[-1].get("Close")}
                    for sym, rows in (getattr(self.scanner, "candles_by_symbol", None) or {}).items()
                    if rows
                }
                closed = self.auto_executor.force_squareoff_all(market_ticks=ticks, reason="TELEGRAM_MANUAL_SQUAREOFF")
                return f"*[PAPER_ONLY]* Squared off `{len(closed)}` open positions."
            return "*[PAPER_ONLY]* Executor unavailable."
        if cmd == "/news":
            picks = self.latest_premarket.get("picks") or []
            if not picks:
                rep = self.run_premarket_cycle(force_telegram=False)
                picks = rep.get("picks") or []
            if not picks:
                return "*[PAPER_ONLY]* No NSE news stock picks right now."
            return "*[PAPER_ONLY] NSE NEWS PICKS*\n" + "\n".join(
                f"• [{p.get('bias')}] *{', '.join(p.get('matched_symbols') or ['MARKET'])}*: {str(p.get('title', ''))[:95]}"
                for p in picks[:6]
            )
        if cmd == "/eod":
            self.run_eod_summary_if_due(force=True)
            return "*[PAPER_ONLY]* EOD summary triggered."
        return "Commands: `/status`, `/premarket`, `/scan`, `/positions`, `/squareoff`, `/news`, `/eod`"

    def poll_telegram_once(self, long_poll_timeout: int = 8) -> int:
        if not self.bot_token:
            return 0
        url = (
            f"https://api.telegram.org/bot{self.bot_token}/getUpdates"
            f"?offset={self.tg_offset}&timeout={long_poll_timeout}"
        )
        try:
            data = _http_get_json(url, timeout_sec=float(long_poll_timeout + 5))
        except Exception:
            return 0
        if not data.get("ok"):
            return 0

        handled = 0
        for upd in data.get("result", []):
            upd_id = int(upd.get("update_id", 0))
            if upd_id >= self.tg_offset:
                self.tg_offset = upd_id + 1
            msg = upd.get("message") or upd.get("edited_message") or {}
            chat_id = str((msg.get("chat") or {}).get("id", ""))
            text = str(msg.get("text") or "").strip()
            if not text or not chat_id:
                continue
            if self.allowed_chat_id and chat_id != self.allowed_chat_id:
                continue
            reply = self._handle_command(text)
            if reply and self.notifier.send_markdown(reply):
                handled += 1
        return handled


async def run_automation_loop(
    engine: Node709AutomationEngine,
    *,
    premarket_interval_sec: int = 300,
    live_interval_sec: int = 60,
    poll_enabled: bool = True,
) -> None:
    last_scan_ts = 0.0
    while True:
        now = datetime.now(IST)
        mono = asyncio.get_running_loop().time()

        if poll_enabled and engine.bot_token:
            await asyncio.to_thread(engine.poll_telegram_once, 6)

        if engine.is_premarket_window(now):
            if mono - last_scan_ts >= premarket_interval_sec:
                last_scan_ts = mono
                await asyncio.to_thread(engine.run_premarket_cycle, now_ist=now)
        elif engine.is_live_scan_window(now):
            if mono - last_scan_ts >= live_interval_sec:
                last_scan_ts = mono
                await asyncio.to_thread(engine.run_live_cycle, now_ist=now, notify_telegram=True, auto_execute_paper=True)
        else:
            await asyncio.to_thread(engine.run_eod_summary_if_due, now)
            next_wake = datetime.combine(
                now.date() if (now.weekday() < 5 and now.time() < time(7, 0)) else (
                    now.date() + timedelta(days=(3 if now.weekday() == 4 else (2 if now.weekday() == 5 else 1)))
                ),
                time(7, 0),
                tzinfo=IST,
            )
            sleep_sec = max(5.0, min(30.0, (next_wake - now).total_seconds()))
            await asyncio.sleep(sleep_sec)
            continue

        await asyncio.sleep(2.0)


router = APIRouter(prefix="/api/v7/automation", tags=["node709-automation"])
_engine_ref: Node709AutomationEngine | None = None


class PremarketRunReq(BaseModel):
    force_telegram: bool = True
    min_news_score: str = "15.00"
    top_n: int = 10


class LiveRunReq(BaseModel):
    symbols: list[str] = Field(default_factory=list)
    notify_telegram: bool = True
    auto_execute_paper: bool = True


def bind_engine(engine: Node709AutomationEngine) -> None:
    global _engine_ref
    _engine_ref = engine


def _require_engine() -> Node709AutomationEngine:
    if _engine_ref is None:
        raise HTTPException(status_code=503, detail="Automation engine not initialized")
    return _engine_ref


def verify_admin_header(x_admin_token: str = Header(default="")) -> None:
    expected = os.getenv("PAPER_ADMIN_TOKEN", "")
    if not expected or not hmac.compare_digest(x_admin_token, expected):
        raise HTTPException(status_code=401, detail="Unauthorized")


@router.get("/status", dependencies=[Depends(verify_admin_header)])
def automation_status() -> dict[str, Any]:
    eng = _require_engine()
    return {
        "mode": "PAPER_ONLY",
        "now_ist": datetime.now(IST).isoformat(),
        "telegram_enabled": eng.notifier.enabled,
        "premarket": eng.latest_premarket,
        "live": eng.latest_live,
    }


@router.post("/premarket/run", dependencies=[Depends(verify_admin_header)])
def trigger_premarket(req: PremarketRunReq) -> dict[str, Any]:
    eng = _require_engine()
    return eng.run_premarket_cycle(
        force_telegram=req.force_telegram,
        min_news_score=Decimal(req.min_news_score),
        top_n=req.top_n,
    )


@router.post("/live/run", dependencies=[Depends(verify_admin_header)])
def trigger_live(req: LiveRunReq) -> dict[str, Any]:
    eng = _require_engine()
    return eng.run_live_cycle(
        symbols=req.symbols or None,
        notify_telegram=req.notify_telegram,
        auto_execute_paper=req.auto_execute_paper,
    )


@router.post("/telegram/poll-once", dependencies=[Depends(verify_admin_header)])
def trigger_poll_once() -> dict[str, Any]:
    eng = _require_engine()
    handled = eng.poll_telegram_once(long_poll_timeout=2)
    return {"mode": "PAPER_ONLY", "handled_updates": handled, "offset": eng.tg_offset}
