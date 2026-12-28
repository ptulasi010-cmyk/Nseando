"""
Complete 200-constituent NSE NIFTY 200 universe list, canonical sector classifier,
and helper utilities to construct token maps for scanners and SmartWebSocketV2 feeds.
"""
from __future__ import annotations

from strategies_registry import SECTOR_MAP

NIFTY_200_SYMBOLS: tuple[str, ...] = (
    # Core large-cap & index leaders (1-40)
    "RELIANCE", "TCS", "HDFCBANK", "ICICIBANK", "BHARTIARTL", "SBIN", "INFY", "LICI", "ITC", "LT",
    "HCLTECH", "SUNPHARMA", "AXISBANK", "KOTAKBANK", "M&M", "BAJFINANCE", "MARUTI", "ULTRACEMCO", "TITAN", "ADANIENT",
    "ADANIPORTS", "NTPC", "POWERGRID", "ONGC", "COALINDIA", "ASIANPAINT", "WIPRO", "BAJAJFINSV", "NESTLEIND", "JSWSTEEL",
    "TATASTEEL", "HINDALCO", "TRENT", "SBILIFE", "HDFCLIFE", "TECHM", "INDUSINDBK", "BAJAJ-AUTO", "CIPLA", "DRREDDY",
    # NIFTY Next 50 & major sector constituents (41-100)
    "EICHERMOT", "GRASIM", "DIVISLAB", "APOLLOHOSP", "BRITANNIA", "HEROMOTOCO", "BPCL", "IOC", "GAIL", "HINDUNILVR",
    "HAVELLS", "PIDILITIND", "DABUR", "GODREJCP", "MARICO", "COLPAL", "BERGEPAINT", "SIEMENS", "ABB", "HAL",
    "BEL", "VBL", "ZOMATO", "JIOFIN", "DLF", "LODHA", "OBEROIRLTY", "PRESTIGE", "PHOENIXLTD", "DMART",
    "IRCTC", "ADANIGREEN", "ADANIPOWER", "ATGL", "JSWENERGY", "NHPC", "PFC", "RECLINC", "CHOLAFIN", "SHRIRAMFIN",
    "MUTHOOTFIN", "SBICARD", "ICICIGI", "ICICIPRULI", "HDFCAMC", "MAXHEALTH", "FORTIS", "LUPIN", "TORNTPHARM", "AUROBINDO",
    "BIOCON", "ALKEM", "ZYDUSLIFE", "ABCAPITAL", "OFSS", "PERSISTENT", "COFORGE", "LTIM", "MPHASIS", "KPITTECH",
    # Midcap 100 / NIFTY 200 breadth constituents (101-200)
    "TATAELXSI", "LTTS", "CYIENT", "TATACOMM", "INDUSTOWER", "IDEA", "SUZLON", "YESBANK", "PNB", "BANKBARODA",
    "CANBK", "UNIONBANK", "IDFCFIRSTB", "FEDERALBNK", "AUBANK", "BANDHANBNK", "RBLBANK", "CUMMINSIND", "THERMAX", "CGPOWER",
    "BHEL", "RVNL", "IRFC", "MAZDOCK", "COCHINSHIP", "BDL", "ASTRAL", "SUPREMEIND", "POLYCAB", "KEI",
    "VOLTAS", "BLUESTARCO", "CROMPTON", "DIXON", "AMBER", "PAGEIND", "MANYAVAR", "ABFRL", "UBL", "UNITEDSPR",
    "TATACONSUM", "RADICO", "EMAMILTD", "BALRAMCHIN", "SOLARINDS", "DEEPAKNTR", "ATUL", "PIIND", "UPL", "COROMANDEL",
    "MRF", "BALKRISIND", "APOLLOTYRE", "EXIDEIND", "AMARAJABAT", "SONACOMS", "MOTHERSON", "BOSCHLTD", "TVSMOTOR", "ASHOKLEY",
    "CONCOR", "DELHIVERY", "INDIGO", "GMRINFRA", "GMRAIRPORT", "BHARATFORG", "AIAENG", "SCHAEFFLER", "SKFINDIA", "TIMKEN",
    "HONAUT", "3MINDIA", "PFIZER", "GLAXO", "SANOFI", "ABBOTINDIA", "LAURUSLABS", "SYNGENE", "GLAND", "IPCALAB",
    "METROPOLIS", "LALPATHLAB", "ESCORTS", "STARHEALTH", "POLICYBZR", "PAYTM", "NYKAA", "DELTACORP", "SUNTV", "ZEEL",
    "PVRINOX", "ITCHOTELS", "INDHOTEL", "LEMONTREE", "CHALET", "OBEROI", "KAYNES", "PGHH", "GILLETTE", "HINDPETRO",
)

