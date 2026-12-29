from __future__ import annotations

import math
from typing import Any

import numpy as np

from ledgerline import engine
from ledgerline.advisor import (
    FIT_FRACTION, MIN_SHARED_OBS, STALE_DAYS, exposure_vector, history_stats, is_restricted, portfolio_exposure,
    position_cap,
)

OBJECTIVES = {
    "balanced": "Balance growth and stability (best return at your risk level)",
    "min_vol": "Minimize volatility",
    "max_sharpe": "Maximize modeled risk-adjusted return",
    "target_risk": "Target a specified risk level",
    "max_diversification": "Maximize diversification",
    "risk_parity": "Risk parity",
    "min_turnover": "Minimize turnover while improving risk",
}


# ------------------------------------------------------------------ model and constraints

def make_model(ctx: dict[str, Any], tickers: list[str]) -> dict[str, Any] | None:
    aligned = engine.align_prices(ctx["series"], tickers, min_obs=MIN_SHARED_OBS)
    used = aligned["tickers"]
    if not used:
        return None
    returns = engine.daily_returns(aligned["prices"])
    cov, shrink = engine.annual_covariance(returns)
    classes = [ctx["info"][t]["assumption_class"] for t in used]
    mu = engine.expected_returns(classes, ctx["rules"]["assumptions"], returns, ctx["rules"]["history_weight"])
    return {
        "tickers": used, "dropped": aligned["dropped"], "dates": aligned["dates"], "returns": returns, "cov": cov,
        "shrinkage": shrink, "mu": mu, "corr": engine.correlation_matrix(returns), "classes": classes,
        "groups": [ctx["info"][t]["group"] for t in used],
    }


def current_vector(ctx: dict[str, Any], model: dict[str, Any]) -> np.ndarray:
    vector = np.array([ctx["weights"].get(t, 0.0) or 0.0 for t in model["tickers"]], dtype=float)
    return vector / vector.sum() if vector.sum() > 0 else vector


def _feasible(lower: np.ndarray, upper: np.ndarray, a_ub: np.ndarray, b_ub: np.ndarray) -> bool:
    if lower.sum() > 1 + 1e-9 or upper.sum() < 1 - 1e-9:
        return False
    top = engine.maximum_return(np.zeros(len(lower)), lower, upper, a_ub if len(a_ub) else None, b_ub if len(a_ub) else None)
    return top is not None


