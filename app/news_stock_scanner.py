from __future__ import annotations

import re
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from email.utils import parsedate_to_datetime
from typing import Callable, Iterable
from zoneinfo import ZoneInfo

from strategies_registry import SECTOR_MAP
from telegram_notifier import TelegramPaperNotifier

IST = ZoneInfo("Asia/Kolkata")

DEFAULT_GLOBAL_FEEDS: tuple[str, ...] = (
    "https://feeds.finance.yahoo.com/rss/2.0/headline?s=%5ENSEI,%5EBSESN,%5EGSPC,GC=F,CL=F&region=US&lang=en-US",
    "https://www.cnbc.com/id/100003114/device/rss/rss.html",
)

DEFAULT_LOCAL_FEEDS: tuple[str, ...] = (
    "https://www.moneycontrol.com/rss/latestnews.xml",
    "https://www.moneycontrol.com/rss/economy.xml",
    "https://b2b.economictimes.indiatimes.com/rss/topstories",
    "https://nsearchives.nseindia.com/content/RSS/Financial_Results.xml",
)

SYMBOL_ALIASES: dict[str, tuple[str, ...]] = {
    "RELIANCE": ("RELIANCE", "RIL", "MUKESH AMBANI", "JIO"),
    "TCS": ("TCS", "TATA CONSULTANCY"),
    "INFY": ("INFY", "INFOSYS"),
    "HDFCBANK": ("HDFCBANK", "HDFC BANK"),
    "ICICIBANK": ("ICICIBANK", "ICICI BANK"),
    "SBIN": ("SBIN", "STATE BANK OF INDIA", "SBI"),
    "AXISBANK": ("AXISBANK", "AXIS BANK"),
    "KOTAKBANK": ("KOTAKBANK", "KOTAK MAHINDRA BANK", "KOTAK BANK"),
    "WIPRO": ("WIPRO",),
    "HCLTECH": ("HCLTECH", "HCL TECH", "HCL TECHNOLOGIES"),
    "TECHM": ("TECHM", "TECH MAHINDRA"),
    "SUNPHARMA": ("SUNPHARMA", "SUN PHARMA"),
    "CIPLA": ("CIPLA",),
    "DRREDDY": ("DRREDDY", "DR REDDY", "DR. REDDY"),
    "LUPIN": ("LUPIN",),
    "TATAMOTORS": ("TATAMOTORS", "TATA MOTORS"),
    "M&M": ("M&M", "MAHINDRA & MAHINDRA", "MAHINDRA"),
    "MARUTI": ("MARUTI", "MARUTI SUZUKI"),
    "BAJAJ-AUTO": ("BAJAJ-AUTO", "BAJAJ AUTO"),
    "ONGC": ("ONGC",),
    "BPCL": ("BPCL",),
    "IOC": ("IOC", "INDIAN OIL"),
    "ITCHOTELS": ("ITCHOTELS", "ITC HOTELS"),
    "INDHOTEL": ("INDHOTEL", "INDIAN HOTELS", "TAJ HOTELS"),
}

SECTOR_KEYWORDS: dict[str, tuple[str, ...]] = {
    "BANKING": ("RBI", "REPO RATE", "NIM", "CREDIT GROWTH", "NPA", "BANKING", "BFSI", "FED", "TREASURY"),
    "IT": ("IT SPENDING", "AI DEALS", "US TECH", "NASDAQ", "OUTSOURCING", "H1B", "SOFTWARE"),
    "ENERGY": ("CRUDE", "BRENT", "WTI", "OPEC", "OIL", "REFINING", "GAS"),
    "PHARMA": ("USFDA", "FDA", "ANDA", "DRUG", "PHARMA", "CLINICAL"),
    "AUTO": ("EV", "AUTO SALES", "VEHICLE", "TWO-WHEELER", "EXPORTS", "TARIFF"),
    "HOSPITALITY": ("OCCUPANCY", "ARR", "HOSPITALITY", "HOTELS", "TOURISM"),
}

BULLISH_WORDS: tuple[str, ...] = (
    "SURGE", "RALLY", "GAIN", "JUMP", "BEAT", "RECORD", "ORDER WIN", "CONTRACT",
    "APPROVAL", "UPGRADE", "BUYBACK", "DIVIDEND", "STRONG", "GROWTH", "RECLAIM",
)

