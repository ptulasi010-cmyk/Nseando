from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Callable, Iterable
from zoneinfo import ZoneInfo

from alpha_screener import BlockDealDecision, evaluate_clean_block_absorption
from backtest_engine import OhlcvBar, run_intraday_backtest
from band_screener import (
    BandMover,
    build_market_bar_context,
    scan_bearish_3_to_6_pct,
    scan_bullish_3_to_6_pct,
)
from news_stock_scanner import GlobalLocalNewsStockScanner, NewsHeadline
from strategies_registry import STRATEGY_REGISTRY, scan_all_19_strategies
from telegram_notifier import TelegramPaperNotifier

IST = ZoneInfo("Asia/Kolkata")


@dataclass(frozen=True, slots=True)
class UnifiedStockCandidate:
    symbol: str
    sector: str
    composite_score: Decimal
    recommended_side: str
    top_strategy_id: str
    top_strategy_bucket: str
    matched_strategies: tuple[dict[str, str], ...]
    band_screener: dict[str, Any] | None
    alpha_gate: dict[str, Any]
    news_hits: tuple[dict[str, Any], ...]
    backtest_90d: dict[str, Any]


def _bars_from_candles(candles: list[dict[str, Any]], *, default_source: str = "NON_REAL_SYNTHETIC") -> list[OhlcvBar]:
    bars: list[OhlcvBar] = []
    for row in candles:
        ts_raw = row.get("ts") or row.get("timestamp")
        dt = datetime.fromisoformat(str(ts_raw).strip())
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=IST)
        else:
            dt = dt.astimezone(IST)
        src = str(row.get("data_source") or default_source).strip()
        bars.append(
            OhlcvBar(
                ts=dt,
                open=Decimal(str(row["open"])),
                high=Decimal(str(row["high"])),
                low=Decimal(str(row["low"])),
                close=Decimal(str(row["close"])),
                volume=int(float(row.get("volume", 0))),
                data_source=src,
            )
        )
    return bars


def _filter_last_90_days(bars: list[OhlcvBar]) -> list[OhlcvBar]:
    if not bars:
        return []
    cutoff = bars[-1].ts - timedelta(days=90)
    return [b for b in bars if b.ts >= cutoff]