def prepare_constraints(ctx: dict[str, Any], model: dict[str, Any], *, equity_cap: float | None = None,
                        equity_floor: float | None = None) -> dict[str, Any]:
    rules = ctx["rules"]
    tickers = model["tickers"]
    n = len(tickers)
    notes: list[str] = []
    upper = np.array([position_cap(ctx, t) for t in tickers])
    lower = np.zeros(n)
    groups = np.array(model["groups"])
    equity_cap = rules["equity_cap"] if equity_cap is None else equity_cap
    rows, limits, labels = [], [], []

    def add(mask: np.ndarray, limit: float, label: str, sign: float = 1.0) -> None:
        rows.append(sign * mask.astype(float))
        limits.append(sign * limit)
        labels.append(label)

    if equity_cap < 0.999:
        add(groups == "equity", equity_cap, f"Equity exposure at most {equity_cap:.0%}")
    if rules["real_assets_cap"] < 0.999:
        add(groups == "real_assets", rules["real_assets_cap"], f"Gold and commodities at most {rules['real_assets_cap']:.0%}")
    if rules["cash_like_min"] > 0:
        add(groups == "cash_like", rules["cash_like_min"], f"Cash-like at least {rules['cash_like_min']:.0%}", sign=-1.0)
    if equity_floor:
        add(groups == "equity", equity_floor, f"Equity exposure at least {equity_floor:.0%}", sign=-1.0)
    sector_rows = []
    sectors: dict[str, np.ndarray] = {}
    for index, ticker in enumerate(tickers):
        found = exposure_vector(ctx, ticker, "sector")
        if found:
            for sector, share in found[0].items():
                if sector != "Unspecified":
                    sectors.setdefault(sector, np.zeros(n))[index] = share
    for sector, vector in sectors.items():
        if vector.sum() > 0:
            sector_rows.append((vector, f"{sector} exposure at most {rules['sector_cap']:.0%}"))
    a_ub = np.array(rows) if rows else np.zeros((0, n))
    b_ub = np.array(limits) if limits else np.zeros(0)
    full_a = np.vstack([a_ub] + [row for row, _ in sector_rows]) if sector_rows else a_ub
    full_b = np.concatenate([b_ub, [rules["sector_cap"]] * len(sector_rows)]) if sector_rows else b_ub
    stage_labels = labels + [label for _, label in sector_rows]
    if _feasible(lower, upper, full_a, full_b):
        return {"lower": lower, "upper": upper, "a_ub": full_a, "b_ub": full_b, "notes": notes, "active": stage_labels}
    if sector_rows and _feasible(lower, upper, a_ub, b_ub):
        notes.append("Sector exposure limits were dropped because they could not be satisfied with the eligible funds.")
        return {"lower": lower, "upper": upper, "a_ub": a_ub, "b_ub": b_ub, "notes": notes, "active": labels}
    eligible = upper > 0
    widened = upper.copy()
    if eligible.any() and widened[eligible].sum() < 1.05:
        widened[eligible] = np.minimum(1.0, np.maximum(widened[eligible], 1.6 / eligible.sum()))
        notes.append("Position limits were widened because too few eligible funds were available to reach 100%.")
    if _feasible(lower, widened, a_ub, b_ub):
        return {"lower": lower, "upper": widened, "a_ub": a_ub, "b_ub": b_ub, "notes": notes, "active": labels}
    notes.append("Equity and cash-like limits were relaxed because the available funds could not satisfy them. "
                 "Add lower-risk or cash-like funds to the watchlist to meet your profile limits.")
    empty_a, empty_b = np.zeros((0, n)), np.zeros(0)
    if not _feasible(lower, widened, empty_a, empty_b):
        widened = np.where(eligible, 1.0, 0.0)
    return {"lower": lower, "upper": widened, "a_ub": empty_a, "b_ub": empty_b, "notes": notes, "active": []}


def solve(plan: dict[str, Any], mu: np.ndarray, cov: np.ndarray, objective: str, ctx: dict[str, Any], *,
          current: np.ndarray | None = None, turnover_cap: float | None = None, target_vol: float | None = None,
          min_return: float | None = None, max_vol: float | None = None) -> dict[str, Any]:
    rules = ctx["rules"]
    kwargs = dict(lower=plan["lower"], upper=plan["upper"], a_ub=plan["a_ub"], b_ub=plan["b_ub"], rf=rules["rf"],
                  gamma=rules["gamma"], current=current, target_vol=target_vol, min_return=min_return, max_vol=max_vol)
    notes: list[str] = []
    if objective == "target_risk":
        floor = engine.optimize(mu, cov, "min_vol", **{k: v for k, v in kwargs.items() if k in {"lower", "upper", "a_ub", "b_ub"}})["weights"]
        floor_vol = math.sqrt(float(floor @ cov @ floor))
        if target_vol is not None and target_vol < floor_vol:
            notes.append(f"The requested risk level is below the lowest achievable volatility ({floor_vol:.1%}) under your limits, so the minimum-volatility allocation is shown.")
            return {"weights": floor, "notes": notes, "objective_used": "min_vol", "turnover_cap_applied": False}
    if turnover_cap is not None and current is not None and turnover_cap < 0.999:
        try:
            result = engine.optimize(mu, cov, objective, turnover_cap=turnover_cap, **kwargs)
            return {"weights": result["weights"], "notes": notes, "objective_used": objective, "turnover_cap_applied": True}
        except engine.OptimizationError:
            notes.append(f"Your {turnover_cap:.0%} turnover limit could not be met while satisfying your other limits, so it was not applied.")
    result = engine.optimize(mu, cov, objective, **kwargs)
    return {"weights": result["weights"], "notes": notes, "objective_used": objective, "turnover_cap_applied": False}


