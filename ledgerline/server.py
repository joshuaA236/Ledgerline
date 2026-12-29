from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
import sqlite3
import statistics
import uuid
from datetime import date, datetime, timedelta, timezone
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.error import URLError
from urllib.parse import parse_qs, quote, unquote, urlsplit
from urllib.request import Request, urlopen

from ledgerline import invest_api
from ledgerline.common import RequestError, now_iso
from ledgerline.db import APP_DIR, HOLDING_ACCOUNT_TYPES, connect, initialize
from ledgerline.market import download_history
from ledgerline.quant import QUANT_MODEL_VERSION, bootstrap_ranges, correlation, historical_metrics, portfolio_beta
from pypdf import PdfReader
from pypdf.errors import PdfReadError

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
MAX_UPLOAD = 10 * 1024 * 1024
CATEGORIES = [
    "Housing", "Groceries", "Dining", "Transportation", "Utilities",
    "Health", "Shopping", "Debt payments", "Income", "Entertainment",
    "Transfers", "Other",
]
BUDGET_CATEGORIES = [category for category in CATEGORIES if category not in {"Income", "Transfers"}]
CONSENT_VERSION = "1.2"
ASSET_CLASS_BY_TICKER = {
    "BND": "U.S. bonds",
    "SCHD": "U.S. dividend equities",
    "VOO": "U.S. large-cap equities",
    "VTI": "U.S. total-market equities",
    "VTIP": "U.S. inflation-protected bonds",
    "VXUS": "International equities",
}
CATEGORY_HINTS = {
    "housing": ("rent", "mortgage", "property management"),
    "groceries": ("grocery", "market", "supermarket", "whole foods", "trader joe"),
    "dining": ("restaurant", "cafe", "coffee", "doordash", "ubereats", "grubhub"),
    "transportation": ("gas", "fuel", "transit", "uber", "lyft", "parking"),
    "utilities": ("electric", "water", "internet", "phone", "utility"),
    "health": ("pharmacy", "medical", "clinic", "dentist", "health"),
    "debt payments": ("loan payment", "credit card payment", "student loan"),
    "income": ("payroll", "paycheck", "salary", "direct deposit"),
    "entertainment": ("movie", "theater", "netflix", "spotify", "concert"),
}
MODEL_VERSION = "ledgerline-cashflow-1.1"


def _row_dict(row: Any) -> dict[str, Any]:
    return dict(row)


def _audit(connection: Any, action: str, resource: str) -> None:
    connection.execute(
        "INSERT INTO audit_events (id, action, resource, created_at) VALUES (?, ?, ?, ?)",
        (str(uuid.uuid4()), action, resource, now_iso()),
    )


def _normalized_merchant(merchant: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9 ]", " ", merchant.casefold()).split())


def _fingerprint(account_name: str, posted: str, amount: float, merchant: str) -> str:
    value = "|".join((account_name.casefold().strip(), posted, f"{amount:.2f}", merchant.casefold().strip()))
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _categorize(connection: Any, merchant: str, amount: float) -> tuple[str, str, float]:
    normalized = _normalized_merchant(merchant)
    rule = connection.execute("SELECT category FROM category_rules WHERE pattern = ?", (normalized,)).fetchone()
    if rule:
        return rule["category"], "rule", 0.96
    for category, hints in CATEGORY_HINTS.items():
        if any(hint in normalized for hint in hints):
            return category.title(), "rule", 0.82
    return ("Income", "rule", 0.55) if amount > 0 else ("Other", "model", 0.35)


def _date_string(value: str) -> str:
    text = value.strip()
    if not text:
        raise ValueError("A transaction date is required.")
    parsed_date = None
    if re.match(r"^\d{8}", text):
        parsed_date = datetime.strptime(text[:8], "%Y%m%d").date()
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%Y-%m-%dT%H:%M:%S"):
        if parsed_date:
            break
        try:
            parsed_date = datetime.strptime(text[:19], fmt).date()
            break
        except ValueError:
            continue
    if parsed_date is None:
        try:
            parsed_date = datetime.fromisoformat(text.replace("Z", "+00:00")).date()
        except ValueError as exc:
            raise ValueError(f"Unrecognized transaction date: {text[:32]}") from exc
    if parsed_date > date.today():
        raise ValueError("Future transaction dates are not supported.")
    return parsed_date.isoformat()


def _parse_money(value: str) -> float:
    text = value.strip().replace("$", "").replace(",", "").replace("(", "-").replace(")", "")
    try:
        amount = float(text)
    except ValueError as exc:
        raise ValueError(f"Invalid amount: {value[:32]}") from exc
    if not math.isfinite(amount) or abs(amount) > 100_000_000:
        raise ValueError("Amount is outside the supported range.")
    return round(amount, 2)


def _parse_csv(content: str) -> list[dict[str, str]]:
    reader = csv.DictReader(io.StringIO(content.lstrip("\ufeff")))
    if not reader.fieldnames:
        raise ValueError("The CSV file needs a header row.")
    aliases = {
        "posted date": "date", "transaction date": "date", "trans date": "date",
        "description": "merchant", "payee": "merchant", "name": "merchant",
        "account name": "account", "account type": "account_type",
        "transaction amount": "amount", "category name": "category",
    }
    rows = []
    for raw in reader:
        rows.append({
            aliases.get(str(key or "").strip().casefold(), str(key or "").strip().casefold()): str(value or "").strip()
            for key, value in raw.items()
        })
    if not rows:
        raise ValueError("The CSV file contains no transactions.")
    return rows


def _parse_ofx(content: str) -> tuple[list[dict[str, str]], float | None]:
    entries = re.findall(r"<STMTTRN>(.*?)</STMTTRN>", content, re.IGNORECASE | re.DOTALL)
    if not entries:
        raise ValueError("No OFX transactions were found in this file.")

    def tag(block: str, name: str) -> str:
        match = re.search(rf"<{name}>([^<\r\n]+)", block, re.IGNORECASE)
        return match.group(1).strip() if match else ""

    rows = []
    for block in entries:
        rows.append({
            "date": tag(block, "DTPOSTED"),
            "amount": tag(block, "TRNAMT"),
            "merchant": tag(block, "NAME") or tag(block, "MEMO") or "OFX transaction",
            "account": "OFX account",
        })
    balance_text = tag(content, "BALAMT")
    return rows, _parse_money(balance_text) if balance_text else None


def _parse_pdf_text(content: str) -> list[dict[str, str]]:
    date_pattern = re.compile(r"^\s*(\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{2,4})\s+(.+?)\s*$")
    amount_pattern = re.compile(
        r"(?<![\w.])(?P<amount>\(\s*\$?\s*\d[\d,]*(?:\.\d{1,2})?\s*\)"
        r"|[+-]\s*\$?\s*\d[\d,]*(?:\.\d{1,2})?|\$\s*\d[\d,]*(?:\.\d{1,2})?"
        r"|\d[\d,]*\.\d{1,2})(?![\w.])"
    )
    rows = []
    for line in content.splitlines():
        match = date_pattern.match(line)
        if not match:
            continue
        description_and_amount = match.group(2)
        amounts = list(amount_pattern.finditer(description_and_amount))
        signed = [
            item for item in amounts
            if item.group("amount").lstrip().startswith(("+", "-", "("))
        ]
        if amounts and len(signed) != 1:
            raise ValueError(
                "A PDF transaction row has an unsigned or ambiguous amount. "
                "Use a PDF with explicitly signed transaction amounts, or import a CSV/OFX/QFX file."
            )
        if len(signed) != 1:
            continue
        amount_match = signed[0]
        merchant = description_and_amount[:amount_match.start()].strip(" \t-|")
        if not merchant:
            continue
        amount_text = amount_match.group("amount").replace("$", "").replace(" ", "")
        rows.append({
            "date": match.group(1),
            "amount": amount_text,
            "merchant": merchant,
        })
    if not rows:
        raise ValueError(
            "No supported transactions were found. Use a text-based PDF with one transaction per line "
            "and explicitly signed amounts, or import a CSV/OFX/QFX file."
        )
    return rows


def _parse_pdf(content: bytes, password: str = "") -> list[dict[str, str]]:
    try:
        reader = PdfReader(io.BytesIO(content), strict=False)
    except (PdfReadError, OSError, ValueError) as exc:
        raise ValueError("This file is not a readable PDF.") from exc
    if reader.is_encrypted:
        try:
            if not reader.decrypt(password):
                if password:
                    raise ValueError("The PDF password is incorrect.")
                raise ValueError(
                    "Ledgerline could not unlock this PDF with a blank password. "
                    "Enter its PDF password in the import form."
                )
        except NotImplementedError as exc:
            raise ValueError("This PDF uses an unsupported encryption method.") from exc
    if len(reader.pages) > 500:
        raise ValueError("PDF imports are limited to 500 pages.")
    try:
        text = "\n".join(page.extract_text() or "" for page in reader.pages)
    except (PdfReadError, OSError, ValueError) as exc:
        raise ValueError("Text could not be extracted from this PDF.") from exc
    if not text.strip():
        raise ValueError("This PDF has no selectable text. Scanned PDFs are not supported.")
    return _parse_pdf_text(text)


def _transactions(connection: Any, start_date: str | None = None) -> list[dict[str, Any]]:
    query = "SELECT t.*, a.name AS account_name FROM transactions t LEFT JOIN accounts a ON t.account_id = a.id"
    parameters: tuple[Any, ...] = ()
    if start_date:
        query += " WHERE t.date >= ?"
        parameters = (start_date,)
    query += " ORDER BY t.date DESC, t.created_at DESC"
    return [_row_dict(row) for row in connection.execute(query, parameters).fetchall()]


def _accounts(connection: Any) -> list[dict[str, Any]]:
    return [
        _row_dict(row)
        for row in connection.execute(
            """SELECT a.*, d.apr, d.minimum_payment, d.payoff_strategy
            FROM accounts a LEFT JOIN debts d ON d.account_id = a.id ORDER BY a.name"""
        )
    ]