class UnifiedStockSelector:
    """Selects NIFTY 200 stocks meeting 19-strategy rules, all screeners, and 90-day backtest checks."""

    def __init__(
        self,
        *,
        news_scanner: GlobalLocalNewsStockScanner | None = None,
        notifier: TelegramPaperNotifier | None = None,
    ) -> None:
        self.notifier = notifier or TelegramPaperNotifier()
        self.news_scanner = news_scanner or GlobalLocalNewsStockScanner(notifier=self.notifier)

    def select_stocks(
        self,
        *,
        candles_by_symbol: dict[str, list[dict[str, Any]]],
        news_min_score: Decimal = Decimal("15.00"),
        require_news: bool = False,
        require_band_screener: bool = False,
        require_alpha_gate: bool = False,
        min_90d_trades: int = 0,
        min_90d_win_rate: float = 0.0,
        min_90d_profit_factor: float = 0.0,
        breadth_adv_dec_ratio: Decimal = Decimal("1.50"),
        block_deal_meta: dict[str, dict[str, Any]] | None = None,
        data_source_label: str = "NON_REAL_SYNTHETIC",
        notify_telegram: bool = False,
        top_n: int = 10,
    ) -> dict[str, Any]:
        norm_candles = {k.strip().upper(): v for k, v in candles_by_symbol.items() if v}

        # 1. Run Global + Local News Stock Scanner
        news_report = self.news_scanner.scan(min_score=news_min_score, limit=50)
        news_by_symbol: dict[str, list[NewsHeadline]] = {}
        news_by_sector: dict[str, list[NewsHeadline]] = {}
        for hl in news_report.stock_picks:
            for s in hl.matched_symbols:
                news_by_symbol.setdefault(s, []).append(hl)
            for sec in hl.matched_sectors:
                news_by_sector.setdefault(sec, []).append(hl)

        # 2. Run Bullish (+3%..+6%) and Bearish (-6%..-3%) Band Screeners
        bull_movers = scan_bullish_3_to_6_pct(norm_candles)
        bear_movers = scan_bearish_3_to_6_pct(norm_candles)
        band_map: dict[str, BandMover] = {}
        for m in bull_movers + bear_movers:
            band_map[m.symbol] = m

        # 3. Evaluate every symbol across 19 Strategies + Alpha Gate + 90-Day Backtest
        candidates: list[UnifiedStockCandidate] = []
        rejected_summary: dict[str, str] = {}
        block_meta = {k.strip().upper(): v for k, v in (block_deal_meta or {}).items()}

        for sym, raw_candles in sorted(norm_candles.items()):
            ctx = build_market_bar_context(sym, raw_candles, breadth_adv_dec_ratio=breadth_adv_dec_ratio)

            # A. 19 Strategies Check
            strat_hits = scan_all_19_strategies(ctx)
            if not strat_hits:
                rejected_summary[sym] = "NO_19_STRATEGY_MATCH"
                continue

            # B. Band Screener Check
            mover = band_map.get(sym)
            if require_band_screener and mover is None:
                rejected_summary[sym] = "FAILED_3_TO_6_BAND_SCREENER"
                continue

            # C. News Check (direct symbol hit or sector catalyst hit)
            sym_news = news_by_symbol.get(sym, []) + [
                h for h in news_by_sector.get(ctx.sector, []) if sym not in h.matched_symbols
            ]
            if require_news and not sym_news:
                rejected_summary[sym] = "NO_GLOBAL_OR_LOCAL_NEWS_MATCH"
                continue

            # D. Alpha Screener (Clean Block Absorption Gate)
            bmeta = block_meta.get(sym, {})
            alpha_dec: BlockDealDecision = evaluate_clean_block_absorption(
                symbol=sym,
                timestamp=ctx.timestamp,
                block_price=Decimal(str(bmeta.get("block_price", ctx.vwap))),
                stake_cleared_cleanly=bool(bmeta.get("stake_cleared_cleanly", True)),
                ltp=ctx.ltp,
                orb_15m_high=ctx.orb_15m_high,
                vwap=ctx.vwap,
                rvol=ctx.rvol,
            )
            if require_alpha_gate and not alpha_dec.allow_trade:
                rejected_summary[sym] = f"FAILED_ALPHA_GATE:{alpha_dec.reason}"
                continue

            # Align strategy direction with band mover if present
            aligned_hits = strat_hits
            if mover is not None:
                expected_side = "BUY" if mover.direction == "BULLISH_3_TO_6" else "SELL"
                side_filtered = [h for h in strat_hits if h["side"] == expected_side]
                if side_filtered:
                    aligned_hits = side_filtered

            top_hit = aligned_hits[0]
            top_strat_id = top_hit["strategy_id"]

            # E. 90-Day Historical Backtest Verification on the matched strategy
            ohlcv_90d = _filter_last_90_days(_bars_from_candles(raw_candles, default_source=data_source_label))
            lookback_len = min(20, max(2, len(ohlcv_90d) // 4)) if len(ohlcv_90d) >= 4 else 2
            bt_report = run_intraday_backtest(
                symbol=sym,
                bars=ohlcv_90d,
                strategy_id=top_strat_id,
                lookback=lookback_len,
            )
            metrics = bt_report["metrics"]
            bt_trades = int(metrics.get("trades") or 0)
            bt_win_rate = float(metrics.get("win_rate") or 0.0)
            bt_pf = float(metrics.get("profit_factor") or 0.0)
            bt_net_pnl = Decimal(str(metrics.get("net_pnl_inr") or "0.00"))

            if bt_trades < min_90d_trades:
                rejected_summary[sym] = f"90D_TRADES_BELOW_MIN({bt_trades}<{min_90d_trades})"
                continue
            if bt_trades > 0 and bt_win_rate < min_90d_win_rate:
                rejected_summary[sym] = f"90D_WIN_RATE_BELOW_MIN({bt_win_rate}<{min_90d_win_rate})"
                continue
            if bt_trades > 0 and metrics.get("profit_factor") is not None and bt_pf < min_90d_profit_factor:
                rejected_summary[sym] = f"90D_PROFIT_FACTOR_BELOW_MIN({bt_pf}<{min_90d_profit_factor})"
                continue

            # Composite ranking score combining 19-strategy count, band screener, alpha gate, news, and 90d results
            score = Decimal(len(aligned_hits)) * Decimal("15.0")
            if mover is not None:
                score += Decimal("20.0") + abs(mover.pct_change)
            if alpha_dec.allow_trade:
                score += Decimal("15.0")
            if sym_news:
                best_news = max(n.score for n in sym_news)
                score += (best_news * Decimal("0.25"))
            if bt_net_pnl > Decimal("0"):
                score += Decimal("15.0")
            score += Decimal(str(bt_win_rate * 10.0))
            score = score.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

            candidates.append(
                UnifiedStockCandidate(
                    symbol=sym,
                    sector=ctx.sector,
                    composite_score=score,
                    recommended_side=top_hit["side"],
                    top_strategy_id=top_strat_id,
                    top_strategy_bucket=top_hit["bucket"],
                    matched_strategies=tuple(aligned_hits),
                    band_screener=(
                        {
                            "direction": mover.direction,
                            "pct_change": str(mover.pct_change),
                            "current_price": str(mover.current_price),
                            "session_volume": mover.session_volume,
                        }
                        if mover is not None
                        else None
                    ),
                    alpha_gate={
                        "allow_trade": alpha_dec.allow_trade,
                        "reason": alpha_dec.reason,
                        "stop_price": str(alpha_dec.stop_price),
                    },
                    news_hits=tuple(
                        {
                            "title": n.title,
                            "scope": n.source_scope,
                            "bias": n.bias,
                            "score": str(n.score),
                        }
                        for n in sym_news[:3]
                    ),
                    backtest_90d={
                        "strategy_id": top_strat_id,
                        "data_source": bt_report["data_source"],
                        "label": bt_report["label"],
                        "bars": bt_report["bars"],
                        "trades": bt_trades,
                        "win_rate": metrics.get("win_rate"),
                        "profit_factor": metrics.get("profit_factor"),
                        "net_pnl_inr": metrics.get("net_pnl_inr"),
                        "expectancy_inr": metrics.get("expectancy_inr"),
                        "max_drawdown_pct": metrics.get("max_drawdown_pct"),
                        "disclaimer": bt_report["disclaimer"],
                    },
                )
            )

        candidates.sort(key=lambda c: c.composite_score, reverse=True)
        selected = candidates[:top_n]

        telegram_sent = False
        if notify_telegram and selected:
            telegram_sent = self.notifier.notify_unified_stock_picks(selected)

        return {
            "mode": "PAPER_ONLY",
            "selected_count": len(selected),
            "telegram_sent": telegram_sent,
            "news_summary": {
                "global_headlines": news_report.global_count,
                "local_headlines": news_report.local_count,
                "news_stock_picks": len(news_report.stock_picks),
            },
            "band_screener_summary": {
                "bullish_3_to_6_count": len(bull_movers),
                "bearish_3_to_6_count": len(bear_movers),
            },
            "selected_stocks": [
                {
                    "symbol": c.symbol,
                    "sector": c.sector,
                    "composite_score": str(c.composite_score),
                    "recommended_side": c.recommended_side,
                    "top_strategy_id": c.top_strategy_id,
                    "top_strategy_bucket": c.top_strategy_bucket,
                    "matched_19_strategies_count": len(c.matched_strategies),
                    "matched_19_strategies": list(c.matched_strategies),
                    "band_screener": c.band_screener,
                    "alpha_gate": c.alpha_gate,
                    "news_hits": list(c.news_hits),
                    "backtest_90d": c.backtest_90d,
                }
                for c in selected
            ],
            "rejected": rejected_summary,
        }