def low_turnover_improvement(plan: dict[str, Any], model: dict[str, Any], ctx: dict[str, Any], current: np.ndarray) -> dict[str, Any]:
    cov, mu = model["cov"], model["mu"]
    base_vol = math.sqrt(float(current @ cov @ current))
    base_ret = float(mu @ current)
    target = min(base_vol, ctx["rules"]["target_vol"] * 1.05)
    for factor, tolerance in ((0.90, 0.0025), (0.93, 0.005), (0.96, 0.01), (0.98, 0.015)):
        try:
            result = engine.optimize(
                mu, cov, "min_turnover", lower=plan["lower"], upper=plan["upper"], a_ub=plan["a_ub"], b_ub=plan["b_ub"],
                current=current, max_vol=min(base_vol * factor, max(target, 0.0001)) if base_vol > target else base_vol * factor,
                min_return=base_ret - tolerance,
            )
            return {"weights": result["weights"], "notes": [
                f"Smallest set of changes found that lowers modeled volatility to about {factor:.0%} of today's level "
                f"while keeping assumed return within {tolerance * 100:.2f} percentage points."], "objective_used": "min_turnover",
                "turnover_cap_applied": False}
        except engine.OptimizationError:
            continue
    fallback = solve(plan, mu, cov, "min_vol", ctx, current=current, turnover_cap=ctx["rules"]["turnover_cap"])
    fallback["notes"].append("No low-turnover risk improvement satisfied your limits; the minimum-volatility allocation is shown instead.")
    return fallback


# ------------------------------------------------------------------ describing portfolios

def trade_costs(ctx: dict[str, Any], trades: dict[str, float]) -> dict[str, Any]:
    profile = ctx["profile"]
    significant = {t: v for t, v in trades.items() if abs(v) >= 1.0}
    commission = profile.get("commission_per_trade") or 0.0
    spread = profile.get("spread_bps")
    gross = sum(abs(v) for v in significant.values())
    spread_cost = gross * (spread / 10_000) / 2 if spread is not None else None
    total = commission * len(significant) + (spread_cost or 0.0)
    known = commission > 0 or spread is not None
    return {
        "trade_count": len(significant), "gross_traded": gross, "commission": commission * len(significant),
        "spread_cost": spread_cost, "estimated_total": total if known else None,
        "note": ("Costs use your entered commission and half of your entered bid-ask spread per dollar traded."
                 if known else "No commission or spread was entered, so transaction costs are unknown."),
    }


def describe_portfolio(ctx: dict[str, Any], model: dict[str, Any], weights: np.ndarray, total: float, current: np.ndarray,
                       label: str, key: str, *, include_forecast: bool = True) -> dict[str, Any]:
    tickers = model["tickers"]
    rules = ctx["rules"]
    metrics = engine.portfolio_metrics(weights, model["returns"], model["mu"], model["cov"], rules["rf"])
    contributions = engine.risk_contributions(weights, model["cov"])
    weight_map = {t: float(w) for t, w in zip(tickers, weights)}
    current_map = {t: float(w) for t, w in zip(tickers, current)}
    held_values = {t: (ctx["weights"].get(t) or 0.0) * ctx["portfolio_value"] for t in tickers}
    trades = {t: weights[i] * total - held_values[t] for i, t in enumerate(tickers)}
    allocations = [{
        "ticker": t, "name": ctx["info"][t]["name"], "weight": weight_map[t], "value": weight_map[t] * total,
        "current_weight": current_map[t], "change_pct_points": weight_map[t] - current_map[t],
        "change_value": trades[t], "risk_contribution": float(contributions[i]),
    } for i, t in enumerate(tickers) if weights[i] > 0 or current[i] > 0]
    allocations.sort(key=lambda item: -item["weight"])

    def aggregate(selector: Any) -> list[dict[str, Any]]:
        totals: dict[str, float] = {}
        for t, w in weight_map.items():
            totals[selector(t)] = totals.get(selector(t), 0.0) + w
        return sorted(({"name": k, "weight": v} for k, v in totals.items() if v > 0), key=lambda i: -i["weight"])

    forecast = None
    if include_forecast:
        series = model["returns"] @ weights
        horizon = min(max(rules["horizon_years"], 1), 30)
        forecast = engine.simulate_growth(
            start_value=total, monthly_contribution=rules["monthly_contribution"], horizon_years=horizon,
            annual_return=metrics["expected_return"], annual_volatility=metrics["volatility"], inflation=rules["inflation"],
            method="bootstrap", daily_portfolio_returns=series, simulations=1000,
        )
        forecast = {"horizon_years": horizon, "checkpoints": forecast["checkpoints"], "notes": forecast["notes"],
                    "probability_drawdown_20": forecast["probability_drawdown_20"],
                    "probability_below_contributions": forecast["probability_below_contributions"],
                    "method": forecast["method"], "return_basis": forecast["return_basis"]}
    return {
        "key": key, "label": label, "allocations": allocations, "metrics": metrics,
        "by_group": aggregate(lambda t: ctx["info"][t]["group"]), "by_class": aggregate(lambda t: ctx["info"][t]["class_label"]),
        "by_region": aggregate(lambda t: ctx["info"][t]["region"]),
        "by_sector": portfolio_exposure(ctx, weight_map, "sector"),
        "turnover": float(np.abs(weights - current).sum() / 2),
        "costs": trade_costs(ctx, trades), "forecast": forecast,
        "expected_return_assumption": metrics["expected_return"],
        "equity_share": float(sum(w for t, w in weight_map.items() if ctx["info"][t]["group"] == "equity")),
    }


