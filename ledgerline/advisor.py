from __future__ import annotations

import hashlib
import json
import math
from datetime import date, timedelta
from typing import Any

import numpy as np

from ledgerline import engine, universe
from ledgerline.investor_profile import completeness, normalize_profile, rules as profile_rules
from ledgerline.market import load_meta, load_prices

ADVISOR_VERSION = "ledgerline-advisor-1.4"
STALE_DAYS = 10
FIT_FRACTION = 0.05
MIN_SHARED_OBS = 504
REDUNDANT_CORRELATION = 0.97

FACTOR_LABELS = {
    "valuation": "Valuation", "quality": "Quality", "growth": "Growth", "momentum": "Momentum",
    "risk": "Risk (lower is better)", "risk_adjusted": "Risk-adjusted return", "income": "Dividend yield",
}
FACTOR_NOTES = {
    "valuation": "Lower forward P/E (or P/E) and lower price-to-book rank higher. Needs imported fundamentals.",
    "quality": "Higher profit margin and return on equity, lower debt-to-equity. Needs imported fundamentals.",
    "growth": "Higher reported revenue and earnings growth. Needs imported fundamentals.",
    "momentum": "Price change from 12 months ago to 1 month ago (the usual 12-1 momentum measure).",
    "risk": "Lower three-year volatility and shallower three-year maximum drawdown rank higher.",
    "risk_adjusted": "Three-year annualized return above the risk-free planning assumption, divided by volatility.",
    "income": "Higher dividend yield. Needs imported fundamentals.",
}


# ------------------------------------------------------------------ context

def _json_row(row: Any) -> dict[str, Any]:
    return dict(row)


def load_context(connection: Any, *, today: date | None = None) -> dict[str, Any]:
    today = today or date.today()
    holdings = [_json_row(row) for row in connection.execute(
        "SELECT * FROM holdings WHERE quantity > 0 ORDER BY ticker, account_type"
    )]
    stored = connection.execute("SELECT profile_json, updated_at FROM investment_profile WHERE id = 1").fetchone()
    profile = normalize_profile(json.loads(stored["profile_json"]) if stored else None)
    rules = profile_rules(profile)
    profiles = {row["ticker"]: _json_row(row) for row in connection.execute("SELECT * FROM security_profiles")}
    exposures: dict[str, dict[str, dict[str, float]]] = {}
    exposure_dates: dict[str, str | None] = {}
    for row in connection.execute("SELECT fund, dimension, name, weight, as_of FROM fund_exposures"):
        exposures.setdefault(row["fund"], {}).setdefault(row["dimension"], {})[row["name"]] = row["weight"]
        exposure_dates[row["fund"]] = row["as_of"]
    watchlist = [row["ticker"] for row in connection.execute("SELECT ticker FROM watchlist ORDER BY ticker")]
    targets = {row["ticker"]: row["target_percent"] for row in connection.execute("SELECT ticker, target_percent FROM portfolio_targets")}
    held = sorted({item["ticker"] for item in holdings})
    tickers = sorted(set(universe.UNIVERSE) | set(watchlist) | set(profiles) | set(held))
    meta = load_meta(connection)
    since = (today - timedelta(days=366 * 11)).isoformat()
    loaded = load_prices(connection, [t for t in tickers if t not in held], since=since, columns="date, close, adj_close")
    loaded.update(load_prices(connection, held, columns="date, open, high, low, close, adj_close, volume"))
    series = {t: {p["date"]: float(p["adj_close"]) for p in points} for t, points in loaded.items()}
    last: dict[str, dict[str, Any]] = {}
    for ticker, points in loaded.items():
        previous = points[-2]["close"] if len(points) > 1 else None
        last[ticker] = {"date": points[-1]["date"], "close": float(points[-1]["close"]),
                        "prev_close": float(previous) if previous else None, "count": len(points)}
    info = {t: universe.describe(t, profiles.get(t)) for t in tickers}
    priced = []
    for holding in holdings:
        latest = last.get(holding["ticker"])
        row = dict(holding)
        row["price"] = latest["close"] if latest else None
        row["price_date"] = latest["date"] if latest else None
        row["value"] = holding["quantity"] * latest["close"] if latest else None
        row["stale"] = bool(latest and (today - date.fromisoformat(latest["date"])).days > STALE_DAYS)
        priced.append(row)
    total = sum(row["value"] for row in priced if row["value"] is not None)
    ticker_values: dict[str, float] = {}
    for row in priced:
        row["weight"] = row["value"] / total if row["value"] is not None and total > 0 else None
        if row["value"] is not None:
            ticker_values[row["ticker"]] = ticker_values.get(row["ticker"], 0.0) + row["value"]
    return {
        "today": today, "holdings": priced, "held": held, "profile": profile, "profile_status": completeness(profile),
        "profile_updated_at": stored["updated_at"] if stored else None, "rules": rules, "sec_profiles": profiles,
        "exposures": exposures, "exposure_dates": exposure_dates, "watchlist": watchlist, "targets": targets,
        "tickers": tickers, "meta": meta, "loaded": loaded, "series": series, "last": last, "info": info,
        "portfolio_value": float(total),
        "weights": {ticker: value / total for ticker, value in ticker_values.items()} if total > 0 else {},
    }


