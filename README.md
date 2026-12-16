# Ledgerline

Ledgerline is a local-only personal finance workspace. It supports manually imported transactions, budget and goal planning, cash-flow scenarios, alerts, and educational investment research. It does not connect to banks, move money, or place trades.

## Run locally

Requirements: Python 3.10 or later and the Python package listed in `requirements.txt`. No npm packages, cloud account, or API keys are required.

From this folder, run:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m ledgerline.server
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000). Stop the app with Ctrl+C. The server binds to loopback only; do not expose it to your network or the internet. Set `LEDGERLINE_PORT` if port 8000 is occupied.

Run the local tests with:

```sh
python3 -m unittest discover -s tests -v
```

## Importing transactions

On the Transactions page, import CSV, OFX, QFX, or text-based PDF statements. PDF extraction runs locally and supports transaction rows with a date, description, and explicitly signed amount on one line. Enter the PDF password in the import form when needed; it is used only for that import and is not saved. Scanned PDFs, unsigned or ambiguous amounts, and layouts that split a transaction across lines are not supported; use CSV or OFX/QFX for those statements. Choose a PDF account name and type during import, or leave the name blank to use “Imported account.”

CSV imports accept these columns:

| Column | Required | Notes |
|---|---|---|
| `date` | Yes | `YYYY-MM-DD`, `MM/DD/YYYY`, or OFX date format |
| `amount` | Yes* | Expenses negative, income positive; USD |
| `merchant` | Yes | `description` and `payee` aliases are accepted |
| `account` | No | Defaults to “Imported account” |
| `account_type` | No | `cash`, `investment`, or `debt` |
| `category` | No | One of Ledgerline's listed categories |
| `debit`, `credit` | Alternative | Used if there is no `amount` column |

Use the downloadable CSV header template as a starting point. Imports are limited to 10 MB and 50,000 transactions. Re-imports skip matching rows. The account balance initially reflects the net of imported rows; reconcile it in Data & settings with a current statement balance. Debt balances should be entered as positive amounts owed. For payoff comparisons, enter each debt's APR as a percent and its minimum payment in Data & settings. Review categories and correct low-confidence entries; corrections teach a local merchant rule.

Only import files you trust. Imports do not include an authenticated bank connection or a complete opening-balance reconciliation.

## Local data and privacy

- The SQLite database is stored at `~/.ledgerline/ledgerline.sqlite3` (override its directory with `LEDGERLINE_HOME`).
- Ledgerline sets the data directory to owner-only access and the main database file to owner read/write where supported by the operating system. The database is **not encrypted at rest**.
- The app has no user account, cloud sync, telemetry, bank credentials, or model-training workflow. Keep your computer account and disk protected.
- A versioned consent screen explains local storage and optional market-data lookups. Data & settings supports a JSON export and an explicit, confirmed delete-all flow with a receipt.
- The HTTP server only listens on `127.0.0.1`, rejects other Host/origin values, and does not log request content.
- Investment reports contact Stooq, with Yahoo as a fallback, only after you explicitly request an analysis or portfolio review. The requested ticker, SPY benchmark, and/or saved holding ticker symbols may be sent for delayed daily closing-price history; quantities, cost basis, transactions, and balances remain local. Source availability, delay, completeness, and licensing terms are not guaranteed. Verify the source terms for your intended use.

## What is included

- Dashboard with account net worth, month-to-date cash flow, category spending, recurring monthly items, notices, and a 90-day P10/P50/P90 cash-flow range.
- Rule-based transaction categories and corrections saved as local merchant rules.
- Category budgets and threshold notices.
- Emergency fund, debt payoff, major purchase, and custom goals with simple contribution-based timelines.
- Debt avalanche/snowball comparison using manually entered balances, APRs, and minimum payments.
- Saved what-if scenarios for income, rent, spending, and goal contributions; saved scenarios can be replayed against current inputs.
- Stock/ETF daily-price research with historical CAGR, volatility, drawdown, Sharpe/Sortino, beta to SPY, and a daily-return bootstrap range.
- An explicit current-portfolio review with current position values and weights, price coverage, known-basis gain/loss, estimated entered fund fees, approximate ticker-based asset mix, historical risk metrics, and correlations. It does not analyze ETF constituent overlap or actual account-level performance.
- A portfolio landing page showing the last locally saved price review, its price-date range, holdings, data-quality notices, and user-entered holding allocation targets. Targets must cover all recorded holdings and sum to 100%; differences of at least one percentage point are highlighted for review. Allocation comparisons are withheld when a holding is unpriced or its latest price is more than 14 days old. Editing holdings invalidates the saved review and requires a fresh lookup.
- Saved research snapshots with model/data dates, assumptions, profile snapshot, and input hash.
- Local account balance correction, export, and delete controls.

## Important limitations

Ledgerline is an individual-use prototype, not a financial, investment, or tax adviser. It provides no trade or money-movement actions. Forecasts are experimental, use only the history you import, and are not calibrated or backtested against your personal outcomes. Sparse histories get wider ranges; stale data is labeled, and balance alerts are suppressed for stale forecasts. Recurring-item detection is heuristic.

The local MVP does not include bank aggregation, general-purpose or scanned-PDF statement extraction, licensed fundamentals/valuation feeds, company revenue/margin trends, analyst expectations, factor/sector data, ETF constituent overlap, recommended allocations, regulatory review, production monitoring, or a validated model card. Investment scenario ranges resample historical daily returns independently; they are illustrative, not forecasts, and do not account for changing fundamentals, market regimes, fees, or taxes. Portfolio values depend on delayed public data, and unpriced holdings are identified rather than silently valued at zero. No investment output is a recommendation.

User-entered holding targets are comparisons, not suggested or optimized allocations; they do not include unrecorded cash or tax lots. Saved portfolio reviews do not refresh automatically. Account balances and recorded holdings are separate and are not reconciled; do not add them together as if they were distinct assets.

Earlier versions rounded entered holding quantities and expense ratios to two decimal places. Check and re-enter those values if needed. Older saved research reports may also contain misaligned correlations or fee estimates that treat missing fees as zero; rerun the analysis to use the corrected calculations.

For budgeting suggestions, Ledgerline compares current category spending with the median of the previous six complete calendar months, only when enough history exists. Suggestions are based on your own history, not peer benchmarks.

## Architecture

- `ledgerline/server.py`: dependency-free HTTP API and static web server; loopback-only.
- `ledgerline/db.py`: SQLite schema, permissions, and local data path.
- `ledgerline/quant.py`: versioned, deterministic quantitative calculations.
- `web/`: responsive, keyboard-accessible browser UI; no external JavaScript or CSS assets.
- `tests/`: standard-library unit and HTTP integration tests using a temporary database.

The browser UI intentionally uses native JavaScript so Ledgerline remains runnable without package installation or an external frontend build service.
