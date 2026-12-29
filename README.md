# Ledgerline

Ledgerline is a local investment research and portfolio decision-support workspace. It analyzes the holdings you enter, screens a built-in ETF universe plus tickers you add, proposes constrained allocations, and simulates possible outcomes. Budgeting, transactions, goals, debt payoff and cash-flow scenarios remain available under **Financial Planning**. The interface and database run on your computer; the internet is used only when you explicitly refresh market data or run research.

**Ledgerline is an individual-use prototype, not a financial, investment, or tax adviser.** Its suggestions are model output built from historical prices and editable assumptions; they can be wrong and are labeled *illustrative* until your investment profile is complete. It does not connect to financial accounts, place trades, or move money.

## Investment workspace

Navigation: **Dashboard, My Portfolio, Discover Investments, Recommendations, Portfolio Optimizer, Forecasting, Research, Financial Planning, Data & Settings.** Charts are dependency-free interactive SVG (tooltips, legends, keyboard support and a data table for each).

- **Dashboard:** portfolio value and performance context, health findings, top opportunities, suggested allocation changes, a forecast fan chart, risk exposure and recent findings. Every figure carries a *Data*, *Estimate*, *Model suggestion* or *Simulation* badge.
- **My Portfolio:** holdings, day change, gain/loss on entered basis, allocation donuts by holding, asset class, region and sector (when data exists), your own optional targets.
- **Discover Investments:** screens a curated list of about 50 broad ETFs plus your watchlist and imported profiles. Standalone factor percentiles (valuation, quality, growth, momentum, risk, risk-adjusted return, dividend yield) and **portfolio fit** are ranked separately, with editable factor weights and filters. Valuation, quality, growth and income factors appear only for securities whose fundamentals you import; otherwise they are shown as unavailable.
- **Recommendations:** an Action Center of prioritized findings (concentration, overlapping or highly correlated holdings, equity above your profile limit, sector or region imbalance, unexpected risk contributions, restricted holdings, data-quality problems) with evidence, alternatives, proposed changes and before/after impact; per-security cards (add, increase, reduce, replace, hold, research further) with thesis, evidence, risks, evidence quality, suggested range, dollar amount and outcome distribution; contribution-only and full rebalancing plans with costs and a tax caveat.
- **Portfolio Optimizer:** shrinkage (Ledoit–Wolf) covariance and constrained optimization (balanced at your risk level, minimum volatility, maximum Sharpe, target risk, maximum diversification, risk parity, minimum turnover). Compares current, optimized, conservative and aggressive portfolios, with an interactive efficient frontier. Allocations come from the optimizer, not presets; ranges come from block-bootstrap resampling.
- **Forecasting:** portfolio growth with contributions, inflation and return assumptions (bootstrap, lognormal or regime-aware simulation); single-security candlestick and price-range forecasts versus a benchmark; a risk dashboard (rolling volatility, drawdown, VaR/CVaR, correlation heatmap, risk contributions); scenario analysis that keeps historical replays, user-defined shocks and probabilistic forecasts separate; and a walk-forward model evaluation against simple baselines.
- **Investment profile** (Recommendations or Data & Settings): horizon, risk tolerance, objective, contributions, liquidity, restrictions, stock/ETF and dividend/growth preferences, tax status, costs and return assumptions. Each setting's effect on the results is explained beside the form, and results update when you save.

### Data, assumptions and honest limits

- Prices are delayed daily bars from Yahoo (Stooq is a fallback), cached locally. Refreshing sends only ticker symbols. Python needs working HTTPS certificates; `certifi` is in `requirements.txt`.
- Expected returns are **editable planning assumptions by asset class**, blended with a small share (20% by default) of clipped historical returns. They are not forecasts.
- Fundamentals, sector and country look-through, and fund holdings are **not fetched**. Import your own CSVs in Data & Settings (templates provided); anything missing is marked unavailable and nothing is estimated.
- The machine-learning evaluation uses price-derived features only and typically shows no edge over the baseline, in which case Ledgerline says so and does not use it. Gradient boosting, quantile regression and macro or volume features are not included.
- Tax lots are not stored, so tax-aware execution cannot be calculated reliably. Transaction costs use only the commission and spread you enter.
- Analysis results are cached by a digest of your data and the model version; the cache is invalidated when either changes.