# ------------------------------------------------------------------ rebalancing

def contribution_only_plan(values: dict[str, float], targets: dict[str, float], cash: float,
                           prices: dict[str, float | None]) -> dict[str, Any]:
    if cash <= 0:
        return {"available": False, "message": "Enter an amount of new cash to see a contribution-only plan.", "cash": cash, "buys": []}
    total = sum(values.values()) + cash
    gaps = {t: targets.get(t, 0.0) * total - values.get(t, 0.0) for t in set(targets) | set(values)}
    low, high = 0.0, max(max(gaps.values(), default=0.0), 0.0)
    for _ in range(80):
        theta = (low + high) / 2
        spent = sum(max(0.0, gap - theta) for gap in gaps.values())
        if spent > cash:
            low = theta
        else:
            high = theta
    buys = {t: max(0.0, gap - high) for t, gap in gaps.items()}
    spent = sum(buys.values())
    if 0 < spent < cash - 0.01:
        scale = cash / spent
        buys = {t: v * scale for t, v in buys.items()}
    after = {t: values.get(t, 0.0) + buys.get(t, 0.0) for t in gaps}
    drift_after = sum(abs(after[t] / total - targets.get(t, 0.0)) for t in gaps) / 2
    drift_before = sum(abs(values.get(t, 0.0) / (total - cash) - targets.get(t, 0.0)) for t in gaps) / 2 if total > cash else None
    return {
        "available": True, "cash": cash,
        "buys": sorted(({"ticker": t, "amount": v, "shares": (v / prices[t]) if prices.get(t) else None,
                         "weight_after": after[t] / total, "target_weight": targets.get(t, 0.0)}
                        for t, v in buys.items() if v >= 0.5), key=lambda item: -item["amount"]),
        "remaining_drift": drift_after, "drift_before": drift_before,
        "residual_overweights": sorted(({"ticker": t, "weight_after": after[t] / total, "target_weight": targets.get(t, 0.0)}
                                        for t in gaps if after[t] / total - targets.get(t, 0.0) > 0.005), key=lambda i: -i["weight_after"]),
        "note": "New cash is directed only to positions below target; nothing is sold, so overweight positions may remain until further contributions.",
    }


