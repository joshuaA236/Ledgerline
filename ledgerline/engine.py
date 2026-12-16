from __future__ import annotations

import math
from typing import Any, Sequence

import numpy as np
from scipy.optimize import linprog, minimize

ENGINE_VERSION = "ledgerline-engine-1.0"
TRADING_DAYS = 252
MONTH_DAYS = 21


class OptimizationError(Exception):
    pass


# ---------------------------------------------------------------- price matrices

def align_prices(
    histories: dict[str, list[dict[str, Any]]], tickers: Sequence[str], *,
    field: str = "adj_close", min_obs: int = 252, max_obs: int = 2520,
) -> dict[str, Any]:
    """Inner-join price series on common dates; drop the youngest series until enough dates remain."""
    series: dict[str, dict[str, float]] = {}
    dropped: dict[str, str] = {}
    for ticker in tickers:
        points = histories.get(ticker) or []
        if isinstance(points, dict):
            values = points
        else:
            values = {point["date"]: float(point.get(field) or point["close"]) for point in points}
        if len(values) < min_obs:
            dropped[ticker] = f"Only {len(values)} daily prices are available; at least {min_obs} are needed."
        else:
            series[ticker] = values
    while series:
        common = sorted(set.intersection(*(set(values) for values in series.values())))
        if len(common) >= min_obs:
            common = common[-max_obs:]
            matrix = np.array([[series[t][day] for t in series] for day in common], dtype=float)
            return {"tickers": list(series), "dates": common, "prices": matrix, "dropped": dropped}
        youngest = max(series, key=lambda t: min(series[t]))
        dropped[youngest] = "Its price history starts too recently to share enough dates with the other securities."
        del series[youngest]
    return {"tickers": [], "dates": [], "prices": np.empty((0, 0)), "dropped": dropped}


def daily_returns(prices: np.ndarray) -> np.ndarray:
    return prices[1:] / prices[:-1] - 1.0


def ledoit_wolf(returns: np.ndarray) -> tuple[np.ndarray, float]:
    """Ledoit-Wolf shrinkage of the sample covariance toward a scaled identity matrix."""
    x = returns - returns.mean(axis=0)
    n, p = x.shape
    sample = x.T @ x / n
    mu = float(np.trace(sample) / p)
    d2 = float(np.sum((sample - mu * np.eye(p)) ** 2))
    if d2 <= 0:
        return sample, 0.0
    norms = np.sum(x ** 2, axis=1)
    quad = np.einsum("ij,jk,ik->i", x, sample, x)
    b2 = float(np.sum(norms ** 2 - 2 * quad + np.sum(sample ** 2)) / n ** 2)
    shrink = min(max(b2 / d2, 0.0), 1.0)
    return shrink * mu * np.eye(p) + (1 - shrink) * sample, shrink


def annual_covariance(returns: np.ndarray) -> tuple[np.ndarray, float]:
    cov, shrink = ledoit_wolf(returns)
    return cov * TRADING_DAYS, shrink


def correlation_matrix(returns: np.ndarray) -> np.ndarray:
    if returns.shape[1] == 1:
        return np.ones((1, 1))
    with np.errstate(invalid="ignore", divide="ignore"):
        corr = np.corrcoef(returns, rowvar=False)
    return np.nan_to_num(corr, nan=0.0)


def expected_returns(
    asset_classes: Sequence[str], assumptions: dict[str, float], returns: np.ndarray, history_weight: float,
) -> np.ndarray:
    """Blend editable planning assumptions with a clipped share of historical mean returns."""
    historical = returns.mean(axis=0) * TRADING_DAYS
    result = []
    for index, asset_class in enumerate(asset_classes):
        base = assumptions[asset_class]
        clipped = float(np.clip(historical[index], base - 0.08, base + 0.08))
        result.append((1 - history_weight) * base + history_weight * clipped)
    return np.array(result)


# ---------------------------------------------------------------- portfolio statistics

def max_drawdown_series(values: np.ndarray) -> np.ndarray:
    peaks = np.maximum.accumulate(values)
    return values / peaks - 1.0


def growth_index(returns: np.ndarray, base: float = 100.0) -> np.ndarray:
    return np.concatenate([[base], base * np.cumprod(1 + returns)])