def context_digest(connection: Any, params: dict[str, Any]) -> str:
    parts: dict[str, Any] = {"version": ADVISOR_VERSION, "engine": engine.ENGINE_VERSION, "params": params}
    for name, query in (
        ("holdings", "SELECT ticker, account_type, quantity, cost_basis, expense_ratio FROM holdings ORDER BY ticker, account_type"),
        ("targets", "SELECT ticker, target_percent FROM portfolio_targets ORDER BY ticker"),
        ("profile", "SELECT profile_json FROM investment_profile"),
        ("watchlist", "SELECT ticker FROM watchlist ORDER BY ticker"),
        ("meta", "SELECT ticker, fetched_at, last_date, observations FROM price_meta ORDER BY ticker"),
        ("securities", "SELECT * FROM security_profiles ORDER BY ticker"),
        ("exposures", "SELECT * FROM fund_exposures ORDER BY fund, dimension, name"),
    ):
        parts[name] = [tuple(row) for row in connection.execute(query)]
    parts["day"] = date.today().isoformat()
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()


# ------------------------------------------------------------------ exposures

def exposure_vector(ctx: dict[str, Any], ticker: str, dimension: str) -> tuple[dict[str, float], str] | None:
    """Look-through exposure for one security, with its evidence basis."""
    imported = ctx["exposures"].get(ticker, {}).get(dimension)
    if imported:
        vector = dict(imported)
        remainder = 1.0 - sum(vector.values())
        if remainder > 0.005:
            vector["Unspecified"] = remainder
        return vector, "imported"
    info = ctx["info"][ticker]
    if dimension == "sector" and info.get("sector"):
        return {info["sector"]: 1.0}, "label"
    if dimension == "country" and info.get("region") and info["region"] != "Unknown":
        return {info["region"]: 1.0}, "label"
    return None


def portfolio_exposure(ctx: dict[str, Any], weights: dict[str, float], dimension: str) -> dict[str, Any]:
    totals: dict[str, float] = {}
    covered = 0.0
    for ticker, weight in weights.items():
        if weight <= 0:
            continue
        found = exposure_vector(ctx, ticker, dimension)
        if found is None:
            continue
        covered += weight
        for name, share in found[0].items():
            totals[name] = totals.get(name, 0.0) + weight * share
    return {"items": sorted(({"name": k, "weight": v} for k, v in totals.items()), key=lambda i: -i["weight"]),
            "coverage": covered / sum(weights.values()) if weights and sum(weights.values()) > 0 else 0.0}


