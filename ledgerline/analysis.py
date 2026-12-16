from __future__ import annotations

import math
from typing import Any

import numpy as np

from ledgerline import engine
from ledgerline.advisor import ADVISOR_VERSION, REDUNDANT_CORRELATION, discover, pair_correlation
from ledgerline.common import RequestError
from ledgerline.recommend import (
    OBJECTIVES, build_recommendations, contribution_only_plan, current_vector, describe_portfolio, full_rebalance_plan,
    low_turnover_improvement, make_model, prepare_constraints, resampled_ranges, solve,
)

REFERENCE_AMOUNT = 10_000.0
SHORTLIST_SIZE = 14


def select_shortlist(ctx: dict[str, Any], discovery: dict[str, Any]) -> list[dict[str, Any]]:
    candidates = [c for c in discovery["candidates"] if not c["held"] and not c["restricted"] and not c.get("redundant_with")]
    if ctx["weights"]:
        useful = [c for c in candidates if c["improves"]]
        useful.sort(key=lambda c: (c["fit"].get("score", -1), c["standalone_score"] or -1), reverse=True)
        # Keep the best two per asset class so the optimizer sees a diverse set of roles, not only bond funds.
        per_class: dict[str, int] = {}
        picked = []
        for candidate in useful:
            key = ctx["info"][candidate["ticker"]]["assumption_class"]
            if per_class.get(key, 0) >= 2:
                continue
            twin = any((pair_correlation(ctx, candidate["ticker"], other["ticker"]) or 0) >= REDUNDANT_CORRELATION
                       for other in picked if ctx["info"][other["ticker"]]["assumption_class"] == key)
            if twin:
                continue
            picked.append(candidate)
            per_class[key] = per_class.get(key, 0) + 1
        picked.sort(key=lambda c: (c["fit"].get("score", -1), c["standalone_score"] or -1), reverse=True)
        return picked[:SHORTLIST_SIZE]
    # No holdings: build a diversified starting set, at most two per asset class.
    pool = [c for c in candidates if c["asset_type"] == "etf" and c["stats"]["years"] >= 3]
    pool.sort(key=lambda c: (c["standalone_score"] if c["standalone_score"] is not None else 50), reverse=True)
    picked, counts = [], {}
    for candidate in pool:
        key = ctx["info"][candidate["ticker"]]["assumption_class"]
        if counts.get(key, 0) < 2 and candidate["group"] != "real_assets":
            picked.append(candidate)
            counts[key] = counts.get(key, 0) + 1
        if len(picked) >= 12:
            break
    return picked


MIN_WINDOW_OBS = 1260


def common_window(ctx: dict[str, Any], tickers: list[str]) -> int:
    sets = [set(ctx["series"][t]) for t in tickers if t in ctx["series"]]
    return len(set.intersection(*sets)) if sets else 0