def _debt_payoff_result(debts: list[dict[str, Any]], extra_monthly: float, strategy: str) -> dict[str, Any]:
    balances = {item["account_id"]: round(item["balance"], 2) for item in debts}
    interest_paid = 0.0
    monthly_minimums = sum(item["minimum_payment"] for item in debts)
    ordered = sorted(
        debts,
        key=lambda item: (
            -item["apr"] if strategy == "avalanche" else item["balance"],
            item["balance"] if strategy == "avalanche" else -item["apr"],
        ),
    )
    for month in range(1, 601):
        interest_this_month = {}
        for debt in debts:
            account_id = debt["account_id"]
            interest = round(balances[account_id] * debt["apr"] / 12, 2)
            interest_this_month[account_id] = interest
            balances[account_id] = round(balances[account_id] + interest, 2)
        interest_paid = round(interest_paid + sum(interest_this_month.values()), 2)
        available = monthly_minimums + extra_monthly
        for debt in debts:
            account_id = debt["account_id"]
            payment = min(debt["minimum_payment"], balances[account_id])
            balances[account_id] = round(balances[account_id] - payment, 2)
            available -= payment
        for debt in ordered:
            if available <= 0:
                break
            account_id = debt["account_id"]
            payment = min(available, balances[account_id])
            balances[account_id] = round(balances[account_id] - payment, 2)
            available -= payment
        if not any(balance > 0 for balance in balances.values()):
            return {
                "strategy": strategy,
                "months": month,
                "total_interest": round(interest_paid, 2),
                "total_paid": round(sum(item["balance"] for item in debts) + interest_paid, 2),
                "monthly_budget": round(monthly_minimums + extra_monthly, 2),
                "remaining_balance": 0,
            }
    return {
        "strategy": strategy,
        "months": None,
        "total_interest": round(interest_paid, 2),
        "total_paid": None,
        "monthly_budget": round(monthly_minimums + extra_monthly, 2),
        "remaining_balance": round(sum(balances.values()), 2),
    }


def _recurring(connection: Any) -> list[dict[str, Any]]:
    tx = _transactions(connection, (date.today() - timedelta(days=400)).isoformat())
    grouped: dict[str, list[dict[str, Any]]] = {}
    for item in tx:
        if item["amount"] < 0 and item["category"] != "Transfers":
            grouped.setdefault(_normalized_merchant(item["merchant"]), []).append(item)
    bills = []
    for items in grouped.values():
        items.sort(key=lambda item: item["date"])
        if len(items) < 2:
            continue
        gaps = [
            (date.fromisoformat(second["date"]) - date.fromisoformat(first["date"])).days
            for first, second in zip(items, items[1:])
        ]
        monthly = [gap for gap in gaps if 25 <= gap <= 35]
        if monthly:
            cadence = round(statistics.median(monthly))
            next_date = date.fromisoformat(items[-1]["date"]) + timedelta(days=cadence)
            while next_date < date.today():
                next_date += timedelta(days=cadence)
            bills.append({
                "merchant": items[-1]["merchant"],
                "amount": round(abs(statistics.median(item["amount"] for item in items)), 2),
                "cadence": "Monthly",
                "next_date": next_date.isoformat(),
                "confidence": round(min(0.95, 0.55 + 0.1 * (len(monthly) - 1)), 2),
            })
    return sorted(bills, key=lambda item: item["next_date"])


def _forecast(connection: Any) -> dict[str, Any]:
    today = date.today()
    tx = _transactions(connection, (date.today() - timedelta(days=365)).isoformat())
    balance = connection.execute(
        "SELECT COALESCE(SUM(balance), 0) AS total FROM accounts WHERE kind = 'cash'"
    ).fetchone()["total"]
    if not tx:
        return {
            "available": False, "model_version": MODEL_VERSION, "data_as_of": None,
            "limited_history": True, "message": "Import transaction history to create a cash-flow range.", "paths": [],
        }
    oldest = min(date.fromisoformat(item["date"]) for item in tx)
    latest = max(date.fromisoformat(item["date"]) for item in tx)
    limited = (today - oldest).days < 60
    stale = (today - latest).days > 45
    recurring = _recurring(connection)
    recurring_merchants = {_normalized_merchant(item["merchant"]) for item in recurring}
    daily: dict[str, float] = {}
    for item in tx:
        if item["category"] == "Transfers" or _normalized_merchant(item["merchant"]) in recurring_merchants:
            continue
        daily[item["date"]] = daily.get(item["date"], 0) + float(item["amount"])
    start = max(today - timedelta(days=364), oldest)
    values = [
        daily.get((start + timedelta(days=offset)).isoformat(), 0.0)
        for offset in range((today - start).days + 1)
    ]
    if limited and len(values) < 3:
        return {
            "available": False, "model_version": MODEL_VERSION,
            "data_as_of": max(item["date"] for item in tx), "limited_history": True,
            "message": "Limited history. Add at least 3 distinct transaction dates for a useful range.",
            "paths": [],
        }
    seed = hashlib.sha256(
        json.dumps([(item["date"], item["amount"], item["merchant"]) for item in tx], sort_keys=True).encode()
    ).hexdigest()
    import random
    rng = random.Random(int(seed[:16], 16))
    per_day: list[list[float]] = [[] for _ in range(90)]
    simulations = 600
    below_zero_count = 0
    below_buffer_count = 0
    weights = [0.5 + index / max(1, len(values) - 1) for index in range(len(values))]
    cold_start_noise = max(25.0, statistics.pstdev(values) * 1.8) if limited and len(values) > 1 else 0
    recurring_flows = [0.0] * 90
    for bill in recurring:
        bill_date = date.fromisoformat(bill["next_date"])
        while bill_date <= today + timedelta(days=90):
            day_index = (bill_date - today).days - 1
            if 0 <= day_index < 90:
                recurring_flows[day_index] -= bill["amount"]
            bill_date += timedelta(days=30)
    for _ in range(simulations):
        running = float(balance)
        lowest = running
        sampled_flows = rng.choices(values, weights=weights, k=90)
        for day_index, flow in enumerate(sampled_flows):
            if cold_start_noise:
                flow += rng.gauss(0, cold_start_noise)
            running += flow + recurring_flows[day_index]
            lowest = min(lowest, running)
            per_day[day_index].append(running)
        below_zero_count += int(lowest < 0)
        below_buffer_count += int(lowest < 500)
    paths = []
    for day_index, outcomes in enumerate(per_day, start=1):
        outcomes.sort()

        def percentile(value: float) -> float:
            return round(outcomes[int((simulations - 1) * value)], 2)

        paths.append({
            "day": day_index,
            "p05": percentile(0.05),
            "p10": percentile(0.10),
            "p25": percentile(0.25),
            "p50": percentile(0.50),
            "p75": percentile(0.75),
            "p90": percentile(0.90),
            "p95": percentile(0.95),
        })
    digest = hashlib.sha256(json.dumps({
        "history": seed, "balance": balance, "recurring": recurring, "model_version": MODEL_VERSION,
    }, sort_keys=True).encode()).hexdigest()
    result = {
        "available": True, "model_version": MODEL_VERSION,
        "data_as_of": max(item["date"] for item in tx), "limited_history": limited, "stale_data": stale,
        "message": "Data is more than 45 days old." if stale else (
            "Limited history, so this range is wide." if limited else "Range is based on your imported transaction history."
        ),
        "starting_balance": round(balance, 2), "probability_below_zero": round(below_zero_count / simulations, 2),
        "probability_below_500": round(below_buffer_count / simulations, 2),
        "low_balance_threshold": 500,
        "method": "Recency-weighted bootstrap of variable daily net flows, plus detected monthly bills.",
        "paths": paths,
    }
    existing = connection.execute(
        "SELECT id FROM forecast_runs WHERE inputs_hash = ? LIMIT 1", (digest,)
    ).fetchone()
    if existing is None:
        connection.execute(
            "INSERT INTO forecast_runs (id, model_version, inputs_hash, outputs_json, data_as_of, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (str(uuid.uuid4()), MODEL_VERSION, digest, json.dumps(result), result["data_as_of"], now_iso()),
        )
    return result


def _suggestions(connection: Any, transactions: list[dict[str, Any]], goals: list[dict[str, Any]]) -> list[dict[str, Any]]:
    today = date.today()
    month_start = today.replace(day=1)
    month_starts = []
    for offset in range(6, 0, -1):
        year = month_start.year
        month = month_start.month - offset
        while month <= 0:
            year -= 1
            month += 12
        month_starts.append(date(year, month, 1))
    if not transactions:
        return []
    month_totals: dict[tuple[str, str], float] = {}
    for item in transactions:
        if item["amount"] >= 0 or item["category"] == "Transfers":
            continue
        month_key = item["date"][:7]
        key = (item["category"], month_key)
        month_totals[key] = month_totals.get(key, 0) + abs(item["amount"])
    month_names = [month.strftime("%Y-%m") for month in month_starts]
    if min(item["date"][:7] for item in transactions) > month_names[0]:
        return []
    current_spending: dict[str, float] = {}
    for item in transactions:
        if item["amount"] < 0 and item["category"] != "Transfers" and item["date"] >= month_start.isoformat():
            current_spending[item["category"]] = current_spending.get(item["category"], 0) + abs(item["amount"])
    suggestions = []
    categories = {category for category, _ in month_totals}
    for category in categories:
        baseline_values = [month_totals.get((category, month), 0.0) for month in month_names]
        baseline = statistics.median(baseline_values)
        actual = current_spending.get(category, 0)
        delta = actual - baseline
        if baseline > 0 and actual >= baseline * 1.2 and delta >= 15:
            goal_impact = None
            goal_name = None
            for goal in goals:
                remaining = max(0, goal["target_amount"] - goal["current_amount"])
                base_rate = goal["monthly_contribution"]
                if base_rate > 0:
                    old_months = remaining / base_rate
                    new_months = remaining / (base_rate + delta)
                    weeks_saved = max(0, round((old_months - new_months) * 4.345))
                    if goal_impact is None or weeks_saved > goal_impact:
                        goal_impact = weeks_saved
                        goal_name = goal["name"]
            suggestions.append({
                "category": category,
                "month": today.strftime("%Y-%m"),
                "current": round(actual, 2),
                "baseline": round(baseline, 2),
                "difference": round(delta, 2),
                "window": "Prior six complete calendar months",
                "goal_weeks_saved": goal_impact,
                "goal_name": goal_name,
                "message": f"You spent ${actual:,.0f} on {category.lower()} this month, above your six-month median of ${baseline:,.0f}.",
            })
    return sorted(
        suggestions,
        key=lambda item: (item["goal_weeks_saved"] is not None, item["goal_weeks_saved"] or 0, item["difference"]),
        reverse=True,
    )[:3]