BEARISH_WORDS: tuple[str, ...] = (
    "FALL", "DROP", "SLUMP", "PLUNGE", "MISS", "LOSS", "WARNING", "PROBE",
    "DOWNGRADE", "BAN", "TARIFF", "STRIKE", "DEFAULT", "SELLOFF", "WEAK",
)


@dataclass(frozen=True, slots=True)
class NewsHeadline:
    title: str
    link: str
    source_scope: str  # "GLOBAL" or "LOCAL"
    feed_url: str
    published_ist: str
    matched_symbols: tuple[str, ...]
    matched_sectors: tuple[str, ...]
    bias: str  # "BULLISH", "BEARISH", or "NEUTRAL"
    score: Decimal


@dataclass
class NewsScanReport:
    scanned_at_ist: str
    global_count: int
    local_count: int
    stock_picks: list[NewsHeadline] = field(default_factory=list)
    all_headlines: list[NewsHeadline] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def _default_xml_fetcher(url: str, timeout_sec: float = 5.0) -> str:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; Nifty200PaperTrader/7.0.8)",
            "Accept": "application/rss+xml, application/xml, text/xml, */*",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
        return resp.read().decode("utf-8", errors="replace")


def parse_rss_items(xml_text: str, source_scope: str, feed_url: str) -> list[tuple[str, str, str, str]]:
    """Return list of (title, link, published_ist, scope_and_feed) tuples from RSS/Atom XML."""
    root = ET.fromstring(xml_text)
    rows: list[tuple[str, str, str, str]] = []
    now_str = datetime.now(IST).strftime("%Y-%m-%d %H:%M IST")

    # RSS 2.0 <item>
    for item in root.findall(".//item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        pub_raw = (item.findtext("pubDate") or "").strip()
        pub_ist = now_str
        if pub_raw:
            try:
                dt = parsedate_to_datetime(pub_raw)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                pub_ist = dt.astimezone(IST).strftime("%Y-%m-%d %H:%M IST")
            except Exception:
                pub_ist = pub_raw
        if title:
            rows.append((title, link, pub_ist, f"{source_scope}:{feed_url}"))

    # Atom <entry>
    if not rows:
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        for entry in root.findall(".//atom:entry", ns):
            title = (entry.findtext("atom:title", namespaces=ns) or "").strip()
            link_el = entry.find("atom:link", ns)
            link = (link_el.attrib.get("href", "") if link_el is not None else "").strip()
            if title:
                rows.append((title, link, now_str, f"{source_scope}:{feed_url}"))

    return rows


def _word_present(word: str, text: str) -> bool:
    """Whole-word match against an upper-cased headline.

    Delegates to the shared screener matcher so the desk has one definition of a keyword hit.
    """
    from screener.news_screener import _term_present

    return _term_present(word, text.lower())


def score_headline_for_stocks(
    title: str,
    *,
    link: str = "",
    source_scope: str = "LOCAL",
    feed_url: str = "",
    published_ist: str = "",
    watchlist: Iterable[str] | None = None,
) -> NewsHeadline:
    upper = re.sub(r"\s+", " ", title.upper()).strip()
    allowed_syms = {s.strip().upper() for s in watchlist} if watchlist is not None else None

    matched_syms: list[str] = []
    for sym, aliases in SYMBOL_ALIASES.items():
        if allowed_syms is not None and sym not in allowed_syms:
            continue
        for alias in aliases:
            pattern = r"(?<![A-Z0-9&])" + re.escape(alias) + r"(?![A-Z0-9&])"
            if re.search(pattern, upper):
                matched_syms.append(sym)
                break

    matched_sectors: list[str] = []
    for sym in matched_syms:
        sec = SECTOR_MAP.get(sym)
        if sec and sec not in matched_sectors:
            matched_sectors.append(sec)
    for sec, words in SECTOR_KEYWORDS.items():
        if any(w in upper for w in words) and sec not in matched_sectors:
            matched_sectors.append(sec)

    # Whole-word matching through the shared screener (v7.1.7). Substring matching scored
    # "ITC beaten down on weak demand" as BULLISH because "BEAT" sits inside "BEATEN".
    bull_hits = sum(1 for w in BULLISH_WORDS if _word_present(w, upper))
    bear_hits = sum(1 for w in BEARISH_WORDS if _word_present(w, upper))

    if bull_hits > bear_hits:
        bias = "BULLISH"
    elif bear_hits > bull_hits:
        bias = "BEARISH"
    else:
        bias = "NEUTRAL"

    raw_score = (
        Decimal(len(matched_syms)) * Decimal("35.0")
        + Decimal(len(matched_sectors)) * Decimal("12.0")
        + Decimal(abs(bull_hits - bear_hits)) * Decimal("10.0")
    )
    if source_scope == "GLOBAL" and (matched_syms or matched_sectors):
        raw_score += Decimal("5.0")
    capped_score = min(Decimal("100.00"), raw_score).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    return NewsHeadline(
        title=title.strip(),
        link=link.strip(),
        source_scope=source_scope.upper(),
        feed_url=feed_url,
        published_ist=published_ist or datetime.now(IST).strftime("%Y-%m-%d %H:%M IST"),
        matched_symbols=tuple(matched_syms),
        matched_sectors=tuple(matched_sectors),
        bias=bias,
        score=capped_score,
    )


class GlobalLocalNewsStockScanner:
    """Scans global and local market news feeds and selects stock-relevant news picks."""

    def __init__(
        self,
        *,
        global_feeds: Iterable[str] | None = None,
        local_feeds: Iterable[str] | None = None,
        fetcher: Callable[[str], str] | None = None,
        notifier: TelegramPaperNotifier | None = None,
        watchlist: Iterable[str] | None = None,
    ) -> None:
        self.global_feeds = list(global_feeds) if global_feeds is not None else list(DEFAULT_GLOBAL_FEEDS)
        self.local_feeds = list(local_feeds) if local_feeds is not None else list(DEFAULT_LOCAL_FEEDS)
        self.fetcher = fetcher or _default_xml_fetcher
        self.notifier = notifier or TelegramPaperNotifier()
        self.watchlist = [s.strip().upper() for s in watchlist] if watchlist is not None else None
        self.latest_report: NewsScanReport | None = None

    def scan(self, *, min_score: Decimal = Decimal("20.00"), limit: int = 15) -> NewsScanReport:
        now_ist = datetime.now(IST).strftime("%Y-%m-%d %H:%M IST")
        all_items: list[NewsHeadline] = []
        errors: list[str] = []
        global_count = 0
        local_count = 0

        feed_groups = [("GLOBAL", self.global_feeds), ("LOCAL", self.local_feeds)]
        for scope, urls in feed_groups:
            for url in urls:
                try:
                    xml_data = self.fetcher(url)
                    parsed = parse_rss_items(xml_data, scope, url)
                    if scope == "GLOBAL":
                        global_count += len(parsed)
                    else:
                        local_count += len(parsed)
                    for title, link, pub_ist, _ in parsed:
                        hl = score_headline_for_stocks(
                            title,
                            link=link,
                            source_scope=scope,
                            feed_url=url,
                            published_ist=pub_ist,
                            watchlist=self.watchlist,
                        )
                        all_items.append(hl)
                except Exception as exc:
                    errors.append(f"{scope} feed error ({url}): {exc}")

        stock_picks = [
            h for h in all_items
            if (h.matched_symbols or h.matched_sectors) and h.score >= min_score
        ]
        stock_picks.sort(key=lambda x: x.score, reverse=True)
        stock_picks = stock_picks[:limit]

        report = NewsScanReport(
            scanned_at_ist=now_ist,
            global_count=global_count,
            local_count=local_count,
            stock_picks=stock_picks,
            all_headlines=all_items,
            errors=errors,
        )
        self.latest_report = report
        return report

    def scan_and_notify(self, *, min_score: Decimal = Decimal("20.00"), limit: int = 10) -> dict[str, object]:
        report = self.scan(min_score=min_score, limit=limit)
        sent = False
        if report.stock_picks:
            sent = self.notifier.notify_news_stock_picks(report)
        return {
            "mode": "PAPER_ONLY",
            "scanned_at_ist": report.scanned_at_ist,
            "global_headlines": report.global_count,
            "local_headlines": report.local_count,
            "stock_picks_count": len(report.stock_picks),
            "telegram_sent": sent,
            "errors": report.errors,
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
                for p in report.stock_picks
            ],
        }
