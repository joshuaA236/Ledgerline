from __future__ import annotations

import os
import io
import json
import stat
import tempfile
import threading
import unittest
from datetime import date, timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from ledgerline import db
from ledgerline.quant import bootstrap_ranges, correlation, historical_metrics, max_drawdown, portfolio_beta, returns_from_prices
from ledgerline.server import (
    CONSENT_VERSION,
    LedgerlineHandler,
    _aligned_prices,
    _date_string,
    _debt_payoff_result,
    _parse_csv,
    _parse_pdf,
    _parse_pdf_text,
    _portfolio_review,
    _portfolio_dashboard,
    _store_transaction,
    _summary,
    clear_local_data,
)
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject


def _pdf_with_text(text: str, password: str | None = None) -> bytes:
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    })
    font_ref = writer._add_object(font)
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref}),
    })
    stream = DecodedStreamObject()
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream.set_data(f"BT /F1 12 Tf 50 700 Td ({escaped}) Tj ET".encode())
    page[NameObject("/Contents")] = writer._add_object(stream)
    if password is not None:
        writer.encrypt(user_password=password, algorithm="AES-256")
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


class QuantTests(unittest.TestCase):
    def test_alignment_uses_shared_dates_not_trailing_lengths(self) -> None:
        left = [{"date": day, "close": value} for day, value in [
            ("2024-01-01", 100), ("2024-01-02", 130),
            ("2024-01-03", 110), ("2024-01-04", 121),
        ]]
        right = [{"date": day, "close": value} for day, value in [
            ("2024-01-01", 50), ("2024-01-03", 55), ("2024-01-04", 66),
        ]]
        self.assertEqual(_aligned_prices(left, right), ([100, 110, 121], [50, 55, 66]))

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

    def test_pdf_extracts_signed_rows_and_ignores_trailing_balance(self) -> None:
        rows = _parse_pdf(_pdf_with_text(
            "01/15/2025 Grocery Market -12.34 1,234.56\n"
            "2025-01-16 PAYROLL +2,000.00 3,234.56"
        ))
        self.assertEqual(
            rows,
            [
                {"date": "01/15/2025", "amount": "-12.34", "merchant": "Grocery Market"},
                {"date": "2025-01-16", "amount": "+2,000.00", "merchant": "PAYROLL"},
            ],
        )

    def test_pdf_rejects_unsigned_and_textless_documents(self) -> None:
        with self.assertRaisesRegex(ValueError, "unsigned or ambiguous"):
            _parse_pdf_text("01/15/2025 Grocery Market 12.34")
        with self.assertRaisesRegex(ValueError, "no selectable text"):
            _parse_pdf(_pdf_with_text(""))
        with self.assertRaisesRegex(ValueError, "not a readable PDF"):
            _parse_pdf(b"not a PDF")

    def test_pdf_password_is_required_validated_and_used_without_persisting(self) -> None:
        encrypted = _pdf_with_text("01/15/2025 Grocery Market -12.34", "local-test-password")
        with self.assertRaisesRegex(ValueError, "Enter its PDF password"):
            _parse_pdf(encrypted)
        with self.assertRaisesRegex(ValueError, "password is incorrect"):
            _parse_pdf(encrypted, "wrong-password")
        rows = _parse_pdf(encrypted, "local-test-password")
        self.assertEqual(rows[0]["merchant"], "Grocery Market")

    def test_pdf_with_blank_password_opens_without_prompt(self) -> None:
        encrypted = _pdf_with_text("01/15/2025 Grocery Market -12.34", "")
        rows = _parse_pdf(encrypted)
        self.assertEqual(rows[0]["merchant"], "Grocery Market")


