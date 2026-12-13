from __future__ import annotations

import hashlib
import math
import random
from statistics import mean, pstdev
from typing import Sequence

QUANT_MODEL_VERSION = "ledgerline-quant-1.0"


def returns_from_prices(prices: Sequence[float]) -> list[float]:
    return [
        current / previous - 1
        for previous, current in zip(prices, prices[1:])
        if previous > 0 and math.isfinite(current / previous)
    ]


def max_drawdown(prices: Sequence[float]) -> float:
    peak = 0.0
    worst = 0.0
    for price in prices:
        peak = max(peak, price)
        if peak > 0:
            worst = min(worst, price / peak - 1)
    return worst


def historical_metrics(prices: Sequence[float]) -> dict[str, float | int | None]:
    returns = returns_from_prices(prices)
    if len(prices) < 2 or not returns:
        raise ValueError("At least two valid closing prices are required.")
    years = (len(prices) - 1) / 252
    cagr = (prices[-1] / prices[0]) ** (1 / years) - 1 if years > 0 else None
    volatility = pstdev(returns) * math.sqrt(252) if len(returns) > 1 else 0
    downside = [min(value, 0) for value in returns]
    downside_deviation = math.sqrt(mean(value * value for value in downside)) * math.sqrt(252)
    return {
        "observations": len(prices),
        "cagr": cagr,
        "volatility": volatility,
        "max_drawdown": max_drawdown(prices),
        "sharpe_zero_rf": (mean(returns) * 252) / volatility if volatility else None,
        "sortino_zero_rf": (mean(returns) * 252) / downside_deviation if downside_deviation else None,
    }


def portfolio_beta(asset_prices: Sequence[float], benchmark_prices: Sequence[float]) -> float | None:
    asset_returns = returns_from_prices(asset_prices)
    market_returns = returns_from_prices(benchmark_prices)
    count = min(len(asset_returns), len(market_returns))
    if count < 2:
        return None
    asset = asset_returns[-count:]
    market = market_returns[-count:]
    market_mean = mean(market)
    variance = mean((value - market_mean) ** 2 for value in market)
    if variance == 0:
        return None
    covariance = mean((a - mean(asset)) * (m - market_mean) for a, m in zip(asset, market))
    return covariance / variance


def correlation(left_prices: Sequence[float], right_prices: Sequence[float]) -> float | None:
    left = returns_from_prices(left_prices)
    right = returns_from_prices(right_prices)
    count = min(len(left), len(right))
    if count < 2:
        return None
    left = left[-count:]
    right = right[-count:]
    left_mean = mean(left)
    right_mean = mean(right)
    left_sd = pstdev(left)
    right_sd = pstdev(right)
    if left_sd == 0 or right_sd == 0:
        return None
    covariance = mean((a - left_mean) * (b - right_mean) for a, b in zip(left, right))
    return covariance / (left_sd * right_sd)


def bootstrap_ranges(prices: Sequence[float], horizon_years: int, seed: str) -> dict[str, float]:
    returns = returns_from_prices(prices)
    if len(returns) < 2:
        raise ValueError("More historical observations are needed for scenario ranges.")
    rng = random.Random(int(hashlib.sha256(seed.encode()).hexdigest()[:16], 16))
    horizon_days = max(1, min(horizon_years, 50)) * 252
    outcomes: list[float] = []
    for _ in range(1200):
        value = 1.0
        for _day in range(horizon_days):
            value *= 1 + rng.choice(returns)
        outcomes.append(value)
    outcomes.sort()

    def percentile(p: float) -> float:
        return outcomes[min(len(outcomes) - 1, round((len(outcomes) - 1) * p))]

    return {"p05": percentile(0.05), "p50": percentile(0.50), "p95": percentile(0.95)}
