from __future__ import annotations

import csv
import urllib.request
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Callable

from options_strategy_builder import OptionChainRow

ANGEL_SCRIP_MASTER_URL = (
    "https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json"
)


@dataclass(frozen=True, slots=True)
class AngelOneConfig:
    api_key: str
    client_code: str
    password_or_mpin: str
    totp_secret: str
    paper_only: bool = True


class AngelOneChainAdapter:
    """
    Paper-only Angel One SmartAPI adapter for loading and normalizing option chain rows
    from SmartAPI feed payloads, JSON dumps, or CSV exports without placing live orders.
    """

    def __init__(
        self,
        config: AngelOneConfig | None = None,
        http_get_json: Callable[[str], object] | None = None,
    ) -> None:
        self.config = config
        self._http_get_json = http_get_json or self._default_http_get_json

    @staticmethod
    def _default_http_get_json(url: str) -> object:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "Mozilla/5.0 (Nifty200PaperTrader/5.5)"},
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            import json
            return json.loads(resp.read().decode("utf-8"))

    def fetch_scrip_master(self, url: str = ANGEL_SCRIP_MASTER_URL) -> list[dict]:
        data = self._http_get_json(url)
        if not isinstance(data, list):
            raise ValueError("Expected list payload from Angel One scrip master")
        return [row for row in data if isinstance(row, dict)]

    @staticmethod
    def select_expiry_contracts(
        scrip_rows: list[dict],
        *,
        underlying: str = "NIFTY",
        expiry: str | None = None,
    ) -> list[dict]:
        sym = underlying.upper()
        matched = [
            r for r in scrip_rows
            if str(r.get("name", "")).upper() == sym
            and str(r.get("exch_seg", "")).upper() in {"NFO", "NSE"}
            and str(r.get("instrumenttype", "")).upper() in {"OPTIDX", "OPTFUT", ""}
        ]
        expiries = sorted({str(r.get("expiry", "")).strip() for r in matched if str(r.get("expiry", "")).strip()})
        target_exp = expiry or (expiries[0] if expiries else "")
        if not target_exp:
            return matched
        return [r for r in matched if str(r.get("expiry", "")).strip() == target_exp]

    @staticmethod
    def rows_from_market_quote_payload(quotes: list[dict]) -> list[OptionChainRow]:
        """
        Normalizes SmartAPI Market Data / Option Chain quote dicts into OptionChainRow items.
        Expected fields per quote dict:
          strike (or strikePrice), option_type (CE/PE), oi, openday_oi_change / change_oi,
          iv, bid, ask.
        """
        grouped: dict[Decimal, dict[str, dict]] = {}
        for q in quotes:
            raw_strike = q.get("strike", q.get("strikePrice"))
            if raw_strike is None:
                continue
            strike = Decimal(str(raw_strike))
            opt_type = str(q.get("option_type", q.get("optionType", ""))).upper()
            if opt_type not in {"CE", "PE"}:
                sym_str = str(q.get("tradingsymbol", q.get("symbol", ""))).upper()
                if sym_str.endswith("CE"):
                    opt_type = "CE"
                elif sym_str.endswith("PE"):
                    opt_type = "PE"
                else:
                    continue
            grouped.setdefault(strike, {})[opt_type] = q

        out: list[OptionChainRow] = []
        for strike in sorted(grouped.keys()):
            ce = grouped[strike].get("CE", {})
            pe = grouped[strike].get("PE", {})
            out.append(
                OptionChainRow(
                    strike=strike,
                    ce_oi=int(Decimal(str(ce.get("oi", ce.get("opnInterest", 0))))),
                    ce_change_oi=int(Decimal(str(ce.get("change_oi", ce.get("chgOi", 0))))),
                    ce_iv_pct=Decimal(str(ce.get("iv", "14.80"))),
                    ce_bid=Decimal(str(ce.get("bid", ce.get("bestBidPrice", "0.00")))),
                    ce_ask=Decimal(str(ce.get("ask", ce.get("bestAskPrice", "0.00")))),
                    pe_bid=Decimal(str(pe.get("bid", pe.get("bestBidPrice", "0.00")))),
                    pe_ask=Decimal(str(pe.get("ask", pe.get("bestAskPrice", "0.00")))),
                    pe_iv_pct=Decimal(str(pe.get("iv", "14.80"))),
                    pe_change_oi=int(Decimal(str(pe.get("change_oi", pe.get("chgOi", 0))))),
                    pe_oi=int(Decimal(str(pe.get("oi", pe.get("opnInterest", 0))))),
                )
            )
        return out

    @staticmethod
    def export_rows_to_csv(rows: list[OptionChainRow], out_csv: str | Path) -> Path:
        path = Path(out_csv)
        path.parent.mkdir(parents=True, exist_ok=True)
        fieldnames = [
            "strike",
            "ce_oi",
            "ce_change_oi",
            "ce_iv_pct",
            "ce_bid",
            "ce_ask",
            "pe_bid",
            "pe_ask",
            "pe_iv_pct",
            "pe_change_oi",
            "pe_oi",
        ]
        with path.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=fieldnames)
            writer.writeheader()
            for r in rows:
                writer.writerow(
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
                )
        return path

    def save_option_chain_snapshot(
        self,
        *,
        quotes: list[dict],
        underlying: str = "NIFTY",
        data_feeds_dir: str | Path = "data_feeds",
    ) -> Path:
        rows = self.rows_from_market_quote_payload(quotes)
        out_path = Path(data_feeds_dir) / f"angel_one_{underlying.lower()}_option_chain.csv"
        return self.export_rows_to_csv(rows, out_path)