SECTOR_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("BANKING", ("BANK", "FIN", "CARD", "AMC", "INSUR", "CAP", "MUTHOOT", "SHRIRAM", "CHOLA", "PFC", "REC", "POLICYBZR", "PAYTM")),
    ("IT", ("TECH", "SOFT", "INFY", "TCS", "WIPRO", "HCL", "LTIM", "COFORGE", "PERSISTENT", "MPHASIS", "OFSS", "ELXSI", "LTTS", "CYIENT")),
    ("PHARMA", ("PHARM", "LAB", "MED", "HEALTH", "HOSP", "DRREDDY", "CIPLA", "LUPIN", "BIOCON", "SUN", "DIVI", "AURO", "ALKEM", "ZYDUS", "PFIZER", "GLAXO", "SANOFI", "ABBOT", "SYNGENE", "GLAND", "METROPOLIS", "LALPATH")),
    ("AUTO", ("MOTOR", "AUTO", "MARUTI", "M&M", "EICHER", "HERO", "BAJAJ-AUTO", "TVS", "ASHOK", "MRF", "TYRE", "EXIDE", "AMARA", "SONA", "MOTHERSON", "BOSCH", "ESCORTS", "FORGE")),
    ("ENERGY", ("RELIANCE", "ONGC", "COAL", "NTPC", "POWER", "BPCL", "IOC", "GAIL", "PETRO", "GREEN", "SOLAR", "SUZLON", "JSWENERGY", "NHPC", "ATGL", "ADANI")),
    ("METALS", ("STEEL", "HINDALCO", "JINDAL", "VEDL", "NMDC", "NALCO")),
    ("FMCG", ("ITC", "HINDU", "NESTLE", "BRITANNIA", "DABUR", "GODREJCP", "MARICO", "COLPAL", "VBL", "TATACONSUM", "UBL", "UNITEDSPR", "RADICO", "EMAMI", "BALRAM", "DMART", "TRENT", "PAGE", "MANYAVAR", "ABFRL", "NYKAA", "ZOMATO")),
    ("INFRA_CAPGOODS", ("LT", "SIEMENS", "ABB", "HAL", "BEL", "CUMMINS", "THERMAX", "CGPOWER", "BHEL", "RVNL", "IRFC", "MAZDOCK", "COCHIN", "BDL", "ASTRAL", "SUPREME", "POLYCAB", "KEI", "VOLTAS", "BLUE", "CROMPTON", "DIXON", "AMBER", "CONCOR", "DELHIVERY", "INDIGO", "AIRPORT", "PORTS", "DLF", "LODHA", "OBEROI", "PRESTIGE", "PHOENIX", "KAYNES")),
    ("HOSPITALITY", ("HOTEL", "LEMONTREE", "CHALET", "ITCHOTELS", "INDHOTEL")),
)


def classify_nifty200_sector(symbol: str) -> str:
    sym = symbol.strip().upper()
    if sym in SECTOR_MAP:
        return SECTOR_MAP[sym]
    for sec, kws in SECTOR_KEYWORDS:
        if any(kw in sym for kw in kws):
            return sec
    return "NIFTY200_OTHER"


def build_nifty200_token_map(master_rows) -> dict[str, str]:
    """
    Token map from a broker instrument master. Raises if any symbol is missing or ambiguous.
    Tokens are never generated here.
    """
    from instrument_master import build_equity_token_map

    mapping, problems = build_equity_token_map(NIFTY_200_SYMBOLS, master_rows)
    if problems:
        raise ValueError("instrument master incomplete: " + "; ".join(problems[:10]))
    return mapping
