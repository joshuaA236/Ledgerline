from __future__ import annotations

from typing import Any

from ledgerline import universe

ESSENTIAL_FIELDS = {
    "horizon_years": "investment horizon",
    "risk_tolerance": "risk tolerance",
    "objective": "investment objective",
}

DEFAULT_PROFILE: dict[str, Any] = {
    "horizon_years": None,
    "risk_tolerance": None,
    "objective": None,
    "monthly_contribution": 0.0,
    "liquidity_needs": "medium",
    "cash_reserve_pct": 0.0,
    "excluded_tickers": [],
    "excluded_sectors": [],
    "max_position_pct": 40.0,
    "max_single_stock_pct": 10.0,
    "max_sector_pct": 40.0,
    "max_turnover_pct": 40.0,
    "tax_status": "unknown",
    "marginal_tax_rate_pct": None,
    "instrument_preference": "etf_preferred",
    "income_preference": "neutral",
    "commission_per_trade": 0.0,
    "spread_bps": None,
    "inflation_pct": 2.5,
    "risk_free_pct": 4.0,
    "history_weight_pct": 20.0,
    "return_assumptions": {},
}

CHOICES = {
    "risk_tolerance": {"conservative", "moderate", "aggressive"},
    "objective": {"growth", "balanced", "income", "preservation"},
    "liquidity_needs": {"low", "medium", "high"},
    "tax_status": {"unknown", "taxable", "tax_advantaged"},
    "instrument_preference": {"etf_only", "etf_preferred", "open"},
    "income_preference": {"neutral", "dividend", "growth"},
}

RANGES = {
    "horizon_years": (1, 60), "monthly_contribution": (0, 10_000_000), "cash_reserve_pct": (0, 50),
    "max_position_pct": (5, 100), "max_single_stock_pct": (1, 50), "max_sector_pct": (10, 100),
    "max_turnover_pct": (5, 100), "marginal_tax_rate_pct": (0, 60), "commission_per_trade": (0, 1000),
    "spread_bps": (0, 500), "inflation_pct": (0, 15), "risk_free_pct": (0, 15), "history_weight_pct": (0, 100),
}


def normalize_profile(raw: dict[str, Any] | None) -> dict[str, Any]:
    """Validate user input and fill defaults. Raises ValueError with a plain-language message."""
    source = raw or {}
    profile = {key: (list(value) if isinstance(value, list) else dict(value) if isinstance(value, dict) else value)
               for key, value in DEFAULT_PROFILE.items()}
    for key in DEFAULT_PROFILE:
        if key not in source:
            continue
        value = source[key]
        if key in CHOICES:
            if value in (None, ""):
                profile[key] = None if key in ESSENTIAL_FIELDS else DEFAULT_PROFILE[key]
            elif value not in CHOICES[key]:
                raise ValueError(f"Choose a supported value for {key.replace('_', ' ')}.")
            else:
                profile[key] = value
        elif key in RANGES:
            if value in (None, ""):
                profile[key] = DEFAULT_PROFILE[key]
                continue
            try:
                number = float(value)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{key.replace('_', ' ').capitalize()} must be a number.") from exc
            low, high = RANGES[key]
            if not low <= number <= high:
                raise ValueError(f"{key.replace('_', ' ').capitalize()} must be between {low:g} and {high:g}.")
            profile[key] = number
        elif key in {"excluded_tickers", "excluded_sectors"}:
            items = value if isinstance(value, list) else str(value or "").replace("\n", ",").split(",")
            cleaned = []
            for item in items:
                text = str(item).strip()
                if not text:
                    continue
                cleaned.append(text.upper() if key == "excluded_tickers" else text)
            if len(cleaned) > 100:
                raise ValueError("Exclusion lists are limited to 100 entries.")
            profile[key] = sorted(set(cleaned))
        elif key == "return_assumptions":
            if not isinstance(value, dict):
                raise ValueError("Return assumptions must be a mapping of asset class to annual percent.")
            overrides = {}
            for asset_class, percent in value.items():
                if asset_class not in universe.ASSUMPTION_CLASSES:
                    raise ValueError(f"Unknown asset class for a return assumption: {asset_class}")
                if percent in (None, ""):
                    continue
                try:
                    number = float(percent)
                except (TypeError, ValueError) as exc:
                    raise ValueError("Return assumptions must be numbers.") from exc
                if not -10 <= number <= 25:
                    raise ValueError("Return assumptions must be between -10% and 25% per year.")
                overrides[asset_class] = number
            profile[key] = overrides
    return profile


def completeness(profile: dict[str, Any]) -> dict[str, Any]:
    missing = [label for key, label in ESSENTIAL_FIELDS.items() if profile.get(key) in (None, "")]
    return {
        "complete": not missing,
        "missing": missing,
        "basis": "personalized" if not missing else "illustrative",
        "message": (
            "Your profile has the essential suitability inputs. Results are tailored to those inputs but remain model-based estimates."
            if not missing else
            "Missing " + ", ".join(missing) + ". Allocations are labeled illustrative, not personalized recommendations."
        ),
    }