def _alerts(connection: Any, forecast: dict[str, Any], recurring: list[dict[str, Any]]) -> list[dict[str, Any]]:
    today = date.today()
    month_start = today.replace(day=1).isoformat()
    tx = _transactions(connection, (today - timedelta(days=400)).isoformat())
    budgets = {
        row["category"]: row["monthly_limit"]
        for row in connection.execute("SELECT category, monthly_limit FROM budgets")
    }
    month_tx = [
        item for item in tx
        if item["date"] >= month_start and item["amount"] < 0 and item["category"] != "Transfers"
    ]
    spent: dict[str, float] = {}
    for item in month_tx:
        spent[item["category"]] = spent.get(item["category"], 0) + abs(item["amount"])
    alerts = []
    for category, limit in budgets.items():
        if limit > 0 and spent.get(category, 0) >= limit * 0.8:
            alerts.append({
                "kind": "budget", "title": f"{category} budget is at {round(spent[category] / limit * 100)}%",
                "detail": f"${spent[category]:,.0f} of ${limit:,.0f} this month.", "level": "notice",
            })
    for bill in recurring:
        days = (date.fromisoformat(bill["next_date"]) - today).days
        if 0 <= days <= 7:
            alerts.append({
                "kind": "bill", "title": f"{bill['merchant']} is coming up",
                "detail": f"About ${bill['amount']:,.2f} expected in {days} days.", "level": "notice",
            })
    if forecast["available"] and not forecast.get("stale_data") and forecast["paths"]:
        minimum = min(point["p10"] for point in forecast["paths"])
        if minimum < 500:
            alerts.append({
                "kind": "balance", "title": "Your projected cash buffer may get low",
                "detail": f"The lower forecast range reaches ${minimum:,.0f} within 90 days.", "level": "notice",
            })
    prior_by_category: dict[str, list[float]] = {}
    for item in tx:
        if item["date"] < month_start and item["amount"] < 0 and item["category"] != "Transfers":
            prior_by_category.setdefault(item["category"], []).append(abs(item["amount"]))
    for item in month_tx:
        prior = prior_by_category.get(item["category"], [])
        if len(prior) >= 5 and abs(item["amount"]) > statistics.median(prior) * 3:
            alerts.append({
                "kind": "unusual", "title": "A transaction is larger than usual",
                "detail": f"${abs(item['amount']):,.2f} at {item['merchant']} in {item['category']}.",
                "level": "notice",
            })
    return alerts[:8]


def _summary(connection: Any) -> dict[str, Any]:
    tx = _transactions(connection)
    month_start = date.today().replace(day=1).isoformat()
    current = [item for item in tx if item["date"] >= month_start]
    income = sum(item["amount"] for item in current if item["amount"] > 0 and item["category"] != "Transfers")
    expenses = sum(-item["amount"] for item in current if item["amount"] < 0 and item["category"] != "Transfers")
    categories: dict[str, float] = {}
    for item in current:
        if item["amount"] < 0 and item["category"] != "Transfers":
            categories[item["category"]] = categories.get(item["category"], 0) + abs(item["amount"])
    accounts = _accounts(connection)
    assets = sum(row["balance"] for row in accounts if row["kind"] != "debt")
    debts = sum(row["balance"] for row in accounts if row["kind"] == "debt")
    asset_total = sum(max(0, row["balance"]) for row in accounts if row["kind"] != "debt")
    account_mix = []
    for kind, label in (("cash", "Cash accounts"), ("investment", "Investment accounts")):
        amount = sum(max(0, row["balance"]) for row in accounts if row["kind"] == kind)
        if amount > 0:
            account_mix.append({
                "kind": label,
                "amount": round(amount, 2),
                "share": amount / asset_total if asset_total else None,
            })
    goals = [_row_dict(row) for row in connection.execute("SELECT * FROM goals ORDER BY created_at DESC")]
    for goal in goals:
        goal["progress"] = min(1, goal["current_amount"] / goal["target_amount"])
        remaining = max(0, goal["target_amount"] - goal["current_amount"])
        goal["months_remaining"] = math.ceil(remaining / goal["monthly_contribution"]) if goal["monthly_contribution"] > 0 else None
    suggestions = _suggestions(connection, tx, goals)
    recurring = _recurring(connection)
    forecast = _forecast(connection)
    return {
        "as_of": now_iso(), "data_as_of": max((item["date"] for item in tx), default=None),
        "income_this_month": round(income, 2), "spending_this_month": round(expenses, 2),
        "net_cash_flow": round(income - expenses, 2), "net_worth": round(assets - debts, 2),
        "accounts": accounts, "account_mix": account_mix,
        "category_spending": [
            {"category": category, "amount": round(amount, 2)}
            for category, amount in sorted(categories.items(), key=lambda pair: pair[1], reverse=True)
        ],
        "recent_transactions": tx[:8], "recurring": recurring, "forecast": forecast,
        "goals": goals, "alerts": _alerts(connection, forecast, recurring), "suggestions": suggestions,
        "transaction_count": len(tx),
        "storage_path": str(APP_DIR / "ledgerline.sqlite3"),
    }


