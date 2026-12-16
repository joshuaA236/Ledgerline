from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from collections.abc import Iterator

APP_DIR = Path(os.environ.get("LEDGERLINE_HOME", Path.home() / ".ledgerline")).expanduser()
DB_PATH = APP_DIR / "ledgerline.sqlite3"

SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS accounts (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL DEFAULT 'cash',
    institution TEXT NOT NULL DEFAULT 'Imported locally',
    currency TEXT NOT NULL DEFAULT 'USD',
    balance REAL NOT NULL DEFAULT 0,
    as_of TEXT NOT NULL,
    balance_source TEXT NOT NULL DEFAULT 'Imported transactions'
);
CREATE TABLE IF NOT EXISTS transactions (
    id TEXT PRIMARY KEY,
    account_id TEXT REFERENCES accounts(id) ON DELETE SET NULL,
    date TEXT NOT NULL,
    amount REAL NOT NULL,
    merchant TEXT NOT NULL,
    category TEXT NOT NULL,
    category_source TEXT NOT NULL DEFAULT 'rule',
    confidence REAL NOT NULL DEFAULT 0.5,
    fingerprint TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS transactions_date_idx ON transactions(date DESC);
CREATE INDEX IF NOT EXISTS transactions_category_idx ON transactions(category, date DESC);
CREATE TABLE IF NOT EXISTS category_rules (
    pattern TEXT PRIMARY KEY,
    category TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS budgets (
    category TEXT PRIMARY KEY,
    monthly_limit REAL NOT NULL CHECK(monthly_limit >= 0),
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS goals (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,
    target_amount REAL NOT NULL CHECK(target_amount > 0),
    current_amount REAL NOT NULL DEFAULT 0,
    monthly_contribution REAL NOT NULL DEFAULT 0,
    target_date TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS debts (
    account_id TEXT PRIMARY KEY REFERENCES accounts(id) ON DELETE CASCADE,
    apr REAL NOT NULL DEFAULT 0 CHECK(apr >= 0 AND apr <= 1),
    minimum_payment REAL NOT NULL DEFAULT 0 CHECK(minimum_payment >= 0),
    payoff_strategy TEXT NOT NULL DEFAULT 'avalanche' CHECK(payoff_strategy IN ('avalanche', 'snowball'))
);
CREATE TABLE IF NOT EXISTS debt_comparisons (
    id TEXT PRIMARY KEY,
    extra_monthly REAL NOT NULL,
    outputs_json TEXT NOT NULL,
    model_version TEXT NOT NULL,
    inputs_hash TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS holdings (
    ticker TEXT PRIMARY KEY,
    quantity REAL NOT NULL CHECK(quantity >= 0),
    cost_basis REAL NOT NULL DEFAULT 0,
    expense_ratio REAL CHECK(expense_ratio IS NULL OR (expense_ratio >= 0 AND expense_ratio <= 1)),
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS portfolio_targets (
    ticker TEXT PRIMARY KEY REFERENCES holdings(ticker) ON DELETE CASCADE,
    target_percent REAL NOT NULL CHECK(target_percent >= 0 AND target_percent <= 100)
);
CREATE TABLE IF NOT EXISTS portfolio_snapshot (
    id INTEGER PRIMARY KEY CHECK(id = 1),
    report_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS scenarios (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    deltas_json TEXT NOT NULL,
    result_json TEXT NOT NULL,
    model_version TEXT NOT NULL,
    inputs_hash TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS forecast_runs (
    id TEXT PRIMARY KEY,
    model_version TEXT NOT NULL,
    inputs_hash TEXT NOT NULL,
    outputs_json TEXT NOT NULL,
    data_as_of TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS research_reports (
    id TEXT PRIMARY KEY,
    ticker TEXT NOT NULL,
    profile_snapshot_json TEXT NOT NULL,
    model_version TEXT NOT NULL,
    data_as_of TEXT NOT NULL,
    outputs_json TEXT NOT NULL,
    assumptions_json TEXT NOT NULL,
    inputs_hash TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_events (
    id TEXT PRIMARY KEY,
    action TEXT NOT NULL,
    resource TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS consent (
    scope TEXT PRIMARY KEY,
    version TEXT NOT NULL,
    granted_at TEXT NOT NULL,
    revoked_at TEXT,
    purpose TEXT NOT NULL
);
"""


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    APP_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        APP_DIR.chmod(0o700)
    except OSError:
        pass
    connection = sqlite3.connect(DB_PATH, timeout=10)
    try:
        DB_PATH.chmod(0o600)
    except OSError:
        pass
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def initialize() -> None:
    with connect() as connection:
        connection.execute("PRAGMA journal_mode = WAL")
        connection.executescript(SCHEMA)