def rules(profile: dict[str, Any]) -> dict[str, Any]:
    """Translate profile choices into optimizer constraints and explain each translation."""
    explanations: list[dict[str, str]] = []
    risk = profile.get("risk_tolerance") or "moderate"
    if profile.get("risk_tolerance") is None:
        explanations.append({"setting": "Risk tolerance", "value": "Not set",
                             "effect": "A moderate default is used for illustration only."})
    target_vol = universe.RISK_TARGET_VOL[risk]
    gamma = universe.RISK_GAMMA[risk]
    explanations.append({"setting": "Risk tolerance", "value": risk.title(),
                         "effect": f"Targets about {target_vol:.0%} annual volatility. The balanced objective seeks the highest modeled return at that risk level."})
    horizon = profile.get("horizon_years")
    horizon_cap = universe.horizon_equity_cap(horizon)
    explanations.append({
        "setting": "Investment horizon", "value": f"{horizon:g} years" if horizon else "Not set",
        "effect": (f"Limits equity exposure to {horizon_cap:.0%} (shorter horizons allow less equity)."
                   if horizon else "No horizon limit is applied until you enter one; projections use 10 years."),
    })
    objective = profile.get("objective")
    objective_cap = universe.OBJECTIVE_EQUITY_CAP.get(objective, 1.0)
    explanations.append({
        "setting": "Investment objective", "value": (objective or "Not set").title(),
        "effect": f"Caps equity exposure at {objective_cap:.0%} for this objective." if objective else "No objective cap is applied.",
    })
    equity_cap = min(universe.RISK_EQUITY_CAP[risk], horizon_cap, objective_cap)
    explanations.append({"setting": "Combined equity limit", "value": f"{equity_cap:.0%}",
                         "effect": "The lowest of the risk, horizon and objective limits."})
    liquidity = profile.get("liquidity_needs", "medium")
    cash_min = max(0.10 if liquidity == "high" else 0.0, profile.get("cash_reserve_pct", 0) / 100)
    if cash_min > 0:
        explanations.append({"setting": "Liquidity and cash reserve", "value": f"{cash_min:.0%} cash-like",
                             "effect": "Requires at least this share in cash-like funds such as T-bill ETFs."})
    stock_cap = profile.get("max_single_stock_pct", 10) / 100
    preference = profile.get("instrument_preference", "etf_preferred")
    if preference == "etf_only":
        stock_cap = 0.0
    elif preference == "etf_preferred":
        stock_cap = min(stock_cap, 0.05)
    explanations.append({
        "setting": "Stocks versus ETFs", "value": preference.replace("_", " "),
        "effect": {"etf_only": "Individual stocks are excluded from candidates and capped at 0%.",
                   "etf_preferred": f"Individual stocks are allowed but capped at {stock_cap:.0%} each.",
                   "open": f"Individual stocks are allowed up to {stock_cap:.0%} each."}[preference],
    })
    income = profile.get("income_preference", "neutral")
    explanations.append({
        "setting": "Dividend or growth preference", "value": income.title(),
        "effect": {"dividend": "Raises the weight of dividend yield when ranking candidates (only where yield data is imported).",
                   "growth": "Raises the weight of reported revenue and earnings growth (only where data is imported).",
                   "neutral": "Uses the default factor weights."}[income],
    })
    excluded = profile.get("excluded_tickers", [])
    excluded_sectors = profile.get("excluded_sectors", [])
    if excluded or excluded_sectors:
        explanations.append({"setting": "Restrictions", "value": ", ".join(excluded + excluded_sectors),
                             "effect": "Excluded from candidates; a current holding with these restrictions is capped at 0%."})
    explanations.append({"setting": "Maximum position", "value": f"{profile.get('max_position_pct', 40):g}%",
                         "effect": "Upper limit for any single fund."})
    explanations.append({"setting": "Maximum turnover", "value": f"{profile.get('max_turnover_pct', 40):g}%",
                         "effect": "Limits how much of the portfolio the recommended allocation may change (one-way)."})
    tax = profile.get("tax_status", "unknown")
    explanations.append({
        "setting": "Tax status", "value": tax.replace("_", " "),
        "effect": "Tax-lot data is not stored, so tax-aware execution cannot be calculated reliably; "
                  "a rough average-cost estimate appears only for taxable accounts with a tax rate entered.",
    })
    assumptions = {key: meta["expected_return"] for key, meta in universe.ASSUMPTION_CLASSES.items()}
    for key, percent in (profile.get("return_assumptions") or {}).items():
        assumptions[key] = percent / 100
    return {
        "risk": risk, "target_vol": target_vol, "gamma": gamma, "equity_cap": equity_cap,
        "real_assets_cap": 0.15, "cash_like_min": cash_min, "etf_cap": profile.get("max_position_pct", 40) / 100,
        "stock_cap": stock_cap, "etf_only": preference == "etf_only",
        "sector_cap": profile.get("max_sector_pct", 40) / 100, "turnover_cap": profile.get("max_turnover_pct", 40) / 100,
        "excluded_tickers": set(excluded), "excluded_sectors": {item.casefold() for item in excluded_sectors},
        "rf": profile.get("risk_free_pct", 4.0) / 100, "inflation": profile.get("inflation_pct", 2.5) / 100,
        "history_weight": profile.get("history_weight_pct", 20.0) / 100, "assumptions": assumptions,
        "horizon_years": horizon or 10.0, "monthly_contribution": profile.get("monthly_contribution", 0.0),
        "income_preference": income, "objective": objective, "explanations": explanations,
    }