def rolling_volatility(returns: np.ndarray, window: int = 63) -> np.ndarray:
    if len(returns) < window:
        return np.array([])
    windows = np.lib.stride_tricks.sliding_window_view(returns, window)
    return windows.std(axis=1, ddof=1) * math.sqrt(TRADING_DAYS)


def var_cvar(returns: np.ndarray, level: float) -> tuple[float, float]:
    """Historical value at risk and expected shortfall, reported as positive loss fractions."""
    if len(returns) < 20:
        return float("nan"), float("nan")
    losses = -returns
    var = float(np.quantile(losses, level))
    tail = losses[losses >= var]
    return max(var, 0.0), float(max(tail.mean(), 0.0)) if len(tail) else max(var, 0.0)


def compounded_windows(returns: np.ndarray, window: int = MONTH_DAYS) -> np.ndarray:
    if len(returns) < window:
        return np.array([])
    logs = np.concatenate([[0.0], np.cumsum(np.log1p(returns))])
    return np.expm1(logs[window:] - logs[:-window])


def risk_contributions(weights: np.ndarray, cov: np.ndarray) -> np.ndarray:
    variance = float(weights @ cov @ weights)
    if variance <= 0:
        return np.zeros_like(weights)
    return weights * (cov @ weights) / variance


def effective_number(weights: np.ndarray) -> float:
    total = float(np.sum(weights ** 2))
    return 1.0 / total if total > 0 else 0.0


def diversification_ratio(weights: np.ndarray, cov: np.ndarray) -> float:
    vol = math.sqrt(max(float(weights @ cov @ weights), 0.0))
    return float(weights @ np.sqrt(np.diag(cov)) / vol) if vol > 0 else 1.0


def weighted_average_correlation(weights: np.ndarray, corr: np.ndarray) -> float | None:
    cross = np.outer(weights, weights)
    np.fill_diagonal(cross, 0.0)
    total = cross.sum()
    return float((cross * corr).sum() / total) if total > 0 else None


def portfolio_metrics(
    weights: np.ndarray, returns: np.ndarray, mu: np.ndarray, cov: np.ndarray, rf: float,
) -> dict[str, Any]:
    series = returns @ weights
    vol = math.sqrt(max(float(weights @ cov @ weights), 0.0))
    expected = float(mu @ weights)
    var95, cvar95 = var_cvar(series, 0.95)
    var99, cvar99 = var_cvar(series, 0.99)
    monthly = compounded_windows(series)
    mvar95, mcvar95 = var_cvar(monthly, 0.95) if len(monthly) else (float("nan"), float("nan"))
    drawdown = float(max_drawdown_series(growth_index(series)).min()) if len(series) else 0.0
    corr = correlation_matrix(returns)
    return {
        "expected_return": expected, "volatility": vol,
        "sharpe_assumed": (expected - rf) / vol if vol > 0 else None,
        "max_drawdown": drawdown,
        "var_95_1d": var95, "cvar_95_1d": cvar95, "var_99_1d": var99, "cvar_99_1d": cvar99,
        "var_95_1m": mvar95, "cvar_95_1m": mcvar95,
        "effective_n": effective_number(weights),
        "diversification_ratio": diversification_ratio(weights, cov),
        "weighted_avg_correlation": weighted_average_correlation(weights, corr),
        "largest_weight": float(weights.max()) if len(weights) else 0.0,
    }


# ---------------------------------------------------------------- optimization

def _feasible_start(lower: np.ndarray, upper: np.ndarray) -> np.ndarray:
    if lower.sum() > 1 + 1e-9 or upper.sum() < 1 - 1e-9:
        raise OptimizationError("Position limits cannot sum to 100%. Relax maximum position or exclusion settings.")
    start = lower.copy()
    remaining = 1.0 - start.sum()
    room = upper - lower
    if room.sum() > 0:
        start += room * (remaining / room.sum())
    return start