Run the test suite with `python -m unittest discover -s tests -v` (the investing tests use deterministic synthetic prices, no network).

## Run locally

Requirements: Python 3.10 or later and the Python dependency in `requirements.txt`. No npm packages, cloud account, or API keys are required.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m ledgerline.server
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000). Stop the server with Ctrl+C. Set `LEDGERLINE_PORT` before starting if port 8000 is in use. The server binds to `127.0.0.1` only; do not expose it to a network or the internet.

Run the test suite with:

```sh
python -m unittest discover -s tests -v
```

## Getting started

1. Review and accept the local-storage and market-lookup consent notice.
2. On **Investment research**, enter the ticker, account type, units owned, total cost basis, and optional expense ratio for each holding. The same ticker can be recorded separately in Personal Investments (taxable), a Roth IRA, and a 401(k). Add or correct cash, investment, and debt account balances under **Data & settings**.
3. On **Portfolio**, select **Refresh delayed prices** to request a review. The overview combines holdings across account types; use the account filter to focus the holdings table on one account. Allocation targets are set once per ticker across the combined portfolio.
4. On **Transactions**, import a supported statement and review its categories. Reconcile imported account balances with current statements.
5. Use **Budgets**, **Goals**, **Scenarios**, and **Overview** to explore the imported data. Import more recent statements and update manual balances as needed.

Portfolio holdings and account balances are independent records; Ledgerline does not reconcile them or automatically update account balances from securities prices. Existing holdings are migrated to Personal Investments (taxable), preserving their units, cost basis, expense ratio, and update time. The three account types are labels only: there is no account linking, custom label, or tax-aware execution.

## Features

### Portfolio

The Portfolio landing page opens with the last locally saved portfolio review, without automatically contacting a market-data provider. If no review exists, it shows the holdings entered so far and prompts you to refresh prices.

After an explicit refresh, the page shows:

- **Priced holdings value:** the sum of available delayed closing prices multiplied by entered units, and the number of holdings priced. Positions without prices are excluded, not valued at zero; this is not necessarily the complete portfolio value.
- **Unrealized gain or loss on entered basis:** market value minus total cost basis, only for priced positions with a positive entered basis and quantity. The basis-coverage percentage is the share of priced value with known basis. This is not a tax calculation or a personal rate of return.
- **Largest position:** its share of the priced portfolio.
- **Historical volatility:** a proxy calculated using today's quantities over shared historical prices; the landing page displays it only with at least 64 shared price observations. It is not actual account performance.
- **Holdings table:** ticker, units, latest available price, position value, weight, known gain or loss, and the price date. Dates can differ by holding.
- **Account grouping:** each holding retains its account type, and the portfolio view can filter the holdings table by account while keeping totals and charts combined across accounts. Repeated tickers remain separate positions; security-level allocations and analyses combine their exposure.
- **Approximate asset mix:** a chart using a small built-in ticker classification. BND, SCHD, VOO, VTI, VTIP, and VXUS have predefined labels; other symbols appear as **Unclassified**. It is not fund look-through or sector analysis.

#### User-defined targets and insights

Enter a percentage for every recorded ticker, with up to two decimal places. Targets must total 100%. When all positions are priced, none of their price dates is more than 14 days old, and the priced total is positive, Ledgerline compares current weights with those targets:

- The chart and table show each holding's current weight, target, percentage-point difference, target dollar value, and dollar difference from that target at the saved portfolio value.
- Holdings at least one percentage point above or below target receive a **Review** insight, ordered by the size of the difference. The text may suggest considering contributions to underweight holdings; it does not calculate orders or personalized recommendations.
- Missing and stale prices receive **High** priority data-quality notices. A **Setup** notice appears when targets are incomplete. The page shows the first three insights and allows the rest to be expanded.

Comparisons are withheld if prices are missing or stale. Targets are your own inputs, not recommended or optimized allocations. They do not account for unrecorded cash, tax lots, taxes, fees, or suitability. Editing, adding, or removing a holding invalidates the saved review; refresh prices again to calculate a new one. Changing targets does not trigger a market lookup.

### Investment research

Under **Investment research**, add, edit, or remove holdings. A holding is stored once per ticker with its units, total cost basis in USD, and optional user-entered expense ratio. Enter the ratio as a decimal: `0.0003` means 0.03%. Holdings are not linked to specific brokerage accounts or tax lots.

#### Review current holdings

**Review current portfolio** explicitly fetches delayed daily price history for saved tickers and replaces the locally saved portfolio review. The detailed review provides:

- Position prices, dates, values, portfolio weights, entered basis, known gain or loss, expense ratios, and estimated annual fees.
- Priced-holding count and coverage, largest-position and top-five concentration, known-basis gain or loss and its coverage, and estimated annual fees and their coverage. Fee estimates are based only on entered expense ratios and current priced values.
- Historical CAGR, annualized volatility, and maximum drawdown for individual tickers.
- The approximate ticker-based asset mix, pairwise historical return correlations over common dates, and a historical portfolio proxy using today's quantities and dates shared by the priced holdings. The proxy also reports historical annualized return, volatility, and drawdown.

The proxy excludes unpriced holdings and does not reconstruct past holdings, trades, deposits, withdrawals, or dividends. It is not actual account-level performance. Fee and basis coverage describe the priced portion, not the value of positions that could not be priced.

#### Explore a ticker

Enter a US ticker, a hypothetical dollar amount, and a scenario horizon of 1, 5, 10, 20, or 30 years. **Run educational analysis** looks up that ticker, the SPY benchmark, and saved holding tickers. If sufficient history is available, the report includes:

- Historical annualized return (CAGR), annualized volatility, maximum drawdown, Sharpe and Sortino ratios using a zero risk-free rate, and beta versus SPY when available.
- A chart and expandable table of up to the latest 252 closing prices.
- A deterministic historical bootstrap of daily returns, with P5, P50, and P95 outcome multiples and illustrative values for the entered amount over the chosen horizon. It uses 1,200 simulated paths, 252 trading days per year, and independent sampling of observed daily returns. The P50 is not a prediction.
- A limited portfolio-fit comparison: value of priced recorded holdings, hypothetical ticker weight after adding the entered amount, top-five concentration before and after, weighted expense ratio for positions with entered fees and its coverage, and historical correlations with other priced holdings.
- Data date, retrieval time, model version, assumptions, and limitations. The report flags the researched ticker's latest price if it is more than 14 days old.

Beta and correlations use common price dates. The proposed amount is a calculation only; no order is submitted. The range is for a single ticker and initial amount, not a contribution-based portfolio projection. Results do not model changing fundamentals, market regimes, taxes, or fees.

Research reports are saved locally with an input hash, assumptions, model version, data date, and a snapshot of the relevant inputs. The **Saved reports** list lets you reopen up to 50 recent reports without a new lookup. Reopening displays the stored result rather than rerunning the analysis.

**Earlier-version note:** Old versions rounded holding quantities and expense ratios to two decimal places; check and re-enter them if needed. Reports from `ledgerline-quant-1.0` may contain misaligned correlations or fee estimates that treat missing fees as zero. Rerun research for the corrected calculations.

### Overview

The separate **Overview** page summarizes locally stored account and transaction data:

- **Net worth:** cash and investment account balances minus debt balances.
- **Income, spending, and cash flow this calendar month:** income minus spending, excluding transactions categorized as Transfers.
- The six largest current-month spending categories, up to five recent transactions, up to five detected upcoming bills, up to four accounts, and up to three goal previews.
- A cash-versus-investment account mix based on positive account balances. This is an account-type mix, not a securities allocation.
- Informational notices and spending suggestions described below.

#### 90-day cash-flow outlook

When sufficient usable history exists, Overview displays simulated daily balance ranges for the next 90 days. The chart shows P5–P95 and P25–P75 bands and a P50 median; an expandable table includes P5, P10, P25, P50, P75, P90, and P95 for each day. The page also displays the simulated probability of the balance dropping below $0 or $500 at any point in the modeled period.

The model starts with the sum of recorded cash-account balances, samples recent daily net transaction flows with recency weighting, and adds detected monthly bills. Transfers and detected recurring merchants are excluded from the sampled flows. It uses up to one year of transaction history and 600 simulations. Histories beginning less than 60 days ago are marked limited and use additional simulation noise; very short histories can be unavailable. A latest transaction more than 45 days old is marked stale.

These are experimental estimates, not calibrated probabilities or promises. Results depend on imported transactions, category accuracy, account balances, detected bills, and model assumptions. The model does not know future changes in your finances.

#### Notices and spending suggestions

Overview can display up to eight notices, including:

- A budget category reaching at least 80% of its monthly limit.
- A detected recurring outflow expected within seven days.
- A projected lower cash-balance range below $500 within 90 days. This notice is suppressed when the forecast data is stale.
- A current-month transaction more than three times the median of at least five prior transactions in the same category.

Recurring outflows are estimated by grouping merchants and looking for at least one 25–35-day gap between transactions in the past 400 days. The displayed amount is based on the group's median and the next date is estimated from its cadence. Detection is heuristic and may identify non-bills or miss real bills.

Up to three spending suggestions compare a category's current-month outflows with the median of the previous six complete calendar months, including zero-spending months. A suggestion requires an existing six-month history window, a positive median, and current spending at least 20% and $15 above that median. When a goal has a positive monthly contribution, the app may estimate how many weeks could be saved by applying the difference to that goal. Suggestions are ordered by estimated goal impact and spending difference. You can dismiss one, mark it not relevant, or prefill the category budget with the historical median; save the budget separately to apply it.

### Transactions and importing

Import locally from the **Transactions** page. The interface displays the newest 500 transactions, including date, merchant, amount, account, category, category source, and confidence. Select a different category and save it to create a local merchant rule for future imports; matching existing transactions with the same merchant are also recategorized.

Ledgerline uses saved merchant rules and built-in keyword rules. Otherwise, positive amounts default to Income and other amounts to Other, with lower confidence. Imported categories, when provided and valid, take precedence. Review the results: category confidence is a heuristic, not a guarantee.

**Import limits:** 10 MB per upload, up to 50,000 transactions per import, and up to 500 pages per PDF. Future-dated transactions are rejected. Duplicate detection uses the account name, date, rounded amount, and merchant; a matching transaction is skipped, including a genuinely separate transaction with identical fields.

#### CSV

Download the header template from the import form. Amounts are in USD.

| Column | Required | Details |
|---|---|---|
| `date` | Yes | Examples: `YYYY-MM-DD`, `MM/DD/YYYY`, or OFX-style `YYYYMMDD`; future dates are rejected. |
| `merchant` | Yes | `description`, `payee`, and `name` are accepted aliases. |
| `amount` | Yes, unless debit/credit supplied | Negative for outflows; positive for inflows. Dollar signs, commas, and parentheses for negatives are accepted. |
| `debit`, `credit` | Alternative to `amount` | Used when `amount` is empty: amount = credit minus debit. |
| `account` | No | Defaults to `Imported account`; `account name` is an alias. |
| `account_type` | No | `cash`, `investment`, or `debt`; invalid or missing types default to cash. `account type` is an alias. |
| `category` | No | Must match a supported category; `category name` is an alias. |

