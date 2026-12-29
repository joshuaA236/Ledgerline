from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from collections.abc import Iterator


HOLDING_ACCOUNT_TYPES = {
    "personal": "Personal Investments (taxable)",
    "roth_ira": "Roth IRA",
    "401k": "401(k)",
}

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
    ticker TEXT NOT NULL,
    account_type TEXT NOT NULL DEFAULT 'personal' CHECK(account_type IN ('personal', 'roth_ira', '401k')),
    quantity REAL NOT NULL CHECK(quantity >= 0),
    cost_basis REAL NOT NULL DEFAULT 0,
    expense_ratio REAL CHECK(expense_ratio IS NULL OR (expense_ratio >= 0 AND expense_ratio <= 1)),
    updated_at TEXT NOT NULL,
    PRIMARY KEY (ticker, account_type)
);
CREATE TABLE IF NOT EXISTS portfolio_targets (
    ticker TEXT PRIMARY KEY,
    target_percent REAL NOT NULL CHECK(target_percent >= 0 AND target_percent <= 100)
);
CREATE TABLE IF NOT EXISTS portfolio_snapshot (
    id INTEGER PRIMARY KEY CHECK(id = 1),
    report_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS price_cache (
    ticker TEXT NOT NULL,
    date TEXT NOT NULL,
    open REAL,
    high REAL,
    low REAL,
    close REAL NOT NULL,
    adj_close REAL NOT NULL,
    volume REAL,
    PRIMARY KEY (ticker, date)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS price_meta (
    ticker TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    first_date TEXT,
    last_date TEXT,
    observations INTEGER,
    error TEXT
);
CREATE TABLE IF NOT EXISTS investment_profile (
    id INTEGER PRIMARY KEY CHECK(id = 1),
    profile_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS watchlist (
    ticker TEXT PRIMARY KEY,
    added_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS security_profiles (
    ticker TEXT PRIMARY KEY,
    name TEXT,
    asset_type TEXT,
    asset_class TEXT,
    sector TEXT,
    industry TEXT,
    country TEXT,
    market_cap REAL,
    pe_ratio REAL,
    forward_pe REAL,
    price_to_book REAL,
    dividend_yield REAL,
    revenue_growth REAL,
    earnings_growth REAL,
    profit_margin REAL,
    debt_to_equity REAL,
    return_on_equity REAL,
    as_of TEXT,
    source TEXT
);
CREATE TABLE IF NOT EXISTS fund_exposures (
    fund TEXT NOT NULL,
    dimension TEXT NOT NULL CHECK(dimension IN ('sector', 'country', 'holding')),
    name TEXT NOT NULL,
    weight REAL NOT NULL CHECK(weight >= 0 AND weight <= 1),
    as_of TEXT,
    source TEXT,
    PRIMARY KEY (fund, dimension, name)
);
CREATE TABLE IF NOT EXISTS analysis_runs (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    inputs_hash TEXT NOT NULL,
    model_version TEXT NOT NULL,
    data_as_of TEXT,
    outputs_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS analysis_runs_hash_idx ON analysis_runs(kind, inputs_hash);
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
        _migrate_holding_accounts(connection)


def _migrate_holding_accounts(connection: sqlite3.Connection) -> None:
    table_info = list(connection.execute("PRAGMA table_info(holdings)"))
    columns = {row["name"] for row in table_info}
    primary_key = [row["name"] for row in sorted(table_info, key=lambda item: item["pk"]) if row["pk"]]
    rebuild_holdings = "account_type" not in columns or primary_key != ["ticker", "account_type"]
    rebuild_targets = bool(list(connection.execute("PRAGMA foreign_key_list(portfolio_targets)")))
    if not rebuild_holdings and not rebuild_targets:
        return

    targets = [
        (row["ticker"], row["target_percent"])
        for row in connection.execute("SELECT ticker, target_percent FROM portfolio_targets")
    ]
    foreign_keys_enabled = connection.execute("PRAGMA foreign_keys").fetchone()[0]
    connection.execute("PRAGMA foreign_keys = OFF")
    try:
        connection.execute("BEGIN IMMEDIATE")
        if rebuild_holdings:
            account_type = "account_type" if "account_type" in columns else "'personal'"
            connection.execute(
                "CREATE TABLE holdings_new ("
                "ticker TEXT NOT NULL, "
                "account_type TEXT NOT NULL DEFAULT 'personal' CHECK(account_type IN ('personal', 'roth_ira', '401k')), "
                "quantity REAL NOT NULL CHECK(quantity >= 0), "
                "cost_basis REAL NOT NULL DEFAULT 0, "
                "expense_ratio REAL CHECK(expense_ratio IS NULL OR (expense_ratio >= 0 AND expense_ratio <= 1)), "
                "updated_at TEXT NOT NULL, PRIMARY KEY (ticker, account_type))"
            )
            connection.execute(
                "INSERT INTO holdings_new (ticker, account_type, quantity, cost_basis, expense_ratio, updated_at) "
                f"SELECT ticker, {account_type}, quantity, cost_basis, expense_ratio, updated_at FROM holdings"
            )
            connection.execute("DROP TABLE holdings")
            connection.execute("ALTER TABLE holdings_new RENAME TO holdings")
            connection.execute("DELETE FROM portfolio_snapshot")
        if rebuild_targets:
            connection.execute("DROP TABLE portfolio_targets")
            connection.execute(
                "CREATE TABLE portfolio_targets ("
                "ticker TEXT PRIMARY KEY, "
                "target_percent REAL NOT NULL CHECK(target_percent >= 0 AND target_percent <= 100))"
            )
            connection.executemany(
                "INSERT INTO portfolio_targets (ticker, target_percent) VALUES (?, ?)", targets
            )
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        if foreign_keys_enabled:
            connection.execute("PRAGMA foreign_keys = ON")