def optimize(
    mu: np.ndarray, cov: np.ndarray, objective: str, *, lower: np.ndarray, upper: np.ndarray,
    rf: float = 0.0, gamma: float = 4.0, target_vol: float | None = None, current: np.ndarray | None = None,
    turnover_cap: float | None = None, a_ub: np.ndarray | None = None, b_ub: np.ndarray | None = None,
    min_return: float | None = None, max_vol: float | None = None,
) -> dict[str, Any]:
    n = len(mu)
    start = _feasible_start(lower, upper)
    sigma = np.sqrt(np.diag(cov))
    use_t = objective == "min_turnover" or turnover_cap is not None
    if use_t and current is None:
        raise OptimizationError("A current portfolio is required for turnover constraints.")

    def unpack(x: np.ndarray) -> np.ndarray:
        return x[:n]

    def variance(x: np.ndarray) -> float:
        w = unpack(x)
        return float(w @ cov @ w)

    def vol(x: np.ndarray) -> float:
        return math.sqrt(max(variance(x), 1e-18))

    if objective == "min_vol":
        fun = variance
        jac = lambda x: np.concatenate([2 * cov @ unpack(x), np.zeros(len(x) - n)])
    elif objective == "max_sharpe":
        fun = lambda x: -(float(mu @ unpack(x)) - rf) / vol(x)
        def jac(x: np.ndarray) -> np.ndarray:
            w = unpack(x)
            s = vol(x)
            grad = -(mu / s - (float(mu @ w) - rf) * (cov @ w) / s ** 3)
            return np.concatenate([grad, np.zeros(len(x) - n)])
    elif objective == "target_risk":
        fun = lambda x: -float(mu @ unpack(x))
        jac = lambda x: np.concatenate([-mu, np.zeros(len(x) - n)])
    elif objective == "max_diversification":
        fun = lambda x: -float(sigma @ unpack(x)) / vol(x)
        def jac(x: np.ndarray) -> np.ndarray:
            w = unpack(x)
            s = vol(x)
            grad = -(sigma / s - float(sigma @ w) * (cov @ w) / s ** 3)
            return np.concatenate([grad, np.zeros(len(x) - n)])
    elif objective == "risk_parity":
        def fun(x: np.ndarray) -> float:
            w = unpack(x)
            contrib = w * (cov @ w) / max(float(w @ cov @ w), 1e-18)
            return float(np.sum((contrib - 1.0 / n) ** 2))
        jac = None
    elif objective == "balanced":
        fun = lambda x: -(float(mu @ unpack(x)) - 0.5 * gamma * variance(x))
        jac = lambda x: np.concatenate([-(mu - gamma * cov @ unpack(x)), np.zeros(len(x) - n)])
    elif objective == "min_turnover":
        fun = lambda x: float(np.sum(x[n:]))
        jac = lambda x: np.concatenate([np.zeros(n), np.ones(n)])
    else:
        raise OptimizationError(f"Unknown objective: {objective}")

    constraints: list[dict[str, Any]] = [{"type": "eq", "fun": lambda x: float(unpack(x).sum() - 1.0),
                                          "jac": lambda x: np.concatenate([np.ones(n), np.zeros(len(x) - n)])}]
    if a_ub is not None and len(a_ub):
        constraints.append({"type": "ineq", "fun": lambda x: b_ub - a_ub @ unpack(x),
                            "jac": lambda x: np.hstack([-a_ub, np.zeros((len(a_ub), len(x) - n))])})
    if objective == "target_risk" and target_vol is not None:
        constraints.append({"type": "ineq", "fun": lambda x: target_vol ** 2 - variance(x)})
    if max_vol is not None and objective != "target_risk":
        constraints.append({"type": "ineq", "fun": lambda x: max_vol ** 2 - variance(x)})
    if min_return is not None:
        constraints.append({"type": "ineq", "fun": lambda x: float(mu @ unpack(x)) - min_return})
    bounds = list(zip(lower, upper))
    x0 = start
    if use_t:
        assert current is not None
        bounds += [(0.0, 2.0)] * n
        x0 = np.concatenate([start, np.abs(start - current)])
        constraints.append({"type": "ineq", "fun": lambda x: x[n:] - (unpack(x) - current)})
        constraints.append({"type": "ineq", "fun": lambda x: x[n:] + (unpack(x) - current)})
        if turnover_cap is not None:
            constraints.append({"type": "ineq", "fun": lambda x: 2 * turnover_cap - float(np.sum(x[n:]))})
    starts = [x0]
    inverse_vol = np.clip(1.0 / np.maximum(sigma, 1e-6), lower + 1e-9, upper)
    inverse_vol = inverse_vol / inverse_vol.sum()
    starts.append(np.concatenate([inverse_vol, np.abs(inverse_vol - current)]) if use_t else inverse_vol)
    best = None
    for candidate in starts:
        result = minimize(fun, candidate, jac=jac, method="SLSQP", bounds=bounds, constraints=constraints,
                          options={"maxiter": 400, "ftol": 1e-11})
        weights = np.clip(unpack(result.x), lower, upper)
        if abs(weights.sum() - 1) > 1e-4:
            continue
        weights = weights / weights.sum()
        feasible = _is_feasible(weights, lower, upper, a_ub, b_ub, cov, mu, objective, target_vol, max_vol, min_return, turnover_cap, current)
        if best is None or (feasible and not best["feasible"]) or (feasible == best["feasible"] and result.fun < best["fun"]):
            best = {"weights": weights, "fun": float(result.fun), "feasible": feasible,
                    "message": str(result.message), "success": bool(result.success)}
    if best is None or not best["feasible"]:
        raise OptimizationError("No allocation satisfied every constraint. Relax risk, position or turnover limits.")
    weights = best["weights"]
    weights[weights < 5e-5] = 0.0
    weights = weights / weights.sum()
    return {"weights": weights, "converged": best["success"], "message": best["message"]}


