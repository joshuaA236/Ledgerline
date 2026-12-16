from __future__ import annotations

from typing import Any

UNIVERSE_VERSION = "ledgerline-universe-1.0"

# Planning assumptions (annual, nominal). They are editable defaults used for
# expected-return inputs, not forecasts or market data.
ASSUMPTION_CLASSES: dict[str, dict[str, Any]] = {
    "us_equity": {"label": "U.S. equity", "group": "equity", "expected_return": 0.065, "shock_group": "equity_us"},
    "us_small": {"label": "U.S. small-cap equity", "group": "equity", "expected_return": 0.075, "shock_group": "small_cap"},
    "intl_developed": {"label": "International developed equity", "group": "equity", "expected_return": 0.065, "shock_group": "equity_intl"},
    "emerging": {"label": "Emerging-markets equity", "group": "equity", "expected_return": 0.070, "shock_group": "equity_intl"},
    "sector_equity": {"label": "U.S. sector equity", "group": "equity", "expected_return": 0.065, "shock_group": "equity_us"},
    "us_reit": {"label": "U.S. real estate (REIT)", "group": "equity", "expected_return": 0.060, "shock_group": "reit"},
    "us_bond": {"label": "U.S. core bonds", "group": "bond", "expected_return": 0.043, "shock_group": "bonds_core"},
    "treasury_short": {"label": "Short-term U.S. Treasuries", "group": "bond", "expected_return": 0.040, "shock_group": "bonds_treasury"},
    "treasury_long": {"label": "Long-term U.S. Treasuries", "group": "bond", "expected_return": 0.043, "shock_group": "bonds_treasury"},
    "tips": {"label": "Inflation-protected bonds", "group": "bond", "expected_return": 0.040, "shock_group": "bonds_treasury"},
    "corp_ig": {"label": "Investment-grade corporate bonds", "group": "bond", "expected_return": 0.048, "shock_group": "credit"},
    "high_yield": {"label": "High-yield corporate bonds", "group": "bond", "expected_return": 0.060, "shock_group": "credit"},
    "intl_bond": {"label": "International bonds", "group": "bond", "expected_return": 0.038, "shock_group": "bonds_core"},
    "muni": {"label": "U.S. municipal bonds", "group": "bond", "expected_return": 0.032, "shock_group": "bonds_core"},
    "gold": {"label": "Gold", "group": "real_assets", "expected_return": 0.030, "shock_group": "gold"},
    "commodities": {"label": "Broad commodities", "group": "real_assets", "expected_return": 0.030, "shock_group": "commodities"},
    "cash": {"label": "Cash-like", "group": "cash_like", "expected_return": 0.038, "shock_group": "cash"},
    "unclassified": {"label": "Unclassified (assumed equity)", "group": "equity", "expected_return": 0.065, "shock_group": "equity_us"},
}

SHOCK_GROUPS = {
    "equity_us": "U.S. equity and sector funds",
    "small_cap": "U.S. small-cap equity",
    "equity_intl": "International equity",
    "reit": "Real estate (REITs)",
    "bonds_treasury": "Treasuries and TIPS",
    "bonds_core": "Core, international and municipal bonds",
    "credit": "Corporate credit",
    "gold": "Gold",
    "commodities": "Commodities",
    "cash": "Cash-like",
}

REGIONS = ("U.S.", "International developed", "Emerging markets", "International (mixed)", "Global")

