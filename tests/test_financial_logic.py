from __future__ import annotations

import os
import stat
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from ledgerline import db
from ledgerline.quant import bootstrap_ranges, correlation, historical_metrics, max_drawdown, returns_from_prices
from ledgerline.server import (
    _date_string,
    _debt_payoff_result,
    _parse_csv,
    _store_transaction,
    _summary,
    clear_local_data,
)


class QuantTests(unittest.TestCase):
    def test_historical_metrics_and_drawdown(self) -> None:
        prices = [100, 110, 90, 120]
        for value in returns_from_prices([100, 110, 121]):
            self.assertAlmostEqual(value, 0.1)
        self.assertAlmostEqual(max_drawdown(prices), -2 / 11)
        metrics = historical_metrics(prices)
        self.assertEqual(metrics["observations"], 4)
        self.assertGreater(metrics["volatility"], 0)
        self.assertIsNotNone(metrics["cagr"])

    def test_correlation_requires_matching_variable_returns(self) -> None:
        self.assertAlmostEqual(correlation([10, 11, 12], [20, 22, 24]) or 0, 1)
        self.assertIsNone(correlation([10, 10, 10], [20, 22, 24]))

    def test_bootstrap_is_reproducible_and_ordered(self) -> None:
        prices = [100 + index * 0.1 + (index % 4) for index in range(120)]
        first = bootstrap_ranges(prices, 1, "same-inputs")
        second = bootstrap_ranges(prices, 1, "same-inputs")
        self.assertEqual(first, second)
        self.assertLessEqual(first["p05"], first["p50"])
        self.assertLessEqual(first["p50"], first["p95"])

    def test_debt_payoff_strategies_roll_minimums_forward(self) -> None:
        debts = [
            {"account_id": "high-rate", "balance": 2000, "apr": 0.30, "minimum_payment": 100},
            {"account_id": "small-balance", "balance": 1000, "apr": 0.10, "minimum_payment": 100},
        ]
        avalanche = _debt_payoff_result(debts, 300, "avalanche")
        snowball = _debt_payoff_result(debts, 300, "snowball")
        self.assertIsNotNone(avalanche["months"])
        self.assertIsNotNone(snowball["months"])
        self.assertLess(avalanche["total_interest"], snowball["total_interest"])
        self.assertEqual(avalanche["remaining_balance"], 0)


class ImportFormatTests(unittest.TestCase):
    def test_ofx_date_and_amount_formats(self) -> None:
        self.assertEqual(_date_string("20240102120000.000[-5:EST]"), "2024-01-02")
        self.assertEqual(_date_string("12/31/2024"), "2024-12-31")
        with self.assertRaisesRegex(ValueError, "Future transaction dates"):
            _date_string((date.today() + timedelta(days=10)).isoformat())

    def test_csv_aliases_and_signed_values(self) -> None:
        rows = _parse_csv("Posted Date,Description,Amount,Account Name\n2024-02-01,Coffee,-4.50,Checking\n")
        self.assertEqual(rows[0]["date"], "2024-02-01")
        self.assertEqual(rows[0]["merchant"], "Coffee")
        self.assertEqual(rows[0]["amount"], "-4.50")
        self.assertEqual(rows[0]["account"], "Checking")


class LocalServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.original_dir, self.original_db = db.APP_DIR, db.DB_PATH
        db.APP_DIR = Path(self.temporary.name)
        db.DB_PATH = Path(self.temporary.name) / "ledgerline.sqlite3"
        db.initialize()

    def tearDown(self) -> None:
        db.APP_DIR, db.DB_PATH = self.original_dir, self.original_db
        self.temporary.cleanup()

    def test_import_idempotency_forecast_budget_alerts_and_delete(self) -> None:
        today = date.today()
        with db.connect() as connection:
            for offset in range(6, 0, -1):
                year, month = today.year, today.month - offset
                while month <= 0:
                    year -= 1
                    month += 12
                posted = date(year, month, 1).isoformat()
                self.assertTrue(_store_transaction(connection, "Checking", "cash", posted, -100, "Grocery Market"))
                self.assertFalse(_store_transaction(connection, "Checking", "cash", posted, -100, "Grocery Market"))
            self.assertTrue(_store_transaction(connection, "Checking", "cash", today.isoformat(), -200, "Grocery Market"))
            self.assertTrue(_store_transaction(connection, "Checking", "cash", today.isoformat(), 2500, "Payroll"))
            self.assertTrue(_store_transaction(connection, "Checking", "cash", today.isoformat(), -900, "Savings transfer", "Transfers"))
            self.assertFalse(_store_transaction(connection, "Checking", "cash", today.isoformat(), -900, "Savings transfer", "Transfers"))
            connection.execute(
                "INSERT INTO budgets (category, monthly_limit, updated_at) VALUES (?, ?, ?)",
                ("Groceries", 150, today.isoformat()),
            )
            summary = _summary(connection)
            self.assertEqual(summary["income_this_month"], 2500)
            self.assertEqual(summary["spending_this_month"], 200)
            self.assertEqual(summary["net_cash_flow"], 2300)
            self.assertTrue(summary["forecast"]["available"])
            self.assertEqual(len(summary["forecast"]["paths"]), 90)
            path = summary["forecast"]["paths"][0]
            self.assertEqual(
                {"day", "p05", "p10", "p25", "p50", "p75", "p90", "p95"},
                set(path),
            )
            percentiles = tuple(path[key] for key in ("p05", "p10", "p25", "p50", "p75", "p90", "p95"))
            self.assertEqual(tuple(sorted(percentiles)), percentiles)
            self.assertTrue(summary["suggestions"])
            self.assertEqual(summary["suggestions"][0]["category"], "Groceries")
            self.assertTrue(any("Groceries budget" in item["title"] for item in summary["alerts"]))
            _summary(connection)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM forecast_runs").fetchone()[0], 1)

            receipt = clear_local_data(connection)
            self.assertTrue(receipt["deleted"])
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0], 0)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM budgets").fetchone()[0], 0)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM debts").fetchone()[0], 0)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM debt_comparisons").fetchone()[0], 0)

    def test_local_database_file_permissions(self) -> None:
        mode = stat.S_IMODE(os.stat(db.DB_PATH).st_mode)
        self.assertEqual(mode, 0o600)

    def test_debt_balance_uses_positive_amount_owed(self) -> None:
        with db.connect() as connection:
            _store_transaction(connection, "Card", "debt", date.today().isoformat(), -250, "Purchase")
            debt_balance = connection.execute("SELECT balance FROM accounts WHERE name = 'Card'").fetchone()[0]
            self.assertEqual(debt_balance, 250)
            self.assertEqual(_summary(connection)["net_worth"], -250)


if __name__ == "__main__":
    unittest.main()