def fund_overlap(ctx: dict[str, Any], left: str, right: str) -> float | None:
    a = ctx["exposures"].get(left, {}).get("holding")
    b = ctx["exposures"].get(right, {}).get("holding")
    if not a or not b:
        return None
    return float(sum(min(a[name], b[name]) for name in a.keys() & b.keys()))


# ------------------------------------------------------------------ helpers

def percentile_rank(value: float, population: list[float], higher_better: bool = True) -> float:
    if not population:
        return 50.0
    below = sum(1 for item in population if item < value)
    equal = sum(1 for item in population if item == value)
    pct = (below + 0.5 * equal) / len(population) * 100
    return pct if higher_better else 100 - pct


def history_stats(ctx: dict[str, Any], ticker: str) -> dict[str, Any] | None:
    series = ctx["series"].get(ticker)
    if not series or len(series) < 60:
        return None
    dates = sorted(series)
    prices = np.array([series[d] for d in dates])
    returns = prices[1:] / prices[:-1] - 1
    recent = returns[-756:]
    years = (len(prices) - 1) / engine.TRADING_DAYS
    recent_prices = prices[-757:] if len(prices) > 757 else prices
    recent_years = (len(recent_prices) - 1) / engine.TRADING_DAYS
    cagr3 = (recent_prices[-1] / recent_prices[0]) ** (1 / recent_years) - 1 if recent_years > 0.5 else None
    vol3 = float(recent.std(ddof=1) * math.sqrt(engine.TRADING_DAYS)) if len(recent) > 20 else None
    drawdown3 = float(engine.max_drawdown_series(recent_prices).min()) if len(recent_prices) > 20 else None
    momentum = float(prices[-22] / prices[-253] - 1) if len(prices) >= 253 else None
    rf = ctx["rules"]["rf"]
    return {
        "years": years, "observations": len(prices), "start": dates[0], "end": dates[-1],
        "cagr_3y": cagr3, "vol_3y": vol3, "max_drawdown_3y": drawdown3, "momentum_12_1": momentum,
        "sharpe_3y": ((cagr3 - rf) / vol3) if cagr3 is not None and vol3 else None,
        "return_1m": float(prices[-1] / prices[-22] - 1) if len(prices) > 22 else None,
        "return_1y": float(prices[-1] / prices[-253] - 1) if len(prices) > 253 else None,
        "above_200d": bool(prices[-1] > prices[-200:].mean()) if len(prices) >= 200 else None,
    }


def is_restricted(ctx: dict[str, Any], ticker: str) -> str | None:
    rules = ctx["rules"]
    info = ctx["info"][ticker]
    if ticker in rules["excluded_tickers"]:
        return "Excluded by your profile restrictions."
    sector = info.get("sector")
    if sector and sector.casefold() in rules["excluded_sectors"]:
        return f"Its sector ({sector}) is excluded by your profile."
    if rules["etf_only"] and info["asset_type"] in {"stock", "unknown"}:
        return "Individual stocks are excluded by your ETF-only preference."
    return None


def position_cap(ctx: dict[str, Any], ticker: str) -> float:
    if is_restricted(ctx, ticker):
        return 0.0
    info = ctx["info"][ticker]
    return ctx["rules"]["etf_cap"] if info["asset_type"] == "etf" else ctx["rules"]["stock_cap"]


# ------------------------------------------------------------------ candidate evaluation and discovery

def _factor_inputs(ctx: dict[str, Any], ticker: str, stats: dict[str, Any] | None) -> dict[str, float | None]:
    profile = ctx["sec_profiles"].get(ticker, {})
    pe = profile.get("forward_pe") or profile.get("pe_ratio")
    return {
        "momentum": stats["momentum_12_1"] if stats else None,
        "vol": stats["vol_3y"] if stats else None,
        "drawdown": stats["max_drawdown_3y"] if stats else None,
        "sharpe": stats["sharpe_3y"] if stats else None,
        "pe": pe if pe and pe > 0 else None,
        "pb": profile.get("price_to_book") if (profile.get("price_to_book") or 0) > 0 else None,
        "margin": profile.get("profit_margin"), "roe": profile.get("return_on_equity"),
        "de": profile.get("debt_to_equity") if (profile.get("debt_to_equity") is not None and profile.get("debt_to_equity") >= 0) else None,
        "revenue_growth": profile.get("revenue_growth"), "earnings_growth": profile.get("earnings_growth"),
        "dividend_yield": profile.get("dividend_yield"),
    }


