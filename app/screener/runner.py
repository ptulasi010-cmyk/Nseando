"""Unified screener pipeline combining Band, Alpha, and News screeners."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Iterable, List

from .alpha_screener import AlphaCandidate, AlphaMomentumScreener, AlphaSnapshot
from .band_screener import BandCandidate, BandScreener, BandSnapshot
from .news_screener import NewsItem, NewsScreener, ScoredNews


@dataclass(frozen=True)
class ScreenerReport:
    band_candidates: List[BandCandidate]
    alpha_candidates: List[AlphaCandidate]
    news_by_symbol: Dict[str, List[ScoredNews]]


class ScreenerPipeline:
    def __init__(
        self,
        band_screener: BandScreener | None = None,
        alpha_screener: AlphaMomentumScreener | None = None,
        news_screener: NewsScreener | None = None,
    ) -> None:
        self.band = band_screener or BandScreener()
        self.alpha = alpha_screener or AlphaMomentumScreener()
        self.news = news_screener or NewsScreener()

    def run(
        self,
        band_snapshots: Iterable[BandSnapshot],
        alpha_snapshots: Iterable[AlphaSnapshot],
        news_items: Iterable[NewsItem],
    ) -> ScreenerReport:
        return ScreenerReport(
            band_candidates=self.band.scan(band_snapshots),
            alpha_candidates=self.alpha.scan(alpha_snapshots),
            news_by_symbol=self.news.scan(news_items),
        )