def full_rebalance_plan(ctx: dict[str, Any], values: dict[str, float], targets: dict[str, float], cash: float,
                        prices: dict[str, float | None]) -> dict[str, Any]:
    total = sum(values.values()) + max(cash, 0.0)
    trades = {t: targets.get(t, 0.0) * total - values.get(t, 0.0) for t in set(targets) | set(values)}
    holding_rows: dict[str, dict[str, float]] = {}
    for row in ctx["holdings"]:
        holding = holding_rows.setdefault(row["ticker"], {"cost_basis": 0.0})
        holding["cost_basis"] += row["cost_basis"]
    profile = ctx["profile"]
    rate = (profile.get("marginal_tax_rate_pct") or 0) / 100
    estimate = 0.0
    has_non_taxable_account = any(row["account_type"] != "personal" for row in ctx["holdings"])
    estimate_possible = (
        profile.get("tax_status") == "taxable" and rate > 0
        and not has_non_taxable_account
    )
    rows = []
    for ticker, amount in trades.items():
        if abs(amount) < 1.0:
            continue
        row = {"ticker": ticker, "action": "Buy" if amount > 0 else "Sell", "amount": amount,
               "shares": abs(amount) / prices[ticker] if prices.get(ticker) else None,
               "weight_before": values.get(ticker, 0.0) / (total - cash) if total > cash else 0.0,
               "weight_after": targets.get(ticker, 0.0)}
        if amount < 0 and estimate_possible:
            holding = holding_rows.get(ticker)
            current_value = values.get(ticker, 0.0)
            if holding and holding["cost_basis"] > 0 and current_value > 0:
                gain_share = 1 - holding["cost_basis"] / current_value
                gain = -amount * gain_share
                row["estimated_gain"] = gain
                estimate += max(gain, 0.0) * rate
            else:
                estimate_possible = False
        rows.append(row)
    rows.sort(key=lambda item: item["amount"])
    if estimate_possible and estimate > 0:
        tax_note = (
            "Tax-aware execution cannot be calculated reliably because Ledgerline does not store tax lots. "
            "The rough figure uses your average cost per holding and entered marginal rate; actual tax depends on "
            "the lots sold, holding periods, and account type."
        )
    elif has_non_taxable_account:
        tax_note = (
            "This combined portfolio includes retirement-account positions, but the plan does not assign trades to "
            "accounts, so a tax estimate is unavailable."
        )
    else:
        tax_note = (
            "Tax-aware execution cannot be calculated reliably because Ledgerline does not store tax lots. "
            "Enter taxable status and a marginal rate, with a cost basis for each holding sold, for a rough "
            "average-cost estimate."
        )
    return {
        "available": True, "cash": cash, "trades": rows, "turnover": sum(abs(v) for v in trades.values()) / 2 / total if total else 0.0,
        "costs": trade_costs(ctx, trades),
        "tax": {
            "reliable": False,
            "estimated_tax_on_sales": estimate if estimate_possible and estimate > 0 else None,
            "note": tax_note,
        },
        "note": "These are hypothetical trades for review. Ledgerline never places trades.",
    }


# ------------------------------------------------------------------ resampling

def resampled_ranges(model: dict[str, Any], plan: dict[str, Any], ctx: dict[str, Any], objective: str, current: np.ndarray,
                     kwargs: dict[str, Any], draws: int = 20, seed: int = 3) -> dict[str, Any]:
    rng = np.random.default_rng(seed)
    returns = model["returns"]
    rows = len(returns)
    block = engine.MONTH_DAYS
    collected = []
    for _ in range(draws):
        starts = rng.integers(0, rows - block, size=math.ceil(rows / block))
        index = np.concatenate([np.arange(s, s + block) for s in starts])[:rows]
        sample = returns[index]
        try:
            cov, _ = engine.annual_covariance(sample)
            mu = engine.expected_returns(model["classes"], ctx["rules"]["assumptions"], sample, ctx["rules"]["history_weight"])
            result = solve(plan, mu, cov, objective, ctx, current=current, **kwargs)
            collected.append(result["weights"])
        except engine.OptimizationError:
            continue
    if len(collected) < 5:
        return {"draws": len(collected), "low": None, "high": None}
    stacked = np.array(collected)
    return {"draws": len(collected), "low": np.percentile(stacked, 25, axis=0), "high": np.percentile(stacked, 75, axis=0)}


# ------------------------------------------------------------------ orchestration