def _is_feasible(w, lower, upper, a_ub, b_ub, cov, mu, objective, target_vol, max_vol, min_return, cap, current, tol=1e-4) -> bool:
    if np.any(w < lower - tol) or np.any(w > upper + tol):
        return False
    if a_ub is not None and len(a_ub) and np.any(a_ub @ w > b_ub + tol):
        return False
    vol = math.sqrt(max(float(w @ cov @ w), 0.0))
    if objective == "target_risk" and target_vol is not None and vol > target_vol + tol:
        return False
    if max_vol is not None and objective != "target_risk" and vol > max_vol + tol:
        return False
    if min_return is not None and float(mu @ w) < min_return - tol:
        return False
    if cap is not None and current is not None and float(np.abs(w - current).sum()) / 2 > cap + tol:
        return False
    return True


def maximum_return(mu: np.ndarray, lower: np.ndarray, upper: np.ndarray,
                   a_ub: np.ndarray | None, b_ub: np.ndarray | None) -> np.ndarray | None:
    result = linprog(-mu, A_ub=a_ub if a_ub is not None and len(a_ub) else None,
                     b_ub=b_ub if a_ub is not None and len(a_ub) else None,
                     A_eq=np.ones((1, len(mu))), b_eq=[1.0], bounds=list(zip(lower, upper)), method="highs")
    return result.x if result.success else None


def efficient_frontier(
    mu: np.ndarray, cov: np.ndarray, *, lower: np.ndarray, upper: np.ndarray,
    a_ub: np.ndarray | None = None, b_ub: np.ndarray | None = None, points: int = 24,
    random_samples: int = 300, seed: int = 7,
) -> dict[str, Any]:
    min_vol = optimize(mu, cov, "min_vol", lower=lower, upper=upper, a_ub=a_ub, b_ub=b_ub)["weights"]
    top = maximum_return(mu, lower, upper, a_ub, b_ub)
    low_return = float(mu @ min_vol)
    high_return = float(mu @ top) if top is not None else low_return
    curve = []
    for target in np.linspace(low_return, high_return, points):
        try:
            solved = optimize(mu, cov, "min_vol", lower=lower, upper=upper, a_ub=a_ub, b_ub=b_ub, min_return=float(target) - 1e-9)
        except OptimizationError:
            continue
        w = solved["weights"]
        curve.append({"expected_return": float(mu @ w), "volatility": math.sqrt(float(w @ cov @ w)), "weights": w})
    rng = np.random.default_rng(seed)
    feasible = []
    for _ in range(random_samples * 4):
        w = rng.dirichlet(np.full(len(mu), 0.7))
        for _ in range(25):
            w = np.clip(w, lower, upper)
            if abs(w.sum() - 1) < 1e-10:
                break
            w = w / w.sum()
        w = np.clip(w, lower, upper)
        if abs(w.sum() - 1) > 1e-8 or not _is_feasible(w, lower, upper, a_ub, b_ub, cov, mu, "", None, None, None, None, None, tol=1e-9):
            continue
        feasible.append({"expected_return": float(mu @ w), "volatility": math.sqrt(float(w @ cov @ w)), "weights": w})
        if len(feasible) >= random_samples:
            break
    return {"curve": curve, "random": feasible}