# ticker: (name, assumption_class, region, category label, sector tag)
_ETFS: dict[str, tuple[str, str, str, str, str | None]] = {
    "VTI": ("Vanguard Total Stock Market ETF", "us_equity", "U.S.", "U.S. total market", None),
    "VOO": ("Vanguard S&P 500 ETF", "us_equity", "U.S.", "U.S. large-cap blend", None),
    "SPY": ("SPDR S&P 500 ETF Trust", "us_equity", "U.S.", "U.S. large-cap blend", None),
    "IVV": ("iShares Core S&P 500 ETF", "us_equity", "U.S.", "U.S. large-cap blend", None),
    "QQQ": ("Invesco QQQ Trust", "us_equity", "U.S.", "U.S. large-cap growth (Nasdaq-100)", None),
    "VUG": ("Vanguard Growth ETF", "us_equity", "U.S.", "U.S. large-cap growth", None),
    "VTV": ("Vanguard Value ETF", "us_equity", "U.S.", "U.S. large-cap value", None),
    "SCHD": ("Schwab U.S. Dividend Equity ETF", "us_equity", "U.S.", "U.S. dividend equity", None),
    "VIG": ("Vanguard Dividend Appreciation ETF", "us_equity", "U.S.", "U.S. dividend growth", None),
    "MTUM": ("iShares MSCI USA Momentum Factor ETF", "us_equity", "U.S.", "U.S. momentum factor", None),
    "QUAL": ("iShares MSCI USA Quality Factor ETF", "us_equity", "U.S.", "U.S. quality factor", None),
    "USMV": ("iShares MSCI USA Min Vol Factor ETF", "us_equity", "U.S.", "U.S. minimum-volatility factor", None),
    "VO": ("Vanguard Mid-Cap ETF", "us_equity", "U.S.", "U.S. mid-cap blend", None),
    "VB": ("Vanguard Small-Cap ETF", "us_small", "U.S.", "U.S. small-cap blend", None),
    "IJR": ("iShares Core S&P Small-Cap ETF", "us_small", "U.S.", "U.S. small-cap blend", None),
    "VBR": ("Vanguard Small-Cap Value ETF", "us_small", "U.S.", "U.S. small-cap value", None),
    "AVUV": ("Avantis U.S. Small Cap Value ETF", "us_small", "U.S.", "U.S. small-cap value", None),
    "IWM": ("iShares Russell 2000 ETF", "us_small", "U.S.", "U.S. small-cap blend", None),
    "VXUS": ("Vanguard Total International Stock ETF", "intl_developed", "International (mixed)", "International total market", None),
    "VEA": ("Vanguard FTSE Developed Markets ETF", "intl_developed", "International developed", "International developed", None),
    "IEFA": ("iShares Core MSCI EAFE ETF", "intl_developed", "International developed", "International developed", None),
    "VGK": ("Vanguard FTSE Europe ETF", "intl_developed", "International developed", "European equity", None),
    "AVDV": ("Avantis International Small Cap Value ETF", "intl_developed", "International developed", "International small-cap value", None),
    "VWO": ("Vanguard FTSE Emerging Markets ETF", "emerging", "Emerging markets", "Emerging markets", None),
    "IEMG": ("iShares Core MSCI Emerging Markets ETF", "emerging", "Emerging markets", "Emerging markets", None),
    "XLK": ("Technology Select Sector SPDR Fund", "sector_equity", "U.S.", "Technology sector", "Technology"),
    "XLF": ("Financial Select Sector SPDR Fund", "sector_equity", "U.S.", "Financials sector", "Financials"),
    "XLV": ("Health Care Select Sector SPDR Fund", "sector_equity", "U.S.", "Health care sector", "Health Care"),
    "XLE": ("Energy Select Sector SPDR Fund", "sector_equity", "U.S.", "Energy sector", "Energy"),
    "XLY": ("Consumer Discretionary Select Sector SPDR Fund", "sector_equity", "U.S.", "Consumer discretionary sector", "Consumer Discretionary"),
    "XLP": ("Consumer Staples Select Sector SPDR Fund", "sector_equity", "U.S.", "Consumer staples sector", "Consumer Staples"),
    "XLI": ("Industrial Select Sector SPDR Fund", "sector_equity", "U.S.", "Industrials sector", "Industrials"),
    "XLU": ("Utilities Select Sector SPDR Fund", "sector_equity", "U.S.", "Utilities sector", "Utilities"),
    "XLB": ("Materials Select Sector SPDR Fund", "sector_equity", "U.S.", "Materials sector", "Materials"),
    "XLRE": ("Real Estate Select Sector SPDR Fund", "us_reit", "U.S.", "Real estate sector", "Real Estate"),
    "XLC": ("Communication Services Select Sector SPDR Fund", "sector_equity", "U.S.", "Communication services sector", "Communication Services"),
    "VNQ": ("Vanguard Real Estate ETF", "us_reit", "U.S.", "U.S. real estate", "Real Estate"),
    "BND": ("Vanguard Total Bond Market ETF", "us_bond", "U.S.", "U.S. core bonds", None),
    "AGG": ("iShares Core U.S. Aggregate Bond ETF", "us_bond", "U.S.", "U.S. core bonds", None),
    "VGSH": ("Vanguard Short-Term Treasury ETF", "treasury_short", "U.S.", "Short-term Treasuries", None),
    "VGIT": ("Vanguard Intermediate-Term Treasury ETF", "treasury_short", "U.S.", "Intermediate-term Treasuries", None),
    "TLT": ("iShares 20+ Year Treasury Bond ETF", "treasury_long", "U.S.", "Long-term Treasuries", None),
    "VTIP": ("Vanguard Short-Term Inflation-Protected Securities ETF", "tips", "U.S.", "Short-term inflation-protected bonds", None),
    "SCHP": ("Schwab U.S. TIPS ETF", "tips", "U.S.", "Inflation-protected bonds", None),
    "LQD": ("iShares iBoxx $ Investment Grade Corporate Bond ETF", "corp_ig", "U.S.", "Investment-grade corporate bonds", None),
    "HYG": ("iShares iBoxx $ High Yield Corporate Bond ETF", "high_yield", "U.S.", "High-yield corporate bonds", None),
    "BNDX": ("Vanguard Total International Bond ETF", "intl_bond", "International (mixed)", "International bonds", None),
    "MUB": ("iShares National Muni Bond ETF", "muni", "U.S.", "U.S. municipal bonds", None),
    "GLD": ("SPDR Gold Shares", "gold", "Global", "Gold", None),
    "IAU": ("iShares Gold Trust", "gold", "Global", "Gold", None),
    "DBC": ("Invesco DB Commodity Index Tracking Fund", "commodities", "Global", "Broad commodities", None),
    "SGOV": ("iShares 0-3 Month Treasury Bond ETF", "cash", "U.S.", "Cash-like Treasury bills", None),
}