def default_factor_weights(rules: dict[str, Any]) -> dict[str, float]:
    weights = {"valuation": 15, "quality": 15, "growth": 15, "momentum": 15, "risk": 20, "risk_adjusted": 10, "income": 0}
    if rules["income_preference"] == "dividend":
        weights.update({"income": 20, "growth": 5, "momentum": 10})
    elif rules["income_preference"] == "growth":
        weights.update({"growth": 25, "valuation": 5})
    return {key: float(value) for key, value in weights.items()}


def factor_percentiles(ctx: dict[str, Any], tickers: list[str], stats: dict[str, dict[str, Any] | None]) -> dict[str, dict[str, Any]]:
    inputs = {t: _factor_inputs(ctx, t, stats.get(t)) for t in tickers}
    peers: dict[str, list[str]] = {}
    for ticker in tickers:
        peers.setdefault("etf" if ctx["info"][ticker]["asset_type"] == "etf" else "stock", []).append(ticker)
    result: dict[str, dict[str, Any]] = {t: {} for t in tickers}
    definitions = {
        "momentum": [("momentum", True)], "risk": [("vol", False), ("drawdown", True)], "risk_adjusted": [("sharpe", True)],
        "valuation": [("pe", False), ("pb", False)], "quality": [("margin", True), ("roe", True), ("de", False)],
        "growth": [("revenue_growth", True), ("earnings_growth", True)], "income": [("dividend_yield", True)],
    }
    for group in peers.values():
        for factor, parts in definitions.items():
            for ticker in group:
                scores, raw = [], {}
                for key, higher in parts:
                    value = inputs[ticker][key]
                    population = [inputs[t][key] for t in group if inputs[t][key] is not None]
                    if value is None or len(population) < 5 and key not in {"momentum", "vol", "drawdown", "sharpe"}:
                        continue
                    raw[key] = value
                    # Drawdown is negative; a shallower (higher) value ranks better.
                    scores.append(percentile_rank(value, population, higher))
                result[ticker][factor] = {"percentile": float(np.mean(scores)) if scores else None, "inputs": raw}
    return result


def evaluate_fit(ctx: dict[str, Any], candidate: str, base_weights: dict[str, float], fraction: float = FIT_FRACTION) -> dict[str, Any]:
    base_tickers = [t for t in base_weights if base_weights[t] > 0]
    if not base_tickers:
        return {"available": False, "reason": "No priced holdings to compare against."}
    aligned = engine.align_prices(ctx["series"], base_tickers + [candidate], min_obs=MIN_SHARED_OBS)
    if candidate not in aligned["tickers"]:
        return {"available": False, "reason": aligned["dropped"].get(candidate, "Not enough shared history."),
                "shared_observations": 0}
    used = aligned["tickers"]
    returns = engine.daily_returns(aligned["prices"])
    cov, _ = engine.annual_covariance(returns)
    index = {t: i for i, t in enumerate(used)}
    w0 = np.zeros(len(used))
    for ticker in base_tickers:
        if ticker in index:
            w0[index[ticker]] = base_weights[ticker]
    if w0.sum() <= 0:
        return {"available": False, "reason": "Current holdings share too little history with this security."}
    w0 = w0 / w0.sum()
    w1 = (1 - fraction) * w0
    w1[index[candidate]] += fraction
    classes = [ctx["info"][t]["assumption_class"] for t in used]
    mu = engine.expected_returns(classes, ctx["rules"]["assumptions"], returns, ctx["rules"]["history_weight"])
    before = engine.portfolio_metrics(w0, returns, mu, cov, ctx["rules"]["rf"])
    after = engine.portfolio_metrics(w1, returns, mu, cov, ctx["rules"]["rf"])
    portfolio_series = returns @ w0
    cand_series = returns[:, index[candidate]]
    corr = float(np.corrcoef(portfolio_series, cand_series)[0, 1]) if portfolio_series.std() > 0 and cand_series.std() > 0 else None
    return {
        "available": True, "fraction": fraction, "shared_observations": len(returns), "window_start": aligned["dates"][0],
        "window_end": aligned["dates"][-1], "correlation_to_portfolio": corr, "before": before, "after": after,
        "delta_volatility": after["volatility"] - before["volatility"],
        "delta_diversification_ratio": after["diversification_ratio"] - before["diversification_ratio"],
        "delta_avg_correlation": (after["weighted_avg_correlation"] or 0) - (before["weighted_avg_correlation"] or 0),
        "delta_cvar_95_1d": after["cvar_95_1d"] - before["cvar_95_1d"],
        "delta_max_drawdown": after["max_drawdown"] - before["max_drawdown"],
        "delta_sharpe_assumed": (after["sharpe_assumed"] or 0) - (before["sharpe_assumed"] or 0),
    }


