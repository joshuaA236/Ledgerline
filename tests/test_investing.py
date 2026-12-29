from __future__ import annotations

import json
import ssl
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))

from synthetic_market import business_days, seed_prices, synthetic_histories  # noqa: E402

from ledgerline import db, engine, invest_api, investor_profile, market, universe  # noqa: E402
from ledgerline.common import RequestError  # noqa: E402
from ledgerline.recommend import contribution_only_plan  # noqa: E402
from ledgerline.server import CONSENT_VERSION, LedgerlineHandler, clear_local_data  # noqa: E402

COMPLETE_PROFILE = {"horizon_years": 15, "risk_tolerance": "moderate", "objective": "balanced", "monthly_contribution": 500}


def _returns(seed: int = 1, days: int = 1500) -> np.ndarray:
    rng = np.random.default_rng(seed)
    market = rng.normal(0.0004, 0.01, days)
    return np.column_stack([
        market + rng.normal(0, 0.004, days), 1.2 * market + rng.normal(0, 0.006, days),
        rng.normal(0.0002, 0.003, days), 0.7 * market + rng.normal(0.0001, 0.008, days),
    ])


class MarketDataTests(unittest.TestCase):
    def test_monthly_bars_are_not_accepted_as_daily_history(self) -> None:
        monthly = [{"date": f"{2010 + i // 12}-{i % 12 + 1:02d}-01", "close": 1.0} for i in range(60)]
        daily = [{"date": d.isoformat(), "close": 1.0} for d in business_days(60)]
        self.assertFalse(market._is_daily(monthly))
        self.assertTrue(market._is_daily(daily))

    def test_certificate_failures_are_reported_with_a_fix(self) -> None:
        with patch("ledgerline.market.urlopen", side_effect=URLError(ssl.SSLCertVerificationError("unable to get local issuer certificate"))):
            with self.assertRaisesRegex(RequestError, "certificate"):
                market._yahoo("SPY", "10y")
            # The fallback provider must not turn a certificate problem into a misleading result.
            self.assertEqual(market._stooq("SPY")[0], [])

    def test_full_history_uses_explicit_dates_and_parses_adjusted_prices(self) -> None:
        payload = {"chart": {"result": [{"timestamp": [1_700_000_000 + 86_400 * i for i in range(40)], "indicators": {
            "quote": [{"open": [10.0] * 40, "high": [11.0] * 40, "low": [9.0] * 40, "close": [10.5] * 39 + [None], "volume": [1000] * 40}],
            "adjclose": [{"adjclose": [9.5] * 40}]}}]}}
        seen = []

        def fake_open(request, timeout, limit):
            seen.append(request.full_url)
            return json.dumps(payload).encode(), "Mon, 01 Jan 2026 00:00:00 GMT"

        with patch("ledgerline.market._open", side_effect=fake_open):
            history, _ = market._yahoo("SPY", "max")
        self.assertIn("period1=", seen[0])
        self.assertNotIn("range=max", seen[0])
        self.assertEqual(len(history), 39)
        self.assertEqual((history[0]["close"], history[0]["adj_close"], history[0]["open"], history[0]["volume"]), (10.5, 9.5, 10.0, 1000.0))


