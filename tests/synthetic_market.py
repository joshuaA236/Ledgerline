"""Deterministic synthetic market data for tests and offline demos. Not real prices."""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import numpy as np

from ledgerline import universe
from ledgerline.market import store_history

FACTORS = ["market", "growth", "size", "intl", "rates", "gold"]
FACTOR_VOL = np.array([0.0100, 0.0050, 0.0040, 0.0060, 0.0030, 0.0090])
CLASS_LOADINGS = {
    "us_equity": ([1.0, 0, 0, 0, 0, 0], 0.003, 0.00028), "us_small": ([1.1, 0, 0.7, 0, 0, 0], 0.004, 0.00032),
    "intl_developed": ([0.65, 0, 0, 0.9, 0, 0], 0.004, 0.00022), "emerging": ([0.6, 0, 0, 1.2, 0, 0], 0.006, 0.00025),
    "sector_equity": ([1.0, 0.3, 0, 0, 0, 0], 0.006, 0.00028), "us_reit": ([0.7, 0, 0, 0, 0.8, 0], 0.005, 0.00024),
    "us_bond": ([0.03, 0, 0, 0, 1.0, 0], 0.0006, 0.00016), "treasury_short": ([0, 0, 0, 0, 0.3, 0], 0.0003, 0.00014),
    "treasury_long": ([0, 0, 0, 0, 3.0, 0], 0.001, 0.00016), "tips": ([0.02, 0, 0, 0, 0.5, 0], 0.0006, 0.00015),
    "corp_ig": ([0.2, 0, 0, 0, 1.2, 0], 0.0008, 0.00018), "high_yield": ([0.4, 0, 0, 0, 0.6, 0], 0.0015, 0.00022),
    "intl_bond": ([0.02, 0, 0, 0.1, 0.8, 0], 0.0008, 0.00014), "muni": ([0.03, 0, 0, 0, 0.9, 0], 0.0007, 0.00012),
    "gold": ([0.05, 0, 0, 0, -0.3, 1.0], 0.003, 0.00012), "commodities": ([0.3, 0, 0, 0, 0, 0.3], 0.007, 0.0001),
    "cash": ([0, 0, 0, 0, 0.02, 0], 0.00003, 0.00015), "unclassified": ([1.0, 0, 0, 0, 0, 0], 0.01, 0.00028),
}
OVERRIDES = {"QQQ": ([1.15, 0.9, 0, 0, 0, 0], 0.003), "SCHD": ([0.85, -0.3, 0, 0, 0, 0], 0.003), "VTI": ([1.0, 0.05, 0.05, 0, 0, 0], 0.002)}


def business_days(count: int, end: date | None = None) -> list[date]:
    day = end or date.today()
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    days = []
    while len(days) < count:
        if day.weekday() < 5:
            days.append(day)
        day -= timedelta(days=1)
    return days[::-1]


def synthetic_histories(tickers: list[str], days: int = 2700, seed: int = 11, end: date | None = None) -> dict[str, list[dict[str, Any]]]:
    rng = np.random.default_rng(seed)
    dates = business_days(days, end)
    factors = rng.normal(0.0, 1.0, size=(days, len(FACTORS))) * FACTOR_VOL
    factors[:, 0] += 0.0002
    # A shared volatility regime so crises and calm periods exist.
    regime = 1 + 1.2 * (np.sin(np.linspace(0, 14, days)) > 0.85)
    factors *= regime[:, None]
    result: dict[str, list[dict[str, Any]]] = {}
    for ticker in tickers:
        info = universe.describe(ticker)
        loadings, idio, drift = CLASS_LOADINGS[info["assumption_class"]]
        if ticker in OVERRIDES:
            loadings, idio = OVERRIDES[ticker]
        ticker_rng = np.random.default_rng(seed * 1000 + sum(ord(c) for c in ticker))
        returns = factors @ np.array(loadings) + ticker_rng.normal(drift, idio, size=days)
        close = 100 * np.cumprod(1 + returns)
        opens = close * (1 + ticker_rng.normal(0, 0.001, size=days))
        points = []
        for index, day in enumerate(dates):
            high = max(opens[index], close[index]) * 1.003
            low = min(opens[index], close[index]) * 0.997
            points.append({"date": day.isoformat(), "open": float(opens[index]), "high": float(high), "low": float(low),
                           "close": float(close[index]), "adj_close": float(close[index]), "volume": float(1_000_000 + 1000 * index % 500_000)})
        result[ticker] = points
    return result


def seed_prices(connection: Any, tickers: list[str], **kwargs: Any) -> dict[str, list[dict[str, Any]]]:
    histories = synthetic_histories(tickers, **kwargs)
    for ticker, points in histories.items():
        store_history(connection, ticker, {"history": points, "source": "synthetic", "retrieved": "test"})
    return histories