def protect_window(ctx: dict[str, Any], held: list[str], candidates: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Drop the youngest candidates when they would shorten the shared analysis window for everything else."""
    kept, excluded = list(candidates), {}
    if not held or common_window(ctx, held) < MIN_WINDOW_OBS:
        return kept, excluded
    while kept and common_window(ctx, held + [c["ticker"] for c in kept]) < MIN_WINDOW_OBS:
        youngest = max(kept, key=lambda c: min(ctx["series"][c["ticker"]]))
        kept.remove(youngest)
        excluded[youngest["ticker"]] = (
            f"Its price history starts {min(ctx['series'][youngest['ticker']])}; modeling it together with the others would shorten the shared window "
            f"below {MIN_WINDOW_OBS // 252} years, so it is left for further research.")
    return kept, excluded


def optimizer_run(ctx: dict[str, Any], options: dict[str, Any], discovery: dict[str, Any] | None = None) -> dict[str, Any]:
    rules = ctx["rules"]
    objective = options.get("objective") or "balanced"
    if objective not in OBJECTIVES:
        raise RequestError(400, "Choose a supported optimization objective.")
    cash = max(float(options.get("cash") or 0.0), 0.0)
    discovery = discovery or discover(ctx, {"exclude_held": True, "hide_restricted": True})
    mode = options.get("candidates", "shortlist")
    shortlist = select_shortlist(ctx, discovery) if mode == "shortlist" else []
    held_priced = [t for t in ctx["held"] if t in ctx["series"] and ctx["weights"].get(t)]
    shortlist, window_excluded = protect_window(ctx, held_priced, shortlist)
    custom = [t.upper() for t in options.get("tickers", []) if t.upper() in ctx["series"]] if mode == "custom" else []
    universe_tickers = list(dict.fromkeys(held_priced + [c["ticker"] for c in shortlist] + custom))
    if len(universe_tickers) < 2:
        raise RequestError(409, "At least two securities with cached price history are needed. Refresh market data, add holdings, or add tickers to your watchlist.")
    model = make_model(ctx, universe_tickers)
    if model is None or len(model["tickers"]) < 2:
        raise RequestError(409, "The selected securities do not share enough price history (about two years) to optimize together.")
    current = current_vector(ctx, model)
    has_current = current.sum() > 0
    value = ctx["portfolio_value"]
    total = value + cash
    reference_used = total <= 0
    if reference_used:
        total = REFERENCE_AMOUNT
    notes: list[str] = []
    if reference_used:
        notes.append(f"No holdings or new cash were entered, so dollar amounts use an illustrative ${REFERENCE_AMOUNT:,.0f}.")
    modeled_share = float(sum(ctx["weights"].get(t, 0.0) for t in model["tickers"]))
    if has_current and modeled_share < 0.98:
        notes.append(f"{1 - modeled_share:.0%} of your portfolio could not be modeled (missing or short price history); weights are normalized over the modeled holdings.")
    turnover_pct = options.get("turnover_pct")
    turnover_cap = (float(turnover_pct) / 100) if turnover_pct not in (None, "") else rules["turnover_cap"]
    if not has_current:
        turnover_cap = 1.0
    plan = prepare_constraints(ctx, model)
    notes.extend(plan["notes"])
    mu, cov = model["mu"], model["cov"]
    # "Balance growth and stability" seeks the highest modeled return at the profile's risk level.
    engine_objective = "target_risk" if objective == "balanced" else objective
    kwargs: dict[str, Any] = {"turnover_cap": turnover_cap if has_current else None}
    if engine_objective == "target_risk":
        kwargs["target_vol"] = float(options.get("target_vol") or rules["target_vol"])
    try:
        if objective == "min_turnover":
            if not has_current:
                raise RequestError(409, "Minimizing turnover requires current holdings.")
            chosen = low_turnover_improvement(plan, model, ctx, current)
        else:
            chosen = solve(plan, mu, cov, engine_objective, ctx, current=current if has_current else None, **kwargs)
            if objective == "balanced" and chosen["objective_used"] == "target_risk":
                chosen["objective_used"] = "balanced"
    except engine.OptimizationError as exc:
        raise RequestError(409, str(exc)) from exc
    notes.extend(chosen["notes"])
    weights = chosen["weights"]
    # Alternatives.
    def alternative(scale: float, cap_delta: float, label: str, key: str) -> dict[str, Any] | None:
        try:
            alt_plan = prepare_constraints(ctx, model, equity_cap=min(1.0, max(0.05, rules["equity_cap"] * scale if scale < 1 else rules["equity_cap"] + cap_delta)))
            result = solve(alt_plan, mu, cov, "target_risk", ctx, current=current if has_current else None,
                           turnover_cap=turnover_cap if has_current else None, target_vol=rules["target_vol"] * (0.7 if scale < 1 else 1.3))
            return describe_portfolio(ctx, model, result["weights"], total, current, label, key)
        except engine.OptimizationError:
            return None

    comparison: dict[str, Any] = {}
    if has_current:
        comparison["current"] = describe_portfolio(ctx, model, current, total, current, "Current portfolio", "current")
    comparison["optimized"] = describe_portfolio(ctx, model, weights, total, current, "Optimized portfolio", "optimized")
    conservative = alternative(0.8, 0.0, "Conservative alternative", "conservative")
    aggressive = alternative(1.0, 0.15, "Aggressive alternative", "aggressive")
    if conservative:
        comparison["conservative"] = conservative
    if aggressive:
        comparison["aggressive"] = aggressive
    resample_objective = {"balanced": "target_risk", "min_turnover": "min_vol"}.get(chosen["objective_used"], chosen["objective_used"])
    ranges = resampled_ranges(model, plan, ctx, resample_objective,
                              current if has_current else np.zeros(len(current)),
                              {k: v for k, v in kwargs.items() if k in {"turnover_cap", "target_vol"}} if chosen["objective_used"] != "min_turnover" else {})
    # Frontier.
    frontier = None
    try:
        raw = engine.efficient_frontier(mu, cov, lower=plan["lower"], upper=plan["upper"], a_ub=plan["a_ub"], b_ub=plan["b_ub"])
        tickers = model["tickers"]
        def as_weights(vector: np.ndarray) -> dict[str, float]:
            return {t: round(float(w), 4) for t, w in zip(tickers, vector) if w > 0.0005}
        min_vol_w = engine.optimize(mu, cov, "min_vol", lower=plan["lower"], upper=plan["upper"], a_ub=plan["a_ub"], b_ub=plan["b_ub"])["weights"]
        max_sharpe_w = engine.optimize(mu, cov, "max_sharpe", lower=plan["lower"], upper=plan["upper"], a_ub=plan["a_ub"], b_ub=plan["b_ub"], rf=rules["rf"])["weights"]
        def point(vector: np.ndarray, label: str, key: str) -> dict[str, Any]:
            return {"key": key, "label": label, "volatility": float(math.sqrt(vector @ cov @ vector)),
                    "expected_return": float(mu @ vector), "weights": as_weights(vector)}
        points = [point(min_vol_w, "Minimum volatility", "min_vol"), point(max_sharpe_w, "Maximum modeled Sharpe", "max_sharpe"),
                  point(weights, "Selected optimized portfolio", "optimized")]
        if has_current:
            points.insert(0, point(current, "Current portfolio", "current"))
        frontier = {
            "curve": [{"volatility": p["volatility"], "expected_return": p["expected_return"], "weights": as_weights(p["weights"])} for p in raw["curve"]],
            "feasible": [{"volatility": p["volatility"], "expected_return": p["expected_return"]} for p in raw["random"]],
            "points": points,
            "note": "The frontier applies your position and group limits but not the turnover limit. Expected returns are planning assumptions, not forecasts.",
        }
    except engine.OptimizationError:
        frontier = None
    # Rebalancing.
    value_map = {t: (ctx["weights"].get(t) or 0.0) * value for t in ctx["held"] if ctx["weights"].get(t)}
    price_map = {t: ctx["last"].get(t, {}).get("close") for t in set(model["tickers"]) | set(value_map)}
    target_map = {t: float(w) for t, w in zip(model["tickers"], weights) if w > 0}
    contribution = contribution_only_plan(value_map, target_map, cash, price_map)
    full = full_rebalance_plan(ctx, value_map, target_map, cash, price_map)
    shortlist_by_ticker = {c["ticker"]: c for c in shortlist}
    current_metrics = comparison["current"]["metrics"] if has_current else comparison["optimized"]["metrics"]
    recommendations = build_recommendations(ctx, model, chosen, current, weights, ranges, {**{c["ticker"]: c for c in discovery["candidates"]}, **shortlist_by_ticker}, total, current_metrics)
    included = {r["ticker"] for r in recommendations} | set(model["tickers"])
    research = []
    for candidate in discovery["candidates"]:
        if candidate["ticker"] in included or candidate["restricted"] or candidate["held"]:
            continue
        if candidate["improves"] or (candidate["standalone_score"] or 0) >= 75 or candidate["ticker"] in window_excluded:
            research.append({
                "ticker": candidate["ticker"], "name": candidate["name"], "category": "Research further",
                "reason": window_excluded.get(candidate["ticker"]) or (
                    ("It passed the improvement screen but received little weight in the optimizer. " if candidate["improves"] else "") +
                    ("It ranks in the top quartile on standalone factors with available data." if (candidate["standalone_score"] or 0) >= 75 else "")),
                "standalone_score": candidate["standalone_score"], "fit_score": candidate["fit"].get("score"),
                "missing": [f for f, v in candidate["factors"].items() if v["percentile"] is None],
            })
    research.sort(key=lambda r: -(r["fit_score"] or r["standalone_score"] or 0))
    for ticker, reason in model["dropped"].items():
        if ticker in ctx["held"]:
            research.append({"ticker": ticker, "name": ctx["info"][ticker]["name"], "category": "Research further", "reason": reason,
                             "standalone_score": None, "fit_score": None, "missing": []})
    dates = [ctx["last"][t]["date"] for t in model["tickers"] if t in ctx["last"]]
    return {
        "model_version": ADVISOR_VERSION, "objective": chosen["objective_used"], "objective_label": OBJECTIVES[chosen["objective_used"]],
        "requested_objective": objective, "basis": ctx["profile_status"]["basis"], "profile_status": ctx["profile_status"],
        "total_investable": total, "portfolio_value": value, "cash": cash, "reference_amount_used": reference_used,
        "has_holdings": has_current, "turnover_cap": turnover_cap if has_current else None,
        "model": {
            "tickers": model["tickers"], "window_start": model["dates"][0], "window_end": model["dates"][-1],
            "observations": len(model["returns"]), "covariance": f"Ledoit-Wolf shrinkage (intensity {model['shrinkage']:.1%})",
            "expected_returns": ("Editable planning assumptions by asset class blended with "
                                 f"{rules['history_weight']:.0%} of clipped historical mean returns. Historical returns are not assumed to persist."),
            "assumptions": {t: float(m) for t, m in zip(model["tickers"], mu)}, "risk_free": rules["rf"],
            "dropped": model["dropped"], "constraints": plan["active"], "relaxations": plan["notes"],
            "data_as_of": max(dates) if dates else None, "oldest_price": min(dates) if dates else None,
        },
        "notes": notes, "comparison": comparison, "frontier": frontier, "recommendations": recommendations,
        "research_further": research[:8], "rebalancing": {"contribution_only": contribution, "full": full},
        "shortlist": [{"ticker": c["ticker"], "name": c["name"], "fit_score": c["fit"].get("score"), "standalone_score": c["standalone_score"],
                       "correlation": c["fit"].get("correlation_to_portfolio"), "delta_volatility": c["fit"].get("delta_volatility"),
                       "delta_diversification_ratio": c["fit"].get("delta_diversification_ratio"), "group": c["group"], "region": c["region"],
                       "sector": c["sector"], "reasons": c["improvement_reasons"]} for c in shortlist],
        "resampling": {"draws": ranges["draws"], "method": "21-day block bootstrap of daily returns; interquartile range of optimized weights"},
        "explanations": rules["explanations"],
    }