# ---------------------------------------------------------------- simulation

def monthly_returns_from_daily(returns: np.ndarray) -> np.ndarray:
    blocks = len(returns) // MONTH_DAYS
    if blocks == 0:
        return np.array([])
    trimmed = returns[len(returns) - blocks * MONTH_DAYS:].reshape(blocks, MONTH_DAYS)
    return np.prod(1 + trimmed, axis=1) - 1


def simulate_growth(
    *, start_value: float, monthly_contribution: float, horizon_years: float, annual_return: float,
    annual_volatility: float, inflation: float, method: str, daily_portfolio_returns: np.ndarray | None,
    return_basis: str = "assumption", simulations: int = 2000, seed: int = 11,
) -> dict[str, Any]:
    months = int(round(min(max(horizon_years, 0.25), 40) * 12))
    rng = np.random.default_rng(seed)
    notes: list[str] = []
    monthly_mean_log = (annual_return - 0.5 * annual_volatility ** 2) / 12
    hist_monthly = monthly_returns_from_daily(daily_portfolio_returns) if daily_portfolio_returns is not None else np.array([])
    effective_method = method
    if method in {"bootstrap", "regime"} and len(hist_monthly) < 24:
        effective_method = "gbm"
        notes.append("Fewer than 24 monthly historical observations were available, so the lognormal model was used instead.")
    if effective_method == "gbm":
        draws = rng.normal(monthly_mean_log, annual_volatility / math.sqrt(12), size=(simulations, months))
        log_returns = draws
    else:
        logs = np.log1p(hist_monthly)
        centered = logs - logs.mean()
        shift = monthly_mean_log if return_basis == "assumption" else logs.mean()
        if effective_method == "bootstrap":
            picks = rng.integers(0, len(logs), size=(simulations, months))
            log_returns = centered[picks] + shift
        else:
            vol_proxy = np.abs(logs - np.median(logs))
            state = (vol_proxy > np.median(vol_proxy)).astype(int)
            transitions = np.full((2, 2), 1.0)
            for before, after in zip(state[:-1], state[1:]):
                transitions[before, after] += 1
            transitions = transitions / transitions.sum(axis=1, keepdims=True)
            pools = [centered[state == s] if np.any(state == s) else centered for s in (0, 1)]
            current = np.full(simulations, int(state[-1]))
            log_returns = np.empty((simulations, months))
            for month in range(months):
                flip = rng.random(simulations) < transitions[current, 1]
                current = flip.astype(int)
                for s in (0, 1):
                    mask = current == s
                    log_returns[mask, month] = rng.choice(pools[s], size=int(mask.sum())) + shift
    growth = np.expm1(log_returns) + 1.0
    values = np.empty((simulations, months))
    value = np.full(simulations, float(start_value))
    for month in range(months):
        value = (value + monthly_contribution) * growth[:, month]
        values[:, month] = value
    contributions = start_value + monthly_contribution * np.arange(1, months + 1)
    deflator = (1 + inflation) ** (np.arange(1, months + 1) / 12)
    levels = (5, 25, 50, 75, 95)

    def percentile_table(array: np.ndarray) -> dict[str, list[float]]:
        return {f"p{level:02d}": np.percentile(array, level, axis=0).round(2).tolist() for level in levels}

    index = np.cumprod(growth, axis=1)
    drawdowns = (index / np.maximum.accumulate(np.maximum(index, 1.0), axis=1) - 1).min(axis=1)
    checkpoints = [year for year in (1, 3, 5, 10, 20, 30) if year * 12 <= months]
    if months % 12 == 0 and months // 12 not in checkpoints:
        checkpoints.append(months // 12)
    return {
        "method": effective_method, "requested_method": method, "return_basis": return_basis,
        "months": months, "simulations": simulations, "notes": notes,
        "nominal": percentile_table(values), "real": percentile_table(values / deflator),
        "contributions": contributions.round(2).tolist(),
        "real_contributions": (contributions / deflator).round(2).tolist(),
        "checkpoints": [
            {"years": year, "month_index": year * 12 - 1,
             "nominal": {key: values_[year * 12 - 1] for key, values_ in percentile_table(values).items()},
             "real": {key: values_[year * 12 - 1] for key, values_ in percentile_table(values / deflator).items()},
             "contributions": float(contributions[year * 12 - 1])}
            for year in checkpoints
        ],
        "probability_below_contributions": float(np.mean(values[:, -1] < contributions[-1])),
        "probability_drawdown_20": float(np.mean(drawdowns <= -0.20)),
        "probability_drawdown_30": float(np.mean(drawdowns <= -0.30)),
        "median_max_drawdown": float(np.median(drawdowns)),
        "annual_return_assumption": annual_return, "annual_volatility": annual_volatility, "inflation": inflation,
    }


def simulate_price_distribution(
    *, daily_returns_: np.ndarray, annual_return: float, horizon_years: float, method: str = "bootstrap",
    simulations: int = 2000, seed: int = 5,
) -> dict[str, Any]:
    """Distribution of the growth of one unit invested in a single security."""
    vol = float(np.std(daily_returns_, ddof=1) * math.sqrt(TRADING_DAYS))
    result = simulate_growth(
        start_value=1.0, monthly_contribution=0.0, horizon_years=horizon_years, annual_return=annual_return,
        annual_volatility=vol, inflation=0.0, method=method, daily_portfolio_returns=daily_returns_,
        simulations=simulations, seed=seed,
    )
    return result


# ---------------------------------------------------------------- walk-forward evaluation

def _ridge(x: np.ndarray, y: np.ndarray, alpha: float = 10.0) -> tuple[np.ndarray, np.ndarray, np.ndarray, float]:
    mean, std = x.mean(axis=0), x.std(axis=0)
    std[std == 0] = 1.0
    z = (x - mean) / std
    intercept = float(y.mean())
    coef = np.linalg.solve(z.T @ z + alpha * np.eye(z.shape[1]), z.T @ (y - intercept))
    return coef, mean, std, intercept


def walk_forward_evaluation(daily: np.ndarray, rf: float = 0.0, min_train_months: int = 36) -> dict[str, Any]:
    months = len(daily) // MONTH_DAYS
    if months < min_train_months + 18:
        return {"available": False, "message": f"At least {min_train_months + 18} months of aligned history are needed; found {months}."}
    trimmed = daily[len(daily) - months * MONTH_DAYS:].reshape(months, MONTH_DAYS)
    monthly = np.prod(1 + trimmed, axis=1) - 1
    realized_vol = trimmed.std(axis=1, ddof=1) * math.sqrt(TRADING_DAYS)
    logs = np.log1p(monthly)
    index = np.cumprod(1 + monthly)
    drawdown_state = index / np.maximum.accumulate(index) - 1

    def features(k: int) -> np.ndarray:
        return np.array([
            logs[max(0, k - 2): k + 1].sum(), logs[max(0, k - 11): k + 1].sum(),
            realized_vol[k], realized_vol[max(0, k - 2): k + 1].mean(), drawdown_state[k],
        ])

    rows = []
    z90, z50 = 1.645, 0.6745
    for k in range(min_train_months, months - 1):
        train_idx = list(range(11, k))
        x_train = np.array([features(j) for j in train_idx])
        y_train = monthly[[j + 1 for j in train_idx]]
        coef, mean, std, intercept = _ridge(x_train, y_train)
        ridge_pred = float(intercept + ((features(k) - mean) / std) @ coef)
        history = monthly[: k + 1]
        base_mean = float(history.mean())
        base_std = float(history.std(ddof=1))
        past_daily = trimmed[: k + 1].reshape(-1)
        weights = 0.94 ** np.arange(len(past_daily))[::-1]
        weights = weights / weights.sum()
        ewma_vol = math.sqrt(float(np.sum(weights * (past_daily - past_daily.mean()) ** 2)) * TRADING_DAYS)
        q = np.quantile(history, [0.05, 0.25, 0.75, 0.95])
        actual = float(monthly[k + 1])
        rows.append({
            "actual": actual, "base": base_mean, "ridge": ridge_pred, "zero": 0.0,
            "in90_norm": abs(actual - base_mean) <= z90 * base_std, "in50_norm": abs(actual - base_mean) <= z50 * base_std,
            "in90_ewma": abs(actual - base_mean) <= z90 * ewma_vol / math.sqrt(12),
            "in50_ewma": abs(actual - base_mean) <= z50 * ewma_vol / math.sqrt(12),
            "in90_emp": q[0] <= actual <= q[3], "in50_emp": q[1] <= actual <= q[2],
            "vol_actual": float(realized_vol[k + 1]), "vol_trailing": float(realized_vol[max(0, k - 2): k + 1].mean()),
            "vol_ewma": ewma_vol, "vol_long": float(realized_vol[: k + 1].mean()),
        })
    actual = np.array([row["actual"] for row in rows])

    def regression_metrics(key: str) -> dict[str, float]:
        pred = np.array([row[key] for row in rows])
        error = actual - pred
        return {
            "mae": float(np.mean(np.abs(error))), "rmse": float(math.sqrt(np.mean(error ** 2))),
            "directional_accuracy": float(np.mean(np.sign(pred) == np.sign(actual))),
        }

    models = {"Expanding historical mean (baseline)": regression_metrics("base"),
              "Zero-return baseline": regression_metrics("zero"),
              "Ridge regression on price features": regression_metrics("ridge")}
    baseline_rmse = models["Expanding historical mean (baseline)"]["rmse"]
    ridge_rmse = models["Ridge regression on price features"]["rmse"]
    skill = 1 - ridge_rmse / baseline_rmse if baseline_rmse else 0.0
    half = len(rows) // 2
    ridge_pred_all = np.array([row["ridge"] for row in rows])
    base_pred_all = np.array([row["base"] for row in rows])

    def half_skill(sl: slice) -> float:
        b = math.sqrt(np.mean((actual[sl] - base_pred_all[sl]) ** 2))
        r = math.sqrt(np.mean((actual[sl] - ridge_pred_all[sl]) ** 2))
        return 1 - r / b if b else 0.0

    skills = [half_skill(slice(0, half)), half_skill(slice(half, None))]
    useful = skill > 0.02 and min(skills) > 0.0 and models["Ridge regression on price features"]["directional_accuracy"] > 0.52
    cash = rf / 12
    timed = np.where(ridge_pred_all > 0, actual, cash)

    def summarize(series: np.ndarray) -> dict[str, float]:
        years = len(series) / 12
        growth = np.prod(1 + series)
        curve = np.cumprod(1 + series)
        return {
            "cagr": float(growth ** (1 / years) - 1), "volatility": float(series.std(ddof=1) * math.sqrt(12)),
            "max_drawdown": float((curve / np.maximum.accumulate(curve) - 1).min()),
        }

    def coverage(prefix: str, nominal: float) -> dict[str, float]:
        return {"nominal": nominal, "observed": float(np.mean([row[prefix] for row in rows]))}

    vol_metrics = {}
    vol_actual = np.array([row["vol_actual"] for row in rows])
    for label, key in (("Trailing 3-month realized volatility", "vol_trailing"), ("EWMA volatility (λ = 0.94)", "vol_ewma"),
                       ("Long-run expanding average (baseline)", "vol_long")):
        pred = np.array([row[key] for row in rows])
        vol_metrics[label] = {"mae": float(np.mean(np.abs(vol_actual - pred))), "rmse": float(math.sqrt(np.mean((vol_actual - pred) ** 2)))}
    return {
        "available": True, "out_of_sample_months": len(rows), "min_train_months": min_train_months,
        "return_models": models, "ridge_skill_vs_baseline": skill, "ridge_skill_by_half": skills,
        "interval_coverage": {
            "Normal interval, historical volatility": {"90%": coverage("in90_norm", 0.9), "50%": coverage("in50_norm", 0.5)},
            "Normal interval, EWMA volatility": {"90%": coverage("in90_ewma", 0.9), "50%": coverage("in50_ewma", 0.5)},
            "Empirical quantile interval": {"90%": coverage("in90_emp", 0.9), "50%": coverage("in50_emp", 0.5)},
        },
        "volatility_models": vol_metrics,
        "timing_strategy": {"model_timed": summarize(timed), "buy_and_hold": summarize(actual)},
        "useful": bool(useful),
        "verdict": (
            "The price-feature model showed some out-of-sample improvement over the simple baseline in both halves of the test period. "
            "This is not proof of predictive ability, and Ledgerline still does not use it for recommendations."
            if useful else
            "The price-feature model did not demonstrate a reliable out-of-sample improvement over the simple historical-mean baseline, "
            "so Ledgerline does not use it as a basis for recommendations."
        ),
    }