def evidence_quality(ctx: dict[str, Any], ticker: str, stability_width: float | None) -> dict[str, Any]:
    points, reasons = 0, []
    stats = history_stats(ctx, ticker)
    years = stats["years"] if stats else 0
    if years >= 5:
        points += 2
        reasons.append(f"{years:.1f} years of price history.")
    elif years >= 3:
        points += 1
        reasons.append(f"{years:.1f} years of price history (moderate).")
    else:
        reasons.append(f"Only {years:.1f} years of history (short).")
    last = ctx["last"].get(ticker)
    if last and (ctx["today"] - __import__("datetime").date.fromisoformat(last["date"])).days <= STALE_DAYS:
        points += 1
        reasons.append("Price data is recent.")
    else:
        reasons.append("Price data is stale or missing.")
    if ctx["sec_profiles"].get(ticker) or ctx["exposures"].get(ticker):
        points += 1
        reasons.append("Imported fundamentals or fund exposures are available.")
    else:
        reasons.append("No fundamentals or exposures imported; valuation is unassessed.")
    if stability_width is not None and stability_width <= 0.06:
        points += 1
        reasons.append("The suggested weight is stable across resampled histories.")
    elif stability_width is not None:
        reasons.append("The suggested weight varies materially across resampled histories.")
    if ctx["profile_status"]["complete"]:
        points += 1
        reasons.append("Your profile has the essential suitability inputs.")
    else:
        reasons.append("Profile is incomplete, so this is illustrative.")
    tier = "Good (for a model-based estimate)" if points >= 5 else "Moderate" if points >= 3 else "Low"
    reasons.append("Expected returns are editable planning assumptions blended with limited history; no machine-learning forecast is used.")
    return {"tier": tier, "score": points, "max_score": 6, "reasons": reasons}


def category_for(old: float, new: float, restricted: bool) -> str:
    delta = new - old
    if restricted and old > 0:
        return "Consider reducing" if new > 0.005 else "Consider replacing"
    if old < 0.005 and new >= 0.02:
        return "Consider adding"
    if old >= 0.03 and new < 0.005:
        return "Consider replacing"
    if delta >= 0.02:
        return "Consider increasing"
    if delta <= -0.02 and new >= 0.005:
        return "Consider reducing"
    return "Hold / monitor"