def _store_transaction(
    connection: Any, account_name: str, account_type: str, posted: str, amount: float,
    merchant: str, category: str | None = None,
) -> bool:
    name = account_name.strip() or "Imported account"
    kind = account_type.casefold().strip()
    kind = kind if kind in {"cash", "investment", "debt"} else "cash"
    account = connection.execute(
        "SELECT id, kind, balance, as_of, balance_source FROM accounts WHERE name = ?", (name,)
    ).fetchone()
    if account is None:
        account_id = str(uuid.uuid4())
        connection.execute(
            "INSERT INTO accounts (id, name, kind, as_of) VALUES (?, ?, ?, ?)",
            (account_id, name, kind, posted),
        )
        account_kind = kind
    else:
        account_id = account["id"]
        account_kind = account["kind"]
    if account_kind == "debt":
        connection.execute(
            "INSERT OR IGNORE INTO debts (account_id, apr, minimum_payment) VALUES (?, 0, 0)",
            (account_id,),
        )
    chosen, source, confidence = _categorize(connection, merchant, amount)
    if category:
        if category not in CATEGORIES:
            raise ValueError(f"Unsupported category: {category}")
        chosen, source, confidence = category, "user", 1.0
    fingerprint = _fingerprint(name, posted, amount, merchant)
    cursor = connection.execute(
        """INSERT OR IGNORE INTO transactions
        (id, account_id, date, amount, merchant, category, category_source, confidence, fingerprint, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (str(uuid.uuid4()), account_id, posted, amount, merchant[:240], chosen, source, confidence, fingerprint, now_iso()),
    )
    if cursor.rowcount:
        current_account = connection.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
        import_date = date.fromisoformat(posted)
        balance_delta = -amount if current_account["kind"] == "debt" else amount
        if current_account["balance_source"] == "Imported transactions":
            connection.execute(
                "UPDATE accounts SET balance = balance + ?, as_of = MAX(as_of, ?), balance_source = 'Imported transactions' WHERE id = ?",
                (balance_delta, posted, account_id),
            )
        elif import_date > date.fromisoformat(current_account["as_of"]):
            connection.execute(
                "UPDATE accounts SET balance = balance + ?, as_of = ?, balance_source = 'Manually entered plus newer imports' WHERE id = ?",
                (balance_delta, posted, account_id),
            )
        return True
    return False


def _parse_market_history(ticker: str) -> tuple[list[dict[str, Any]], str]:
    return download_history(ticker)


def _aligned_prices(
    left: list[dict[str, Any]], right: list[dict[str, Any]],
) -> tuple[list[float], list[float]]:
    left_by_date = {point["date"]: point["close"] for point in left}
    right_by_date = {point["date"]: point["close"] for point in right}
    dates = sorted(left_by_date.keys() & right_by_date.keys())
    return [left_by_date[day] for day in dates], [right_by_date[day] for day in dates]


def _portfolio_review(
    holdings: list[dict[str, Any]],
    histories: dict[str, list[dict[str, Any]]],
    failures: dict[str, str],
) -> dict[str, Any]:
    reviewed = []
    total_market_value = 0.0
    known_basis_market_value = 0.0
    known_gain_loss = 0.0
    known_fee_market_value = 0.0
    annual_fee_estimate = 0.0
    asset_values: dict[str, float] = {}
    data_dates = []
    histories_by_ticker: dict[str, list[dict[str, Any]]] = {}
    quantities_by_ticker: dict[str, float] = {}
    values_by_ticker: dict[str, float] = {}

    for holding in holdings:
        ticker = holding["ticker"]
        account_type = holding.get("account_type", "personal")
        account_type_label = HOLDING_ACCOUNT_TYPES[account_type]
        history = histories.get(ticker)
        if not history:
            reviewed.append({
                "ticker": ticker, "account_type": account_type, "account_type_label": account_type_label,
                "quantity": holding["quantity"],
                "cost_basis": holding["cost_basis"], "expense_ratio": holding["expense_ratio"],
                "asset_class": ASSET_CLASS_BY_TICKER.get(ticker, "Unclassified"),
                "price": None, "price_as_of": None, "market_value": None, "weight": None,
                "unrealized_gain_loss": None, "unrealized_return": None,
                "annual_fee_estimate": None, "historical": None,
                "price_status": failures.get(ticker, "Price data unavailable."),
            })
            continue

        latest = history[-1]
        market_value = holding["quantity"] * latest["close"]
        if not math.isfinite(market_value):
            reviewed.append({
                "ticker": ticker, "account_type": account_type, "account_type_label": account_type_label,
                "quantity": holding["quantity"],
                "cost_basis": holding["cost_basis"], "expense_ratio": holding["expense_ratio"],
                "asset_class": ASSET_CLASS_BY_TICKER.get(ticker, "Unclassified"),
                "price": latest["close"], "price_as_of": latest["date"],
                "market_value": None, "weight": None,
                "unrealized_gain_loss": None, "unrealized_return": None,
                "annual_fee_estimate": None, "historical": None,
                "price_status": "Calculated market value is outside the supported range.",
            })
            continue

        basis = holding["cost_basis"]
        gain_loss = market_value - basis if basis > 0 and holding["quantity"] > 0 else None
        expense_ratio = holding["expense_ratio"]
        annual_fee = market_value * expense_ratio if expense_ratio is not None else None
        prices = [point["close"] for point in history]
        metrics = historical_metrics(prices) if len(prices) >= 2 else None
        is_stale = (date.today() - date.fromisoformat(latest["date"])).days > 14
        reviewed.append({
            "ticker": ticker, "account_type": account_type, "account_type_label": account_type_label,
            "quantity": holding["quantity"],
            "cost_basis": basis, "expense_ratio": expense_ratio,
            "asset_class": ASSET_CLASS_BY_TICKER.get(ticker, "Unclassified"),
            "price": latest["close"], "price_as_of": latest["date"],
            "market_value": round(market_value, 2), "weight": None,
            "unrealized_gain_loss": round(gain_loss, 2) if gain_loss is not None else None,
            "unrealized_return": gain_loss / basis if gain_loss is not None and basis > 0 else None,
            "annual_fee_estimate": round(annual_fee, 2) if annual_fee is not None else None,
            "historical": metrics, "price_status": "stale" if is_stale else "available",
        })
        total_market_value += market_value
        data_dates.append(latest["date"])
        histories_by_ticker[ticker] = history
        quantities_by_ticker[ticker] = quantities_by_ticker.get(ticker, 0.0) + holding["quantity"]
        values_by_ticker[ticker] = values_by_ticker.get(ticker, 0.0) + market_value
        asset_class = ASSET_CLASS_BY_TICKER.get(ticker, "Unclassified")
        asset_values[asset_class] = asset_values.get(asset_class, 0.0) + market_value
        if basis > 0 and holding["quantity"] > 0:
            known_basis_market_value += market_value
            known_gain_loss += gain_loss
        if annual_fee is not None:
            known_fee_market_value += market_value
            annual_fee_estimate += annual_fee

    for holding in reviewed:
        if holding["market_value"] is not None and total_market_value > 0:
            holding["weight"] = holding["market_value"] / total_market_value
    priced = sorted(values_by_ticker.values(), reverse=True)
    correlations = []
    tickers = sorted(histories_by_ticker)
    for index, left_ticker in enumerate(tickers):
        left_history = histories_by_ticker[left_ticker]
        left_prices = {point["date"]: point["close"] for point in left_history}
        for right_ticker in tickers[index + 1:]:
            right_history = histories_by_ticker[right_ticker]
            right_prices = {point["date"]: point["close"] for point in right_history}
            common_dates = sorted(left_prices.keys() & right_prices.keys())
            value = (
                correlation(
                    [left_prices[day] for day in common_dates],
                    [right_prices[day] for day in common_dates],
                )
                if len(common_dates) >= 3 else None
            )
            correlations.append({
                "left": left_ticker, "right": right_ticker,
                "correlation": value, "observations": max(0, len(common_dates) - 1),
            })

    portfolio_history = None
    if histories_by_ticker:
        close_by_ticker = {
            ticker: {point["date"]: point["close"] for point in history}
            for ticker, history in histories_by_ticker.items()
        }
        common_dates = set.intersection(*(set(prices) for prices in close_by_ticker.values()))
        ordered_dates = sorted(common_dates)
        if len(ordered_dates) >= 3:
            values = [
                sum(
                    quantity * close_by_ticker[ticker][day]
                    for ticker, quantity in quantities_by_ticker.items()
                )
                for day in ordered_dates
            ]
            if all(value > 0 and math.isfinite(value) for value in values):
                portfolio_history = {
                    "metrics": historical_metrics(values),
                    "start_date": ordered_dates[0],
                    "end_date": ordered_dates[-1],
                    "observations": len(ordered_dates),
                    "holdings_used": len(histories_by_ticker),
                }

    holding_count = len(holdings)
    priced_count = sum(1 for item in reviewed if item["market_value"] is not None)
    return {
        "source": "Delayed daily prices from Stooq, with Yahoo fallback",
        "reviewed_at": now_iso(),
        "data_as_of": max(data_dates, default=None),
        "oldest_price_as_of": min(data_dates, default=None),
        "holding_count": holding_count,
        "priced_count": priced_count,
        "price_coverage": priced_count / holding_count if holding_count else None,
        "market_value": round(total_market_value, 2),
        "largest_position_weight": priced[0] / total_market_value if priced and total_market_value > 0 else None,
        "top_five_concentration": sum(priced[:5]) / total_market_value if priced and total_market_value > 0 else None,
        "known_unrealized_gain_loss": round(known_gain_loss, 2),
        "cost_basis_coverage": known_basis_market_value / total_market_value if total_market_value > 0 else None,
        "known_annual_fee_estimate": round(annual_fee_estimate, 2),
        "fee_coverage": known_fee_market_value / total_market_value if total_market_value > 0 else None,
        "weighted_expense_ratio": (
            annual_fee_estimate / known_fee_market_value if known_fee_market_value > 0 else None
        ),
        "portfolio_history": portfolio_history,
        "correlations": correlations,
        "asset_mix": [
            {
                "asset_class": asset_class,
                "market_value": round(value, 2),
                "weight": value / total_market_value if total_market_value > 0 else None,
            }
            for asset_class, value in sorted(asset_values.items(), key=lambda item: item[1], reverse=True)
        ],
        "holdings": sorted(
            reviewed,
            key=lambda item: item["market_value"] if item["market_value"] is not None else -1,
            reverse=True,
        ),
        "limitations": [
            "Prices are delayed; holdings may have different price dates. Unpriced positions are excluded from value and concentration totals.",
            "Gain/loss is shown only for holdings with an entered cost basis. It is not a tax calculation and excludes unrecorded cash flows and adjustments.",
            "Annual fee estimates use only entered expense ratios; fee coverage shows how much of the priced portfolio has fee data.",
            "Asset-type groups are approximate labels based on ticker symbols, not fund look-through. ETF overlap, sectors, and underlying security exposure are not measured.",
            "Historical metrics describe each holding, not your actual account-level performance. Past performance does not predict future results.",
            "This educational review is not investment advice or a recommendation.",
        ],
    }


def _portfolio_dashboard(connection: Any) -> dict[str, Any]:
    holdings = [_row_dict(row) for row in connection.execute("SELECT * FROM holdings ORDER BY ticker, account_type")]
    targets = {
        row["ticker"]: row["target_percent"]
        for row in connection.execute("SELECT ticker, target_percent FROM portfolio_targets ORDER BY ticker")
    }
    row = connection.execute("SELECT report_json FROM portfolio_snapshot WHERE id = 1").fetchone()
    report = json.loads(row["report_json"]) if row else None
    insights: list[dict[str, str]] = []
    allocations: list[dict[str, Any]] = []
    held_tickers = {item["ticker"] for item in holdings}
    targets_complete = bool(holdings) and set(targets) == held_tickers
    targets_complete = targets_complete and abs(sum(targets.values()) - 100) < 0.005
    if report:
        stale = sorted({
            item["ticker"] for item in report["holdings"]
            if item["price_as_of"] and (date.today() - date.fromisoformat(item["price_as_of"])).days > 14
        })
        missing = sorted({item["ticker"] for item in report["holdings"] if item["market_value"] is None})
        if missing:
            insights.append({
                "priority": "High", "title": "Prices unavailable",
                "detail": f"Refresh or check prices for {', '.join(missing)}. Portfolio value and weights exclude these holdings.",
                "risk": "Allocation comparisons are unavailable until all holdings are priced.",
            })
        if stale:
            insights.append({
                "priority": "High", "title": "Prices are stale",
                "detail": f"Prices for {', '.join(stale)} are more than 14 days old.",
                "risk": "Refresh prices before using allocation comparisons.",
            })
        usable = not missing and not stale and report["market_value"] > 0
        if targets_complete and usable:
            current_by_ticker: dict[str, dict[str, float]] = {}
            for item in report["holdings"]:
                current = current_by_ticker.setdefault(item["ticker"], {"weight": 0.0, "market_value": 0.0})
                current["weight"] += item["weight"] or 0.0
                current["market_value"] += item["market_value"] or 0.0
            for ticker, current in current_by_ticker.items():
                target = targets[ticker] / 100
                drift = current["weight"] - target
                allocations.append({
                    "ticker": ticker, "current": current["weight"], "target": target,
                    "drift": drift, "target_value": round(report["market_value"] * target, 2),
                    "difference": round(report["market_value"] * target - current["market_value"], 2),
                })
            for item in sorted(allocations, key=lambda value: abs(value["drift"]), reverse=True):
                if abs(item["drift"]) + 1e-12 >= 0.01:
                    direction = "above" if item["drift"] > 0 else "below"
                    consideration = (
                        "Consider directing new contributions toward underweight holdings."
                        if item["drift"] > 0
                        else "Consider whether a new contribution fits your plan."
                    )
                    insights.append({
                        "priority": "Review", "title": f"Review {item['ticker']} allocation",
                        "detail": (
                            f"{item['ticker']} is {abs(item['drift']) * 100:.1f} percentage points {direction} "
                            f"your {item['target'] * 100:.1f}% target. {consideration}"
                        ),
                        "risk": "Targets are yours, not recommendations. Selling may involve taxes and fees.",
                    })
    if holdings and not targets_complete:
        insights.append({
            "priority": "Setup", "title": "Set allocation targets",
            "detail": "Enter a target for each holding; targets must add up to 100%.",
            "risk": "Targets reflect your choices and do not assess suitability.",
        })
    return {
        "holdings": holdings, "targets": targets, "targets_complete": targets_complete,
        "report": report, "allocations": allocations, "insights": insights,
    }


def clear_local_data(connection: Any) -> dict[str, Any]:
    connection.execute("PRAGMA secure_delete = ON")
    for table in (
        "transactions", "debts", "accounts", "category_rules", "budgets", "goals",
        "debt_comparisons", "portfolio_targets", "portfolio_snapshot", "holdings", "scenarios", "forecast_runs", "research_reports", "audit_events", "consent",
        "investment_profile", "watchlist", "security_profiles", "fund_exposures", "analysis_runs", "price_cache", "price_meta",
    ):
        connection.execute(f"DELETE FROM {table}")
    invest_api.reset_caches()
    connection.commit()
    connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    return {
        "deleted": True,
        "receipt": {
            "completed_at": now_iso(),
            "scope": "All Ledgerline accounts, transactions, budgets, goals, holdings, scenarios, forecasts, consent records, rules, and audit events on this device.",
        },
    }


class LedgerlineHandler(BaseHTTPRequestHandler):
    server_version = "LedgerlineLocal/1.0"

    def log_message(self, format: str, *args: Any) -> None:
        # Avoid writing request content or financial data to the terminal.
        return

    def _allow_local_request(self) -> bool:
        port = self.server.server_port
        allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        allowed_origins = {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}
        if self.headers.get("Host") not in allowed_hosts:
            self._json({"detail": "Ledgerline accepts requests only through its local address."}, 421)
            return False
        origin = self.headers.get("Origin")
        if origin and origin not in allowed_origins:
            self._json({"detail": "Cross-origin requests are not allowed."}, 403)
            return False
        fetch_site = self.headers.get("Sec-Fetch-Site")
        if fetch_site and fetch_site not in {"same-origin", "none"}:
            self._json({"detail": "Cross-origin requests are not allowed."}, 403)
            return False
        path = urlsplit(self.path).path
        exempt = {
            "/api/health", "/api/meta", "/api/freshness", "/api/consent",
            "/api/data", "/api/data/export",
        }
        if path.startswith("/api/") and path not in exempt:
            try:
                with connect() as connection:
                    consent = connection.execute(
                        "SELECT version FROM consent WHERE scope = 'local_data_and_market_lookup' AND revoked_at IS NULL"
                    ).fetchone()
            except sqlite3.Error:
                self._json({"detail": "Local storage is unavailable."}, 500)
                return False
            if consent is None or consent["version"] != CONSENT_VERSION:
                self._json({"detail": "Review and accept the updated local data consent notice to use this feature."}, 403)
                return False
        return True

    def _json(self, value: Any, status: int = 200, headers: dict[str, str] | None = None) -> None:
        payload = json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        self.send_header("Content-Security-Policy", "default-src 'self'; connect-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self'; img-src 'self' data:")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(payload)

    def _body(self) -> bytes:
        length = int(self.headers.get("Content-Length", "0"))
        if length < 0 or length > MAX_UPLOAD + 1_000_000:
            raise RequestError(413, "Request body is too large.")
        return self.rfile.read(length)

    def _json_body(self) -> dict[str, Any]:
        try:
            body = json.loads(self._body() or b"{}")
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise RequestError(400, "Request body must be valid JSON.") from exc
        if not isinstance(body, dict):
            raise RequestError(400, "Request body must be a JSON object.")
        return body

    def _route(self) -> tuple[str, dict[str, list[str]]]:
        parsed = urlsplit(self.path)
        return parsed.path.rstrip("/") or "/", parse_qs(parsed.query)

    def _send_static(self, filename: str) -> None:
        allowed = {
            "index.html": "text/html; charset=utf-8",
            "app.js": "text/javascript; charset=utf-8",
            "invest.js": "text/javascript; charset=utf-8",
            "charts.js": "text/javascript; charset=utf-8",
            "styles.css": "text/css; charset=utf-8",
            "charts.css": "text/css; charset=utf-8",
            "template.csv": "text/csv; charset=utf-8",
            "fundamentals_template.csv": "text/csv; charset=utf-8",
            "exposures_template.csv": "text/csv; charset=utf-8",
        }
        if filename not in allowed:
            raise RequestError(404, "Not found.")
        content = (WEB / filename).read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", allowed[filename])
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        self.send_header("Content-Security-Policy", "default-src 'self'; connect-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self'; img-src 'self' data:")
        self.end_headers()
        self.wfile.write(content)

    def _request_error(self, error: Exception) -> None:
        if isinstance(error, RequestError):
            self._json({"detail": str(error)}, error.status)
        else:
            self._json({"detail": "The local request could not be completed."}, 500)

    def do_GET(self) -> None:
        if not self._allow_local_request():
            return
        path, query = self._route()
        try:
            if path == "/":
                self._send_static("index.html")
                return
            if path in {"/app.js", "/styles.css", "/template.csv", "/charts.js", "/charts.css", "/invest.js",
                        "/fundamentals_template.csv", "/exposures_template.csv"}:
                self._send_static(path[1:])
                return
            if path.startswith("/api/invest/"):
                self._json(invest_api.dispatch("GET", path, query, {}))
                return
            if path == "/api/health":
                self._json({"status": "ok", "storage": "local"})
            elif path == "/api/meta":
                self._json({"categories": CATEGORIES, "currency": "USD", "privacy": "local-only"})
            elif path == "/api/freshness":
                with connect() as connection:
                    latest = connection.execute("SELECT MAX(date) AS latest, COUNT(*) AS count FROM transactions").fetchone()
                    self._json({
                        "data_as_of": latest["latest"],
                        "transaction_count": latest["count"],
                        "source": "Manual local import",
                        "checked_at": now_iso(),
                    })
            elif path == "/api/consent":
                with connect() as connection:
                    row = connection.execute("SELECT * FROM consent WHERE scope = 'local_data_and_market_lookup'").fetchone()
                    self._json(_row_dict(row) if row else None)
            elif path == "/api/summary":
                with connect() as connection:
                    result = _summary(connection)
                self._json(result)
            elif path == "/api/transactions":
                limit = min(max(int(query.get("limit", ["250"])[0]), 1), 1000)
                offset = max(int(query.get("offset", ["0"])[0]), 0)
                with connect() as connection:
                    total = connection.execute("SELECT COUNT(*) AS count FROM transactions").fetchone()["count"]
                    rows = connection.execute(
                        """SELECT t.*, a.name AS account_name FROM transactions t
                        LEFT JOIN accounts a ON t.account_id = a.id
                        ORDER BY t.date DESC, t.created_at DESC LIMIT ? OFFSET ?""",
                        (limit, offset),
                    ).fetchall()
                    self._json({"items": [_row_dict(row) for row in rows], "total": total})
            elif path == "/api/accounts":
                with connect() as connection:
                    result = _accounts(connection)
                self._json(result)
            elif path == "/api/debts":
                with connect() as connection:
                    self._json([
                        account for account in _accounts(connection)
                        if account["kind"] == "debt"
                    ])
            elif path == "/api/debt/comparisons":
                with connect() as connection:
                    rows = connection.execute(
                        "SELECT id, extra_monthly, outputs_json, model_version, inputs_hash, created_at FROM debt_comparisons ORDER BY created_at DESC LIMIT 50"
                    ).fetchall()
                    self._json([
                        {**_row_dict(row), "result": json.loads(row["outputs_json"])}
                        for row in rows
                    ])
            elif path == "/api/budgets":
                with connect() as connection:
                    configured = {row["category"]: row["monthly_limit"] for row in connection.execute("SELECT * FROM budgets")}
                    month = date.today().replace(day=1).isoformat()
                    totals = {
                        row["category"]: row["spent"] or 0
                        for row in connection.execute(
                            "SELECT category, SUM(-amount) AS spent FROM transactions WHERE amount < 0 AND category != 'Transfers' AND date >= ? GROUP BY category",
                            (month,),
                        )
                    }
                    self._json([
                        {"category": category, "monthly_limit": configured.get(category), "spent": round(totals.get(category, 0), 2)}
                        for category in BUDGET_CATEGORIES
                    ])
            elif path == "/api/goals":
                with connect() as connection:
                    result = _summary(connection)["goals"]
                self._json(result)
            elif path == "/api/scenarios":
                with connect() as connection:
                    rows = connection.execute("SELECT * FROM scenarios ORDER BY created_at DESC").fetchall()
                    self._json([
                        {**_row_dict(row), "deltas": json.loads(row["deltas_json"]), "result": json.loads(row["result_json"])}
                        for row in rows
                    ])
            elif path == "/api/holdings":
                with connect() as connection:
                    self._json([
                        {**_row_dict(row), "account_type_label": HOLDING_ACCOUNT_TYPES[row["account_type"]]}
                        for row in connection.execute("SELECT * FROM holdings ORDER BY ticker, account_type")
                    ])
            elif path == "/api/portfolio":
                with connect() as connection:
                    self._json(_portfolio_dashboard(connection))
            elif path == "/api/reports":
                with connect() as connection:
                    reports = connection.execute(
                        "SELECT id, ticker, model_version, data_as_of, inputs_hash, created_at FROM research_reports ORDER BY created_at DESC LIMIT 50"
                    ).fetchall()
                    self._json([_row_dict(row) for row in reports])
            elif path.startswith("/api/reports/"):
                report_id = unquote(path.rsplit("/", 1)[-1])
                with connect() as connection:
                    report = connection.execute(
                        "SELECT id, ticker, model_version, data_as_of, inputs_hash, created_at, outputs_json FROM research_reports WHERE id = ?",
                        (report_id,),
                    ).fetchone()
                    if report is None:
                        raise RequestError(404, "Research report not found.")
                    self._json({**_row_dict(report), "report": json.loads(report["outputs_json"])})
            elif path.startswith("/api/research/"):
                ticker = unquote(path.rsplit("/", 1)[-1]).upper()
                horizon = min(max(int(query.get("horizon_years", ["10"])[0]), 1), 40)
                amount = float(query.get("proposed_amount", ["0"])[0])
                self._research(ticker, horizon, amount)
            elif path == "/api/data/export":
                self._export()
            else:
                raise RequestError(404, "Not found.")
        except (RequestError, ValueError, OSError, sqlite3.Error) as exc:
            self._request_error(exc)

    def do_POST(self) -> None:
        if not self._allow_local_request():
            return
        path, _ = self._route()
        try:
            if path == "/api/import":
                self._import_file()
            elif path.startswith("/api/invest/"):
                self._json(invest_api.dispatch("POST", path, {}, self._json_body()))
            elif path == "/api/portfolio/review":
                with connect() as connection:
                    holdings = [_row_dict(row) for row in connection.execute("SELECT * FROM holdings ORDER BY ticker, account_type")]
                if not holdings:
                    raise RequestError(409, "Add at least one holding before reviewing your portfolio.")
                self._review_portfolio(holdings)
            elif re.fullmatch(r"/api/scenarios/[^/]+/replay", path):
                scenario_id = unquote(path.split("/")[-2])
                with connect() as connection:
                    saved = connection.execute("SELECT * FROM scenarios WHERE id = ?", (scenario_id,)).fetchone()
                    if saved is None:
                        raise RequestError(404, "Saved scenario not found.")
                    deltas = json.loads(saved["deltas_json"])
                    replay = {"name": saved["name"], **deltas}
                self._create_scenario(replay)
            elif path == "/api/consent":
                body = self._json_body()
                if body.get("accepted") is not True:
                    raise RequestError(400, "Consent must be explicitly accepted.")
                version = str(body.get("version", ""))
                if version != CONSENT_VERSION:
                    raise RequestError(400, "Unsupported consent version.")
                with connect() as connection:
                    connection.execute(
                        "INSERT INTO consent (scope, version, granted_at, revoked_at, purpose) VALUES (?, ?, ?, NULL, ?) "
                        "ON CONFLICT(scope) DO UPDATE SET version = excluded.version, granted_at = excluded.granted_at, revoked_at = NULL, purpose = excluded.purpose",
                        (
                            "local_data_and_market_lookup", version, now_iso(),
                            "Local financial storage; explicit ticker research, portfolio reviews, and market-data refreshes may send requested, held, watchlist, or built-in discovery ticker symbols to public delayed-price providers. No quantities or account data are sent.",
                        ),
                    )
                    _audit(connection, "grant_consent", "local_data_and_market_lookup")
                    result = _row_dict(connection.execute("SELECT * FROM consent WHERE scope = 'local_data_and_market_lookup'").fetchone())
                self._json(result)
            elif path == "/api/accounts":
                self._create_account(self._json_body())
            elif path == "/api/debt/compare":
                self._compare_debts(self._json_body())
            elif path == "/api/goals":
                self._create_goal(self._json_body())
            elif path == "/api/scenarios":
                self._create_scenario(self._json_body())
            else:
                raise RequestError(404, "Not found.")
        except (RequestError, ValueError, KeyError, TypeError, OSError, sqlite3.Error) as exc:
            self._request_error(exc)

    def do_PUT(self) -> None:
        if not self._allow_local_request():
            return
        path, _ = self._route()
        try:
            body = self._json_body()
            if path.startswith("/api/invest/"):
                self._json(invest_api.dispatch("PUT", path, {}, body))
            elif path == "/api/budgets":
                category = str(body.get("category", "")).strip()
                limit = self._number(body.get("monthly_limit"), "Monthly limit", maximum=10_000_000)
                if category not in BUDGET_CATEGORIES or limit < 0:
                    raise RequestError(400, "Choose a category and non-negative monthly limit.")
                with connect() as connection:
                    if limit == 0:
                        connection.execute("DELETE FROM budgets WHERE category = ?", (category,))
                    else:
                        connection.execute(
                            "INSERT INTO budgets (category, monthly_limit, updated_at) VALUES (?, ?, ?) "
                            "ON CONFLICT(category) DO UPDATE SET monthly_limit = excluded.monthly_limit, updated_at = excluded.updated_at",
                            (category, limit, now_iso()),
                        )
                    _audit(connection, "save_budget", category)
                self._json({"category": category, "monthly_limit": limit})
            elif re.fullmatch(r"/api/debts/[^/]+", path):
                account_id = unquote(path.rsplit("/", 1)[-1])
                self._save_debt_terms(account_id, body)
            elif path.startswith("/api/accounts/"):
                account_id = unquote(path.rsplit("/", 1)[-1])
                amount = self._number(body.get("balance"), "Balance", minimum=-100_000_000, maximum=100_000_000)
                with connect() as connection:
                    account = connection.execute("SELECT kind FROM accounts WHERE id = ?", (account_id,)).fetchone()
                    if account is None:
                        raise RequestError(404, "Account not found.")
                    if account["kind"] == "debt" and amount < 0:
                        raise RequestError(400, "Enter debt balances as the positive amount owed.")
                    cursor = connection.execute(
                        "UPDATE accounts SET balance = ?, balance_source = 'Manually entered', as_of = ? WHERE id = ?",
                        (amount, date.today().isoformat(), account_id),
                    )
                    if not cursor.rowcount:
                        raise RequestError(404, "Account not found.")
                    _audit(connection, "update_balance", account_id)
                    result = _row_dict(connection.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone())
                self._json(result)
            elif re.fullmatch(r"/api/goals/[^/]+", path):
                self._update_goal(unquote(path.rsplit("/", 1)[-1]), body)
            elif path == "/api/holdings":
                self._save_holding(body)
            elif path == "/api/portfolio/targets":
                self._save_portfolio_targets(body)
            else:
                raise RequestError(404, "Not found.")
        except (RequestError, ValueError, KeyError, TypeError, OSError, sqlite3.Error) as exc:
            self._request_error(exc)

    def do_PATCH(self) -> None:
        if not self._allow_local_request():
            return
        path, _ = self._route()
        match = re.fullmatch(r"/api/transactions/([^/]+)/category", path)
        if not match:
            self._json({"detail": "Not found."}, 404)
            return
        try:
            category = str(self._json_body().get("category", "")).strip()
            if category not in CATEGORIES:
                raise RequestError(400, "Choose a supported category.")
            tx_id = unquote(match.group(1))
            with connect() as connection:
                row = connection.execute("SELECT merchant FROM transactions WHERE id = ?", (tx_id,)).fetchone()
                if row is None:
                    raise RequestError(404, "Transaction not found.")
                pattern = _normalized_merchant(row["merchant"])
                connection.execute(
                    "UPDATE transactions SET category = ?, category_source = 'user', confidence = 1 WHERE id = ?",
                    (category, tx_id),
                )
                connection.execute(
                    "INSERT INTO category_rules (pattern, category, created_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(pattern) DO UPDATE SET category = excluded.category, created_at = excluded.created_at",
                    (pattern, category, now_iso()),
                )
                connection.execute(
                    "UPDATE transactions SET category = ?, category_source = 'rule', confidence = 0.96 "
                    "WHERE id != ? AND merchant = ?",
                    (category, tx_id, row["merchant"]),
                )
                _audit(connection, "recategorize", tx_id)
                self._json(_row_dict(connection.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,)).fetchone()))
        except (RequestError, ValueError, OSError, sqlite3.Error) as exc:
            self._request_error(exc)

    def do_DELETE(self) -> None:
        if not self._allow_local_request():
            return
        path, _ = self._route()
        try:
            if path.startswith("/api/invest/"):
                self._json(invest_api.dispatch("DELETE", path, {}, {}))
                return
            match = re.fullmatch(r"/api/(goals|holdings)/([^/]+)(?:/([^/]+))?", path)
            if match:
                kind, identifier, account_type = match.groups()
                identifier = unquote(identifier)
                with connect() as connection:
                    if kind == "goals":
                        cursor = connection.execute("DELETE FROM goals WHERE id = ?", (identifier,))
                        resource = identifier
                    elif account_type is not None:
                        account_type = unquote(account_type)
                        if account_type not in HOLDING_ACCOUNT_TYPES:
                            raise RequestError(400, "Choose a supported holding account type.")
                        cursor = connection.execute(
                            "DELETE FROM holdings WHERE ticker = ? AND account_type = ?",
                            (identifier.upper(), account_type),
                        )
                        resource = f"{identifier.upper()}:{account_type}"
                    else:
                        cursor = connection.execute(
                            "DELETE FROM holdings WHERE ticker = ? AND account_type = 'personal'",
                            (identifier.upper(),),
                        )
                        resource = f"{identifier.upper()}:personal"
                    if not cursor.rowcount:
                        raise RequestError(404, f"{kind[:-1].title()} not found.")
                    if kind == "holdings":
                        connection.execute(
                            "DELETE FROM portfolio_targets WHERE ticker = ? "
                            "AND NOT EXISTS (SELECT 1 FROM holdings WHERE ticker = ?)",
                            (identifier.upper(), identifier.upper()),
                        )
                        connection.execute("DELETE FROM portfolio_snapshot")
                    _audit(connection, f"delete_{kind[:-1]}", resource)
                self._json({"deleted": True})
            elif path == "/api/data":
                with connect() as connection:
                    receipt = clear_local_data(connection)
                self._json(receipt)
            elif path == "/api/consent":
                with connect() as connection:
                    cursor = connection.execute(
                        "UPDATE consent SET revoked_at = ? WHERE scope = 'local_data_and_market_lookup' AND revoked_at IS NULL",
                        (now_iso(),),
                    )
                    if not cursor.rowcount:
                        raise RequestError(404, "There is no active consent to revoke.")
                    _audit(connection, "revoke_consent", "local_data_and_market_lookup")
                    result = _row_dict(connection.execute(
                        "SELECT * FROM consent WHERE scope = 'local_data_and_market_lookup'"
                    ).fetchone())
                self._json({"revoked": True, "consent": result})
            else:
                raise RequestError(404, "Not found.")
        except (RequestError, ValueError, OSError, sqlite3.Error) as exc:
            self._request_error(exc)

    @staticmethod
    def _number(value: Any, label: str, minimum: float = 0, maximum: float = 100_000_000, precision: int | None = 2) -> float:
        try:
            number = float(value)
        except (TypeError, ValueError) as exc:
            raise RequestError(400, f"{label} must be a number.") from exc
        if not math.isfinite(number) or not minimum <= number <= maximum:
            raise RequestError(400, f"{label} is outside the supported range.")
        return round(number, precision) if precision is not None else number

    def _import_file(self) -> None:
        content_type = self.headers.get("Content-Type", "")
        if not content_type.casefold().startswith("multipart/form-data"):
            raise RequestError(400, "Upload a PDF, CSV, OFX, or QFX statement file.")
        body = self._body()
        message = BytesParser(policy=policy.default).parsebytes(
            b"MIME-Version: 1.0\r\nContent-Type: " + content_type.encode() + b"\r\n\r\n" + body
        )
        uploaded = next((part for part in message.iter_parts() if part.get_filename()), None)
        if uploaded is None:
            raise RequestError(400, "Choose a statement file.")

        def form_value(name: str, default: str) -> str:
            for part in message.iter_parts():
                if part.get_param("name", header="content-disposition") == name:
                    value = part.get_payload(decode=True) or b""
                    return value.decode(part.get_content_charset() or "utf-8", errors="replace").strip()
            return default

        pdf_account_name = form_value("pdf_account_name", "")
        pdf_account_type = form_value("pdf_account_type", "cash")
        pdf_password = form_value("pdf_password", "")
        raw = uploaded.get_payload(decode=True) or b""
        if len(raw) > MAX_UPLOAD:
            raise RequestError(413, "Import files must be 10 MB or smaller.")
        filename = Path(uploaded.get_filename()).name
        try:
            if filename.casefold().endswith(".pdf"):
                rows, statement_balance = _parse_pdf(raw, pdf_password), None
                if pdf_account_name and len(pdf_account_name) > 100:
                    raise ValueError("PDF account name must be 100 characters or fewer.")
                if pdf_account_type not in {"cash", "investment", "debt"}:
                    raise ValueError("Choose a supported account type for the PDF.")
                for row in rows:
                    row["account"] = pdf_account_name or "Imported account"
                    row["account_type"] = pdf_account_type
            elif filename.casefold().endswith((".ofx", ".qfx")):
                content = raw.decode("utf-8-sig", errors="replace")
                rows, statement_balance = _parse_ofx(content)
            elif filename.casefold().endswith(".csv"):
                content = raw.decode("utf-8-sig", errors="replace")
                rows, statement_balance = _parse_csv(content), None
            else:
                raise ValueError("Choose a PDF, CSV, OFX, or QFX transaction export.")
            if len(rows) > 50_000:
                raise ValueError("A single import is limited to 50,000 transactions.")
            imported = 0
            with connect() as connection:
                for index, row in enumerate(rows, 2):
                    try:
                        merchant = row.get("merchant") or row.get("memo") or row.get("name")
                        if not merchant:
                            raise ValueError("A merchant/description is required.")
                        posted = _date_string(row.get("date", ""))
                        if row.get("amount"):
                            amount = _parse_money(row["amount"])
                        elif row.get("debit") or row.get("credit"):
                            amount = _parse_money(row.get("credit", "0") or "0") - _parse_money(row.get("debit", "0") or "0")
                        else:
                            raise ValueError("An amount column is required.")
                        imported += _store_transaction(
                            connection, row.get("account", "Imported account"), row.get("account_type", "cash"),
                            posted, amount, merchant, row.get("category") or None,
                        )
                    except ValueError as exc:
                        raise ValueError(f"Row {index}: {exc}") from exc
                if statement_balance is not None:
                    connection.execute(
                        "UPDATE accounts SET balance = ?, balance_source = 'Statement balance', as_of = ? WHERE name = 'OFX account'",
                        (statement_balance, date.today().isoformat()),
                    )
                _audit(connection, "import", filename)
            self._json({"imported": imported, "duplicates_skipped": len(rows) - imported})
        except ValueError as exc:
            raise RequestError(400, str(exc)) from exc

    def _create_goal(self, body: dict[str, Any]) -> None:
        name = str(body.get("name", "")).strip()
        kind = str(body.get("kind", ""))
        if not name or len(name) > 120 or kind not in {"emergency_fund", "debt_payoff", "major_purchase", "custom"}:
            raise RequestError(400, "Enter a goal name and supported goal type.")
        target = self._number(body.get("target_amount"), "Target amount", minimum=0.01)
        current = self._number(body.get("current_amount", 0), "Current amount")
        contribution = self._number(body.get("monthly_contribution", 0), "Monthly contribution")
        if current > target:
            raise RequestError(400, "Current saved amount cannot exceed the target.")
        target_date = body.get("target_date") or None
        if target_date:
            try:
                target_date = date.fromisoformat(target_date).isoformat()
            except ValueError as exc:
                raise RequestError(400, "Enter a valid target date.") from exc
        goal_id = str(uuid.uuid4())
        with connect() as connection:
            connection.execute(
                "INSERT INTO goals (id, name, kind, target_amount, current_amount, monthly_contribution, target_date, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (goal_id, name, kind, target, current, contribution, target_date, now_iso()),
            )
            _audit(connection, "create_goal", goal_id)
            result = _row_dict(connection.execute("SELECT * FROM goals WHERE id = ?", (goal_id,)).fetchone())
        self._json(result, 201)

    def _update_goal(self, goal_id: str, body: dict[str, Any]) -> None:
        with connect() as connection:
            existing = connection.execute("SELECT * FROM goals WHERE id = ?", (goal_id,)).fetchone()
            if existing is None:
                raise RequestError(404, "Goal not found.")
            name = str(body.get("name", existing["name"])).strip()
            kind = str(body.get("kind", existing["kind"]))
            target = self._number(body.get("target_amount", existing["target_amount"]), "Target amount", minimum=0.01)
            current = self._number(body.get("current_amount", existing["current_amount"]), "Current amount")
            contribution = self._number(body.get("monthly_contribution", existing["monthly_contribution"]), "Monthly contribution")
            target_date = body.get("target_date", existing["target_date"]) or None
            if not name or len(name) > 120 or kind not in {"emergency_fund", "debt_payoff", "major_purchase", "custom"}:
                raise RequestError(400, "Enter a goal name and supported goal type.")
            if current > target:
                raise RequestError(400, "Current saved amount cannot exceed the target.")
            if target_date:
                try:
                    target_date = date.fromisoformat(target_date).isoformat()
                except ValueError as exc:
                    raise RequestError(400, "Enter a valid target date.") from exc
            connection.execute(
                "UPDATE goals SET name = ?, kind = ?, target_amount = ?, current_amount = ?, monthly_contribution = ?, target_date = ? WHERE id = ?",
                (name, kind, target, current, contribution, target_date, goal_id),
            )
            _audit(connection, "update_goal", goal_id)
            result = _row_dict(connection.execute("SELECT * FROM goals WHERE id = ?", (goal_id,)).fetchone())
        self._json(result)

    def _create_account(self, body: dict[str, Any]) -> None:
        name = str(body.get("name", "")).strip()
        kind = str(body.get("kind", ""))
        if not name or len(name) > 100 or kind not in {"cash", "investment", "debt"}:
            raise RequestError(400, "Enter an account name and type.")
        balance = self._number(body.get("balance"), "Balance", minimum=-100_000_000, maximum=100_000_000)
        if kind == "debt" and balance < 0:
            raise RequestError(400, "Enter debt balances as the positive amount owed.")
        account_id = str(uuid.uuid4())
        try:
            with connect() as connection:
                connection.execute(
                    "INSERT INTO accounts (id, name, kind, balance, as_of, balance_source) VALUES (?, ?, ?, ?, ?, 'Manually entered')",
                    (account_id, name, kind, balance, date.today().isoformat()),
                )
                if kind == "debt":
                    apr = self._number(body.get("apr_percent", 0), "APR", maximum=100) / 100
                    minimum_payment = self._number(body.get("minimum_payment", 0), "Minimum payment")
                    connection.execute(
                        "INSERT INTO debts (account_id, apr, minimum_payment) VALUES (?, ?, ?)",
                        (account_id, apr, minimum_payment),
                    )
                _audit(connection, "create_account", account_id)
                result = _row_dict(connection.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone())
        except sqlite3.IntegrityError as exc:
            if "UNIQUE constraint failed" in str(exc):
                raise RequestError(409, "An account with that name already exists.") from exc
            raise
        self._json(result, 201)

    def _save_debt_terms(self, account_id: str, body: dict[str, Any]) -> None:
        apr_percent = self._number(body.get("apr_percent"), "APR", maximum=100)
        minimum_payment = self._number(body.get("minimum_payment"), "Minimum payment")
        with connect() as connection:
            account = connection.execute(
                "SELECT kind FROM accounts WHERE id = ?", (account_id,)
            ).fetchone()
            if account is None:
                raise RequestError(404, "Account not found.")
            if account["kind"] != "debt":
                raise RequestError(400, "APR and minimum payments apply only to debt accounts.")
            connection.execute(
                "INSERT INTO debts (account_id, apr, minimum_payment) VALUES (?, ?, ?) "
                "ON CONFLICT(account_id) DO UPDATE SET apr = excluded.apr, minimum_payment = excluded.minimum_payment",
                (account_id, apr_percent / 100, minimum_payment),
            )
            _audit(connection, "update_debt_terms", account_id)
        self._json({"account_id": account_id, "apr_percent": apr_percent, "minimum_payment": minimum_payment})

    def _compare_debts(self, body: dict[str, Any]) -> None:
        extra = self._number(body.get("extra_monthly", 0), "Extra monthly payment", maximum=10_000_000)
        with connect() as connection:
            debts = [
                _row_dict(row)
                for row in connection.execute(
                    """SELECT a.id AS account_id, a.name, a.balance, d.apr, d.minimum_payment
                    FROM accounts a LEFT JOIN debts d ON d.account_id = a.id
                    WHERE a.kind = 'debt' AND a.balance > 0 ORDER BY a.name"""
                )
            ]
            if not debts:
                raise RequestError(409, "Add at least one debt account with a positive balance to compare payoff options.")
            if any(item["apr"] is None or item["minimum_payment"] is None or item["minimum_payment"] <= 0 for item in debts):
                raise RequestError(409, "Enter an APR and a positive minimum payment for every debt account first.")
            results = {
                strategy: _debt_payoff_result(debts, extra, strategy)
                for strategy in ("avalanche", "snowball")
            }
            inputs = {
                "extra_monthly": extra,
                "debts": [
                    {
                        "account_id": item["account_id"], "balance": item["balance"],
                        "apr": item["apr"], "minimum_payment": item["minimum_payment"],
                    }
                    for item in debts
                ],
            }
            digest = hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()
            comparison_id = str(uuid.uuid4())
            version = "ledgerline-debt-payoff-1.0"
            output = {
                "debts": [{"name": item["name"], "balance": item["balance"]} for item in debts],
                "extra_monthly": extra,
                "results": results,
                "assumptions": [
                    "APR remains constant and interest accrues monthly.",
                    "Minimum payments remain fixed; freed minimum payments roll into the next target debt.",
                    "No new borrowing, fees, tax effects, or payment-date timing are modeled.",
                ],
                "model_version": version,
                "data_as_of": date.today().isoformat(),
            }
            connection.execute(
                "INSERT INTO debt_comparisons (id, extra_monthly, outputs_json, model_version, inputs_hash, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (comparison_id, extra, json.dumps(output), version, digest, now_iso()),
            )
            _audit(connection, "compare_debt_payoff", comparison_id)
        self._json({"id": comparison_id, **output}, 201)

    def _create_scenario(self, body: dict[str, Any]) -> None:
        name = str(body.get("name", "")).strip()
        if not name or len(name) > 100:
            raise RequestError(400, "Enter a scenario name.")
        fields = ("monthly_income_change", "monthly_rent_change", "monthly_spending_change", "monthly_contribution_change")
        deltas = {
            key: self._number(
                body.get(key, 0), key.replace("_", " ").title(),
                minimum=-10_000_000, maximum=10_000_000,
            )
            for key in fields
        }
        with connect() as connection:
            summary = _summary(connection)
            if summary["transaction_count"] == 0:
                raise RequestError(409, "Import transaction history before comparing a what-if scenario.")
            if summary["data_as_of"] and (date.today() - date.fromisoformat(summary["data_as_of"])).days > 45:
                raise RequestError(409, "Your transaction data is over 45 days old. Import a current statement before comparing scenarios.")
            if not connection.execute(
                "SELECT 1 FROM transactions WHERE date >= ? LIMIT 1",
                (date.today().replace(day=1).isoformat(),),
            ).fetchone():
                raise RequestError(409, "Import at least one transaction from this month before comparing scenarios.")
            base = summary["income_this_month"] - summary["spending_this_month"]
            changed = base + deltas["monthly_income_change"] - deltas["monthly_rent_change"] - deltas["monthly_spending_change"] - deltas["monthly_contribution_change"]
            result = {
                "base_monthly_surplus": round(base, 2), "scenario_monthly_surplus": round(changed, 2),
                "monthly_change": round(changed - base, 2), "estimated_goal_months": {},
                "data_as_of": summary["data_as_of"],
                "note": "Scenario assumes the latest month's income and spending repeat.",
            }
            for goal in summary["goals"]:
                remaining = max(0, goal["target_amount"] - goal["current_amount"])
                contribution = max(0, goal["monthly_contribution"] + deltas["monthly_income_change"]
                                   - deltas["monthly_rent_change"] - deltas["monthly_spending_change"]
                                   + deltas["monthly_contribution_change"])
                result["estimated_goal_months"][goal["name"]] = math.ceil(remaining / contribution) if contribution > 0 else None
            scenario_snapshot = {
                "data_as_of": summary["data_as_of"],
                "income_this_month": summary["income_this_month"],
                "spending_this_month": summary["spending_this_month"],
                "goals": [
                    {
                        "id": goal["id"], "target_amount": goal["target_amount"],
                        "current_amount": goal["current_amount"], "monthly_contribution": goal["monthly_contribution"],
                    }
                    for goal in summary["goals"]
                ],
            }
            digest = hashlib.sha256(json.dumps(
                {"deltas": deltas, "base": scenario_snapshot}, sort_keys=True
            ).encode()).hexdigest()
            scenario_id = str(uuid.uuid4())
            connection.execute(
                "INSERT INTO scenarios (id, name, deltas_json, result_json, model_version, inputs_hash, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (scenario_id, name, json.dumps(deltas, sort_keys=True), json.dumps(result), "ledgerline-scenario-1.0", digest, now_iso()),
            )
            _audit(connection, "create_scenario", scenario_id)
        self._json({"id": scenario_id, "name": name, "deltas": deltas, "result": result}, 201)

    def _save_holding(self, body: dict[str, Any]) -> None:
        ticker = str(body.get("ticker", "")).upper().strip()
        if not re.fullmatch(r"[A-Z0-9.^-]{1,12}", ticker):
            raise RequestError(400, "Enter a valid US ticker symbol.")
        account_type = str(body.get("account_type", "personal")).strip()
        if account_type not in HOLDING_ACCOUNT_TYPES:
            raise RequestError(400, "Choose a supported holding account type.")
        previous_account_type = body.get("previous_account_type")
        if previous_account_type in ("", None):
            previous_account_type = None
        elif previous_account_type not in HOLDING_ACCOUNT_TYPES:
            raise RequestError(400, "Choose a supported original holding account type.")
        quantity = self._number(body.get("quantity"), "Quantity", maximum=100_000_000, precision=None)
        cost_basis = self._number(body.get("cost_basis", 0), "Cost basis")
        expense_ratio = body.get("expense_ratio")
        if expense_ratio in ("", None):
            expense_ratio = None
        else:
            expense_ratio = self._number(expense_ratio, "Expense ratio", maximum=1, precision=None)
        with connect() as connection:
            if previous_account_type is not None:
                exists = connection.execute(
                    "SELECT 1 FROM holdings WHERE ticker = ? AND account_type = ?",
                    (ticker, previous_account_type),
                ).fetchone()
                if exists is None:
                    raise RequestError(404, "Holding not found.")
                if account_type != previous_account_type and connection.execute(
                    "SELECT 1 FROM holdings WHERE ticker = ? AND account_type = ?",
                    (ticker, account_type),
                ).fetchone():
                    raise RequestError(409, f"{ticker} already has a holding in {HOLDING_ACCOUNT_TYPES[account_type]}.")
                connection.execute(
                    "UPDATE holdings SET account_type = ?, quantity = ?, cost_basis = ?, expense_ratio = ?, updated_at = ? "
                    "WHERE ticker = ? AND account_type = ?",
                    (account_type, quantity, cost_basis, expense_ratio, now_iso(), ticker, previous_account_type),
                )
            else:
                connection.execute(
                    "INSERT INTO holdings (ticker, account_type, quantity, cost_basis, expense_ratio, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(ticker, account_type) DO UPDATE SET "
                    "quantity = excluded.quantity, cost_basis = excluded.cost_basis, "
                    "expense_ratio = excluded.expense_ratio, updated_at = excluded.updated_at",
                    (ticker, account_type, quantity, cost_basis, expense_ratio, now_iso()),
                )
            connection.execute("DELETE FROM portfolio_snapshot")
            _audit(connection, "save_holding", f"{ticker}:{account_type}")
            result = _row_dict(connection.execute(
                "SELECT * FROM holdings WHERE ticker = ? AND account_type = ?", (ticker, account_type)
            ).fetchone())
        self._json(result)

    def _save_portfolio_targets(self, body: dict[str, Any]) -> None:
        targets = body.get("targets")
        if not isinstance(targets, dict):
            raise RequestError(400, "Provide a target percentage for each holding.")
        values = {
            ticker: self._number(value, f"Target for {ticker}", maximum=100, precision=None)
            for ticker, value in targets.items()
        }
        if any(abs(value * 100 - round(value * 100)) > 1e-8 for value in values.values()):
            raise RequestError(400, "Target percentages can have at most two decimal places.")
        values = {ticker: round(value, 2) for ticker, value in values.items()}
        with connect() as connection:
            tickers = {row["ticker"] for row in connection.execute("SELECT DISTINCT ticker FROM holdings")}
            if not tickers or set(values) != tickers:
                raise RequestError(400, "Provide a target for every current holding.")
            if abs(sum(values.values()) - 100) >= 0.005:
                raise RequestError(400, "Target percentages must add up to 100%.")
            connection.execute("DELETE FROM portfolio_targets")
            connection.executemany(
                "INSERT INTO portfolio_targets (ticker, target_percent) VALUES (?, ?)", values.items(),
            )
            _audit(connection, "save_portfolio_targets", "holdings")
        self._json({"targets": values})

    def _review_portfolio(self, holdings: list[dict[str, Any]]) -> None:
        histories = {}
        failures = {}
        for holding in holdings:
            ticker = holding["ticker"]
            try:
                history, _ = _parse_market_history(ticker)
            except RequestError as exc:
                failures[ticker] = str(exc)
            else:
                histories[ticker] = history
        report = _portfolio_review(holdings, histories, failures)
        with connect() as connection:
            current = [_row_dict(row) for row in connection.execute("SELECT * FROM holdings ORDER BY ticker, account_type")]
            if current != holdings:
                raise RequestError(409, "Holdings changed during the review. Please refresh prices again.")
            connection.execute(
                "INSERT INTO portfolio_snapshot (id, report_json) VALUES (1, ?) "
                "ON CONFLICT(id) DO UPDATE SET report_json = excluded.report_json",
                (json.dumps(report, allow_nan=False),),
            )
        self._json(report)

    def _research(self, ticker: str, horizon: int, amount: float) -> None:
        if not math.isfinite(amount) or amount < 0 or amount > 10_000_000:
            raise RequestError(400, "Proposed amount must be between $0 and $10,000,000.")
        history, retrieved = _parse_market_history(ticker)
        prices = [point["close"] for point in history]
        metrics = historical_metrics(prices)
        ranges = bootstrap_ranges(prices, horizon, f"{ticker}:{history[-1]['date']}:{horizon}")
        try:
            benchmark, _ = _parse_market_history("SPY")
            asset_aligned, benchmark_aligned = _aligned_prices(history, benchmark)
            beta = portfolio_beta(asset_aligned, benchmark_aligned)
        except RequestError:
            beta = None
        with connect() as connection:
            holdings = [_row_dict(row) for row in connection.execute("SELECT * FROM holdings ORDER BY ticker, account_type")]
            valued = []
            market_values = {}
            position_values = []
            price_history: dict[str, list[dict[str, Any]]] = {}
            for holding in holdings:
                try:
                    prices_for_holding, _ = _parse_market_history(holding["ticker"])
                    value = holding["quantity"] * prices_for_holding[-1]["close"]
                    market_values[holding["ticker"]] = market_values.get(holding["ticker"], 0.0) + value
                    position_values.append((holding, value))
                    price_history[holding["ticker"]] = prices_for_holding
                    valued.append({
                        **holding, "account_type_label": HOLDING_ACCOUNT_TYPES[holding["account_type"]],
                        "market_value": round(value, 2), "price_status": "available",
                    })
                except RequestError as exc:
                    valued.append({
                        **holding, "account_type_label": HOLDING_ACCOUNT_TYPES[holding["account_type"]],
                        "market_value": None, "price_status": str(exc),
                    })
            existing_total = sum(market_values.values())
            weight = (market_values.get(ticker, 0) + amount) / (existing_total + amount) if existing_total + amount else None
            concentration = sum(sorted(market_values.values(), reverse=True)[:5]) / existing_total if existing_total else None
            fee_total = sum(holding["expense_ratio"] * value for holding, value in position_values if holding["expense_ratio"] is not None)
            fee_value = sum(value for holding, value in position_values if holding["expense_ratio"] is not None)
            blended_fee = fee_total / fee_value if fee_value else None
            proposed_values = dict(market_values)
            proposed_values[ticker] = proposed_values.get(ticker, 0) + amount
            proposed_total = existing_total + amount
            concentration_after = sum(sorted(proposed_values.values(), reverse=True)[:5]) / proposed_total if proposed_total else None
            correlations = {
                holding_ticker: correlation(*_aligned_prices(history, holding_history))
                for holding_ticker, holding_history in price_history.items()
                if holding_ticker != ticker
            }
        report = {
            "ticker": ticker, "source": "Public delayed historical daily prices",
            "data_as_of": history[-1]["date"], "retrieved_at": retrieved, "model_version": QUANT_MODEL_VERSION,
            "data_stale": (date.today() - date.fromisoformat(history[-1]["date"])).days > 14,
            "proposed_amount": amount,
            "historical": metrics, "beta_vs_spy": beta, "scenario_horizon_years": horizon,
            "scenario_multiples": ranges,
            "scenario_amounts": {key: round(value * amount, 2) for key, value in ranges.items()},
            "portfolio": {
                "holdings": valued, "market_value": round(existing_total, 2), "proposed_weight_after": weight,
                "top_five_concentration_before": concentration, "top_five_concentration_after": concentration_after,
                "blended_expense_ratio": blended_fee, "correlation_with_recorded_holdings": correlations,
                "fee_coverage": fee_value / existing_total if existing_total else None,
                "note": "Expense ratios use only values you entered. Unpriced holdings are excluded. Fund constituent overlap and sector data are not included.",
            },
            "history": [{"date": row["date"], "close": round(row["close"], 4)} for row in history[-252:]],
            "limitations": [
                "Historical performance does not predict future results.",
                "Scenario ranges are a historical bootstrap of daily returns, not forecasts.",
                "They assume independent daily returns and do not model changing fundamentals, fees, taxes, or market regimes.",
                "No valuation multiples or fundamentals are included. Single stocks carry idiosyncratic risk.",
                "This is educational analysis, not a recommendation. No trade actions are available.",
            ],
        }
        if report["data_stale"]:
            report["limitations"].append("The latest available market data is more than 14 days old.")
        profile = {
            "horizon_years": horizon, "proposed_amount": amount,
            "holdings_snapshot": [{
                "ticker": item["ticker"], "account_type": item["account_type"],
                "quantity": item["quantity"], "expense_ratio": item["expense_ratio"],
            } for item in holdings],
        }
        assumptions = {
            "market_source": "Stooq with public fallback for delayed daily prices",
            "scenario_method": "Historical daily-return bootstrap with independent resampling",
            "scenario_percentiles": [5, 50, 95],
            "investment_advice": False,
        }
        digest = hashlib.sha256(json.dumps({
            "ticker": ticker, "prices": history, "profile": profile, "assumptions": assumptions,
        }, sort_keys=True).encode()).hexdigest()
        report_id = str(uuid.uuid4())
        report["report_id"] = report_id
        with connect() as connection:
            connection.execute(
                "INSERT INTO research_reports (id, ticker, profile_snapshot_json, model_version, data_as_of, outputs_json, assumptions_json, inputs_hash, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (report_id, ticker, json.dumps(profile, sort_keys=True), QUANT_MODEL_VERSION,
                 report["data_as_of"], json.dumps(report, allow_nan=False), json.dumps(assumptions, sort_keys=True), digest, now_iso()),
            )
            _audit(connection, "save_research_report", report_id)
        self._json(report)

    def _export(self) -> None:
        tables = [
            "accounts", "transactions", "category_rules", "budgets", "goals", "debts",
            "debt_comparisons", "holdings", "portfolio_targets", "portfolio_snapshot", "scenarios", "forecast_runs", "research_reports", "audit_events", "consent",
            "investment_profile", "watchlist", "security_profiles", "fund_exposures", "analysis_runs", "price_meta",
        ]
        with connect() as connection:
            output: dict[str, Any] = {"exported_at": now_iso(), "format_version": 1}
            for table in tables:
                output[table] = [_row_dict(row) for row in connection.execute(f"SELECT * FROM {table}")]
        self._json(output, headers={"Content-Disposition": 'attachment; filename="ledgerline-export.json"'})


def main() -> None:
    initialize()
    host = "127.0.0.1"
    port = int(__import__("os").environ.get("LEDGERLINE_PORT", "8000"))
    server = ThreadingHTTPServer((host, port), LedgerlineHandler)
    server.daemon_threads = True
    print(f"Ledgerline is ready at http://{host}:{port}")
    print(f"Local database: {APP_DIR / 'ledgerline.sqlite3'}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nLedgerline stopped.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