UNIVERSE: dict[str, dict[str, Any]] = {
    ticker: {
        "ticker": ticker, "name": name, "asset_type": "etf", "assumption_class": assumption,
        "region": region, "category": category, "sector": sector,
    }
    for ticker, (name, assumption, region, category, sector) in _ETFS.items()
}

SHOCK_PRESETS: dict[str, dict[str, Any]] = {
    "equity_decline": {
        "label": "Broad equity decline",
        "description": "Illustrative: stocks fall sharply while high-quality bonds hold up.",
        "shocks": {"equity_us": -0.20, "small_cap": -0.25, "equity_intl": -0.22, "reit": -0.20,
                   "bonds_treasury": 0.03, "bonds_core": 0.02, "credit": -0.06, "gold": 0.03,
                   "commodities": -0.08, "cash": 0.0},
    },
    "rates_up": {
        "label": "Interest rates rise 1 percentage point",
        "description": "Illustrative: bond prices fall in proportion to a rough duration; equities and REITs dip.",
        "shocks": {"equity_us": -0.06, "small_cap": -0.07, "equity_intl": -0.05, "reit": -0.10,
                   "bonds_treasury": -0.04, "bonds_core": -0.06, "credit": -0.05, "gold": -0.03,
                   "commodities": 0.0, "cash": 0.0},
    },
    "high_inflation": {
        "label": "High inflation",
        "description": "Illustrative: real assets hold up better than stocks and conventional bonds.",
        "shocks": {"equity_us": -0.10, "small_cap": -0.10, "equity_intl": -0.10, "reit": -0.08,
                   "bonds_treasury": 0.0, "bonds_core": -0.06, "credit": -0.05, "gold": 0.10,
                   "commodities": 0.15, "cash": 0.0},
    },
    "recession": {
        "label": "Recession",
        "description": "Illustrative: stocks and credit fall while government bonds rise.",
        "shocks": {"equity_us": -0.30, "small_cap": -0.35, "equity_intl": -0.32, "reit": -0.30,
                   "bonds_treasury": 0.10, "bonds_core": 0.05, "credit": -0.12, "gold": 0.05,
                   "commodities": -0.20, "cash": 0.0},
    },
    "strong_growth": {
        "label": "Strong equity market growth",
        "description": "Illustrative: a broad equity rally with modest bond declines.",
        "shocks": {"equity_us": 0.25, "small_cap": 0.30, "equity_intl": 0.20, "reit": 0.15,
                   "bonds_treasury": -0.02, "bonds_core": 0.0, "credit": 0.04, "gold": 0.0,
                   "commodities": 0.05, "cash": 0.0},
    },
}

