from __future__ import annotations

import json
import os
import urllib.request
from decimal import Decimal
from typing import Mapping


class TelegramPaperNotifier:
    """Non-blocking Telegram alert dispatcher for PAPER_ONLY NSE desk."""

    def __init__(
        self,
        bot_token: str | None = None,
        chat_id: str | None = None,
        timeout_sec: float = 4.0,
    ) -> None:
        self.bot_token = bot_token if bot_token is not None else os.getenv("TELEGRAM_BOT_TOKEN", "")
        self.chat_id = chat_id if chat_id is not None else os.getenv("TELEGRAM_CHAT_ID", "")
        self.timeout_sec = timeout_sec

    @property
    def enabled(self) -> bool:
        return bool(self.bot_token and self.chat_id)

    def send_markdown(self, text: str) -> bool:
        if not self.enabled:
            return False
        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        payload = json.dumps(
            {
                "chat_id": self.chat_id,
                "text": text,
                "parse_mode": "Markdown",
                "disable_web_page_preview": True,
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
                return getattr(resp, "status", 200) == 200
        except Exception:
            return False

    def notify_equity_entry(
        self,
        *,
        bucket: str,
        strategy_id: str,
        symbol: str,
        sector: str,
        side: str,
        regime: str,
        quantity: int,
        notional_value: Decimal,
        entry_price: Decimal,
        stop_price: Decimal,
        rr_targets: Mapping[int, Decimal],
        quota: Mapping[str, int],
    ) -> bool:
        t2 = rr_targets.get(2, entry_price)
        t4 = rr_targets.get(4, entry_price)
        t7 = rr_targets.get(7, entry_price)
        msg = (
            f"*[PAPER_ONLY] {bucket} ENTRY*\n"
            f"*Symbol:* `{symbol}` ({side}) | *Sector:* `{sector}`\n"
            f"*Strategy:* `{strategy_id}` | *Regime:* `{regime}`\n"
            f"*Qty:* `{quantity}` @ `₹{entry_price}` (Notional: `₹{notional_value}`) | *SL:* `₹{stop_price}`\n"
            f"*R:R Targets:* 1:2 `₹{t2}` | 1:4 `₹{t4}` | 1:7 `₹{t7}`\n"
            f"*Daily Quota:* `{quota['total_used']}/{quota['total_cap']}` "
            f"(I:{quota['intraday_used']}/{quota['intraday_cap']}, "
            f"S:{quota['swing_used']}/{quota['swing_cap']}, "
            f"O:{quota['options_used']}/{quota['options_cap']})"
        )
        return self.send_markdown(msg)

    def notify_option_entry(
        self,
        *,
        option_symbol: str,
        lots: int,
        quantity: int,
        entry_premium: Decimal,
        stop_premium: Decimal,
        target_premium: Decimal,
        spread_pct: Decimal,
        iv_pct: Decimal,
        quota: Mapping[str, int],
    ) -> bool:
        msg = (
            f"*[PAPER_ONLY] OPTION BUY*\n"
            f"*Contract:* `{option_symbol}`\n"
            f"*Sizing:* `{lots}` lots (`{quantity}` qty) | *Spread:* `{spread_pct}%` | *IV:* `{iv_pct}%`\n"
            f"*Entry:* `₹{entry_premium}` | *SL (-30%):* `₹{stop_premium}` | *TGT (+60%):* `₹{target_premium}`\n"
            f"*Exits:* SL / TGT / Time-Stop `14:30 IST` (Expiry Cutoff `14:45 IST`)\n"
            f"*Daily Quota:* `{quota['total_used']}/{quota['total_cap']}` "
            f"(O:{quota['options_used']}/{quota['options_cap']})"
        )
        return self.send_markdown(msg)

    def notify_trade_exit(
        self,
        *,
        symbol_or_contract: str,
        exit_reason: str,
        entry_price: Decimal,
        effective_exit_price: Decimal,
        gross_pnl_inr: Decimal,
        charges_and_slippage_inr: Decimal,
        net_pnl_inr: Decimal,
    ) -> bool:
        msg = (
            f"*[PAPER_ONLY] EXIT — {exit_reason}*\n"
            f"*Instrument:* `{symbol_or_contract}`\n"
            f"*Entry:* `₹{entry_price}` -> *Eff. Exit:* `₹{effective_exit_price}`\n"
            f"*Gross:* `₹{gross_pnl_inr}` | *Charges+Slippage:* `₹{charges_and_slippage_inr}`\n"
            f"*Net P&L:* `₹{net_pnl_inr}`"
        )
        return self.send_markdown(msg)

    def notify_block_deal_override(
        self,
        *,
        symbol: str,
        block_price: Decimal,
        entry_price: Decimal,
        stop_price: Decimal,
        rvol: Decimal,
        reason: str,
    ) -> bool:
        msg = (
            f"*[PAPER_ONLY] BLOCK-DEAL ABSORPTION*\n"
            f"*Symbol:* `{symbol}` (BUY) | *Reason:* `{reason}`\n"
            f"*Block Floor:* `₹{block_price}` | *Entry:* `₹{entry_price}` | *SL:* `₹{stop_price}`\n"
            f"*RVOL:* `{rvol}x` (Post-09:30 AM IST ORB + VWAP Reclaim)"
        )
        return self.send_markdown(msg)

    def notify_guard_or_halt(
        self,
        *,
        event_type: str,
        detail: str,
        vix: Decimal | None = None,
        drawdown_pct: Decimal | None = None,
    ) -> bool:
        metrics = ""
        if vix is not None and drawdown_pct is not None:
            metrics = f"\n*India VIX:* `{vix}` | *Nifty DD:* `{drawdown_pct}%`"
        msg = (
            f"*[PAPER_ONLY] {event_type}*\n"
            f"*Detail:* `{detail}`{metrics}"
        )
        return self.send_markdown(msg)

    def notify_daily_summary(
        self,
        *,
        trade_date: str,
        buckets: str,
        gross_pnl_inr: str,
        drag_inr: str,
        net_pnl_inr: str,
        cum_net_pnl_inr: str,
    ) -> bool:
        msg = (
            f"*[PAPER_ONLY] DAILY RESULT — {trade_date}*\n"
            f"*Buckets:* `{buckets}`\n"
            f"*Gross P&L:* `₹{gross_pnl_inr}` | *Charges+Slippage:* `₹{drag_inr}`\n"
            f"*Net Day P&L:* `₹{net_pnl_inr}` | *Cumulative Net:* `₹{cum_net_pnl_inr}`"
        )
        return self.send_markdown(msg)


    def notify_band_screener_hits(
        self,
        *,
        direction: str,
        movers: list[object],
        max_items: int = 10,
    ) -> bool:
        if not movers:
            return False
        lines = [f"*[PAPER_ONLY] {direction} SCREENER ({len(movers)} hits)*"]
        for m in movers[:max_items]:
            sym = getattr(m, "symbol", "")
            pct = getattr(m, "pct_change", "")
            px = getattr(m, "current_price", "")
            vol = getattr(m, "session_volume", 0)
            sign = "+" if str(pct) and not str(pct).startswith("-") else ""
            lines.append(f"• `{sym}`: `{sign}{pct}%` @ `₹{px}` (Vol: `{vol}`)")
        if len(movers) > max_items:
            lines.append(f"_...and {len(movers) - max_items} more_")
        return self.send_markdown("\n".join(lines))

    def notify_strategy_bar_hits(
        self,
        *,
        symbol: str,
        sector: str,
        triggered: list[Mapping[str, str]],
    ) -> bool:
        if not triggered:
            return False
        lines = [f"*[PAPER_ONLY] 19-STRATEGY SCAN — {symbol} ({sector})*"]
        for hit in triggered:
            lines.append(
                f"• `{hit['strategy_id']}` ({hit['bucket']} / {hit['side']}): {hit['reason']}"
            )
        return self.send_markdown("\n".join(lines))


    def notify_news_stock_picks(self, report: object, max_items: int = 10) -> bool:
        picks = list(getattr(report, "stock_picks", []) or [])
        if not picks:
            return False
        lines = [f"*[PAPER_ONLY] GLOBAL + LOCAL NEWS STOCK PICKS ({len(picks)})*"]
        for p in picks[:max_items]:
            syms = ", ".join(getattr(p, "matched_symbols", ()) or ()) or "SECTOR"
            secs = ", ".join(getattr(p, "matched_sectors", ()) or ()) or "GENERAL"
            bias = getattr(p, "bias", "NEUTRAL")
            score = getattr(p, "score", "0")
            scope = getattr(p, "source_scope", "LOCAL")
            title = getattr(p, "title", "")
            lines.append(f"• *[{scope} | {bias} | {score}]* `{syms}` ({secs}): {title}")
        return self.send_markdown("\n".join(lines))


    def notify_unified_stock_picks(self, candidates: list[object], max_items: int = 8) -> bool:
        if not candidates:
            return False
        lines = [f"*[PAPER_ONLY] UNIFIED STOCK PICKS (19-STRAT + SCREENERS + NEWS + 90D) — {len(candidates)}*"]
        for c in candidates[:max_items]:
            sym = getattr(c, "symbol", "")
            sec = getattr(c, "sector", "")
            side = getattr(c, "recommended_side", "BUY")
            strat = getattr(c, "top_strategy_id", "")
            score = getattr(c, "composite_score", "0")
            bt = getattr(c, "backtest_90d", {}) or {}
            wr = bt.get("win_rate")
            pnl = bt.get("net_pnl_inr", "0.00")
            news_cnt = len(getattr(c, "news_hits", ()) or ())
            lines.append(
                f"• `{sym}` ({sec}) *{side}* | Strat: `{strat}` | Score: `{score}` | "
                f"90d P&L: `₹{pnl}` (WR: `{wr}`) | News: `{news_cnt}`"
            )
        return self.send_markdown("\n".join(lines))


    def notify_90d_strategy_leaderboard(self, *, symbol: str, evaluations: list[object]) -> bool:
        if not evaluations:
            return False
        lines = [f"*[PAPER_ONLY] 90-DAY STRATEGY WIN/LOSS & RATING — {symbol}*"]
        for idx, ev in enumerate(evaluations, 1):
            sid = getattr(ev, "strategy_id", "")
            wr = getattr(ev, "win_rate_pct", "0.00")
            lr = getattr(ev, "loss_rate_pct", "0.00")
            rt = getattr(ev, "rating_out_of_5", "1.00")
            pnl = getattr(ev, "net_pnl_inr", "0.00")
            lines.append(f"{idx}. `{sid}`: Win `{wr}%` | Loss `{lr}%` | Rating `{rt}/5` | Net `₹{pnl}`")
        return self.send_markdown("\n".join(lines))