def improvement_verdict(fit: dict[str, Any]) -> tuple[bool, list[str]]:
    if not fit.get("available"):
        return False, [fit.get("reason", "Fit could not be evaluated.")]
    reasons = []
    vol_better = fit["delta_volatility"] <= -0.001
    div_better = fit["delta_diversification_ratio"] >= 0.02
    tail_ok = fit["delta_cvar_95_1d"] <= 0.0005
    if vol_better:
        reasons.append(f"Lowers modeled volatility by {abs(fit['delta_volatility']) * 100:.2f} percentage points at a 5% weight.")
    if div_better:
        reasons.append(f"Raises the diversification ratio by {fit['delta_diversification_ratio']:.2f}.")
    if not tail_ok:
        reasons.append("Worsens one-day expected shortfall (CVaR) by more than 0.05 percentage points.")
    if not (vol_better or div_better):
        reasons.append("Does not reduce volatility by 0.10 points or raise diversification by 0.02.")
    return (vol_better or div_better) and tail_ok, reasons


def pair_correlation(ctx: dict[str, Any], left: str, right: str) -> float | None:
    aligned = engine.align_prices(ctx["series"], [left, right], min_obs=MIN_SHARED_OBS)
    if len(aligned["tickers"]) < 2:
        return None
    returns = engine.daily_returns(aligned["prices"])
    if returns[:, 0].std() == 0 or returns[:, 1].std() == 0:
        return None
    return float(np.corrcoef(returns[:, 0], returns[:, 1])[0, 1])


def redundant_holding(ctx: dict[str, Any], ticker: str) -> dict[str, Any] | None:
    """A candidate that moves almost identically to a holding of the same asset class adds no diversification."""
    info = ctx["info"][ticker]
    if info["assumption_class"] == "unclassified":
        return None
    best = None
    for held in ctx["held"]:
        if held == ticker or held not in ctx["series"] or ctx["info"][held]["assumption_class"] != info["assumption_class"]:
            continue
        corr = pair_correlation(ctx, held, ticker)
        if corr is not None and corr >= REDUNDANT_CORRELATION and (best is None or corr > best["correlation"]):
            best = {"ticker": held, "correlation": corr}
    return best


