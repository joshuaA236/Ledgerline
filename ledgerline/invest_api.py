from __future__ import annotations

import csv
import io
import json
import math
import re
import threading
import uuid
from datetime import date, datetime
from typing import Any
from urllib.parse import unquote

import numpy as np

from ledgerline import investor_profile, universe
from ledgerline.advisor import ADVISOR_VERSION, STALE_DAYS, context_digest, discover, load_context, portfolio_exposure
from ledgerline.analysis import optimizer_run
from ledgerline.common import RequestError, now_iso
from ledgerline.db import HOLDING_ACCOUNT_TYPES, connect
from ledgerline.insights import (
    action_center, held_model, model_evaluation, performance_context, portfolio_forecast, portfolio_health, risk_dashboard,
    scenario_analysis, ticker_forecast,
)
from ledgerline.market import TICKER_PATTERN, load_meta, refresh_prices

_LOCK = threading.Lock()
_CTX: dict[str, Any] = {"digest": None, "ctx": None}
_DISCOVER_CACHE: dict[str, Any] = {}
MAX_CSV_BYTES = 2_000_000
PROFILE_COLUMNS = ("name", "asset_type", "asset_class", "sector", "industry", "country", "market_cap", "pe_ratio", "forward_pe",
                   "price_to_book", "dividend_yield", "revenue_growth", "earnings_growth", "profit_margin", "debt_to_equity",
                   "return_on_equity", "as_of", "source")
NUMERIC_PROFILE = {"market_cap", "pe_ratio", "forward_pe", "price_to_book", "dividend_yield", "revenue_growth", "earnings_growth",
                   "profit_margin", "debt_to_equity", "return_on_equity"}
PERCENT_PROFILE = {"dividend_yield", "revenue_growth", "earnings_growth", "profit_margin", "return_on_equity"}


def jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [jsonable(v) for v in value]
    if isinstance(value, np.ndarray):
        return jsonable(value.tolist())
    if isinstance(value, (np.floating, float)):
        number = float(value)
        return number if math.isfinite(number) else None
    if isinstance(value, np.integer):
        return int(value)
    if isinstance(value, np.bool_):
        return bool(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value


def _audit(connection: Any, action: str, resource: str) -> None:
    connection.execute("INSERT INTO audit_events (id, action, resource, created_at) VALUES (?, ?, ?, ?)",
                       (str(uuid.uuid4()), action, resource, now_iso()))


def _context(connection: Any) -> dict[str, Any]:
    digest = context_digest(connection, {})
    with _LOCK:
        if _CTX["digest"] == digest and _CTX["ctx"] is not None:
            return _CTX["ctx"]
    ctx = load_context(connection)
    with _LOCK:
        _CTX["digest"], _CTX["ctx"] = digest, ctx
        _DISCOVER_CACHE.clear()
    return ctx


def _number(value: Any, label: str, minimum: float = -1e12, maximum: float = 1e12) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise RequestError(400, f"{label} must be a number.") from exc
    if not math.isfinite(number) or not minimum <= number <= maximum:
        raise RequestError(400, f"{label} is outside the supported range.")
    return number


# ------------------------------------------------------------------ profile and data status

def get_profile(connection: Any) -> dict[str, Any]:
    ctx = _context(connection)
    return {
        "profile": ctx["profile"], "status": ctx["profile_status"], "updated_at": ctx["profile_updated_at"],
        "rules": [dict(item) for item in ctx["rules"]["explanations"]],
        "limits": {"equity_cap": ctx["rules"]["equity_cap"], "target_volatility": ctx["rules"]["target_vol"],
                   "cash_like_minimum": ctx["rules"]["cash_like_min"], "turnover_cap": ctx["rules"]["turnover_cap"]},
        "asset_classes": {key: {"label": meta["label"], "default_return_pct": round(meta["expected_return"] * 100, 2)}
                          for key, meta in universe.ASSUMPTION_CLASSES.items() if key != "unclassified"},
        "choices": {key: sorted(values) for key, values in investor_profile.CHOICES.items()},
        "sectors": sorted({meta["sector"] for meta in universe.UNIVERSE.values() if meta["sector"]}),
    }


def save_profile(connection: Any, body: dict[str, Any]) -> dict[str, Any]:
    try:
        profile = investor_profile.normalize_profile(body.get("profile", body))
    except ValueError as exc:
        raise RequestError(400, str(exc)) from exc
    connection.execute(
        "INSERT INTO investment_profile (id, profile_json, updated_at) VALUES (1, ?, ?) "
        "ON CONFLICT(id) DO UPDATE SET profile_json = excluded.profile_json, updated_at = excluded.updated_at",
        (json.dumps(profile, sort_keys=True), now_iso()),
    )
    _audit(connection, "save_investment_profile", "profile")
    return get_profile(connection)


def data_status(connection: Any) -> dict[str, Any]:
    ctx = _context(connection)
    meta = load_meta(connection)
    rows = []
    for ticker in ctx["tickers"]:
        info = ctx["info"][ticker]
        entry = meta.get(ticker, {})
        rows.append({"ticker": ticker, "name": info["name"], "held": ticker in ctx["held"], "watchlist": ticker in ctx["watchlist"],
                     "builtin": ticker in universe.UNIVERSE, "last_date": entry.get("last_date"), "fetched_at": entry.get("fetched_at"),
                     "source": entry.get("source"), "observations": entry.get("observations"), "error": entry.get("error")})
    held_missing = [t for t in ctx["held"] if t not in ctx["last"]]
    held_stale = [t for t in ctx["held"] if t in ctx["last"] and (ctx["today"] - date.fromisoformat(ctx["last"][t]["date"])).days > STALE_DAYS]
    fetched = [m["fetched_at"] for m in meta.values() if m.get("fetched_at") and not m.get("error")]
    return {
        "tickers": rows, "cached": sum(1 for r in rows if r["last_date"]), "total": len(rows),
        "held_missing": held_missing, "held_stale": held_stale, "last_refresh": max(fetched) if fetched else None,
        "profiles": len(ctx["sec_profiles"]), "funds_with_exposures": len(ctx["exposures"]), "watchlist": ctx["watchlist"],
        "needs_refresh": bool(held_missing or held_stale or not fetched),
        "disclosure": ("Refreshing sends the listed ticker symbols (and no quantities, balances or transactions) to Stooq/Yahoo to download delayed daily prices."),
    }


def refresh(body: dict[str, Any]) -> dict[str, Any]:
    scope = body.get("scope", "holdings")
    with connect() as connection:
        ctx = load_context(connection)
    if scope == "holdings":
        tickers = list(ctx["held"]) + ["SPY"]
    elif scope == "universe":
        tickers = [t for t in ctx["tickers"]]
    elif scope == "all":
        tickers = list(ctx["tickers"]) + ["SPY"]
    elif scope == "tickers":
        tickers = [str(t).upper() for t in body.get("tickers", [])]
    else:
        raise RequestError(400, "Choose holdings, universe, all or tickers.")
    tickers = sorted({t for t in tickers if TICKER_PATTERN.fullmatch(t)})
    if not tickers:
        raise RequestError(409, "There are no tickers to refresh. Add holdings or a watchlist first.")
    if len(tickers) > 150:
        raise RequestError(400, "Refresh is limited to 150 tickers at a time.")
    result = refresh_prices(connect, tickers)
    with connect() as connection:
        _audit(connection, "refresh_market_data", f"{scope}:{len(tickers)}")
    return result


def add_watchlist(connection: Any, body: dict[str, Any]) -> dict[str, Any]:
    ticker = str(body.get("ticker", "")).upper().strip()
    if not TICKER_PATTERN.fullmatch(ticker):
        raise RequestError(400, "Enter a valid US ticker symbol.")
    count = connection.execute("SELECT COUNT(*) FROM watchlist").fetchone()[0]
    if count >= 60:
        raise RequestError(409, "The watchlist is limited to 60 tickers.")
    connection.execute("INSERT OR IGNORE INTO watchlist (ticker, added_at) VALUES (?, ?)", (ticker, now_iso()))
    _audit(connection, "add_watchlist", ticker)
    return {"ticker": ticker}


def remove_watchlist(connection: Any, ticker: str) -> dict[str, Any]:
    cursor = connection.execute("DELETE FROM watchlist WHERE ticker = ?", (ticker.upper(),))
    if not cursor.rowcount:
        raise RequestError(404, "Ticker is not on the watchlist.")
    _audit(connection, "remove_watchlist", ticker.upper())
    return {"deleted": True}


# ------------------------------------------------------------------ CSV imports

def parse_number(text: str, percent: bool = False) -> float | None:
    value = (text or "").strip().replace(",", "").replace("$", "")
    if value == "" or value.lower() in {"n/a", "na", "-", "none", "null"}:
        return None
    multiplier = 1.0
    suffix = value[-1].upper()
    if suffix in {"K", "M", "B", "T"} and value[:-1].replace(".", "", 1).replace("-", "", 1).isdigit():
        multiplier = {"K": 1e3, "M": 1e6, "B": 1e9, "T": 1e12}[suffix]
        value = value[:-1]
    is_percent = value.endswith("%")
    if is_percent:
        value = value[:-1]
    try:
        number = float(value) * multiplier
    except ValueError as exc:
        raise ValueError(f"'{text}' is not a number") from exc
    if not math.isfinite(number):
        raise ValueError(f"'{text}' is not a finite number")
    return number / 100 if is_percent else number


def _rows(csv_text: str) -> list[dict[str, str]]:
    if len(csv_text.encode()) > MAX_CSV_BYTES:
        raise RequestError(413, "CSV imports are limited to 2 MB.")
    reader = csv.DictReader(io.StringIO(csv_text.lstrip("\ufeff")))
    if not reader.fieldnames:
        raise RequestError(400, "The CSV needs a header row.")
    rows = []
    for raw in reader:
        rows.append({re.sub(r"[^a-z0-9]+", "_", (k or "").strip().lower()).strip("_"): (v or "").strip() for k, v in raw.items()})
    if not rows:
        raise RequestError(400, "The CSV has no data rows.")
    if len(rows) > 5000:
        raise RequestError(400, "CSV imports are limited to 5,000 rows.")
    return rows


def import_csv(connection: Any, body: dict[str, Any]) -> dict[str, Any]:
    kind = body.get("kind")
    text = body.get("csv", "")
    if kind not in {"profiles", "exposures"} or not isinstance(text, str):
        raise RequestError(400, "Choose profiles or exposures and provide the CSV text.")
    rows = _rows(text)
    imported = 0
    if kind == "profiles":
        for index, row in enumerate(rows, 2):
            ticker = row.get("ticker", "").upper()
            if not TICKER_PATTERN.fullmatch(ticker):
                raise RequestError(400, f"Row {index}: enter a valid ticker.")
            values: dict[str, Any] = {"ticker": ticker}
            for column in PROFILE_COLUMNS:
                raw = row.get(column, "")
                if column in NUMERIC_PROFILE:
                    try:
                        values[column] = parse_number(raw)
                    except ValueError as exc:
                        raise RequestError(400, f"Row {index}, {column}: {exc}.") from exc
                    if values[column] is not None and column in PERCENT_PROFILE and abs(values[column]) > 5 and "%" not in raw:
                        raise RequestError(400, f"Row {index}, {column}: enter a decimal (0.12) or add a % sign (12%).")
                else:
                    values[column] = raw or None
            if values.get("asset_type") and values["asset_type"].lower() not in {"stock", "etf"}:
                raise RequestError(400, f"Row {index}: asset_type must be stock or etf.")
            if values.get("asset_type"):
                values["asset_type"] = values["asset_type"].lower()
            if values.get("asset_class") and values["asset_class"].lower() not in universe.ASSUMPTION_CLASSES:
                raise RequestError(400, f"Row {index}: asset_class must be one of {', '.join(sorted(universe.ASSUMPTION_CLASSES))}.")
            if values.get("as_of"):
                try:
                    date.fromisoformat(values["as_of"])
                except ValueError as exc:
                    raise RequestError(400, f"Row {index}: as_of must be YYYY-MM-DD.") from exc
            else:
                values["as_of"] = date.today().isoformat()
            columns = ["ticker", *PROFILE_COLUMNS]
            connection.execute(
                f"INSERT INTO security_profiles ({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)}) "
                f"ON CONFLICT(ticker) DO UPDATE SET {', '.join(f'{c} = excluded.{c}' for c in PROFILE_COLUMNS)}",
                [values[c] for c in columns])
            imported += 1
    else:
        groups: dict[tuple[str, str], dict[str, float]] = {}
        for index, row in enumerate(rows, 2):
            fund, dimension = row.get("fund", "").upper(), row.get("dimension", "").lower()
            name = row.get("name", "")
            if not TICKER_PATTERN.fullmatch(fund) or dimension not in {"sector", "country", "holding"} or not name:
                raise RequestError(400, f"Row {index}: fund, dimension (sector, country or holding) and name are required.")
            try:
                weight = parse_number(row.get("weight", ""))
            except ValueError as exc:
                raise RequestError(400, f"Row {index}: {exc}.") from exc
            if weight is None or not 0 <= weight <= 1:
                raise RequestError(400, f"Row {index}: weight must be a decimal between 0 and 1 or a percentage with a % sign.")
            groups.setdefault((fund, dimension), {})
            groups[(fund, dimension)][name] = groups[(fund, dimension)].get(name, 0.0) + weight
            as_of = row.get("as_of") or date.today().isoformat()
            try:
                date.fromisoformat(as_of)
            except ValueError as exc:
                raise RequestError(400, f"Row {index}: as_of must be YYYY-MM-DD.") from exc
            row["as_of"] = as_of
        for (fund, dimension), items in groups.items():
            if sum(items.values()) > 1.05:
                raise RequestError(400, f"{fund} {dimension} weights add up to {sum(items.values()):.0%}; they must not exceed 100%.")
            connection.execute("DELETE FROM fund_exposures WHERE fund = ? AND dimension = ?", (fund, dimension))
        for row in rows:
            key = (row["fund"].upper(), row["dimension"].lower())
            if row["name"] in groups[key]:
                connection.execute("INSERT OR REPLACE INTO fund_exposures (fund, dimension, name, weight, as_of, source) VALUES (?, ?, ?, ?, ?, ?)",
                                   (key[0], key[1], row["name"], min(groups[key].pop(row["name"]), 1.0), row["as_of"], row.get("source") or "Imported CSV"))
                imported += 1
    _audit(connection, f"import_{kind}", str(imported))
    return {"kind": kind, "imported": imported}


# ------------------------------------------------------------------ analysis bundle (cached)

def _log_run(connection: Any, kind: str, digest: str, payload: dict[str, Any], data_as_of: str | None) -> None:
    connection.execute(
        "INSERT INTO analysis_runs (id, kind, inputs_hash, model_version, data_as_of, outputs_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (str(uuid.uuid4()), kind, digest, ADVISOR_VERSION, data_as_of, json.dumps(payload, allow_nan=False), now_iso()))
    connection.execute(
        "DELETE FROM analysis_runs WHERE kind = ? AND id NOT IN (SELECT id FROM analysis_runs WHERE kind = ? ORDER BY created_at DESC LIMIT 12)",
        (kind, kind))


def analysis_bundle(connection: Any, options: dict[str, Any]) -> dict[str, Any]:
    digest = context_digest(connection, {"options": options})
    cached = connection.execute("SELECT outputs_json FROM analysis_runs WHERE kind = 'bundle' AND inputs_hash = ? ORDER BY created_at DESC LIMIT 1",
                                (digest,)).fetchone()
    if cached:
        return json.loads(cached["outputs_json"])
    ctx = _context(connection)
    discovery = discover(ctx, {"exclude_held": True, "hide_restricted": True})
    run, error = None, None
    try:
        run = optimizer_run(ctx, options, discovery)
    except RequestError as exc:
        if exc.status not in {409}:
            raise
        error = str(exc)
    model = held_model(ctx)
    health = portfolio_health(ctx, run, model, error)
    actions = action_center(health)
    bundle = jsonable({
        "generated_at": now_iso(), "data_as_of": run["model"]["data_as_of"] if run else None, "options": options,
        "run": run, "run_error": error, "health": health, "actions": actions,
        "discovery": {"count": discovery["count"], "universe_size": discovery["universe_size"], "data_dates": discovery["data_dates"]},
    })
    _log_run(connection, "bundle", digest, bundle, bundle["data_as_of"])
    summary = {"top_findings": [f["title"] for f in health["findings"][:3]], "summary": health["summary"],
               "recommendations": [f"{r['category']}: {r['ticker']}" for r in (run or {"recommendations": []})["recommendations"][:3] if r["category"] != "Hold / monitor"],
               "basis": ctx["profile_status"]["basis"]}
    _log_run(connection, "finding_log", digest, jsonable(summary), bundle["data_as_of"])
    return bundle


def _options(query: dict[str, list[str]] | None = None, body: dict[str, Any] | None = None, profile_cash: float = 1000.0) -> dict[str, Any]:
    source: dict[str, Any] = {}
    if query:
        source.update({k: v[0] for k, v in query.items() if v})
    if body:
        source.update(body)
    options: dict[str, Any] = {"objective": source.get("objective") or "balanced",
                               "cash": _number(source.get("cash", profile_cash), "Cash", 0, 1e9),
                               "candidates": source.get("candidates") or "shortlist"}
    if options["candidates"] not in {"shortlist", "holdings", "custom"}:
        raise RequestError(400, "Choose shortlist, holdings or custom candidates.")
    if source.get("turnover_pct") not in (None, ""):
        options["turnover_pct"] = _number(source["turnover_pct"], "Maximum turnover", 5, 100)
    if source.get("target_vol_pct") not in (None, ""):
        options["target_vol"] = _number(source["target_vol_pct"], "Target volatility", 1, 60) / 100
    if source.get("tickers"):
        tickers = source["tickers"] if isinstance(source["tickers"], list) else str(source["tickers"]).split(",")
        options["tickers"] = sorted({str(t).strip().upper() for t in tickers if TICKER_PATTERN.fullmatch(str(t).strip().upper())})[:30]
    return options


def _default_cash(connection: Any) -> float:
    ctx = _context(connection)
    contribution = ctx["profile"].get("monthly_contribution") or 0.0
    return float(contribution) if contribution > 0 else 1000.0


def recommendations(connection: Any, query: dict[str, list[str]]) -> dict[str, Any]:
    bundle = analysis_bundle(connection, _options(query, None, _default_cash(connection)))
    return bundle


def optimize(connection: Any, body: dict[str, Any]) -> dict[str, Any]:
    return analysis_bundle(connection, _options(None, body, _default_cash(connection)))


def health(connection: Any) -> dict[str, Any]:
    bundle = analysis_bundle(connection, _options(None, None, _default_cash(connection)))
    return {"health": bundle["health"], "actions": bundle["actions"], "run_error": bundle["run_error"], "generated_at": bundle["generated_at"],
            "profile_status": _context(connection)["profile_status"]}


# ------------------------------------------------------------------ discovery

def _float_param(query: dict[str, list[str]], key: str, scale: float = 1.0) -> float | None:
    values = query.get(key)
    if not values or values[0] == "":
        return None
    try:
        return float(values[0]) / scale
    except ValueError as exc:
        raise RequestError(400, f"{key.replace('_', ' ')} must be a number.") from exc


def discover_endpoint(connection: Any, query: dict[str, list[str]]) -> dict[str, Any]:
    ctx = _context(connection)
    filters: dict[str, Any] = {"exclude_held": query.get("include_held", ["0"])[0] != "1", "hide_restricted": query.get("show_restricted", ["0"])[0] != "1"}
    for key in ("asset_type", "group", "region", "sector", "category"):
        if query.get(key) and query[key][0]:
            filters[key] = query[key][0]
    if query.get("improves_only", ["0"])[0] == "1":
        filters["improves_only"] = True
    for key, scale in (("market_cap_min", 1.0), ("market_cap_max", 1.0), ("pe_max", 1.0), ("dividend_yield_min", 100.0),
                       ("revenue_growth_min", 100.0), ("earnings_growth_min", 100.0), ("profit_margin_min", 100.0),
                       ("vol_max", 100.0), ("momentum_min", 100.0), ("drawdown_max", 100.0)):
        value = _float_param(query, key, scale)
        if value is not None:
            filters[key] = value
    weights = {}
    for factor in ("valuation", "quality", "growth", "momentum", "risk", "risk_adjusted", "income"):
        value = _float_param(query, f"w_{factor}")
        if value is not None:
            if not 0 <= value <= 100:
                raise RequestError(400, "Factor weights must be between 0 and 100.")
            weights[factor] = value
    sort = query.get("sort", ["fit"])[0]
    key = json.dumps([filters, weights, sort], sort_keys=True)
    with _LOCK:
        cached = _DISCOVER_CACHE.get(key)
    if cached is not None:
        return cached
    result = jsonable(discover(ctx, filters, weights, sort))
    result["candidates"] = result["candidates"][:60]
    result["profile_status"] = jsonable(ctx["profile_status"])
    result["holdings_available"] = bool(ctx["weights"])
    result["filter_options"] = {
        "groups": sorted({c["group"] for c in result["candidates"]}), "regions": list(universe.REGIONS),
        "sectors": sorted({c["sector"] for c in result["candidates"] if c["sector"]}),
    }
    with _LOCK:
        _DISCOVER_CACHE[key] = result
    return result


# ------------------------------------------------------------------ portfolio and dashboard

def portfolio_view(connection: Any) -> dict[str, Any]:
    ctx = _context(connection)
    priced = [h for h in ctx["holdings"] if h["value"] is not None]
    rows = []
    day_change = 0.0
    known_basis_value = known_gain = 0.0
    for holding in ctx["holdings"]:
        info = ctx["info"][holding["ticker"]]
        latest = ctx["last"].get(holding["ticker"])
        change = (latest["close"] - latest["prev_close"]) * holding["quantity"] if latest and latest["prev_close"] else None
        gain = holding["value"] - holding["cost_basis"] if holding["value"] is not None and holding["cost_basis"] > 0 else None
        if change is not None:
            day_change += change
        if gain is not None:
            known_basis_value += holding["value"]
            known_gain += gain
        rows.append({
            "ticker": holding["ticker"], "account_type": holding["account_type"],
            "account_type_label": HOLDING_ACCOUNT_TYPES[holding["account_type"]],
            "name": info["name"], "asset_class": info["class_label"], "group": info["group"],
            "region": info["region"], "quantity": holding["quantity"], "cost_basis": holding["cost_basis"], "expense_ratio": holding["expense_ratio"],
            "price": holding["price"], "price_date": holding["price_date"], "stale": holding["stale"], "value": holding["value"],
            "weight": holding["weight"], "gain_loss": gain, "gain_loss_pct": gain / holding["cost_basis"] if gain is not None else None,
            "day_change": change, "classified": info["classified"], "target": ctx["targets"].get(holding["ticker"]),
        })
    account_values: dict[str, float] = {}
    for holding in priced:
        account_type = holding["account_type"]
        account_values[account_type] = account_values.get(account_type, 0.0) + holding["value"]
    total = ctx["portfolio_value"]
    weights = ctx["weights"]
    performance = performance_context(ctx)
    model = held_model(ctx)
    risk = risk_dashboard(ctx, model)
    return jsonable({
        "holdings": sorted(rows, key=lambda r: -(r["value"] or -1)), "total_value": total, "priced_count": len(priced), "holding_count": len(ctx["holdings"]),
        "account_types": [{"value": key, "label": label} for key, label in HOLDING_ACCOUNT_TYPES.items()],
        "by_account": [
            {"name": HOLDING_ACCOUNT_TYPES[key], "value": value, "weight": value / total if total > 0 else None}
            for key, value in sorted(account_values.items(), key=lambda item: -item[1])
        ],
        "day_change": day_change if priced else None, "day_change_pct": day_change / (total - day_change) if priced and total - day_change > 0 else None,
        "known_gain_loss": known_gain, "basis_coverage": known_basis_value / total if total > 0 else None,
        "by_class": _agg(ctx, weights, lambda t: ctx["info"][t]["class_label"]), "by_group": _agg(ctx, weights, lambda t: ctx["info"][t]["group"]),
        "by_region": _agg(ctx, weights, lambda t: ctx["info"][t]["region"]), "by_sector": portfolio_exposure(ctx, weights, "sector"),
        "performance": performance, "risk_summary": risk.get("metrics") if risk.get("available") else None,
        "profile_status": ctx["profile_status"], "targets": ctx["targets"], "data": _freshness(ctx),
        "targets_complete": bool(ctx["holdings"]) and set(ctx["targets"]) == set(ctx["held"]) and abs(sum(ctx["targets"].values()) - 100) < 0.005,
    })


def _agg(ctx: dict[str, Any], weights: dict[str, float], selector: Any) -> list[dict[str, Any]]:
    totals: dict[str, float] = {}
    for ticker, weight in weights.items():
        totals[selector(ticker)] = totals.get(selector(ticker), 0.0) + weight
    return sorted(({"name": k, "weight": v} for k, v in totals.items()), key=lambda i: -i["weight"])


def _freshness(ctx: dict[str, Any]) -> dict[str, Any]:
    dates = [ctx["last"][t]["date"] for t in ctx["held"] if t in ctx["last"]]
    fetched = [ctx["meta"][t]["fetched_at"] for t in ctx["held"] if t in ctx["meta"] and ctx["meta"][t].get("fetched_at") and not ctx["meta"][t].get("error")]
    return {"price_date": max(dates) if dates else None, "oldest_price_date": min(dates) if dates else None,
            "last_refresh": max(fetched) if fetched else None, "missing": [t for t in ctx["held"] if t not in ctx["last"]],
            "stale": [t for t in ctx["held"] if t in ctx["last"] and (ctx["today"] - date.fromisoformat(ctx["last"][t]["date"])).days > STALE_DAYS]}


def risk(connection: Any) -> dict[str, Any]:
    ctx = _context(connection)
    return jsonable(risk_dashboard(ctx, held_model(ctx)))


def dashboard(connection: Any) -> dict[str, Any]:
    ctx = _context(connection)
    view = portfolio_view(connection)
    bundle = analysis_bundle(connection, _options(None, None, _default_cash(connection)))
    run = bundle["run"]
    actions = bundle["actions"]
    forecast = None
    if ctx["weights"]:
        try:
            forecast = jsonable(portfolio_forecast(ctx, dict(ctx["weights"]), {}))
            forecast = {"months": forecast["months"], "nominal": forecast["nominal"], "contributions": forecast["contributions"],
                        "checkpoints": forecast["checkpoints"], "inputs": forecast["inputs"], "method": forecast["method"], "notes": forecast["notes"]}
        except RequestError:
            forecast = None
    logs = [json.loads(r["outputs_json"]) | {"created_at": r["created_at"], "data_as_of": r["data_as_of"]}
            for r in connection.execute("SELECT outputs_json, created_at, data_as_of FROM analysis_runs WHERE kind = 'finding_log' ORDER BY created_at DESC LIMIT 5")]
    reports = [dict(r) for r in connection.execute("SELECT id, ticker, data_as_of, created_at FROM research_reports ORDER BY created_at DESC LIMIT 3")]
    opportunities = []
    if run:
        for rec in run["recommendations"]:
            if rec["category"] in {"Consider adding", "Consider increasing"}:
                opportunities.append({k: rec[k] for k in ("ticker", "name", "category", "suggested_weight", "current_weight", "suggested_value", "change_value", "thesis", "basis")}
                                      | {"confidence": rec["evidence_quality"]["tier"]})
    return {
        "portfolio": {k: view[k] for k in ("total_value", "day_change", "day_change_pct", "known_gain_loss", "basis_coverage", "holding_count", "priced_count", "data")},
        "performance": view["performance"], "allocation": {"by_class": view["by_class"], "by_region": view["by_region"], "holdings": [
            {"ticker": h["ticker"], "account_type_label": h["account_type_label"], "weight": h["weight"], "value": h["value"]}
            for h in view["holdings"] if h["weight"]]},
        "profile_status": view["profile_status"], "health": {"summary": bundle["health"]["summary"], "top_actions": actions[:3]},
        "opportunities": opportunities[:4],
        "allocation_changes": [{k: r[k] for k in ("ticker", "name", "category", "current_weight", "suggested_weight", "change_value")}
                               for r in (run["recommendations"] if run else []) if r["category"] != "Hold / monitor"][:6],
        "forecast": forecast, "risk": risk_summary(ctx), "recent_research": {"runs": logs, "reports": reports},
        "run_error": bundle["run_error"], "basis": ctx["profile_status"]["basis"], "generated_at": bundle["generated_at"],
        "objective_label": run["objective_label"] if run else None, "data_status": data_status_brief(ctx),
    }


def risk_summary(ctx: dict[str, Any]) -> dict[str, Any] | None:
    dash = jsonable(risk_dashboard(ctx, held_model(ctx)))
    if not dash.get("available"):
        return None
    return {"metrics": dash["metrics"], "top_contributors": dash["risk_contributions"][:4], "sector": dash["sector"], "window": [dash["window_start"], dash["window_end"]]}


def data_status_brief(ctx: dict[str, Any]) -> dict[str, Any]:
    f = _freshness(ctx)
    return {**f, "needs_refresh": bool(f["missing"] or f["stale"] or not f["last_refresh"])}


# ------------------------------------------------------------------ forecasting and scenarios

def _weights_from_body(connection: Any, body: dict[str, Any]) -> dict[str, float]:
    ctx = _context(connection)
    allocation = body.get("allocation", "current")
    if allocation == "current":
        return {t: w for t, w in ctx["weights"].items() if w}
    if allocation == "optimized":
        bundle = analysis_bundle(connection, _options(None, None, _default_cash(connection)))
        if not bundle["run"]:
            raise RequestError(409, bundle["run_error"] or "No optimized allocation is available yet.")
        return {a["ticker"]: a["weight"] for a in bundle["run"]["comparison"]["optimized"]["allocations"] if a["weight"] > 0}
    if allocation == "custom":
        raw = body.get("weights") or {}
        if not isinstance(raw, dict) or not raw or len(raw) > 30:
            raise RequestError(400, "Provide up to 30 custom weights.")
        weights = {}
        for ticker, value in raw.items():
            symbol = str(ticker).upper().strip()
            if not TICKER_PATTERN.fullmatch(symbol):
                raise RequestError(400, f"{ticker} is not a valid ticker.")
            number = _number(value, f"Weight for {symbol}", 0, 100)
            if number > 0:
                weights[symbol] = number
        total = sum(weights.values())
        if total <= 0:
            raise RequestError(400, "Custom weights must be positive.")
        return {t: w / total for t, w in weights.items()}
    raise RequestError(400, "Choose current, optimized or custom allocation.")


def forecast_portfolio_endpoint(connection: Any, body: dict[str, Any]) -> dict[str, Any]:
    ctx = _context(connection)
    weights = _weights_from_body(connection, body)
    missing = [t for t in weights if t not in ctx["series"]]
    if missing:
        raise RequestError(409, f"No cached prices for {', '.join(missing)}. Refresh market data or add them to your watchlist first.")
    result = portfolio_forecast(ctx, weights, body)
    result["allocation"] = body.get("allocation", "current")
    return jsonable(result)


def forecast_ticker_endpoint(connection: Any, ticker: str, query: dict[str, list[str]]) -> dict[str, Any]:
    ctx = _context(connection)
    ticker = ticker.upper()
    if not TICKER_PATTERN.fullmatch(ticker):
        raise RequestError(400, "Enter a valid US ticker symbol.")
    if ticker not in ctx["series"]:
        raise RequestError(409, f"No cached prices for {ticker}. Refresh it first.")
    horizon = _number(query.get("horizon_years", ["5"])[0], "Horizon", 0.25, 30)
    method = query.get("method", ["bootstrap"])[0]
    if method not in {"bootstrap", "gbm", "regime"}:
        raise RequestError(400, "Choose bootstrap, gbm or regime.")
    rows = connection.execute("SELECT date, open, high, low, close, volume FROM price_cache WHERE ticker = ? AND open IS NOT NULL AND high IS NOT NULL AND low IS NOT NULL ORDER BY date DESC LIMIT 180", (ticker,)).fetchall()
    candles = [dict(r) for r in reversed(rows)]
    return jsonable(ticker_forecast(ctx, ticker, horizon, method, candles))


def scenarios_endpoint(connection: Any, body: dict[str, Any]) -> dict[str, Any]:
    ctx = _context(connection)
    weights = _weights_from_body(connection, body)
    if not weights:
        raise RequestError(409, "Add holdings and refresh market data to run scenarios.")
    forecast = None
    try:
        sim = portfolio_forecast(ctx, weights, {"horizon_years": 1, "monthly_contribution": 0, "start_value": ctx["portfolio_value"] or 1.0})
        year = sim["checkpoints"][0] if sim["checkpoints"] else None
        if year:
            base = sim["inputs"]["start_value"]
            forecast = {"label": "One-year simulated range", "p05": year["nominal"]["p05"] / base - 1, "p50": year["nominal"]["p50"] / base - 1,
                        "p95": year["nominal"]["p95"] / base - 1, "probability_drawdown_20": sim["probability_drawdown_20"], "method": sim["method"],
                        "type": "Probabilistic forecast"}
    except RequestError:
        forecast = None
    return jsonable(scenario_analysis(ctx, weights, body, forecast))


def model_evaluation_endpoint(connection: Any) -> dict[str, Any]:
    ctx = _context(connection)
    return jsonable(model_evaluation(ctx, held_model(ctx)))


# ------------------------------------------------------------------ dispatch

def dispatch(method: str, path: str, query: dict[str, list[str]], body: dict[str, Any]) -> Any:
    """Returns a JSON-serializable payload, or raises RequestError."""
    if path == "/api/invest/refresh" and method == "POST":
        return jsonable(refresh(body))
    with connect() as connection:
        if method == "GET":
            if path == "/api/invest/profile":
                return jsonable(get_profile(connection))
            if path == "/api/invest/data-status":
                return jsonable(data_status(connection))
            if path == "/api/invest/portfolio":
                return portfolio_view(connection)
            if path == "/api/invest/dashboard":
                return jsonable(dashboard(connection))
            if path == "/api/invest/discover":
                return discover_endpoint(connection, query)
            if path == "/api/invest/recommendations":
                return recommendations(connection, query)
            if path == "/api/invest/health":
                return jsonable(health(connection))
            if path == "/api/invest/risk":
                return risk(connection)
            if path == "/api/invest/model-evaluation":
                return model_evaluation_endpoint(connection)
            if path.startswith("/api/invest/forecast/ticker/"):
                return forecast_ticker_endpoint(connection, unquote(path.rsplit("/", 1)[-1]), query)
        elif method == "PUT" and path == "/api/invest/profile":
            return jsonable(save_profile(connection, body))
        elif method == "POST":
            if path == "/api/invest/watchlist":
                return add_watchlist(connection, body)
            if path == "/api/invest/import":
                return import_csv(connection, body)
            if path == "/api/invest/optimize":
                return optimize(connection, body)
            if path == "/api/invest/forecast/portfolio":
                return forecast_portfolio_endpoint(connection, body)
            if path == "/api/invest/scenarios":
                return scenarios_endpoint(connection, body)
        elif method == "DELETE" and path.startswith("/api/invest/watchlist/"):
            return remove_watchlist(connection, unquote(path.rsplit("/", 1)[-1]))
    raise RequestError(404, "Not found.")


def reset_caches() -> None:
    with _LOCK:
        _CTX["digest"], _CTX["ctx"] = None, None
        _DISCOVER_CACHE.clear()