Supported categories are Housing, Groceries, Dining, Transportation, Utilities, Health, Shopping, Debt payments, Income, Entertainment, Transfers, and Other. `posted date`, `transaction date`, `trans date`, and `transaction amount` are also recognized aliases.

#### OFX and QFX

OFX/QFX imports read transaction date, amount, and name or memo from statement transaction records. They use the local account name `OFX account`; if a statement balance is present, it replaces that account's balance and is marked as a statement balance. Review the resulting balance and account: this is not an authenticated bank connection or a complete account-identification workflow.

#### PDF

Text-based PDFs must contain selectable text with a date, description, and exactly one explicitly signed transaction amount on each supported line. A plus sign, minus sign, or parentheses can indicate the sign; a trailing unsigned balance can also appear on the line. Unsigned or ambiguous transaction amounts, scanned PDFs, and transactions split across lines are not supported. Choose the PDF account name and type in the import form; an empty name becomes `Imported account`.

For an encrypted PDF, enter its password in the form if needed. It is used for that import and is not saved. Some PDF encryption methods or layouts may not be supported.

#### Account balances after import

When an account's balance is based on imported transactions, new nonduplicate rows change it by their net amount; for debt accounts the sign is inverted so a positive balance represents an amount owed. This is **not** opening-balance reconciliation. A manually entered or statement balance is adjusted only for newly imported transactions dated after its recorded as-of date. Check and correct balances in **Data & settings**. Only import files you trust.

### Budgets

Set a monthly USD limit for any supported category except Income and Transfers. The Budgets page shows current-calendar-month categorized outflows, the configured limit, and progress toward it. Save zero or leave the field empty to remove a limit. Overview displays a notice at 80% or more of the limit. Budgets are guideposts; Ledgerline does not block spending or send external notifications.

### Goals and debt payoff

Create an **emergency fund**, **debt payoff**, **major purchase**, or **custom** goal with a name, target amount, current amount, monthly contribution, and optional target date. The Goals page displays progress and a simple estimated number of months: the remaining target gap divided by the monthly contribution, rounded up. You can update the target, progress, and contribution or remove the goal. The optional target date is stored, but is not used in that estimate. No interest or investment growth is assumed; goal amounts are manually entered rather than linked to an account.

For a debt payoff comparison:

1. Add debt accounts in **Data & settings**, entering positive balances owed, APR as a percentage, and monthly minimum payments.
2. On **Goals**, enter any extra monthly payment and compare **avalanche** (highest APR first) with **snowball** (smallest starting balance first).
3. Review the estimated months and total interest for each strategy and the displayed interest difference. Comparisons are saved locally.

The calculation applies fixed APR monthly, pays minimums, and rolls freed minimum payments and extra funds toward the ordered debts. Each positive-balance debt needs a recorded APR and positive minimum. If a debt is not paid off within 600 months, the result reports a horizon greater than 50 years. New borrowing, changing rates or minimums, fees, taxes, and payment-date timing are not modeled.

### What-if scenarios

Create a named comparison using monthly changes to income, rent, other spending, and goal contributions. The calculation uses the **current calendar month's imported income and spending to date** as its baseline and assumes they repeat:

```text
scenario cash flow = baseline cash flow + income change
                   - rent change - spending change - contribution change
```

The page shows the monthly difference and resulting cash flow, and saves the comparison locally with an input hash and model version. The underlying result also contains simple goal-month estimates, although the saved-comparisons table displays the cash-flow comparison. For each goal, the estimate applies the same income, rent, spending, and contribution changes to that goal's existing contribution, floors the result at zero, and divides the remaining gap by it. It does not allocate a shared surplus between multiple goals, so those estimates should not be combined.