def build_recommendations(ctx: dict[str, Any], model: dict[str, Any], optimized: dict[str, Any], current: np.ndarray,
                          weights: np.ndarray, ranges: dict[str, Any], discover_items: dict[str, dict[str, Any]],
                          total: float, current_metrics: dict[str, Any]) -> list[dict[str, Any]]:
    tickers = model["tickers"]
    contributions_now = engine.risk_contributions(current, model["cov"])
    contributions_new = engine.risk_contributions(weights, model["cov"])
    basis = "Suitability-informed model output" if ctx["profile_status"]["complete"] else "Illustrative model output (profile incomplete)"
    held_values = {t: (ctx["weights"].get(t) or 0.0) * ctx["portfolio_value"] for t in tickers}
    recommendations = []
    increases = [(i, t) for i, t in enumerate(tickers) if weights[i] - current[i] >= 0.02]
    for index, ticker in enumerate(tickers):
        info = ctx["info"][ticker]
        old, new = float(current[index]), float(weights[index])
        restricted = bool(is_restricted(ctx, ticker))
        category = category_for(old, new, restricted)
        if category == "Hold / monitor" and old < 0.005:
            continue
        low = float(ranges["low"][index]) if ranges.get("low") is not None else None
        high = float(ranges["high"][index]) if ranges.get("high") is not None else None
        if low is not None and high is not None:
            low, high = min(low, new), max(high, new)
        width = (high - low) if low is not None and high is not None else None
        item = discover_items.get(ticker)
        stats = history_stats(ctx, ticker)
        profile = ctx["sec_profiles"].get(ticker)
        replacements = []
        if category == "Consider replacing":
            for other_index, other in increases:
                correlation = float(model["corr"][index, other_index])
                if ctx["info"][other]["group"] == info["group"] and other != ticker and correlation >= 0.7:
                    replacements.append({"ticker": other, "name": ctx["info"][other]["name"], "correlation": correlation})
            replacements.sort(key=lambda r: -r["correlation"])
            replacements = replacements[:2]
            if not replacements:
                category = "Consider reducing"
        series = model["returns"][:, index]
        suggested_value = new * total
        horizon = min(max(ctx["rules"]["horizon_years"], 1), 30)
        distribution = None
        if suggested_value > 0:
            sim = engine.simulate_growth(
                start_value=suggested_value, monthly_contribution=0.0, horizon_years=horizon,
                annual_return=float(model["mu"][index]), annual_volatility=float(math.sqrt(model["cov"][index, index])),
                inflation=ctx["rules"]["inflation"], method="bootstrap", daily_portfolio_returns=series, simulations=800, seed=index + 1)
            distribution = {"horizon_years": horizon, "checkpoints": [c for c in sim["checkpoints"] if c["years"] in {1, 5, horizon}],
                            "method": sim["method"], "note": "Illustrative range for the suggested dollar amount; not a forecast."}
        thesis = _thesis(ctx, ticker, category, old, new, contributions_now[index], contributions_new[index], item, current_metrics, replacements)
        disadvantages = _disadvantages(ctx, ticker, category, stats, item, model, index, current_metrics)
        quality = evidence_quality(ctx, ticker, width)
        recommendations.append({
            "ticker": ticker, "name": info["name"], "category": category, "asset_type": info["asset_type"],
            "asset_class": info["class_label"], "group": info["group"], "region": info["region"], "held": ticker in ctx["held"],
            "price": ctx["last"].get(ticker, {}).get("close"), "price_date": ctx["last"].get(ticker, {}).get("date"),
            "retrieved_at": (ctx["meta"].get(ticker) or {}).get("fetched_at"),
            "current_weight": old, "suggested_weight": new, "suggested_range": [low, high],
            "current_value": held_values[ticker], "suggested_value": suggested_value, "change_value": suggested_value - held_values[ticker],
            "thesis": thesis, "evidence": _evidence(ticker, stats, item, model, index, contributions_now[index], contributions_new[index], old, new),
            "valuation": ({k: profile.get(k) for k in ("pe_ratio", "forward_pe", "price_to_book", "dividend_yield", "revenue_growth",
                                                        "earnings_growth", "profit_margin", "debt_to_equity", "return_on_equity", "as_of")}
                          if profile else None),
            "valuation_note": None if profile else "Valuation metrics are unavailable. Import fundamentals to assess valuation; none are estimated.",
            "risk": {"volatility_3y": stats["vol_3y"] if stats else None, "max_drawdown_3y": stats["max_drawdown_3y"] if stats else None,
                     "modeled_volatility": float(math.sqrt(model["cov"][index, index]))},
            "performance_context": {k: stats[k] for k in ("cagr_3y", "return_1y", "return_1m", "momentum_12_1", "years")} if stats else None,
            "diversification_impact": (item or {}).get("fit") if item and item.get("fit", {}).get("available") else {
                "available": False, "portfolio_before": current_metrics, "risk_contribution_before": float(contributions_now[index]),
                "risk_contribution_after": float(contributions_new[index])},
            "disadvantages": disadvantages, "evidence_quality": quality, "replacements": replacements,
            "distribution": distribution, "basis": basis,
            "selection_reason": _selection_reason(ctx, ticker, category, item, old, new),
            "restricted": restricted,
        })
    order = {"Consider adding": 0, "Consider increasing": 1, "Consider replacing": 2, "Consider reducing": 3, "Hold / monitor": 4}
    recommendations.sort(key=lambda r: (order[r["category"]], -abs(r["suggested_weight"] - r["current_weight"])))
    return recommendations


def _evidence(ticker: str, stats: dict[str, Any] | None, item: dict[str, Any] | None, model: dict[str, Any], index: int,
              rc_now: float, rc_new: float, old: float, new: float) -> list[dict[str, str]]:
    evidence = [{"label": "Allocation change", "value": f"{old:.1%} → {new:.1%}"},
                {"label": "Share of portfolio risk", "value": f"{rc_now:.1%} → {rc_new:.1%}"}]
    if stats:
        if stats["vol_3y"] is not None:
            evidence.append({"label": "Three-year volatility", "value": f"{stats['vol_3y']:.1%}"})
        if stats["max_drawdown_3y"] is not None:
            evidence.append({"label": "Three-year max drawdown", "value": f"{stats['max_drawdown_3y']:.1%}"})
        if stats["momentum_12_1"] is not None:
            evidence.append({"label": "12-1 month momentum", "value": f"{stats['momentum_12_1']:.1%}"})
    if item and item.get("fit", {}).get("available"):
        fit = item["fit"]
        evidence.append({"label": "Correlation with your portfolio", "value": f"{fit['correlation_to_portfolio']:.2f}" if fit["correlation_to_portfolio"] is not None else "n/a"})
        evidence.append({"label": f"Effect of a {FIT_FRACTION:.0%} position on volatility", "value": f"{fit['delta_volatility'] * 100:+.2f} percentage points"})
    return evidence


