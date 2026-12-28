"""
Instrument-master loading and strict NSE equity token mapping.

Tokens are only ever read from a broker instrument master supplied by the operator.
This module never generates, guesses or sequentially numbers tokens. A missing or
ambiguous mapping is reported as a problem and the caller must fail closed.

Expected row fields (Angel One scrip-master style): token, symbol, exch_seg.
Equity symbols use the "<SYMBOL>-EQ" convention, e.g. "RELIANCE-EQ", "M&M-EQ".
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable

REQUIRED_FIELDS = ("token", "symbol", "exch_seg")


def load_instrument_master(path: str | Path) -> list[dict[str, Any]]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError("instrument master must be a JSON list of objects")
    for idx, row in enumerate(data):
        if not isinstance(row, dict):
            raise ValueError(f"row {idx} is not an object")
        missing = [f for f in REQUIRED_FIELDS if f not in row]
        if missing:
            raise ValueError(f"row {idx} missing fields: {missing}")
    return data


def build_equity_token_map(symbols: Iterable[str], rows: Iterable[dict[str, Any]]) -> tuple[dict[str, str], list[str]]:
    """
    Map each symbol to its NSE equity token. Returns (mapping, problems).
    A symbol is mapped only when exactly one NSE "-EQ" row matches it.
    """
    index: dict[str, set[str]] = {}
    for row in rows:
        if str(row.get("exch_seg", "")).strip().upper() != "NSE":
            continue
        sym = str(row.get("symbol", "")).strip().upper()
        if not sym.endswith("-EQ"):
            continue
        index.setdefault(sym[:-3], set()).add(str(row.get("token", "")).strip())

    mapping: dict[str, str] = {}
    problems: list[str] = []
    for raw in symbols:
        key = raw.strip().upper()
        tokens = index.get(key, set())
        if not tokens or "" in tokens:
            problems.append(f"missing NSE equity token for {key}")
        elif len(tokens) > 1:
            problems.append(f"ambiguous NSE equity tokens for {key}: {sorted(tokens)}")
        else:
            mapping[key] = next(iter(tokens))
    return mapping, problems