**Replay** applies the saved changes to the current inputs and saves a new comparison. Creating or replaying a scenario requires at least one imported transaction from the current month and a latest transaction no more than 45 days old.

This is arithmetic, not a forecast; it does not model taxes, interest, inflation, or market returns.

### Data & settings

- **Accounts:** add uniquely named cash, investment, or debt accounts, enter or correct current balances, and view balance source and date. For debt accounts, edit APR and minimum payment. Enter debt as a positive amount owed.
- **Export:** download a JSON file containing local accounts, transactions, category rules, budgets, goals, debts and debt comparisons, holdings, allocation targets, saved portfolio review, scenarios, forecasts, research reports, consent records, and audit events. The export can contain sensitive financial information; protect it separately. The app does not provide an import/restore function for this JSON export.
- **Revoke consent:** block access to the workspace until consent is accepted again; existing database records remain.
- **Delete all local data:** confirm the operation and type `DELETE`. Ledgerline deletes records from its local database and displays a receipt. It also clears the app's consent and suggestion-dismissal entries in the current browser. Separately manage any exported files, backups, or copies.
- **Glossary:** expand definitions for percentile ranges, volatility, drawdown, Sharpe/Sortino, and APR.

The interface adapts its layout to smaller screens, includes keyboard focus indicators and reduced-motion styling, and provides text labels and tables for its cash-flow and research charts.

## Data, privacy, and market sources

- By default, the SQLite database is `~/.ledgerline/ledgerline.sqlite3`; set `LEDGERLINE_HOME` to use another directory. The app attempts owner-only directory and main database file permissions where supported. The database is **not encrypted at rest**; protect your computer account and disk.
- The app has no account login, cloud sync, telemetry, bank credentials, or model-training workflow. Some UI preferences, including consent acceptance and dismissed spending suggestions, are stored in the browser's local storage; financial records are in SQLite.
- The HTTP server listens on loopback, checks local Host/origin values, and does not log request content. The local-only server is not a multi-user authentication boundary.
- Market data is requested only when you press a refresh button, run ticker research, or add a watchlist ticker. Yahoo is used first for full adjusted history, with Stooq as a fallback. A refresh sends ticker symbols for your holdings, watchlist, SPY and, if you choose, the built-in discovery list; never quantities, cost basis, transactions, or balances. Network providers can observe the connection and requested symbols. Sources can be delayed, incomplete, unavailable, or subject to licensing restrictions; verify their terms for your intended use.
- Prices are delayed daily closes, **not real-time quotes**. The app does not guarantee consistent dividend or split adjustments across providers. Historical price metrics and bootstrap results are therefore not guaranteed total returns.

## What Ledgerline does not currently do

- Connect to banks or brokerages; automatically sync transactions, holdings, or balances; place trades; or move money.
- Provide real-time prices, alerts by email or push notification, or background refresh; all market data is downloaded on request.
- Provide licensed fundamentals, valuation feeds, analyst expectations, or tax-lot accounting.
- Calculate actual account-level investment performance from trades, contributions, withdrawals, and dividends; performance shown is a price-history proxy for today's holdings.
- Extract scanned PDFs, perform general-purpose statement parsing, or fully reconcile opening balances.
- Provide regulatory review, production monitoring, or a validated model card.

## Architecture

- [`ledgerline/server.py`](ledgerline/server.py): loopback HTTP API, local calculations, importers, and static-file server.
- [`ledgerline/db.py`](ledgerline/db.py): SQLite schema, local storage path, and permission setup.
- [`ledgerline/quant.py`](ledgerline/quant.py): versioned historical metrics, correlations, beta, and bootstrap calculations.
- [`web/`](web/): responsive browser interface using native JavaScript and CSS, without an external frontend build.
- [`tests/`](tests/): standard-library unit and HTTP integration tests using a temporary database.

The web server and calculations use the Python standard library; PDF import additionally uses `pypdf` with its cryptography dependency.