def discover(ctx: dict[str, Any], filters: dict[str, Any] | None = None, weights: dict[str, float] | None = None,
             sort: str = "fit") -> dict[str, Any]:
    filters = filters or {}
    factor_weights = {**default_factor_weights(ctx["rules"]), **(weights or {})}
    base_weights = {t: w for t, w in ctx["weights"].items() if w and w > 0 and t in ctx["series"]}
    universe_tickers = [t for t in ctx["tickers"] if t in ctx["series"]]
    stats = {t: history_stats(ctx, t) for t in universe_tickers}
    percentiles = factor_percentiles(ctx, universe_tickers, stats)
    total_weight = sum(max(w, 0) for w in factor_weights.values())
    items = []
    excluded_missing: dict[str, int] = {}
    for ticker in universe_tickers:
        info = ctx["info"][ticker]
        held = ticker in ctx["held"]
        stat = stats[ticker]
        if stat is None or stat["observations"] < 252:
            continue
        restriction = is_restricted(ctx, ticker)
        factors = percentiles[ticker]
        available_weight = sum(factor_weights[f] for f, v in factors.items() if v["percentile"] is not None)
        composite = (sum(factor_weights[f] * v["percentile"] for f, v in factors.items() if v["percentile"] is not None) / available_weight
                     if available_weight > 0 else None)
        coverage = available_weight / total_weight if total_weight > 0 else 0.0
        fit = evaluate_fit(ctx, ticker, base_weights) if not held and base_weights else {"available": False, "reason": "Already held." if held else "No priced holdings to compare against."}
        improves, reasons = improvement_verdict(fit) if not held else (False, ["Already held."])
        redundant = None if held else redundant_holding(ctx, ticker)
        if redundant:
            reasons = reasons + [f"Nearly identical to your holding {redundant['ticker']} (correlation {redundant['correlation']:.2f}); consider increasing that holding instead of adding this fund."]
        profile = ctx["sec_profiles"].get(ticker, {})
        items.append({
            "ticker": ticker, "name": info["name"], "asset_type": info["asset_type"], "category": info["category"],
            "group": info["group"], "class_label": info["class_label"], "region": info["region"], "sector": info.get("sector") or profile.get("sector"),
            "held": held, "restricted": restriction, "price": ctx["last"][ticker]["close"], "price_date": ctx["last"][ticker]["date"],
            "stats": stat, "factors": {key: {"label": FACTOR_LABELS[key], "percentile": value["percentile"], "inputs": value["inputs"]}
                                       for key, value in factors.items()},
            "standalone_score": composite if coverage >= 0.5 else None, "factor_coverage": coverage,
            "fit": fit, "improves": improves and not redundant, "improvement_reasons": reasons, "redundant_with": redundant,
            "fundamentals": {k: profile.get(k) for k in (
                "market_cap", "pe_ratio", "forward_pe", "price_to_book", "dividend_yield", "revenue_growth",
                "earnings_growth", "profit_margin", "debt_to_equity", "return_on_equity", "as_of")} if profile else None,
        })
    # Fit percentile among candidates evaluated.
    comparable = [i for i in items if i["fit"].get("available")]
    if comparable:
        vols = [-i["fit"]["delta_volatility"] for i in comparable]
        divs = [i["fit"]["delta_diversification_ratio"] for i in comparable]
        corrs = [-(i["fit"]["correlation_to_portfolio"] or 0) for i in comparable]
        tails = [-i["fit"]["delta_cvar_95_1d"] for i in comparable]
        for item in comparable:
            fit = item["fit"]
            fit["score"] = float(np.mean([
                percentile_rank(-fit["delta_volatility"], vols), percentile_rank(fit["delta_diversification_ratio"], divs),
                percentile_rank(-(fit["correlation_to_portfolio"] or 0), corrs), percentile_rank(-fit["delta_cvar_95_1d"], tails),
            ]))
    # Filters.
    def numeric(item: dict[str, Any], key: str) -> float | None:
        if key in {"vol_max"}:
            return item["stats"]["vol_3y"]
        if key == "momentum_min":
            return item["stats"]["momentum_12_1"]
        if key == "drawdown_max":
            return abs(item["stats"]["max_drawdown_3y"]) if item["stats"]["max_drawdown_3y"] is not None else None
        fundamentals = item["fundamentals"] or {}
        mapping = {"market_cap_min": "market_cap", "market_cap_max": "market_cap", "pe_max": "forward_pe",
                   "dividend_yield_min": "dividend_yield", "revenue_growth_min": "revenue_growth",
                   "earnings_growth_min": "earnings_growth", "profit_margin_min": "profit_margin"}
        value = fundamentals.get(mapping[key])
        if key == "pe_max" and value is None:
            value = fundamentals.get("pe_ratio")
        return value

    results = []
    for item in items:
        if filters.get("exclude_held", True) and item["held"]:
            continue
        if filters.get("hide_restricted", True) and item["restricted"]:
            continue
        if filters.get("asset_type"):
            wanted, actual = filters["asset_type"], item["asset_type"]
            if (wanted == "etf" and actual != "etf") or (wanted == "stock" and actual not in {"stock", "unknown"}):
                continue
        if filters.get("group") and item["group"] != filters["group"]:
            continue
        if filters.get("region") and item["region"] != filters["region"]:
            continue
        if filters.get("sector") and (item["sector"] or "").casefold() != filters["sector"].casefold():
            continue
        if filters.get("category") and filters["category"].casefold() not in item["category"].casefold():
            continue
        if filters.get("improves_only") and not item["improves"]:
            continue
        skip = False
        for key in ("market_cap_min", "market_cap_max", "pe_max", "dividend_yield_min", "revenue_growth_min",
                    "earnings_growth_min", "profit_margin_min", "vol_max", "momentum_min", "drawdown_max"):
            if filters.get(key) is None:
                continue
            value = numeric(item, key)
            if value is None:
                excluded_missing[key] = excluded_missing.get(key, 0) + 1
                skip = True
                break
            if key.endswith("_min") and value < filters[key]:
                skip = True
                break
            if (key.endswith("_max") or key == "pe_max") and value > filters[key]:
                skip = True
                break
        if not skip:
            results.append(item)
    keys = {
        "fit": lambda i: (i["fit"].get("score", -1), i["standalone_score"] or -1),
        "standalone": lambda i: (i["standalone_score"] if i["standalone_score"] is not None else -1, i["fit"].get("score", -1)),
        "momentum": lambda i: i["stats"]["momentum_12_1"] if i["stats"]["momentum_12_1"] is not None else -9,
        "volatility": lambda i: -(i["stats"]["vol_3y"] if i["stats"]["vol_3y"] is not None else 9),
    }
    results.sort(key=keys.get(sort, keys["fit"]), reverse=True)
    dates = [ctx["last"][t]["date"] for t in universe_tickers if t in ctx["last"]]
    return {
        "candidates": results, "count": len(results), "universe_size": len(universe_tickers),
        "excluded_for_missing_data": excluded_missing,
        "factor_weights": factor_weights, "factor_notes": FACTOR_NOTES, "factor_labels": FACTOR_LABELS,
        "normalization": ("Each factor is the percentile rank (0-100) within securities of the same type (funds or stocks) "
                          "that have the needed data. A standalone score is the weighted average of available factor percentiles, "
                          "shown only when factors covering at least half of the weight are available."),
        "fit_method": (f"Portfolio fit adds {FIT_FRACTION:.0%} of the candidate, funded pro rata from current priced holdings, "
                       "and compares volatility, diversification ratio, correlation, and one-day CVaR over the shared price history. "
                       "The fit score is the average percentile rank of those four changes among evaluated candidates."),
        "improvement_rule": ("A candidate 'improves' the portfolio when it lowers volatility by at least 0.10 percentage points or raises "
                             "the diversification ratio by 0.02 or more, without worsening one-day CVaR by more than 0.05 points."),
        "data_dates": {"oldest": min(dates) if dates else None, "newest": max(dates) if dates else None},
        "limitations": [
            "Standalone and fit rankings are separate; a high standalone score does not imply a good fit for your portfolio.",
            "Valuation, quality, growth and income factors are available only for securities whose fundamentals you imported; otherwise they are withheld.",
            "Percentile ranks are relative to the screened universe, not absolute measures of value.",
            "Momentum and risk are backward-looking and do not predict future returns.",
        ],
    }
