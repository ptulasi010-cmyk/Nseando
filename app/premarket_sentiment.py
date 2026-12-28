"""
Pre-market (07:00-09:00 AM IST) news sentiment & Nifty 200 breadth gate
plus post-09:30 AM IST clean block-deal supply absorption override helper.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, time
from decimal import Decimal, ROUND_HALF_UP
from typing import Iterable
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
POST_OPEN_CUTOFF = time(9, 30)

BLOCK_KEYWORDS = ("block deal", "bulk deal", "stake sale", "offload", "divest")
POS_KEYWORDS = ("upgrade", "order win", "strong demand", "re-rate", "expansion", "beats")
NEG_KEYWORDS = ("downgrade", "fraud", "sebi probe", "default", "weak guidance", "loss widens")
FLOOR_RE = re.compile(r"(?:floor\s*price|at|price\s*of)\s*(?:₹|rs\.?|inr)?\s*(\d+(?:\.\d{1,2})?)", re.I)


@dataclass(frozen=True, slots=True)
class PreMarketHeadline:
    symbol: str
    title: str
    block_cleared: bool = False
    explicit_floor_price: Decimal | None = None


@dataclass(frozen=True, slots=True)
class MarketSentimentGate:
    advances: int
    declines: int
    news_sentiment_score: Decimal = Decimal("0.00")
    min_sentiment: Decimal = Decimal("0.10")
    min_ad_ratio: Decimal = Decimal("1.15")
    has_event_risk_block: bool = False
    block_cleared: bool = False
    block_floor_price: Decimal | None = None

    @property
    def ad_ratio(self) -> Decimal:
        if self.declines <= 0:
            return Decimal("99.00") if self.advances > 0 else Decimal("1.00")
        return (Decimal(self.advances) / Decimal(self.declines)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    @property
    def bullish_breadth(self) -> bool:
        return self.ad_ratio >= self.min_ad_ratio


def evaluate_post_0930_absorption_override(
    *,
    timestamp_ist: datetime,
    ltp: Decimal,
    orb_15m_high: Decimal,
    vwap: Decimal,
    rvol: Decimal,
    gate: MarketSentimentGate,
    min_rvol: Decimal = Decimal("1.30"),
) -> tuple[bool, str]:
    ts = timestamp_ist.astimezone(IST) if timestamp_ist.tzinfo else timestamp_ist.replace(tzinfo=IST)
    if ts.time() < POST_OPEN_CUTOFF:
        return False, "BEFORE_0930_IST"
    if not gate.bullish_breadth:
        return False, "BEARISH_BREADTH"
    if gate.news_sentiment_score < gate.min_sentiment:
        return False, "SENTIMENT_BELOW_THRESHOLD"
    if gate.has_event_risk_block and not gate.block_cleared:
        return False, "BLOCK_OVERHANG_ACTIVE"
    if gate.block_floor_price is not None and ltp <= gate.block_floor_price:
        return False, "AT_OR_BELOW_BLOCK_FLOOR"
    if ltp <= orb_15m_high:
        return False, "BELOW_15M_ORB_HIGH"
    if ltp < vwap:
        return False, "BELOW_VWAP"
    if rvol < min_rvol:
        return False, "RVOL_TOO_LOW"
    return True, "CLEAN_BLOCK_ABSORPTION_CONFIRMED"


def build_gate_from_headlines(
    headlines: Iterable[PreMarketHeadline],
    *,
    advances: int,
    declines: int,
    min_sentiment: Decimal = Decimal("0.10"),
) -> MarketSentimentGate:
    score = Decimal("0.00")
    has_block = False
    cleared = False
    floor_px: Decimal | None = None

    for h in headlines:
        low = h.title.lower()
        if any(k in low for k in BLOCK_KEYWORDS):
            has_block = True
            if h.block_cleared:
                cleared = True
            m = FLOOR_RE.search(h.title)
            floor_px = h.explicit_floor_price or (Decimal(m.group(1)).quantize(Decimal("0.01")) if m else floor_px)
        score += Decimal("0.25") * Decimal(sum(1 for k in POS_KEYWORDS if k in low))
        score -= Decimal("0.35") * Decimal(sum(1 for k in NEG_KEYWORDS if k in low))

    clamped = max(Decimal("-1.00"), min(Decimal("1.00"), score)).quantize(Decimal("0.01"))
    return MarketSentimentGate(
        advances=advances,
        declines=declines,
        news_sentiment_score=clamped,
        min_sentiment=min_sentiment,
        has_event_risk_block=has_block,
        block_cleared=cleared,
        block_floor_price=floor_px,
    )