def _thesis(ctx: dict[str, Any], ticker: str, category: str, old: float, new: float, rc_now: float, rc_new: float,
            item: dict[str, Any] | None, metrics: dict[str, Any], replacements: list[dict[str, Any]]) -> str:
    info = ctx["info"][ticker]
    label = info["category"] if info["category"] else info["class_label"]
    if category == "Consider adding":
        text = f"The optimizer allocates {new:.1%} to {ticker} ({label}), a fund or stock you do not currently hold."
        if item and item.get("fit", {}).get("available"):
            fit = item["fit"]
            text += (f" At a 5% weight it changes modeled portfolio volatility by {fit['delta_volatility'] * 100:+.2f} percentage points "
                     f"and the diversification ratio by {fit['delta_diversification_ratio']:+.2f}; its correlation with your portfolio is "
                     f"{fit['correlation_to_portfolio']:.2f}." if fit["correlation_to_portfolio"] is not None else "")
        return text
    if category == "Consider increasing":
        return f"Raising {ticker} from {old:.1%} to {new:.1%} improves the modeled balance of return, risk and diversification under your constraints."
    if category == "Consider reducing":
        return (f"{ticker} is {old:.1%} of the portfolio but {rc_now:.1%} of modeled risk. Reducing it to {new:.1%} lowers its risk share to {rc_new:.1%}."
                if rc_now > old else f"Reducing {ticker} from {old:.1%} to {new:.1%} frees weight for holdings the optimizer found more efficient under your limits.")
    if category == "Consider replacing":
        names = ", ".join(r["ticker"] for r in replacements) or "other holdings"
        return f"The optimizer assigns {ticker} about {new:.1%} (from {old:.1%}) and moves the weight toward {names}, which serve a similar role."
    return f"{ticker} is close to its modeled allocation ({old:.1%} versus {new:.1%}); monitor rather than trade."


def _disadvantages(ctx: dict[str, Any], ticker: str, category: str, stats: dict[str, Any] | None, item: dict[str, Any] | None,
                   model: dict[str, Any], index: int, metrics: dict[str, Any]) -> list[str]:
    info = ctx["info"][ticker]
    notes = []
    if stats and stats["vol_3y"] is not None and stats["vol_3y"] > metrics["volatility"] * 1.1:
        notes.append(f"Its three-year volatility ({stats['vol_3y']:.1%}) is higher than your portfolio's modeled volatility ({metrics['volatility']:.1%}).")
    if item and item.get("fit", {}).get("available") and (item["fit"]["correlation_to_portfolio"] or 0) >= 0.85:
        notes.append("It is highly correlated with your current portfolio, so diversification benefit is limited.")
    if stats and stats["years"] < 3:
        notes.append(f"Only {stats['years']:.1f} years of price history are available, so estimates are less reliable.")
    if info["asset_type"] in {"stock", "unknown"}:
        notes.append("A single company carries idiosyncratic risk that diversified funds avoid.")
    if info["region"] not in {"U.S.", "Global"} and info["group"] == "equity":
        notes.append("International holdings add currency and foreign-market risk.")
    if info["group"] == "bond":
        notes.append("Bond prices can fall when interest rates rise.")
    if ticker not in ctx["sec_profiles"] and ticker not in ctx["exposures"]:
        notes.append("Valuation, fundamentals and holdings overlap are unavailable until you import them.")
    if category in {"Consider reducing", "Consider replacing"} and ticker in ctx["held"]:
        notes.append("Selling may trigger taxes and trading costs that this model cannot calculate without tax lots.")
    notes.append("Model-based allocations depend on assumed returns and historical risk, which may not persist.")
    return notes


def _selection_reason(ctx: dict[str, Any], ticker: str, category: str, item: dict[str, Any] | None, old: float, new: float) -> str:
    if item and item.get("improvement_reasons") and not item["held"]:
        return ("Selected because it passed the portfolio-improvement screen: " + " ".join(item["improvement_reasons"])
                + " It then received weight from the constrained optimizer.")
    if category == "Hold / monitor":
        return "Shown because it is a current holding whose modeled allocation is close to its current weight."
    return "Shown because the constrained optimizer changed its allocation relative to your current portfolio."