class EngineTests(unittest.TestCase):
    def test_shrinkage_covariance_is_positive_definite(self) -> None:
        cov, shrink = engine.annual_covariance(_returns())
        self.assertTrue(0 <= shrink <= 1)
        self.assertGreater(np.linalg.eigvalsh(cov).min(), 0)
        self.assertGreater(engine.ledoit_wolf(_returns()[:40])[1], engine.ledoit_wolf(_returns())[1])

    def test_optimizers_respect_limits_and_objectives(self) -> None:
        returns = _returns()
        cov, _ = engine.annual_covariance(returns)
        mu = np.array([0.065, 0.07, 0.043, 0.065])
        lower, upper = np.zeros(4), np.full(4, 0.5)
        equal = np.full(4, 0.25)
        min_vol = engine.optimize(mu, cov, "min_vol", lower=lower, upper=upper)["weights"]
        self.assertAlmostEqual(min_vol.sum(), 1.0, places=6)
        self.assertLessEqual(min_vol.max(), 0.5 + 1e-6)
        self.assertLess(min_vol @ cov @ min_vol, equal @ cov @ equal)
        parity = engine.optimize(mu, cov, "risk_parity", lower=np.full(4, 0.01), upper=np.ones(4))["weights"]
        contributions = engine.risk_contributions(parity, cov)
        self.assertLess(contributions.max() - contributions.min(), 0.05)
        current = np.array([0.5, 0.5, 0, 0])
        capped = engine.optimize(mu, cov, "balanced", lower=lower, upper=upper, current=current, turnover_cap=0.1)["weights"]
        self.assertLessEqual(np.abs(capped - current).sum() / 2, 0.1 + 1e-4)
        group = np.array([[1.0, 1.0, 0.0, 1.0]])
        limited = engine.optimize(mu, cov, "max_sharpe", lower=lower, upper=np.ones(4), a_ub=group, b_ub=np.array([0.4]), rf=0.04)["weights"]
        self.assertLessEqual(limited[[0, 1, 3]].sum(), 0.4 + 1e-4)

    def test_impossible_limits_are_reported(self) -> None:
        cov, _ = engine.annual_covariance(_returns())
        with self.assertRaises(engine.OptimizationError):
            engine.optimize(np.full(4, 0.05), cov, "min_vol", lower=np.zeros(4), upper=np.full(4, 0.2))

    def test_frontier_is_ordered_and_feasible_samples_obey_limits(self) -> None:
        cov, _ = engine.annual_covariance(_returns())
        mu = np.array([0.065, 0.07, 0.043, 0.06])
        frontier = engine.efficient_frontier(mu, cov, lower=np.zeros(4), upper=np.full(4, 0.6), random_samples=50)
        vols = [p["volatility"] for p in frontier["curve"]]
        self.assertGreater(len(vols), 5)
        self.assertEqual(vols, sorted(vols))
        for sample in frontier["random"]:
            self.assertLessEqual(sample["weights"].max(), 0.6 + 1e-6)

    def test_simulation_bands_are_ordered_and_contributions_help(self) -> None:
        series = _returns()[:, 0] * 0.6
        base = dict(start_value=10_000, horizon_years=10, annual_return=0.06, annual_volatility=0.12, inflation=0.025,
                    method="bootstrap", daily_portfolio_returns=series)
        without = engine.simulate_growth(monthly_contribution=0, **base)
        funded = engine.simulate_growth(monthly_contribution=500, **base)
        for key in ("nominal", "real"):
            for month in (11, 59, 119):
                values = [funded[key][level][month] for level in ("p05", "p25", "p50", "p75", "p95")]
                self.assertEqual(values, sorted(values))
        self.assertGreater(funded["nominal"]["p50"][-1], without["nominal"]["p50"][-1])
        self.assertLess(funded["real"]["p50"][-1], funded["nominal"]["p50"][-1])
        self.assertEqual(engine.simulate_growth(monthly_contribution=500, **base)["nominal"], funded["nominal"])
        fallback = engine.simulate_growth(monthly_contribution=0, **{**base, "daily_portfolio_returns": series[:100]})
        self.assertEqual(fallback["method"], "gbm")
        self.assertTrue(fallback["notes"])

    def test_tail_measures(self) -> None:
        returns = np.array([-0.05] * 3 + [-0.02] * 7 + [0.001] * 90)
        var, cvar = engine.var_cvar(returns, 0.95)
        self.assertGreaterEqual(cvar, var)
        self.assertGreater(cvar, 0)

    def test_walk_forward_requires_history_and_reports_a_verdict(self) -> None:
        self.assertFalse(engine.walk_forward_evaluation(_returns()[:300, 0])["available"])
        result = engine.walk_forward_evaluation(_returns(days=1900)[:, 0], 0.04)
        self.assertTrue(result["available"])
        self.assertIn("Expanding historical mean (baseline)", result["return_models"])
        self.assertIn("verdict", result)
        self.assertTrue(0 <= result["interval_coverage"]["Empirical quantile interval"]["90%"]["observed"] <= 1)


