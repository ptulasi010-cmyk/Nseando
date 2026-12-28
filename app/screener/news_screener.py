"""Pre-market news sentiment screener (deterministic keyword scoring)."""
from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
from typing import Dict, Iterable, List, Set


class NewsSentiment(str, Enum):
    BULLISH = "BULLISH"
    BEARISH = "BEARISH"
    NEUTRAL = "NEUTRAL"


@dataclass(frozen=True)
class NewsItem:
    symbol: str
    headline: str
    source: str = "RSS"


@dataclass(frozen=True)
class ScoredNews:
    symbol: str
    headline: str
    sentiment: NewsSentiment
    score: Decimal


BULLISH_TERMS: Set[str] = {
    "beat", "surge", "order win", "approval", "upgrade", "profit jump",
    "dividend", "buyback", "expansion", "record revenue", "breakout",
}
BEARISH_TERMS: Set[str] = {
    "miss", "plunge", "penalty", "downgrade", "loss", "fraud",
    "recall", "default", "lawsuit", "block deal sell", "guidance cut",
}


def _term_present(term: str, text: str) -> bool:
    """Whole-word match, so a term inside a longer word cannot flip the sentiment.

    Substring matching scored "ITC beaten down on weak demand" as BULLISH because "beat"
    sits inside "beaten". Terms may be phrases ("order win"), so each is matched as a
    sequence of words with no letters or digits touching either edge.
    """
    pattern = r"(?<![a-z0-9])" + re.escape(term.lower()) + r"(?![a-z0-9])"
    return re.search(pattern, text) is not None


class NewsScreener:
    def score_item(self, item: NewsItem) -> ScoredNews:
        text = item.headline.lower()
        hits = Decimal("0")
        for term in BULLISH_TERMS:
            if _term_present(term, text):
                hits += Decimal("1.0")
        for term in BEARISH_TERMS:
            if _term_present(term, text):
                hits -= Decimal("1.0")

        if hits > Decimal("0"):
            sentiment = NewsSentiment.BULLISH
        elif hits < Decimal("0"):
            sentiment = NewsSentiment.BEARISH
        else:
            sentiment = NewsSentiment.NEUTRAL

        return ScoredNews(
            symbol=item.symbol.upper(),
            headline=item.headline,
            sentiment=sentiment,
            score=hits.quantize(Decimal("0.01")),
        )

    def scan(self, items: Iterable[NewsItem]) -> Dict[str, List[ScoredNews]]:
        grouped: Dict[str, List[ScoredNews]] = {}
        for item in items:
            scored = self.score_item(item)
            grouped.setdefault(scored.symbol, []).append(scored)
        return grouped
