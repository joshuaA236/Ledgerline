from __future__ import annotations

import bisect
import math
from datetime import date
from typing import Any

import numpy as np

from ledgerline import engine, universe
from ledgerline.advisor import STALE_DAYS, exposure_vector, fund_overlap, portfolio_exposure
from ledgerline.common import RequestError
from ledgerline.recommend import make_model

SEVERITY_RANK = {"high": 3, "medium": 2, "low": 1}
BENCHMARKS = ("SPY", "VOO", "IVV", "VTI")


def pct(value: float | None, digits: int = 1) -> str:
    return "n/a" if value is None or not math.isfinite(value) else f"{value * 100:.{digits}f}%"


def held_model(ctx: dict[str, Any]) -> dict[str, Any] | None:
    tickers = [t for t in ctx["held"] if t in ctx["series"] and ctx["weights"].get(t)]
    if not tickers:
        return None
    return make_model(ctx, tickers)


# ------------------------------------------------------------------ risk dashboard

def risk_dashboard(ctx: dict[str, Any], model: dict[str, Any] | None) -> dict[str, Any]:
    if model is None or len(model["tickers"]) == 0:
        return {"available": False, "message": "Add holdings and refresh market data to measure portfolio risk."}
    weights = np.array([ctx["weights"].get(t, 0.0) for t in model["tickers"]])
    weights = weights / weights.sum()
    series = model["returns"] @ weights
    metrics = engine.portfolio_metrics(weights, model["returns"], model["mu"], model["cov"], ctx["rules"]["rf"])
    growth = engine.growth_index(series)
    drawdown = engine.max_drawdown_series(growth)
    rolling = engine.rolling_volatility(series, 63)
    dates = model["dates"]
    step = max(1, len(growth) // 600)
    contributions = engine.risk_contributions(weights, model["cov"])
    weight_map = {t: float(w) for t, w in zip(model["tickers"], weights)}
    return {
        "available": True, "window_start": dates[0], "window_end": dates[-1], "observations": len(series),
        "metrics": metrics, "tickers": model["tickers"],
        "growth": [{"date": dates[i], "value": float(growth[i])} for i in range(0, len(growth), step)] + ([{"date": dates[-1], "value": float(growth[-1])}] if (len(growth) - 1) % step else []),
        "drawdown": [{"date": dates[i], "value": float(drawdown[i])} for i in range(0, len(drawdown), step)],
        "rolling_volatility": [{"date": dates[i + 62 + 1], "value": float(v)} for i, v in enumerate(rolling) if i % step == 0 and i + 63 < len(dates)],
        "correlation": {"labels": model["tickers"], "matrix": [[round(float(x), 3) for x in row] for row in model["corr"]]},
        "risk_contributions": sorted(({"ticker": t, "weight": weight_map[t], "risk_contribution": float(c)} for t, c in zip(model["tickers"], contributions)), key=lambda i: -i["risk_contribution"]),
        "sector": portfolio_exposure(ctx, weight_map, "sector"),
        "region": portfolio_exposure(ctx, weight_map, "country"),
        "by_class": _aggregate(ctx, weight_map, lambda t: ctx["info"][t]["class_label"]),
        "by_group": _aggregate(ctx, weight_map, lambda t: ctx["info"][t]["group"]),
        "disclosure": "Historical measures use today's weights over the shared price window with daily rebalancing; they are not your actual account performance.",
    }


def _aggregate(ctx: dict[str, Any], weights: dict[str, float], selector: Any) -> list[dict[str, Any]]:
    totals: dict[str, float] = {}
    for ticker, weight in weights.items():
        totals[selector(ticker)] = totals.get(selector(ticker), 0.0) + weight
    return sorted(({"name": k, "weight": v} for k, v in totals.items() if v > 0), key=lambda i: -i["weight"])


# ------------------------------------------------------------------ health findings and action center

def _changes(run: dict[str, Any], tickers: set[str] | None = None, limit: int = 4) -> list[dict[str, Any]]:
    result = []
    for rec in run["recommendations"]:
        if rec["category"] == "Hold / monitor":
            continue
        if tickers is not None and rec["ticker"] not in tickers and rec["current_weight"] > 0 and rec["suggested_weight"] <= rec["current_weight"]:
            continue
        result.append({"ticker": rec["ticker"], "name": rec["name"], "action": rec["category"], "from_pct": rec["current_weight"],
                       "to_pct": rec["suggested_weight"], "change_value": rec["change_value"]})
    return result[:limit]


def _alternatives(run: dict[str, Any], predicate: Any = None, limit: int = 3) -> list[dict[str, Any]]:
    items = [s for s in run["shortlist"] if predicate is None or predicate(s)]
    items.sort(key=lambda s: (s["correlation"] if s["correlation"] is not None else 1))
    return [{"ticker": s["ticker"], "name": s["name"], "correlation": s["correlation"],
             "delta_volatility": s["delta_volatility"],
             "why": f"Correlation with your portfolio {s['correlation']:.2f}; a 5% position changes modeled volatility by {s['delta_volatility'] * 100:+.2f} points."
                    if s["correlation"] is not None and s["delta_volatility"] is not None else "Passed the improvement screen."}
            for s in items[:limit]]


def portfolio_health(ctx: dict[str, Any], run: dict[str, Any] | None, model: dict[str, Any] | None, run_error: str | None = None) -> dict[str, Any]:
    findings: list[dict[str, Any]] = []
    rules = ctx["rules"]
    weights = {t: w for t, w in ctx["weights"].items() if w}
    impact = None
    if run and run.get("has_holdings") and "current" in run["comparison"]:
        cur, opt = run["comparison"]["current"]["metrics"], run["comparison"]["optimized"]["metrics"]
        impact = {"label": "Hypothetical effect of the optimized allocation",
                  "rows": [("Modeled volatility", pct(cur["volatility"]), pct(opt["volatility"])),
                           ("Largest position", pct(cur["largest_weight"]), pct(opt["largest_weight"])),
                           ("Effective number of holdings", f"{cur['effective_n']:.1f}", f"{opt['effective_n']:.1f}"),
                           ("Diversification ratio", f"{cur['diversification_ratio']:.2f}", f"{opt['diversification_ratio']:.2f}"),
                           ("One-day CVaR (95%)", pct(cur["cvar_95_1d"], 2), pct(opt["cvar_95_1d"], 2)),
                           ("Historical max drawdown", pct(cur["max_drawdown"]), pct(opt["max_drawdown"]))]}

    def add(fid: str, severity: str, category: str, title: str, issue: str, evidence: list[tuple[str, str]], why: str,
            alternatives: list[dict[str, Any]] | None = None, changes: list[dict[str, Any]] | None = None,
            risks: list[str] | None = None, magnitude: float = 0.0, with_impact: bool = True) -> None:
        findings.append({
            "id": fid, "severity": severity, "category": category, "title": title, "issue": issue,
            "evidence": [{"label": a, "value": b} for a, b in evidence], "why_it_matters": why,
            "alternatives": alternatives or [], "proposed_changes": changes or [],
            "impact": impact if with_impact and impact and changes else None,
            "risks": (risks or []) + ["Estimates rely on historical data and planning assumptions that may not hold.",
                                      "Changing positions can create taxes and trading costs that are not fully modeled."],
            "magnitude": magnitude, "illustrative": not ctx["profile_status"]["complete"],
        })

    # Restrictions
    for ticker, weight in weights.items():
        from ledgerline.advisor import is_restricted
        reason = is_restricted(ctx, ticker)
        if reason:
            add(f"restricted-{ticker}", "high", "Restrictions", f"{ticker} conflicts with your profile",
                f"You hold {ticker} ({pct(weight)} of priced holdings), which is restricted. {reason}",
                [("Position", pct(weight)), ("Restriction", reason)],
                "Holdings that conflict with your own restrictions undermine the allocation you intended.",
                _alternatives(run) if run else None, _changes(run, {ticker}) if run else None, magnitude=weight)
    if weights:
        top = sorted(weights.items(), key=lambda i: -i[1])
        top_t, top_w = top[0]
        cap = rules["etf_cap"] if ctx["info"][top_t]["asset_type"] == "etf" else rules["stock_cap"]
        eff = engine.effective_number(np.array(list(weights.values())))
        if len(weights) == 1 or top_w >= min(0.35, max(cap, 0.01)) and top_w > cap or top_w >= 0.5:
            severity = "high" if top_w >= 0.5 else "medium"
            add("concentration", severity, "Concentration", f"{top_t} is {pct(top_w)} of your portfolio",
                f"{top_t} makes up {pct(top_w)} of priced holdings; the top three positions hold {pct(sum(w for _, w in top[:3]))}. "
                f"Your profile limits a single {'fund' if ctx['info'][top_t]['asset_type'] == 'etf' else 'stock'} to {pct(cap, 0)}.",
                [("Largest position", f"{top_t} {pct(top_w)}"), ("Top three positions", pct(sum(w for _, w in top[:3]))),
                 ("Effective number of holdings", f"{eff:.1f}"), ("Your position limit", pct(cap, 0))],
                "When one position dominates, a decline in that holding drives most of the portfolio's result.",
                _alternatives(run) if run else None, _changes(run, {top_t}) if run else None, magnitude=top_w)
    # Correlation and overlap
    if model is not None and len(model["tickers"]) >= 2:
        corr = model["corr"]
        pairs = []
        for i in range(len(model["tickers"])):
            for j in range(i + 1, len(model["tickers"])):
                a, b = model["tickers"][i], model["tickers"][j]
                overlap = fund_overlap(ctx, a, b)
                wa, wb = weights.get(a, 0), weights.get(b, 0)
                if min(wa, wb) >= 0.08 and (corr[i, j] >= 0.90 or (overlap is not None and overlap >= 0.4)):
                    pairs.append((a, b, float(corr[i, j]), overlap, wa + wb))
        for a, b, c, overlap, combined in sorted(pairs, key=lambda p: -p[4])[:3]:
            both_etfs = ctx["info"][a]["asset_type"] == "etf" and ctx["info"][b]["asset_type"] == "etf"
            evidence = [("Return correlation", f"{c:.2f}"), ("Combined weight", pct(combined)),
                        ("Weights", f"{a} {pct(weights.get(a))}, {b} {pct(weights.get(b))}")]
            if overlap is not None:
                evidence.append(("Holdings overlap (imported data)", pct(overlap)))
            else:
                evidence.append(("Holdings overlap", "Not measured — import fund holdings to confirm"))
            add(f"overlap-{a}-{b}", "high" if combined >= 0.6 else "medium", "Overlapping exposure",
                (f"{a} and {b} have overlapping ETF exposure" if both_etfs else f"{a} and {b} behave very similarly"),
                f"{a} and {b} have a historical return correlation of {c:.2f} and together are {pct(combined)} of the portfolio.",
                evidence, "Holdings that move together may fall together in a market decline, so owning both adds less diversification than it appears.",
                _alternatives(run) if run else None, _changes(run, {a, b}) if run else None, magnitude=combined)
    # Equity share and missing diversification
    equity_share = sum(w for t, w in weights.items() if ctx["info"][t]["group"] == "equity")
    safe_share = sum(w for t, w in weights.items() if ctx["info"][t]["group"] in {"bond", "cash_like"})
    if weights and equity_share > rules["equity_cap"] + 0.05:
        add("equity-limit", "high" if equity_share > rules["equity_cap"] + 0.2 else "medium", "Risk vs. profile",
            f"Equity exposure is {pct(equity_share)} versus a {pct(rules['equity_cap'], 0)} profile limit",
            f"Equities are {pct(equity_share)} of priced holdings, above the {pct(rules['equity_cap'], 0)} ceiling implied by your risk tolerance, horizon and objective.",
            [("Equity share", pct(equity_share)), ("Profile limit", pct(rules["equity_cap"], 0)), ("Bonds and cash-like", pct(safe_share))],
            "Your profile rules signal a lower tolerance for equity declines than your current mix carries.",
            _alternatives(run, lambda s: s["group"] in {"bond", "cash_like"}) if run else None,
            [c for c in _changes(run, None, 6) if ctx["info"].get(c["ticker"], {}).get("group") in {"bond", "cash_like"} or c["to_pct"] < c["from_pct"]][:4] if run else None,
            magnitude=equity_share - rules["equity_cap"])
    elif weights and safe_share < 0.02 and rules["equity_cap"] < 0.999:
        add("no-ballast", "medium", "Missing diversification", "No bond or cash-like holdings",
            f"Your holdings have no bonds or cash-like funds, although your profile allows at most {pct(rules['equity_cap'], 0)} in equities.",
            [("Bonds and cash-like", pct(safe_share)), ("Equity limit from profile", pct(rules["equity_cap"], 0))],
            "Lower-volatility assets can cushion equity declines and provide funds for withdrawals.",
            _alternatives(run, lambda s: s["group"] in {"bond", "cash_like"}) if run else None, _changes(run, None) if run else None, magnitude=0.3)
    # Geographic
    equity_weights = {t: w for t, w in weights.items() if ctx["info"][t]["group"] == "equity"}
    if equity_weights and equity_share >= 0.3:
        us = sum(w for t, w in equity_weights.items() if ctx["info"][t]["region"] == "U.S.")
        known = sum(w for t, w in equity_weights.items() if ctx["info"][t]["region"] != "Unknown")
        share = us / known if known else 0
        if share >= 0.9:
            add("geography", "low", "Geographic concentration", f"{pct(share, 0)} of your equity exposure is U.S.",
                f"Based on fund region labels, {pct(share)} of equity holdings are U.S. securities.",
                [("U.S. share of equities", pct(share)), ("International share", pct(1 - share)), ("Basis", "Built-in region labels")],
                "Concentrating in one country ties results to that market and currency.",
                _alternatives(run, lambda s: s["region"] not in {"U.S.", "Global"} and s["group"] == "equity") if run else None,
                [c for c in _changes(run, None, 6) if ctx["info"].get(c["ticker"], {}).get("region") not in {"U.S.", "Global", None}][:3] if run else None,
                magnitude=share - 0.8)
    # Sector imbalance
    sector = portfolio_exposure(ctx, weights, "sector")
    if sector["coverage"] >= 0.5 and sector["items"]:
        covered_equity = sector["items"][0]
        if covered_equity["weight"] >= rules["sector_cap"] - 0.05 and covered_equity["name"] != "Unspecified":
            add("sector", "high" if covered_equity["weight"] > rules["sector_cap"] + 0.1 else "medium", "Sector imbalance",
                f"{covered_equity['name']} is {pct(covered_equity['weight'])} of your portfolio",
                f"Look-through sector data shows {pct(covered_equity['weight'])} in {covered_equity['name']} (coverage {pct(sector['coverage'], 0)} of holdings).",
                [("Largest sector", f"{covered_equity['name']} {pct(covered_equity['weight'])}"), ("Your sector limit", pct(rules["sector_cap"], 0)),
                 ("Sector data coverage", pct(sector["coverage"], 0))],
                "A single sector can decline sharply for reasons unrelated to the broader market.",
                _alternatives(run) if run else None, _changes(run, None) if run else None, magnitude=covered_equity["weight"] - rules["sector_cap"])
    # Risk contributions
    if model is not None and len(model["tickers"]) >= 2:
        w = np.array([weights.get(t, 0.0) for t in model["tickers"]])
        w = w / w.sum()
        rc = engine.risk_contributions(w, model["cov"])
        for i, ticker in enumerate(model["tickers"]):
            if rc[i] >= 0.30 and rc[i] >= 1.4 * w[i]:
                add(f"risk-{ticker}", "medium", "Unexpected risk exposure", f"{ticker} drives {pct(float(rc[i]), 0)} of modeled risk with {pct(float(w[i]), 0)} of the money",
                    f"{ticker} is {pct(float(w[i]))} of priced holdings but contributes {pct(float(rc[i]))} of modeled portfolio variance.",
                    [("Weight", pct(float(w[i]))), ("Share of risk", pct(float(rc[i]))), ("Multiple", f"{rc[i] / w[i]:.1f}x its weight")],
                    "A volatile or highly correlated holding can dominate portfolio swings even when its weight looks modest.",
                    _alternatives(run) if run else None, _changes(run, {ticker}) if run else None, magnitude=float(rc[i] - w[i]))
    # Volatility and drawdown vs profile
    if model is not None:
        w = np.array([weights.get(t, 0.0) for t in model["tickers"]])
        w = w / w.sum()
        metrics = engine.portfolio_metrics(w, model["returns"], model["mu"], model["cov"], rules["rf"])
        comfort = universe.DRAWDOWN_COMFORT[rules["risk"]]
        if metrics["volatility"] > rules["target_vol"] * 1.2 or abs(metrics["max_drawdown"]) > comfort:
            add("risk-vs-profile", "medium", "Risk vs. profile", "Historical risk exceeds your profile's comfort level",
                f"Modeled volatility is {pct(metrics['volatility'])} (profile target about {pct(rules['target_vol'], 0)}) and the worst historical decline was {pct(abs(metrics['max_drawdown']))} (comfort level {pct(comfort, 0)}).",
                [("Modeled volatility", pct(metrics["volatility"])), ("Profile target", pct(rules["target_vol"], 0)),
                 ("Max historical drawdown", pct(metrics["max_drawdown"])), ("Drawdown comfort level", pct(comfort, 0)),
                 ("One-day CVaR (95%)", pct(metrics["cvar_95_1d"], 2))],
                "A portfolio that is riskier than you are comfortable with can lead to selling during declines.",
                _alternatives(run) if run else None, _changes(run, None) if run else None, magnitude=max(metrics["volatility"] - rules["target_vol"], abs(metrics["max_drawdown"]) - comfort))
    # Drift versus user targets
    targets = ctx["targets"]
    if targets and weights:
        drifts = [(t, weights.get(t, 0.0) - targets[t] / 100) for t in targets if t in weights]
        big = [(t, d) for t, d in drifts if abs(d) >= 0.05]
        if big:
            t, d = max(big, key=lambda i: abs(i[1]))
            add("drift", "medium" if abs(d) >= 0.10 else "low", "Allocation drift", f"{t} is {abs(d) * 100:.1f} points {'above' if d > 0 else 'below'} your target",
                f"{len(big)} holding(s) differ from your own targets by 5 points or more.",
                [(f"{tt} drift", f"{dd * 100:+.1f} points") for tt, dd in sorted(big, key=lambda i: -abs(i[1]))[:4]],
                "Drift quietly changes your risk level away from the allocation you chose.", None, None, magnitude=abs(d), with_impact=False)
    # Fundamentals
    for ticker in weights:
        profile = ctx["sec_profiles"].get(ticker)
        if not profile:
            continue
        negative = profile.get("revenue_growth") is not None and profile.get("earnings_growth") is not None and profile["revenue_growth"] < 0 and profile["earnings_growth"] < 0
        leveraged = profile.get("debt_to_equity") is not None and profile["debt_to_equity"] > 2
        if negative or leveraged:
            evidence = [("Data as of", profile.get("as_of") or "unknown")]
            if profile.get("revenue_growth") is not None:
                evidence.append(("Revenue growth", pct(profile["revenue_growth"])))
            if profile.get("earnings_growth") is not None:
                evidence.append(("Earnings growth", pct(profile["earnings_growth"])))
            if profile.get("debt_to_equity") is not None:
                evidence.append(("Debt-to-equity", f"{profile['debt_to_equity']:.2f}"))
            add(f"fundamentals-{ticker}", "medium", "Fundamentals", f"{ticker}: weak reported fundamentals in your imported data",
                f"{ticker} shows {'negative revenue and earnings growth' if negative else 'debt-to-equity above 2'} in the fundamentals you imported.",
                evidence, "Weakening growth or high leverage can raise the risk of further declines, though a single snapshot cannot show a trend.",
                _alternatives(run) if run else None, _changes(run, {ticker}) if run else None, magnitude=weights[ticker], with_impact=False)
    # Data quality
    problems = []
    unpriced = [t for t in ctx["held"] if t not in ctx["last"]]
    if unpriced:
        add("dq-unpriced", "high", "Data quality", f"No cached prices for {', '.join(unpriced)}",
            "These holdings are excluded from value, weights and every analysis until market data is refreshed.",
            [("Missing prices", ", ".join(unpriced))], "Missing holdings make portfolio value and risk understate your actual exposure.", with_impact=False, magnitude=1.0)
    stale = [t for t in ctx["held"] if t in ctx["last"] and (ctx["today"] - date.fromisoformat(ctx["last"][t]["date"])).days > STALE_DAYS]
    if stale:
        add("dq-stale", "medium", "Data quality", f"Prices for {', '.join(stale)} are more than {STALE_DAYS} days old",
            "Values and weights use the last cached closing price. Refresh market data before acting on them.",
            [(t, ctx["last"][t]["date"]) for t in stale], "Stale prices can misstate position sizes and drift.", with_impact=False, magnitude=0.5)
    if model is not None:
        for ticker, reason in model["dropped"].items():
            if ticker in ctx["held"]:
                problems.append(f"{ticker}: {reason}")
    if problems:
        add("dq-history", "medium", "Data quality", "Some holdings have too little shared history to analyze",
            "Correlation, risk and optimization exclude these holdings.", [("Excluded", "; ".join(problems[:3]))],
            "Excluded holdings are not reflected in risk estimates.", with_impact=False, magnitude=0.4)
    unclassified = [t for t in weights if not ctx["info"][t]["classified"]]
    if unclassified:
        add("dq-class", "low", "Data quality", f"{', '.join(unclassified)} could not be classified",
            "Unclassified holdings are treated as equities for limits and return assumptions. Import a security profile with an asset class to correct this.",
            [("Unclassified", ", ".join(unclassified))], "Misclassification can distort allocation limits and expected-return assumptions.", with_impact=False, magnitude=0.2)
    if not ctx["profile_status"]["complete"]:
        add("dq-profile", "medium", "Data quality", "Investment profile is incomplete",
            ctx["profile_status"]["message"], [("Missing", ", ".join(ctx["profile_status"]["missing"]))],
            "Without suitability inputs, allocations are illustrative and not tailored to you.", with_impact=False, magnitude=0.6)
    if weights and sector["coverage"] < 0.5 and equity_share > 0.3:
        add("dq-sector", "low", "Data quality", "Sector exposure cannot be measured for most holdings",
            f"Only {pct(sector['coverage'], 0)} of holdings have sector data. Import fund exposures or security profiles to measure sector concentration.",
            [("Sector data coverage", pct(sector["coverage"], 0))], "Hidden sector concentration cannot be flagged without data.", with_impact=False, magnitude=0.1)
    findings.sort(key=lambda f: (-SEVERITY_RANK[f["severity"]], -f["magnitude"]))
    summary = {level: sum(1 for f in findings if f["severity"] == level) for level in SEVERITY_RANK}
    return {"findings": findings, "summary": summary, "run_error": run_error, "impact": impact}


def action_center(health: dict[str, Any], limit: int = 8) -> list[dict[str, Any]]:
    labels = {"high": "HIGH PRIORITY", "medium": "MEDIUM PRIORITY", "low": "LOW PRIORITY"}
    actions = []
    for finding in health["findings"][:limit]:
        candidates = finding["alternatives"]
        actions.append({
            "id": finding["id"], "priority": labels[finding["severity"]], "severity": finding["severity"],
            "title": finding["title"], "issue": finding["issue"], "why_it_matters": finding["why_it_matters"],
            "potential_action": (
                "Evaluate the proposed allocation changes below and the candidate securities selected by the recommendation engine."
                if finding["proposed_changes"] else
                "Review the underlying data or your own targets, then refresh or update them."),
            "candidates": candidates, "proposed_changes": finding["proposed_changes"], "expected_impact": finding["impact"],
            "risks": finding["risks"][:2], "illustrative": finding["illustrative"],
        })
    return actions


# ------------------------------------------------------------------ scenarios and forecasts

def _price_on_or_after(dates: list[str], target: str) -> int | None:
    index = bisect.bisect_left(dates, target)
    return index if index < len(dates) else None


def historical_replays(ctx: dict[str, Any], weights: dict[str, float]) -> list[dict[str, Any]]:
    results = []
    sorted_dates = {t: sorted(ctx["series"][t]) for t in weights if t in ctx["series"]}
    for window in universe.HISTORICAL_WINDOWS:
        per_asset, covered, used = {}, 0.0, []
        for ticker, weight in weights.items():
            dates = sorted_dates.get(ticker)
            if not dates or dates[0] > window["start"] or dates[-1] < window["end"]:
                continue
            start = _price_on_or_after(dates, window["start"])
            end = bisect.bisect_right(dates, window["end"]) - 1
            if start is None or end <= start:
                continue
            series = ctx["series"][ticker]
            per_asset[ticker] = series[dates[end]] / series[dates[start]] - 1
            covered += weight
            used.append(ticker)
        total = sum(weights.values())
        coverage = covered / total if total else 0.0
        entry = {"id": window["id"], "label": window["label"], "start": window["start"], "end": window["end"], "kind": window["kind"],
                 "coverage": coverage, "type": "Historical replay"}
        if coverage < 0.8:
            entry.update({"available": False, "message": f"Price history covers only {pct(coverage, 0)} of your portfolio for this window (80% needed)."})
        else:
            normalized = {t: weights[t] / covered for t in used}
            ret = sum(normalized[t] * per_asset[t] for t in used)
            common = sorted(set.intersection(*(set(d for d in ctx["series"][t] if window["start"] <= d <= window["end"]) for t in used)))
            drawdown = None
            if len(common) > 5:
                matrix = np.array([[ctx["series"][t][d] for t in used] for d in common])
                daily = matrix[1:] / matrix[:-1] - 1
                values = engine.growth_index(daily @ np.array([normalized[t] for t in used]))
                drawdown = float(engine.max_drawdown_series(values).min())
            entry.update({"available": True, "portfolio_return": ret, "max_drawdown": drawdown,
                          "holdings": [{"ticker": t, "return": float(per_asset[t]), "weight": normalized[t]} for t in used],
                          "excluded": [t for t in weights if t not in used]})
        results.append(entry)
    return results


def market_betas(ctx: dict[str, Any], tickers: list[str]) -> tuple[dict[str, float], str | None]:
    benchmark = next((b for b in BENCHMARKS if b in ctx["series"]), None)
    if benchmark is None:
        return {}, None
    betas = {}
    for ticker in tickers:
        aligned = engine.align_prices(ctx["series"], [benchmark, ticker], min_obs=252, max_obs=1260)
        if len(aligned["tickers"]) == 2:
            returns = engine.daily_returns(aligned["prices"])
            order = aligned["tickers"].index(benchmark)
            other = 1 - order
            variance = returns[:, order].var()
            if variance > 0:
                betas[ticker] = float(np.cov(returns[:, other], returns[:, order])[0, 1] / variance)
    return betas, benchmark


def hypothetical_shock(ctx: dict[str, Any], weights: dict[str, float], total: float, shocks: dict[str, float],
                       sector_shocks: dict[str, float], market_shock: float | None, label: str) -> dict[str, Any]:
    rows, unclassified = [], []
    betas, benchmark = ({}, None)
    if market_shock is not None:
        betas, benchmark = market_betas(ctx, list(weights))
    for ticker, weight in weights.items():
        info = ctx["info"][ticker]
        shock = 0.0
        basis = []
        if market_shock is not None:
            if ticker in betas:
                shock += betas[ticker] * market_shock
                basis.append(f"beta {betas[ticker]:.2f} to {benchmark}")
            else:
                basis.append("no beta available")
        if info["shock_group"] in shocks and shocks[info["shock_group"]] is not None and market_shock is None:
            shock += shocks[info["shock_group"]]
            basis.append(universe.SHOCK_GROUPS[info["shock_group"]])
        if sector_shocks:
            vector = exposure_vector(ctx, ticker, "sector")
            if vector:
                for sector, value in sector_shocks.items():
                    for name, share in vector[0].items():
                        if name.casefold() == sector.casefold():
                            shock += share * value
                            basis.append(f"{sector} exposure {share:.0%}")
        if not info["classified"]:
            unclassified.append(ticker)
        rows.append({"ticker": ticker, "weight": weight, "shock": shock, "impact": weight * shock, "basis": "; ".join(basis) or "no matching shock"})
    portfolio = sum(r["impact"] for r in rows)
    return {"type": "User-defined hypothetical shock", "label": label, "portfolio_return": portfolio, "loss_value": portfolio * total,
            "holdings": rows, "unclassified": unclassified,
            "note": "Shocks are assumptions you set or preset illustrations, not predictions or probabilities."}


def scenario_analysis(ctx: dict[str, Any], weights: dict[str, float], body: dict[str, Any], forecast_summary: dict[str, Any] | None) -> dict[str, Any]:
    total = ctx["portfolio_value"]
    replays = historical_replays(ctx, weights)
    presets = []
    for key, preset in universe.SHOCK_PRESETS.items():
        result = hypothetical_shock(ctx, weights, total, preset["shocks"], {}, None, preset["label"])
        result.update({"id": key, "description": preset["description"], "shocks": preset["shocks"]})
        presets.append(result)
    custom = None
    if any(k in body for k in ("shocks", "sector_shocks", "market_shock_pct")):
        shocks = {k: (float(v) / 100 if v not in (None, "") else None) for k, v in (body.get("shocks") or {}).items() if k in universe.SHOCK_GROUPS}
        sector = {k: float(v) / 100 for k, v in (body.get("sector_shocks") or {}).items() if v not in (None, "")}
        market = float(body["market_shock_pct"]) / 100 if body.get("market_shock_pct") not in (None, "") else None
        custom = hypothetical_shock(ctx, weights, total, shocks, sector, market, "Your custom shock")
    return {"portfolio_value": total, "historical": replays, "presets": presets, "custom": custom, "probabilistic": forecast_summary,
            "shock_groups": universe.SHOCK_GROUPS,
            "definitions": {
                "Historical replay": "What today's weights would have returned over a fixed past window, using adjusted prices. Past episodes will not repeat exactly.",
                "User-defined hypothetical shock": "A percentage move you assign to asset groups, sectors or the market. It is a what-if, not a forecast.",
                "Probabilistic forecast": "Simulated outcome ranges from the forecasting model, with stated assumptions and uncertainty."}}


def portfolio_forecast(ctx: dict[str, Any], weights: dict[str, float], body: dict[str, Any]) -> dict[str, Any]:
    tickers = [t for t, w in weights.items() if w > 0 and t in ctx["series"]]
    if not tickers:
        raise RequestError(409, "No priced holdings are available. Refresh market data or choose an allocation with cached prices.")
    model = make_model(ctx, tickers)
    if model is None:
        raise RequestError(409, "The selected securities do not share enough price history (about two years).")
    vector = np.array([weights.get(t, 0.0) for t in model["tickers"]])
    vector = vector / vector.sum()
    rules = ctx["rules"]
    series = model["returns"] @ vector
    assumed = float(model["mu"] @ vector)
    vol = float(math.sqrt(vector @ model["cov"] @ vector))
    override = body.get("annual_return_pct")
    annual_return = float(override) / 100 if override not in (None, "") else assumed
    inflation = float(body["inflation_pct"]) / 100 if body.get("inflation_pct") not in (None, "") else rules["inflation"]
    start = float(body["start_value"]) if body.get("start_value") not in (None, "") else ctx["portfolio_value"]
    monthly = float(body["monthly_contribution"]) if body.get("monthly_contribution") not in (None, "") else rules["monthly_contribution"]
    horizon = float(body["horizon_years"]) if body.get("horizon_years") not in (None, "") else min(rules["horizon_years"], 30)
    if not (0 <= start <= 1e10 and 0 <= monthly <= 1e8 and 0.25 <= horizon <= 40 and -0.1 <= inflation <= 0.2 and -0.2 <= annual_return <= 0.4):
        raise RequestError(400, "Forecast inputs are outside the supported range.")
    method = body.get("method", "bootstrap")
    if method not in {"bootstrap", "gbm", "regime"}:
        raise RequestError(400, "Choose bootstrap, gbm or regime.")
    basis = body.get("return_basis", "assumption")
    result = engine.simulate_growth(
        start_value=start, monthly_contribution=monthly, horizon_years=horizon, annual_return=annual_return, annual_volatility=vol,
        inflation=inflation, method=method, daily_portfolio_returns=series, return_basis=basis if basis in {"assumption", "historical"} else "assumption")
    result.update({
        "tickers": model["tickers"], "weights": {t: float(w) for t, w in zip(model["tickers"], vector)},
        "assumed_return": assumed, "window_start": model["dates"][0], "window_end": model["dates"][-1],
        "inputs": {"start_value": start, "monthly_contribution": monthly, "horizon_years": horizon, "inflation": inflation,
                   "annual_return": annual_return, "annual_volatility": vol},
        "limitations": ["Ranges come from simulation under stated assumptions and are not predictions.",
                        "Expected return is an editable planning assumption unless you chose the historical basis.",
                        "Contributions are added at the start of each month; fees, taxes and rebalancing costs are not deducted.",
                        "Past volatility and correlations may not persist, and extreme events can exceed simulated ranges."],
    })
    return result


def ticker_forecast(ctx: dict[str, Any], ticker: str, horizon: float, method: str, candles: list[dict[str, Any]] | None) -> dict[str, Any]:
    series = ctx["series"].get(ticker)
    if not series or len(series) < 252:
        raise RequestError(409, f"At least one year of cached prices is needed for {ticker}. Refresh market data first.")
    dates = sorted(series)
    prices = np.array([series[d] for d in dates])
    returns = prices[1:] / prices[:-1] - 1
    info = ctx["info"].get(ticker) or universe.describe(ticker)
    base = ctx["rules"]["assumptions"][info["assumption_class"]]
    hist = float(returns.mean() * engine.TRADING_DAYS)
    annual_return = (1 - ctx["rules"]["history_weight"]) * base + ctx["rules"]["history_weight"] * float(np.clip(hist, base - 0.08, base + 0.08))
    horizon = min(max(horizon, 0.25), 30)
    sim = engine.simulate_growth(start_value=float(prices[-1]), monthly_contribution=0.0, horizon_years=horizon, annual_return=annual_return,
                                 annual_volatility=float(returns.std(ddof=1) * math.sqrt(252)), inflation=0.0, method=method,
                                 daily_portfolio_returns=returns, simulations=2000, seed=21)
    ewma_weights = 0.94 ** np.arange(len(returns))[::-1]
    ewma_weights /= ewma_weights.sum()
    ewma = math.sqrt(float(np.sum(ewma_weights * (returns - returns.mean()) ** 2)) * 252)
    benchmark = next((b for b in BENCHMARKS if b in ctx["series"] and b != ticker), None)
    comparison = None
    if benchmark:
        aligned = engine.align_prices(ctx["series"], [ticker, benchmark], min_obs=252, max_obs=1260)
        if len(aligned["tickers"]) == 2:
            window = aligned["prices"]
            comparison = {"benchmark": benchmark, "series": [
                {"date": aligned["dates"][i], "asset": float(window[i, 0] / window[0, 0] * 100), "benchmark": float(window[i, 1] / window[0, 1] * 100)}
                for i in range(0, len(window), max(1, len(window) // 300))]}
    step = max(1, len(prices[-1260:]) // 400)
    recent_dates, recent_prices = dates[-1260:], prices[-1260:]
    return {
        "ticker": ticker, "name": info["name"], "price": float(prices[-1]), "price_date": dates[-1], "method": sim["method"],
        "history": [{"date": recent_dates[i], "close": float(recent_prices[i])} for i in range(0, len(recent_prices), step)],
        "forecast": {"months": sim["months"], "percentiles": sim["nominal"], "checkpoints": sim["checkpoints"], "notes": sim["notes"]},
        "annual_return_assumption": annual_return,
        "volatility": {"trailing_1y": float(returns[-252:].std(ddof=1) * math.sqrt(252)), "trailing_3y": float(returns[-756:].std(ddof=1) * math.sqrt(252)),
                       "ewma": ewma, "full_history": float(returns.std(ddof=1) * math.sqrt(252))},
        "downside": {"probability_drawdown_20": sim["probability_drawdown_20"], "probability_drawdown_30": sim["probability_drawdown_30"],
                     "p05_end_value": sim["nominal"]["p05"][-1], "historical_max_drawdown": float(engine.max_drawdown_series(prices).min())},
        "comparison": comparison, "candles": candles or [],
        "limitations": ["Ranges are simulated under stated assumptions and are not predictions.", "Single securities carry idiosyncratic risk that diversified funds avoid."],
    }


def model_evaluation(ctx: dict[str, Any], model: dict[str, Any] | None) -> dict[str, Any]:
    series_label = None
    daily = None
    if model is not None:
        weights = np.array([ctx["weights"].get(t, 0.0) for t in model["tickers"]])
        if weights.sum() > 0 and len(model["returns"]) >= 1260:
            daily, series_label = model["returns"] @ (weights / weights.sum()), "Your current portfolio (today's weights)"
    if daily is None:
        benchmark = next((b for b in BENCHMARKS if b in ctx["series"]), None)
        if benchmark:
            aligned = engine.align_prices(ctx["series"], [benchmark], min_obs=1260)
            if aligned["tickers"]:
                daily, series_label = engine.daily_returns(aligned["prices"])[:, 0], f"{benchmark} (benchmark)"
    if daily is None:
        return {"available": False, "message": "At least five years of cached price history are needed. Refresh market data first."}
    result = engine.walk_forward_evaluation(daily, ctx["rules"]["rf"])
    result["series"] = series_label
    result["features_used"] = ["3- and 12-month return", "trailing realized volatility", "drawdown from peak"]
    result["features_not_used"] = ["Trading volume", "Valuation ratios", "Earnings and revenue growth", "Interest rates and inflation", "Sector performance",
                                   "Market-regime indicators"]
    result["methodology"] = ("Expanding-window walk-forward test on non-overlapping 21-day periods: every forecast uses only data available at the forecast date, "
                             "and parameters are re-estimated at each step. Features are price-derived only, so they avoid look-ahead bias; "
                             "survivorship bias in the securities you hold or screen is not corrected.")
    result["not_included"] = ("Gradient boosting (for example XGBoost), quantile regression and macro or fundamental features are not included: "
                              "Ledgerline has no point-in-time fundamentals or macro data, and added model complexity is not assumed to help.")
    return result


def performance_context(ctx: dict[str, Any]) -> dict[str, Any] | None:
    held = [r for r in ctx["holdings"] if r["ticker"] in ctx["loaded"] and r["value"] is not None]
    if not held:
        return None
    tickers = sorted({r["ticker"] for r in held})
    aligned = engine.align_prices(ctx["series"], tickers, min_obs=60, max_obs=2520)
    if not aligned["tickers"]:
        return None
    used = aligned["tickers"]
    quantity: dict[str, float] = {}
    for row in held:
        quantity[row["ticker"]] = quantity.get(row["ticker"], 0.0) + row["quantity"]
    close_maps = {t: {p["date"]: p["close"] for p in ctx["loaded"][t]} for t in used}
    values = np.array([sum(quantity[t] * close_maps[t][d] for t in used) for d in aligned["dates"]])
    adjusted = aligned["prices"] @ np.array([quantity[t] for t in used])
    dates = aligned["dates"]

    def period(days: int) -> float | None:
        return float(adjusted[-1] / adjusted[-1 - days] - 1) if len(adjusted) > days else None

    year_start = f"{ctx['today'].year}-01-01"
    ytd_index = bisect.bisect_left(dates, year_start) - 1
    benchmark = next((b for b in BENCHMARKS if b in ctx["series"]), None)
    bench = None
    if benchmark:
        bench_dates = sorted(ctx["series"][benchmark])
        bench_prices = np.array([ctx["series"][benchmark][d] for d in bench_dates])
        year_index = bisect.bisect_left(bench_dates, year_start) - 1
        bench = {"ticker": benchmark, "1m": float(bench_prices[-1] / bench_prices[-22] - 1) if len(bench_prices) > 22 else None,
                 "3m": float(bench_prices[-1] / bench_prices[-64] - 1) if len(bench_prices) > 64 else None,
                 "ytd": float(bench_prices[-1] / bench_prices[year_index] - 1) if year_index >= 0 else None,
                 "1y": float(bench_prices[-1] / bench_prices[-253] - 1) if len(bench_prices) > 253 else None}
    step = max(1, len(values) // 400)
    return {
        "series": [{"date": dates[i], "value": float(values[i])} for i in range(0, len(values), step)][-420:],
        "day_change": float(values[-1] - values[-2]) if len(values) > 1 else None,
        "day_change_pct": float(values[-1] / values[-2] - 1) if len(values) > 1 else None,
        "returns": {"1m": period(21), "3m": period(63), "6m": period(126), "1y": period(252),
                    "ytd": float(adjusted[-1] / adjusted[ytd_index] - 1) if ytd_index >= 0 else None},
        "benchmark": bench, "as_of": dates[-1], "holdings_used": used,
        "disclosure": "Price-history proxy for today's quantities using dividend-adjusted closes. Not your actual account performance.",
    }