class PortfolioReviewTests(unittest.TestCase):
    def test_review_reports_coverage_and_keeps_unpriced_holdings_out_of_totals(self) -> None:
        holdings = [
            {"ticker": "BND", "quantity": 2, "cost_basis": 20, "expense_ratio": 0.0003},
            {"ticker": "VTI", "quantity": 1, "cost_basis": 0, "expense_ratio": None},
            {"ticker": "VXUS", "quantity": 1, "cost_basis": 100, "expense_ratio": 0.0007},
        ]
        histories = {
            "BND": [
                {"date": "2024-01-01", "close": 10},
                {"date": "2024-01-02", "close": 11},
                {"date": "2024-01-03", "close": 12},
            ],
            "VTI": [
                {"date": "2024-01-01", "close": 20},
                {"date": "2024-01-02", "close": 21},
                {"date": "2024-01-03", "close": 22},
            ],
        }

        report = _portfolio_review(holdings, histories, {"VXUS": "No delayed price history was found."})
        by_ticker = {holding["ticker"]: holding for holding in report["holdings"]}

        self.assertEqual(report["market_value"], 46)
        self.assertEqual(report["priced_count"], 2)
        self.assertAlmostEqual(report["price_coverage"], 2 / 3)
        self.assertEqual(by_ticker["BND"]["market_value"], 24)
        self.assertEqual(by_ticker["BND"]["unrealized_gain_loss"], 4)
        self.assertEqual(by_ticker["BND"]["annual_fee_estimate"], 0.01)
        self.assertAlmostEqual(by_ticker["BND"]["weight"], 24 / 46)
        self.assertIsNone(by_ticker["VXUS"]["market_value"])
        self.assertIsNone(by_ticker["VXUS"]["weight"])
        self.assertIsNone(by_ticker["VTI"]["unrealized_gain_loss"])
        self.assertAlmostEqual(report["cost_basis_coverage"], 24 / 46)
        self.assertAlmostEqual(report["fee_coverage"], 24 / 46)
        self.assertEqual(report["asset_mix"][0]["asset_class"], "U.S. bonds")
        self.assertIsNotNone(report["portfolio_history"])
        self.assertEqual(len(report["correlations"]), 1)

        zero_quantity = _portfolio_review(
            [{"ticker": "BND", "quantity": 0, "cost_basis": 20, "expense_ratio": None}],
            {"BND": histories["BND"]},
            {},
        )
        self.assertIsNone(zero_quantity["portfolio_history"])
        self.assertIsNone(zero_quantity["holdings"][0]["unrealized_gain_loss"])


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

    def test_legacy_holding_migration_preserves_data_and_targets(self) -> None:
        with db.connect() as connection:
            connection.execute("DROP TABLE portfolio_targets")
            connection.execute("DROP TABLE holdings")
            connection.execute(
                "CREATE TABLE holdings (ticker TEXT PRIMARY KEY, quantity REAL NOT NULL, cost_basis REAL NOT NULL, "
                "expense_ratio REAL, updated_at TEXT NOT NULL)"
            )
            connection.execute(
                "CREATE TABLE portfolio_targets (ticker TEXT PRIMARY KEY REFERENCES holdings(ticker) ON DELETE CASCADE, "
                "target_percent REAL NOT NULL)"
            )
            connection.execute(
                "INSERT INTO holdings VALUES ('VTI', 12.5, 987.65, 0.0003, '2026-01-02T03:04:05')"
            )
            connection.execute("INSERT INTO portfolio_targets VALUES ('VTI', 100)")
            connection.execute("INSERT INTO portfolio_snapshot VALUES (1, '{}')")

        db.initialize()

        with db.connect() as connection:
            holding = connection.execute("SELECT * FROM holdings").fetchone()
            self.assertEqual(
                tuple(holding),
                ("VTI", "personal", 12.5, 987.65, 0.0003, "2026-01-02T03:04:05"),
            )
            self.assertEqual(connection.execute("SELECT target_percent FROM portfolio_targets WHERE ticker = 'VTI'").fetchone()[0], 100)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM portfolio_snapshot").fetchone()[0], 0)
            primary_key = [
                row["name"] for row in sorted(connection.execute("PRAGMA table_info(holdings)"), key=lambda item: item["pk"])
                if row["pk"]
            ]
            self.assertEqual(primary_key, ["ticker", "account_type"])
            self.assertEqual(list(connection.execute("PRAGMA foreign_key_list(portfolio_targets)")), [])
            connection.execute(
                "INSERT INTO holdings (ticker, account_type, quantity, cost_basis, expense_ratio, updated_at) "
                "VALUES ('VTI', 'roth_ira', 3, 250, NULL, '2026-01-03')"
            )
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM holdings WHERE ticker = 'VTI'").fetchone()[0], 2)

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

    def test_old_consent_requires_accepting_updated_disclosure(self) -> None:
        with db.connect() as connection:
            connection.execute(
                "INSERT INTO consent (scope, version, granted_at, purpose) VALUES (?, ?, ?, ?)",
                ("local_data_and_market_lookup", "1.0", "2024-01-01", "Old ticker-only disclosure"),
            )
        server = ThreadingHTTPServer(("127.0.0.1", 0), LedgerlineHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with self.assertRaises(HTTPError) as raised:
                urlopen(f"http://127.0.0.1:{server.server_port}/api/holdings")
            self.assertEqual(raised.exception.code, 403)
            self.assertIn("updated local data consent", json.load(raised.exception)["detail"])
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_pdf_import_creates_selected_local_account(self) -> None:
        server = ThreadingHTTPServer(("127.0.0.1", 0), LedgerlineHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base_url = f"http://127.0.0.1:{server.server_port}"
        try:
            request = Request(
                f"{base_url}/api/consent",
                data=json.dumps({"accepted": True, "version": CONSENT_VERSION}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urlopen(request) as response:
                self.assertEqual(response.status, 200)

            boundary = "ledgerline-test-boundary"
            body = b"".join([
                f"--{boundary}\r\nContent-Disposition: form-data; name=\"pdf_account_name\"\r\n\r\nCard account\r\n".encode(),
                f"--{boundary}\r\nContent-Disposition: form-data; name=\"pdf_account_type\"\r\n\r\ndebt\r\n".encode(),
                f"--{boundary}\r\nContent-Disposition: form-data; name=\"pdf_password\"\r\n\r\nlocal-test-password\r\n".encode(),
                f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"statement.pdf\"\r\nContent-Type: application/pdf\r\n\r\n".encode(),
                _pdf_with_text("01/15/2025 GROCERY MARKET -12.34", "local-test-password"),
                f"\r\n--{boundary}--\r\n".encode(),
            ])
            request = Request(
                f"{base_url}/api/import",
                data=body,
                headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
                method="POST",
            )
            with urlopen(request) as response:
                result = json.load(response)
            self.assertEqual(result["imported"], 1)
            with db.connect() as connection:
                account = connection.execute("SELECT name, kind, balance FROM accounts").fetchone()
                self.assertEqual(tuple(account), ("Card account", "debt", 12.34))
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_portfolio_review_endpoint_uses_saved_tickers_after_consent(self) -> None:
        with db.connect() as connection:
            connection.executemany(
                "INSERT INTO holdings (ticker, quantity, cost_basis, expense_ratio, updated_at) VALUES (?, ?, ?, ?, ?)",
                [
                    ("BND", 2, 20, 0.0003, date.today().isoformat()),
                    ("VTI", 1, 0, None, date.today().isoformat()),
                ],
            )
        history_by_ticker = {
            ticker: [
                {"date": f"2024-01-0{day}", "close": close}
                for day, close in enumerate(prices, start=1)
            ]
            for ticker, prices in {"BND": [10, 11, 12], "VTI": [20, 21, 22]}.items()
        }
        server = ThreadingHTTPServer(("127.0.0.1", 0), LedgerlineHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base_url = f"http://127.0.0.1:{server.server_port}"
        try:
            consent_request = Request(
                f"{base_url}/api/consent",
                data=json.dumps({"accepted": True, "version": CONSENT_VERSION}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urlopen(consent_request) as response:
                self.assertEqual(response.status, 200)

            with patch(
                "ledgerline.server._parse_market_history",
                side_effect=lambda ticker: (history_by_ticker[ticker], "test"),
            ) as market_history:
                request = Request(f"{base_url}/api/portfolio/review", data=b"", method="POST")
                with urlopen(request) as response:
                    report = json.load(response)
            self.assertEqual(report["priced_count"], 2)
            self.assertEqual(report["holding_count"], 2)
            self.assertEqual(
                {call.args[0] for call in market_history.call_args_list},
                {"BND", "VTI"},
            )
            with patch("ledgerline.server._parse_market_history", side_effect=AssertionError("unexpected network lookup")):
                with urlopen(f"{base_url}/api/portfolio") as response:
                    saved = json.load(response)
            self.assertEqual(saved["report"]["market_value"], 46)
            self.assertEqual(saved["report"]["oldest_price_as_of"], "2024-01-03")
            self.assertTrue(any(item["title"] == "Prices are stale" for item in saved["insights"]))
            self.assertEqual(saved["allocations"], [])

            request = Request(
                f"{base_url}/api/portfolio/targets",
                data=json.dumps({"targets": {"BND": 60, "VTI": 40}}).encode(),
                headers={"Content-Type": "application/json"}, method="PUT",
            )
            with urlopen(request) as response:
                self.assertEqual(json.load(response)["targets"], {"BND": 60, "VTI": 40})
            request = Request(
                f"{base_url}/api/portfolio/targets",
                data=json.dumps({"targets": {"BND": 60, "VTI": 39.99}}).encode(),
                headers={"Content-Type": "application/json"}, method="PUT",
            )
            with self.assertRaises(HTTPError) as raised:
                urlopen(request)
            self.assertEqual(raised.exception.code, 400)
            raised.exception.close()
            request = Request(
                f"{base_url}/api/portfolio/targets",
                data=json.dumps({"targets": {"BND": 60.001, "VTI": 39.999}}).encode(),
                headers={"Content-Type": "application/json"}, method="PUT",
            )
            with self.assertRaises(HTTPError) as raised:
                urlopen(request)
            self.assertEqual(raised.exception.code, 400)
            raised.exception.close()
            with urlopen(f"{base_url}/api/portfolio") as response:
                self.assertEqual(json.load(response)["targets"], {"BND": 60, "VTI": 40})

            request = Request(
                f"{base_url}/api/holdings",
                data=json.dumps({"ticker": "BND", "quantity": 3.1234, "cost_basis": 20, "expense_ratio": 0.0003}).encode(),
                headers={"Content-Type": "application/json"}, method="PUT",
            )
            with urlopen(request) as response:
                updated = json.load(response)
            self.assertEqual(updated["quantity"], 3.1234)
            self.assertEqual(updated["expense_ratio"], 0.0003)
            with urlopen(f"{base_url}/api/portfolio") as response:
                self.assertIsNone(json.load(response)["report"])
            with urlopen(f"{base_url}/api/data/export") as response:
                exported = json.load(response)
            self.assertEqual(len(exported["portfolio_targets"]), 2)
            self.assertEqual(exported["portfolio_snapshot"], [])
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_dashboard_drift_and_missing_price_suppression(self) -> None:
        today = date.today()
        history = [
            {"date": (today - timedelta(days=2 - index)).isoformat(), "close": 100}
            for index in range(3)
        ]
        holdings = [
            {"ticker": "BND", "quantity": 4, "cost_basis": 300, "expense_ratio": None},
            {"ticker": "VTI", "quantity": 6, "cost_basis": 500, "expense_ratio": None},
        ]
        with db.connect() as connection:
            connection.executemany(
                "INSERT INTO holdings (ticker, quantity, cost_basis, expense_ratio, updated_at) VALUES (?, ?, ?, ?, ?)",
                [(item["ticker"], item["quantity"], item["cost_basis"], None, today.isoformat()) for item in holdings],
            )
            connection.executemany(
                "INSERT INTO portfolio_targets (ticker, target_percent) VALUES (?, ?)",
                [("BND", 30), ("VTI", 70)],
            )
            report = _portfolio_review(holdings, {"BND": history, "VTI": history}, {})
            connection.execute("INSERT INTO portfolio_snapshot VALUES (1, ?)", (json.dumps(report),))
            result = _portfolio_dashboard(connection)
            bnd = next(item for item in result["allocations"] if item["ticker"] == "BND")
            self.assertAlmostEqual(bnd["drift"], 0.1)
            self.assertEqual(bnd["target_value"], 300)
            self.assertEqual(bnd["difference"], -100)
            self.assertIn("10.0 percentage points above", result["insights"][0]["detail"])

            connection.execute("UPDATE portfolio_targets SET target_percent = 39 WHERE ticker = 'BND'")
            connection.execute("UPDATE portfolio_targets SET target_percent = 61 WHERE ticker = 'VTI'")
            result = _portfolio_dashboard(connection)
            self.assertTrue(any("1.0 percentage points above" in item["detail"] for item in result["insights"]))

            report = _portfolio_review(holdings, {"BND": history}, {"VTI": "Unavailable"})
            connection.execute("UPDATE portfolio_snapshot SET report_json = ?", (json.dumps(report),))
            result = _portfolio_dashboard(connection)
            self.assertEqual(result["allocations"], [])
            self.assertEqual(result["insights"][0]["title"], "Prices unavailable")
            clear_local_data(connection)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM portfolio_snapshot").fetchone()[0], 0)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM portfolio_targets").fetchone()[0], 0)

    def test_research_aligns_dates_and_reports_fee_coverage(self) -> None:
        with db.connect() as connection:
            connection.executemany(
                "INSERT INTO holdings (ticker, quantity, cost_basis, expense_ratio, updated_at) VALUES (?, ?, ?, ?, ?)",
                [("BND", 1, 0, 0.01, "2024-01-01"), ("VTI", 1, 0, None, "2024-01-01")],
            )
            connection.execute(
                "INSERT INTO consent (scope, version, granted_at, purpose) VALUES (?, ?, ?, ?)",
                ("local_data_and_market_lookup", CONSENT_VERSION, "2024-01-01", "Test"),
            )
        dates = ["2024-01-01", "2024-01-02", "2024-01-03", "2024-01-04"]
        histories = {
            "AAA": [{"date": day, "close": value} for day, value in zip(dates, [100, 130, 110, 121])],
            "SPY": [{"date": dates[i], "close": value} for i, value in [(0, 50), (2, 55), (3, 66)]],
            "BND": [{"date": dates[i], "close": value} for i, value in [(0, 50), (2, 55), (3, 66)]],
            "VTI": [{"date": day, "close": value} for day, value in zip(dates, [60, 65, 70, 99])],
        }
        server = ThreadingHTTPServer(("127.0.0.1", 0), LedgerlineHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with patch("ledgerline.server._parse_market_history", side_effect=lambda ticker: (histories[ticker], "test")):
                with urlopen(f"http://127.0.0.1:{server.server_port}/api/research/AAA?horizon_years=1&proposed_amount=100") as response:
                    report = json.load(response)
            aligned = ([100, 110, 121], [50, 55, 66])
            self.assertAlmostEqual(report["beta_vs_spy"], portfolio_beta(*aligned))
            self.assertAlmostEqual(report["portfolio"]["correlation_with_recorded_holdings"]["BND"], correlation(*aligned))
            self.assertAlmostEqual(report["portfolio"]["blended_expense_ratio"], 0.01)
            self.assertAlmostEqual(report["portfolio"]["fee_coverage"], 66 / 165)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == "__main__":
    unittest.main()