class ProfileAndPlanTests(unittest.TestCase):
    def test_profile_validation_and_completeness(self) -> None:
        profile = investor_profile.normalize_profile({"horizon_years": "12", "risk_tolerance": "moderate", "excluded_tickers": "tsla, xom"})
        self.assertEqual(profile["excluded_tickers"], ["TSLA", "XOM"])
        status = investor_profile.completeness(profile)
        self.assertFalse(status["complete"])
        self.assertEqual(status["missing"], ["investment objective"])
        self.assertEqual(status["basis"], "illustrative")
        for bad in ({"risk_tolerance": "reckless"}, {"horizon_years": 200}, {"return_assumptions": {"nope": 5}}, {"max_position_pct": "x"}):
            with self.assertRaises(ValueError):
                investor_profile.normalize_profile(bad)

    def test_rules_change_with_profile(self) -> None:
        short = investor_profile.rules(investor_profile.normalize_profile({**COMPLETE_PROFILE, "horizon_years": 2}))
        long = investor_profile.rules(investor_profile.normalize_profile({**COMPLETE_PROFILE, "horizon_years": 20, "objective": "growth", "risk_tolerance": "aggressive"}))
        self.assertLess(short["equity_cap"], long["equity_cap"])
        etf_only = investor_profile.rules(investor_profile.normalize_profile({**COMPLETE_PROFILE, "instrument_preference": "etf_only"}))
        self.assertEqual(etf_only["stock_cap"], 0.0)
        self.assertTrue(all({"setting", "value", "effect"} <= set(item) for item in short["explanations"]))

    def test_contribution_only_plan_buys_underweights_and_never_sells(self) -> None:
        values = {"A": 6000.0, "B": 3000.0, "C": 1000.0}
        plan = contribution_only_plan(values, {"A": 0.4, "B": 0.3, "C": 0.2, "D": 0.1}, 2000.0, {"A": 50, "B": 20, "C": 10, "D": 5})
        self.assertAlmostEqual(sum(b["amount"] for b in plan["buys"]), 2000.0, places=1)
        self.assertNotIn("A", {b["ticker"] for b in plan["buys"]})
        self.assertLess(plan["remaining_drift"], plan["drift_before"])
        self.assertEqual(plan["residual_overweights"][0]["ticker"], "A")
        self.assertFalse(contribution_only_plan(values, {"A": 1.0}, 0.0, {})["available"])

    def test_number_parsing(self) -> None:
        self.assertEqual(invest_api.parse_number("2.5T"), 2.5e12)
        self.assertAlmostEqual(invest_api.parse_number("12%"), 0.12)
        self.assertIsNone(invest_api.parse_number("n/a"))
        with self.assertRaises(ValueError):
            invest_api.parse_number("abc")


class InvestingApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.temporary = tempfile.TemporaryDirectory()
        cls.original = (db.APP_DIR, db.DB_PATH)
        db.APP_DIR, db.DB_PATH = Path(cls.temporary.name), Path(cls.temporary.name) / "ledgerline.sqlite3"
        db.initialize()
        invest_api.reset_caches()
        with db.connect() as connection:
            histories = seed_prices(connection, list(universe.UNIVERSE))
            last = {t: points[-1]["close"] for t, points in histories.items()}
            for ticker, value in {"VOO": 45_000, "QQQ": 30_000, "SCHD": 15_000, "BND": 10_000}.items():
                connection.execute("INSERT INTO holdings (ticker, quantity, cost_basis, expense_ratio, updated_at) VALUES (?, ?, ?, ?, ?)",
                                   (ticker, value / last[ticker], value * 0.8, None, "2026-01-01"))
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), LedgerlineHandler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"
        cls.call("POST", "/api/consent", {"accepted": True, "version": CONSENT_VERSION})

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()
        db.APP_DIR, db.DB_PATH = cls.original
        invest_api.reset_caches()
        cls.temporary.cleanup()

    @classmethod
    def call(cls, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
        data = json.dumps(body).encode() if body is not None else (b"" if method in {"POST", "PUT"} else None)
        request = Request(cls.base + path, data=data, headers={"Content-Type": "application/json"}, method=method)
        try:
            with urlopen(request) as response:
                return response.status, json.load(response)
        except HTTPError as error:
            with error:
                return error.code, json.load(error)

    def set_profile(self, profile: dict | None) -> None:
        self.assertEqual(self.call("PUT", "/api/invest/profile", {"profile": profile or {}})[0], 200)

    def test_profile_endpoint_explains_rules_and_rejects_bad_input(self) -> None:
        self.set_profile({})
        status, payload = self.call("GET", "/api/invest/profile")
        self.assertEqual(status, 200)
        self.assertFalse(payload["status"]["complete"])
        self.assertTrue(payload["rules"])
        status, error = self.call("PUT", "/api/invest/profile", {"profile": {"risk_tolerance": "reckless"}})
        self.assertEqual(status, 400)
        self.assertIn("risk tolerance", error["detail"])

    def test_recommendations_are_computed_labeled_and_complete(self) -> None:
        self.set_profile({})
        status, bundle = self.call("GET", "/api/invest/recommendations?cash=1000")
        self.assertEqual(status, 200)
        run = bundle["run"]
        self.assertEqual(run["basis"], "illustrative")
        recommendations = run["recommendations"]
        self.assertTrue(recommendations)
        required = {"ticker", "name", "category", "price", "price_date", "thesis", "evidence", "valuation_note", "risk", "performance_context",
                    "diversification_impact", "disadvantages", "evidence_quality", "suggested_range", "suggested_value", "distribution",
                    "selection_reason", "basis"}
        for item in recommendations:
            self.assertTrue(required <= set(item), required - set(item))
            self.assertIn(item["category"], {"Consider adding", "Consider increasing", "Consider reducing", "Consider replacing", "Hold / monitor"})
            self.assertIn("illustrative", item["basis"].lower())
        optimized = run["comparison"]["optimized"]
        self.assertAlmostEqual(sum(a["weight"] for a in optimized["allocations"]), 1.0, places=3)
        for allocation in optimized["allocations"]:
            self.assertAlmostEqual(allocation["value"], allocation["weight"] * run["total_investable"], places=2)
        self.assertTrue(any(not r["held"] and r["suggested_weight"] >= 0.02 for r in recommendations))
        for key in ("current", "optimized", "conservative", "aggressive"):
            self.assertIn(key, run["comparison"])
        self.assertLess(run["comparison"]["conservative"]["metrics"]["volatility"], run["comparison"]["aggressive"]["metrics"]["volatility"])
        self.assertLessEqual(optimized["turnover"], run["turnover_cap"] + 1e-3)
        self.assertTrue(run["frontier"]["curve"])
        full = run["rebalancing"]["full"]
        self.assertAlmostEqual(sum(t["amount"] for t in full["trades"]), 1000.0, delta=5.0)
        self.assertIn("cannot be calculated reliably", full["tax"]["note"])
        self.assertAlmostEqual(sum(b["amount"] for b in run["rebalancing"]["contribution_only"]["buys"]), 1000.0, delta=1.0)

    def test_profile_changes_the_allocation_and_labels_personalized(self) -> None:
        self.set_profile({**COMPLETE_PROFILE, "risk_tolerance": "conservative", "horizon_years": 4})
        _, conservative = self.call("GET", "/api/invest/recommendations?cash=0")
        self.set_profile({**COMPLETE_PROFILE, "risk_tolerance": "aggressive", "objective": "growth", "horizon_years": 25})
        _, aggressive = self.call("GET", "/api/invest/recommendations?cash=0")
        low, high = conservative["run"], aggressive["run"]
        self.assertEqual(low["basis"], "personalized")
        self.assertLess(low["comparison"]["optimized"]["equity_share"], high["comparison"]["optimized"]["equity_share"])
        self.assertLess(low["comparison"]["optimized"]["metrics"]["volatility"], high["comparison"]["optimized"]["metrics"]["volatility"])
        self.assertTrue(all("illustrative" not in r["basis"].lower() for r in low["recommendations"]))

    def test_restrictions_remove_candidates(self) -> None:
        self.set_profile({**COMPLETE_PROFILE, "excluded_tickers": "AGG, VXUS, VEA"})
        _, bundle = self.call("GET", "/api/invest/recommendations?cash=0")
        self.assertFalse({r["ticker"] for r in bundle["run"]["recommendations"]} & {"AGG", "VXUS", "VEA"})

    def test_health_findings_are_specific_and_prioritized(self) -> None:
        self.set_profile(COMPLETE_PROFILE)
        status, payload = self.call("GET", "/api/invest/health")
        self.assertEqual(status, 200)
        findings = payload["health"]["findings"]
        ids = {f["id"] for f in findings}
        self.assertIn("equity-limit", ids)
        self.assertTrue(any(i.startswith("overlap-") for i in ids))
        ranks = [{"high": 3, "medium": 2, "low": 1}[f["severity"]] for f in findings]
        self.assertEqual(ranks, sorted(ranks, reverse=True))
        equity = next(f for f in findings if f["id"] == "equity-limit")
        self.assertTrue(equity["evidence"] and equity["alternatives"] and equity["proposed_changes"])
        self.assertTrue(equity["impact"]["rows"])
        self.assertTrue(payload["actions"][0]["priority"].endswith("PRIORITY"))
        self.assertNotIn("Consider diversifying your portfolio", json.dumps(payload))

    def test_discover_filters_sort_and_separates_standalone_from_fit(self) -> None:
        self.set_profile(COMPLETE_PROFILE)
        status, result = self.call("GET", "/api/invest/discover?group=bond&sort=fit")
        self.assertEqual(status, 200)
        self.assertTrue(result["candidates"])
        self.assertTrue(all(c["group"] == "bond" and not c["held"] for c in result["candidates"]))
        scores = [c["fit"].get("score", -1) for c in result["candidates"]]
        self.assertEqual(scores, sorted(scores, reverse=True))
        first = result["candidates"][0]
        self.assertIn("standalone_score", first)
        self.assertIn("score", first["fit"])
        self.assertIsNone(first["factors"]["valuation"]["percentile"])
        self.assertTrue(all(c["improves"] for c in self.call("GET", "/api/invest/discover?improves_only=1")[1]["candidates"]))
        _, filtered = self.call("GET", "/api/invest/discover?pe_max=20")
        self.assertEqual(filtered["candidates"], [])
        self.assertGreater(filtered["excluded_for_missing_data"]["pe_max"], 0)
        self.assertEqual(self.call("GET", "/api/invest/discover?pe_max=abc")[0], 400)

    def test_imported_fundamentals_enable_valuation_factors_and_validate(self) -> None:
        self.set_profile(COMPLETE_PROFILE)
        header = "ticker,name,asset_type,pe_ratio,price_to_book,dividend_yield,revenue_growth,earnings_growth,profit_margin,return_on_equity,debt_to_equity,as_of\n"
        rows = "".join(f"{t},{t} Fund,etf,{14 + i},{2 + i / 10},{1 + i / 10}%,{i}%,{i}%,{10 + i}%,{12 + i}%,{0.5 + i / 10},2026-01-01\n"
                       for i, t in enumerate(["VXUS", "VEA", "VWO", "IEFA", "IEMG", "VGK", "AVUV", "VBR"]))
        status, result = self.call("POST", "/api/invest/import", {"kind": "profiles", "csv": header + rows})
        self.assertEqual((status, result["imported"]), (200, 8))
        _, discovered = self.call("GET", "/api/invest/discover?group=equity&asset_type=etf")
        vxus = next(c for c in discovered["candidates"] if c["ticker"] == "VXUS")
        self.assertIsNotNone(vxus["factors"]["valuation"]["percentile"])
        self.assertIsNotNone(vxus["factors"]["quality"]["percentile"])
        self.assertEqual(vxus["fundamentals"]["as_of"], "2026-01-01")
        status, error = self.call("POST", "/api/invest/import", {"kind": "profiles", "csv": "ticker,revenue_growth\nVXUS,45\n"})
        self.assertEqual(status, 400)
        self.assertIn("decimal", error["detail"])
        self.assertEqual(self.call("POST", "/api/invest/import", {"kind": "exposures", "csv": "fund,dimension,name,weight\nVOO,sector,Technology,0.7\nVOO,sector,Financials,0.6\n"})[0], 400)
        self.assertEqual(self.call("POST", "/api/invest/import", {"kind": "exposures", "csv": "fund,dimension,name,weight\nVOO,sector,Technology,30%\nVOO,sector,Financials,12%\n"})[0], 200)
        with db.connect() as connection:
            connection.execute("DELETE FROM security_profiles")
            connection.execute("DELETE FROM fund_exposures")
        invest_api.reset_caches()

    def test_portfolio_forecast_inputs_change_the_outcome(self) -> None:
        self.set_profile(COMPLETE_PROFILE)
        status, base = self.call("POST", "/api/invest/forecast/portfolio", {"horizon_years": 10, "monthly_contribution": 0})
        self.assertEqual(status, 200)
        funded = self.call("POST", "/api/invest/forecast/portfolio", {"horizon_years": 10, "monthly_contribution": 1000})[1]
        higher = self.call("POST", "/api/invest/forecast/portfolio", {"horizon_years": 10, "monthly_contribution": 0, "annual_return_pct": 9})[1]
        custom = self.call("POST", "/api/invest/forecast/portfolio", {"allocation": "custom", "weights": {"BND": 100}, "horizon_years": 10})[1]
        self.assertGreater(funded["nominal"]["p50"][-1], base["nominal"]["p50"][-1])
        self.assertGreater(higher["nominal"]["p50"][-1], base["nominal"]["p50"][-1])
        self.assertLess(custom["inputs"]["annual_volatility"], base["inputs"]["annual_volatility"])
        self.assertEqual([c["years"] for c in base["checkpoints"]], [1, 3, 5, 10])
        self.assertEqual(self.call("POST", "/api/invest/forecast/portfolio", {"horizon_years": 90})[0], 400)
        self.assertEqual(self.call("POST", "/api/invest/forecast/portfolio", {"allocation": "custom", "weights": {"ZZZZ": 100}})[0], 409)

    def test_ticker_forecast_has_candles_and_benchmark(self) -> None:
        status, result = self.call("GET", "/api/invest/forecast/ticker/VXUS?horizon_years=3&method=gbm")
        self.assertEqual(status, 200)
        self.assertEqual(len(result["candles"]), 180)
        self.assertEqual(result["comparison"]["benchmark"], "SPY")
        self.assertLess(result["forecast"]["percentiles"]["p05"][-1], result["forecast"]["percentiles"]["p95"][-1])
        self.assertEqual(self.call("GET", "/api/invest/forecast/ticker/NOPE")[0], 409)

    def test_scenarios_distinguish_replays_hypotheticals_and_forecasts(self) -> None:
        self.set_profile(COMPLETE_PROFILE)
        status, result = self.call("POST", "/api/invest/scenarios", {"shocks": {"equity_us": -30}})
        self.assertEqual(status, 200)
        covid = next(w for w in result["historical"] if w["id"] == "covid")
        gfc = next(w for w in result["historical"] if w["id"] == "gfc")
        self.assertTrue(covid["available"])
        self.assertFalse(gfc["available"])
        self.assertEqual(covid["type"], "Historical replay")
        decline = next(p for p in result["presets"] if p["id"] == "equity_decline")
        growth = next(p for p in result["presets"] if p["id"] == "strong_growth")
        self.assertLess(decline["portfolio_return"], 0)
        self.assertGreater(growth["portfolio_return"], 0)
        self.assertEqual(decline["type"], "User-defined hypothetical shock")
        self.assertLess(result["custom"]["portfolio_return"], 0)
        self.assertEqual(result["probabilistic"]["type"], "Probabilistic forecast")
        self.assertLess(self.call("POST", "/api/invest/scenarios", {"market_shock_pct": -20})[1]["custom"]["portfolio_return"], 0)

    def test_model_evaluation_compares_against_baseline(self) -> None:
        status, result = self.call("GET", "/api/invest/model-evaluation")
        self.assertEqual(status, 200)
        self.assertTrue(result["available"])
        self.assertIn("Expanding historical mean (baseline)", result["return_models"])
        self.assertIn("verdict", result)
        self.assertTrue(result["features_not_used"])

    def test_dashboard_and_portfolio_views_use_cached_data_only(self) -> None:
        self.set_profile(COMPLETE_PROFILE)
        with patch("ledgerline.market.fetch_history", side_effect=AssertionError("network used")):
            status, dashboard = self.call("GET", "/api/invest/dashboard")
            self.assertEqual(status, 200)
            portfolio = self.call("GET", "/api/invest/portfolio")[1]
            risk = self.call("GET", "/api/invest/risk")[1]
        self.assertAlmostEqual(dashboard["portfolio"]["total_value"], 100_000, delta=1)
        self.assertTrue(dashboard["health"]["top_actions"])
        self.assertTrue(dashboard["forecast"]["nominal"]["p50"])
        self.assertEqual(len(portfolio["holdings"]), 4)
        self.assertAlmostEqual(sum(h["weight"] for h in portfolio["holdings"]), 1.0, places=6)
        self.assertAlmostEqual(portfolio["known_gain_loss"], 20_000, delta=1)
        self.assertEqual(len(risk["correlation"]["matrix"]), 4)
        self.assertGreaterEqual(risk["metrics"]["cvar_95_1d"], risk["metrics"]["var_95_1d"] - 1e-12)

    def test_same_ticker_positions_are_separate_and_aggregate_in_portfolio(self) -> None:
        with db.connect() as connection:
            original = [
                dict(row) for row in connection.execute("SELECT * FROM holdings WHERE ticker = 'VTI'")
            ]
            original_target = connection.execute(
                "SELECT target_percent FROM portfolio_targets WHERE ticker = 'VTI'"
            ).fetchone()
            connection.execute("DELETE FROM holdings WHERE ticker = 'VTI'")
            connection.execute("DELETE FROM portfolio_targets WHERE ticker = 'VTI'")
            price = connection.execute(
                "SELECT close FROM price_cache WHERE ticker = 'VTI' ORDER BY date DESC LIMIT 1"
            ).fetchone()[0]
        invest_api.reset_caches()
        before = self.call("GET", "/api/invest/portfolio")[1]["total_value"]
        try:
            for account_type, quantity, basis in (("personal", 1, 100), ("roth_ira", 2, 250)):
                status, saved = self.call("PUT", "/api/holdings", {
                    "ticker": "VTI", "account_type": account_type, "quantity": quantity,
                    "cost_basis": basis, "expense_ratio": None,
                })
                self.assertEqual(status, 200)
                self.assertEqual(saved["account_type"], account_type)

            rows = self.call("GET", "/api/holdings")[1]
            vti = [row for row in rows if row["ticker"] == "VTI"]
            self.assertEqual({row["account_type"] for row in vti}, {"personal", "roth_ira"})
            self.assertEqual({row["quantity"] for row in vti}, {1, 2})

            portfolio = self.call("GET", "/api/invest/portfolio")[1]
            self.assertEqual(portfolio["holding_count"], 6)
            self.assertAlmostEqual(portfolio["total_value"], before + 3 * price, places=2)
            vti_positions = [row for row in portfolio["holdings"] if row["ticker"] == "VTI"]
            self.assertEqual({row["account_type"] for row in vti_positions}, {"personal", "roth_ira"})
            self.assertAlmostEqual(sum(row["weight"] for row in vti_positions), 3 * price / portfolio["total_value"], places=6)
            by_account = {row["name"]: row["value"] for row in portfolio["by_account"]}
            self.assertAlmostEqual(by_account["Personal Investments (taxable)"], before + price, places=2)
            self.assertAlmostEqual(by_account["Roth IRA"], 2 * price, places=2)

            status, conflict = self.call("PUT", "/api/holdings", {
                "ticker": "VTI", "account_type": "roth_ira", "previous_account_type": "personal",
                "quantity": 1, "cost_basis": 100, "expense_ratio": None,
            })
            self.assertEqual(status, 409)
            self.assertIn("already has a holding", conflict["detail"])

            status, updated = self.call("PUT", "/api/holdings", {
                "ticker": "VTI", "account_type": "401k", "previous_account_type": "personal",
                "quantity": 1, "cost_basis": 100, "expense_ratio": None,
            })
            self.assertEqual(status, 200)
            self.assertEqual(updated["account_type"], "401k")
            self.assertEqual(self.call("DELETE", "/api/holdings/VTI/401k")[0], 200)
            remaining = [row for row in self.call("GET", "/api/holdings")[1] if row["ticker"] == "VTI"]
            self.assertEqual([(row["account_type"], row["quantity"]) for row in remaining], [("roth_ira", 2.0)])
        finally:
            with db.connect() as connection:
                connection.execute("DELETE FROM holdings WHERE ticker = 'VTI'")
                connection.execute("DELETE FROM portfolio_targets WHERE ticker = 'VTI'")
                connection.executemany(
                    "INSERT INTO holdings (ticker, account_type, quantity, cost_basis, expense_ratio, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    [
                        (row["ticker"], row["account_type"], row["quantity"], row["cost_basis"], row["expense_ratio"], row["updated_at"])
                        for row in original
                    ],
                )
                if original_target:
                    connection.execute("INSERT INTO portfolio_targets VALUES ('VTI', ?)", (original_target[0],))
            invest_api.reset_caches()

    def test_refresh_stores_prices_and_records_failures(self) -> None:
        histories = synthetic_histories(["SPY"], days=400, seed=3)

        def fake(ticker: str, range_: str = "10y") -> dict:
            if ticker == "BADX":
                raise RequestError(404, "No delayed price history was found for BADX.")
            return {"history": histories["SPY"], "retrieved": "test", "source": "Yahoo"}

        with patch("ledgerline.market.fetch_history", side_effect=fake):
            status, result = self.call("POST", "/api/invest/refresh", {"scope": "tickers", "tickers": ["spy", "BADX"]})
        self.assertEqual(status, 200)
        self.assertEqual(result["refreshed"], ["SPY"])
        self.assertIn("BADX", result["failed"])
        row = next(r for r in self.call("GET", "/api/invest/data-status")[1]["tickers"] if r["ticker"] == "SPY")
        self.assertEqual(row["source"], "Yahoo")
        with db.connect() as connection:
            seed_prices(connection, ["SPY"])
        invest_api.reset_caches()

    def test_unprofiled_watchlist_tickers_match_the_stock_filter(self) -> None:
        with db.connect() as connection:
            seed_prices(connection, ["AAPL"])
        invest_api.reset_caches()
        self.assertEqual(self.call("POST", "/api/invest/watchlist", {"ticker": "AAPL"})[0], 200)
        try:
            _, result = self.call("GET", "/api/invest/discover?asset_type=stock")
            aapl = next(c for c in result["candidates"] if c["ticker"] == "AAPL")
            self.assertEqual(aapl["asset_type"], "unknown")
            self.assertIsNone(aapl["factors"]["valuation"]["percentile"])
            self.assertFalse(any(c["ticker"] == "AAPL" for c in self.call("GET", "/api/invest/discover?asset_type=etf")[1]["candidates"]))
        finally:
            self.call("DELETE", "/api/invest/watchlist/AAPL")
            with db.connect() as connection:
                connection.execute("DELETE FROM price_cache WHERE ticker = 'AAPL'")
                connection.execute("DELETE FROM price_meta WHERE ticker = 'AAPL'")
            invest_api.reset_caches()

    def test_watchlist_and_objective_validation(self) -> None:
        self.assertEqual(self.call("POST", "/api/invest/watchlist", {"ticker": "bad ticker!"})[0], 400)
        self.assertEqual(self.call("POST", "/api/invest/watchlist", {"ticker": "avuv"})[1]["ticker"], "AVUV")
        self.assertEqual(self.call("DELETE", "/api/invest/watchlist/AVUV")[0], 200)
        self.assertEqual(self.call("DELETE", "/api/invest/watchlist/AVUV")[0], 404)
        self.assertEqual(self.call("POST", "/api/invest/optimize", {"objective": "magic"})[0], 400)

    def test_objectives_change_the_result(self) -> None:
        self.set_profile({**COMPLETE_PROFILE, "max_turnover_pct": 100})
        min_vol = self.call("POST", "/api/invest/optimize", {"objective": "min_vol", "cash": 0})[1]["run"]
        sharpe = self.call("POST", "/api/invest/optimize", {"objective": "max_sharpe", "cash": 0})[1]["run"]
        self.assertLessEqual(min_vol["comparison"]["optimized"]["metrics"]["volatility"], sharpe["comparison"]["optimized"]["metrics"]["volatility"] + 1e-6)
        turnover = self.call("POST", "/api/invest/optimize", {"objective": "min_turnover", "cash": 0})[1]["run"]
        self.assertLess(turnover["comparison"]["optimized"]["metrics"]["volatility"], turnover["comparison"]["current"]["metrics"]["volatility"])

    def test_zzz_delete_all_data_clears_investing_tables(self) -> None:
        with db.connect() as connection:
            connection.execute("INSERT OR REPLACE INTO watchlist VALUES ('VTI', 'x')")
            clear_local_data(connection)
            for table in ("price_cache", "price_meta", "investment_profile", "watchlist", "security_profiles", "fund_exposures", "analysis_runs", "holdings"):
                self.assertEqual(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0, table)


if __name__ == "__main__":
    unittest.main()