HISTORICAL_WINDOWS = [
    {"id": "gfc", "label": "Global financial crisis", "start": "2007-10-09", "end": "2009-03-09", "kind": "decline"},
    {"id": "taper", "label": "2013 Taper tantrum", "start": "2013-05-21", "end": "2013-06-24", "kind": "decline"},
    {"id": "q4_2018", "label": "Late-2018 equity selloff", "start": "2018-09-20", "end": "2018-12-24", "kind": "decline"},
    {"id": "covid", "label": "COVID-19 crash", "start": "2020-02-19", "end": "2020-03-23", "kind": "decline"},
    {"id": "rebound", "label": "Post-COVID rebound", "start": "2020-03-23", "end": "2021-12-31", "kind": "growth"},
    {"id": "inflation_2022", "label": "2022 inflation and rate-hike drawdown", "start": "2022-01-03", "end": "2022-10-12", "kind": "decline"},
]

# Rules used to translate an investment profile into optimizer constraints.
RISK_TARGET_VOL = {"conservative": 0.08, "moderate": 0.12, "aggressive": 0.16}
RISK_EQUITY_CAP = {"conservative": 0.55, "moderate": 0.85, "aggressive": 1.0}
RISK_GAMMA = {"conservative": 8.0, "moderate": 4.0, "aggressive": 2.0}
DRAWDOWN_COMFORT = {"conservative": 0.20, "moderate": 0.30, "aggressive": 0.45}
OBJECTIVE_EQUITY_CAP = {"preservation": 0.35, "income": 0.65, "balanced": 0.75, "growth": 1.0}


def horizon_equity_cap(horizon_years: float | None) -> float:
    if horizon_years is None:
        return 0.85
    if horizon_years < 3:
        return 0.30
    if horizon_years < 5:
        return 0.50
    if horizon_years < 10:
        return 0.80
    return 1.0


def describe(ticker: str, profile: dict[str, Any] | None = None) -> dict[str, Any]:
    """Merge built-in classification with an optional imported security profile."""
    base = UNIVERSE.get(ticker)
    imported = profile or {}
    if base is None:
        base = {
            "ticker": ticker, "name": imported.get("name") or ticker, "asset_type": imported.get("asset_type") or "unknown",
            "assumption_class": "unclassified", "region": "U.S." if (imported.get("country") or "").upper() in {"US", "USA", "UNITED STATES"} else (imported.get("country") or "Unknown"),
            "category": imported.get("asset_class") or "Unclassified", "sector": imported.get("sector"),
        }
    else:
        base = dict(base)
        if imported.get("name"):
            base["name"] = imported["name"]
        if imported.get("sector"):
            base["sector"] = imported["sector"]
    requested_class = (imported.get("asset_class") or "").strip().lower()
    if requested_class in ASSUMPTION_CLASSES and ticker not in UNIVERSE:
        base["assumption_class"] = requested_class
    meta = ASSUMPTION_CLASSES[base["assumption_class"]]
    base["group"] = meta["group"]
    base["shock_group"] = meta["shock_group"]
    base["class_label"] = meta["label"]
    base["classified"] = base["assumption_class"] != "unclassified"
    if base["asset_type"] == "unknown" and base["classified"]:
        base["asset_type"] = "stock" if meta["group"] == "equity" else "etf"
    return base
