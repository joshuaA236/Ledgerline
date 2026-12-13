# Personal Financial Assistant: Product and Technical Plan

**Working name:** *Ledgerline*. It's a decision-support tool that explains your finances. It does not decide for you or trade for you.

---

---

## 1. Target users and needs

| Segment | Profile | Primary needs |
|---|---|---|
| **Early-career builders** (core) | 22–35 years old, salaried, renting, student or card debt, starting to invest | "Where does my money go?", building an emergency fund, a debt payoff order, a first portfolio |
| **Mid-career optimizers** | 30–50 years old, multiple accounts and some equity compensation | Consolidated net worth, concentration risk, fees, comparing scenarios |
| **Self-directed investors** | Already research stocks or ETFs | Structured quant analysis, uncertainty ranges, portfolio fit, without hype |

**Jobs to be done**
- Understand my current position quickly and trust the numbers.
- See what will probably happen next month, next year and in 10 years, with honest uncertainty.
- Compare options before I commit.
- Get alerts before problems happen, not after.

**Out of scope:** high-net-worth wealth management, tax filing, business finances and day trading.

---

## 2. Key user journeys

1. **Onboarding:** consent screen → connect accounts or upload statements → auto-categorization → review the 10 categories the system is least confident about → first dashboard. Target time: under 10 minutes.
2. **Monthly check-in:** dashboard → "what changed" summary → drill into an unusual expense → recategorize it → adjust the budget.
3. **Goal planning:** choose a goal (for example, a $15k emergency fund) → see the timeline under current behavior → see levers that could shorten it, such as cutting dining out or adding income → save the plan → turn on progress alerts.
4. **Investment evaluation:** enter tickers, goal, time horizon, risk tolerance and constraints (for example, no tobacco or a maximum of 10% in one position) → quant report → "how it fits my portfolio" → compare allocations → export or save. There is **no trade button**, only optional deep links to the user's own broker.
5. **What-if scenarios:** "Rent goes up $300 and I get a 5% raise" → side-by-side comparison of cash flow, savings rate and goal dates.
6. **Data control:** Settings → see every connection, its source and when it was last synced → disconnect → delete all data → confirmation receipt.

---

## 3. MVP scope vs. deferred

### MVP (Phase 1–2)
- Account aggregation (bank, credit, brokerage holdings) and CSV/PDF upload
- Transaction categorization with user corrections that the model learns from
- Dashboard: cash flow, spending by category, net worth, debts, allocation, upcoming bills, goal progress
- Recurring-bill detection and a 90-day cash-flow forecast with ranges
- Budgets and 3 goal templates: emergency fund, debt payoff, major purchase
- What-if scenarios for income, rent, spending and contributions
- Investment research for US stocks and ETFs: fundamentals, risk metrics, historical performance, scenario ranges and a plain-language explanation
- Portfolio fit analysis: concentration, overlap, fees (expense ratios), diversification
- Alerts: budget threshold, upcoming bill, low balance projection, large or unusual transaction
- Full consent, export and delete flow, plus a data-freshness indicator everywhere

### Deferred
- Options, crypto, bonds and international equities
- Tax-aware features (tax-loss harvesting, asset location)
- Household or shared accounts
- Equity-compensation modeling (RSUs, ISOs)
- Any action-taking, such as moving money or rebalancing. If added later, these would require explicit per-action approval and a regulatory review.
- Open-ended chat over all data. The MVP uses guided Q&A on specific screens.
- Human advisor marketplace

---

## 4. UX and accessibility

**Trust-first design principles**
- **Every number has a source.** Tapping a figure shows its source, last-updated time and calculation method.
- **Ranges, not single numbers.** Forecasts appear as fan charts or bands labeled "likely" (50%) and "plausible" (90%), with the median clearly marked as *not* a prediction.
- **Historical and forecast data look different.** Historical data uses solid lines; forecasts use dashed lines, shaded bands and a "Projection" label.
- **Suggestions show their reasoning.** For example: "You spent $412 on dining in November, 38% above your 6-month median of $298. If you returned to the median, your emergency fund goal would land about 3 weeks earlier." The card also offers *Dismiss*, *Not relevant* and *Adjust* options.
- **Calm tone.** No red-alarm styling for normal fluctuations and no shaming language.
- **Disclaimers in context, not walls of text.** A short line appears near the output ("Educational analysis, not a recommendation"), with a link to the full limitations.

**Accessibility (target WCAG 2.2 AA)**
- Every chart includes a data-table alternative and a text summary for screen readers.
- Color is never the only signal; patterns, labels and icons carry meaning too. Palettes are tested for colorblind users.
- Dynamic type support, a minimum 44px tap target, full keyboard navigation and visible focus indicators.
- Plain-language reading level of about grade 8 for explanations, with a glossary for terms like "volatility" and "drawdown."
- Reduced-motion support.
---

## 5. Architecture

```mermaid
flowchart LR
  subgraph Client
    W[Web app]
  end
  Client --> GW[API Gateway<br/>authN/Z, rate limit]
  GW --> CORE[Core API<br/>accounts, budgets, goals]
  GW --> RES[Research Service<br/>quant analysis]
  GW --> SCN[Scenario Engine]
  GW --> ALR[Alert Service]
  CORE --> ING[Ingestion & Normalization]
  ING --> AGG[(Aggregator<br/>bank/brokerage)]
  ING --> UPL[Statement parser<br/>CSV/OFX/PDF]
  ING --> CAT[Categorization model]
  RES --> MKT[(Market & fundamentals data)]
  RES --> QL[Quant library<br/>risk, simulation]
  SCN --> FC[Forecast service]
  RES --> LLM[Explanation layer<br/>LLM, grounded]
  FC --> LLM
  FC --> TS[(Time-series store)]
  ALR --> NOTIF[Push / email]
  ALL[Audit log] -.-> DB
```

### Components
| Component | Responsibility | Notes |
|---|---|---|
| **Ingestion** | Pull and normalize transactions, balances and holdings; deduplicate; reconcile | Idempotent jobs with a data-quality score for each account |
| **Categorization** | Rule layer, then gradient-boosted model, then merchant lookup | User corrections become per-user rules plus training signal |
| **Forecast service** | Cash-flow and spending forecasts | Deterministic recurring items plus a probabilistic model for variable spending |
| **Research service** | Metrics, risk, scenarios and portfolio fit | Pure, versioned Python library with reproducible outputs |
| **Scenario engine** | Applies user deltas to baseline projections | Stateless, so scenarios can be saved and replayed |
| **Explanation layer (LLM)** | Turns structured results into plain language | **It may only verbalize numbers it is given.** No free-form market claims, and output is validated against the input payload. |
| **Alert service** | Rules engine, scheduling, quiet hours | User-configurable; notifications only, never actions |

### Data sources (examples to evaluate, not commitments)
- **Account aggregation:** Plaid, MX, Finicity or Akoya. Compare coverage, cost, OAuth/API-based access and data rights.
- **Market prices and fundamentals:** a licensed commercial vendor, checked for redistribution rights and delay requirements. SEC EDGAR filings are a free primary source.
- **Macro data:** FRED (inflation and rates for scenario assumptions).
- **Fund fees and holdings:** fund prospectus and holdings data feeds, used for overlap and expense-ratio analysis.

### High-level data model
```
User(id, auth, prefs, jurisdiction, consent_version)
Consent(user_id, scope, granted_at, revoked_at, purpose)
Connection(id, user_id, provider, status, last_sync, quality_score)
Account(id, connection_id, type, institution, currency, balance, as_of)
Transaction(id, account_id, date, amount, merchant_raw, merchant_norm,
            category_id, category_source[model|rule|user], confidence)
CategoryRule(user_id, match_pattern, category_id)
RecurringItem(id, user_id, merchant, cadence, expected_amount, next_date)
Debt(account_id, apr, min_payment, payoff_strategy)
Holding(account_id, quantity, cost_basis, as_of)
Budget(user_id, category_id, period, limit)
Goal(id, user_id, type, target_amount, target_date, linked_accounts)
Scenario(id, user_id, base_snapshot_id, deltas_json)
ForecastRun(id, user_id, model_version, inputs_hash, created_at, outputs)
ResearchReport(id, user_id, tickers, profile_snapshot, model_version,
               data_as_of, outputs, assumptions)
Alert(id, user_id, rule_json, channel, enabled)
AuditEvent(actor, action, resource, timestamp)
```
**Key design point:** every forecast and report stores its `model_version`, `data_as_of` and `inputs_hash`. Any output can then be reproduced and audited later.

---

## 6. Forecasting and quantitative analysis

### 6.1 Personal cash-flow forecast
- **Fixed recurring items** (rent, subscriptions, loan payments) are detected by matching cadence and amount. They are projected deterministically, with a confidence score.
- **Variable spending** is projected per category by bootstrapping from the user's own daily or weekly history (last 6–12 months), with recency weighting and seasonality (holidays) where the history supports it.
- **Income** is projected from paycheck cadence detection. If income is irregular, the forecast falls back to a wider distribution.
- **Output:** P10/P50/P90 balance paths for the next 90 days, plus the probability that the balance drops below $X.
- **Cold start:** with less than 60 days of data, the forecast uses wide bands and states this plainly: "Limited history, so this range is wide."

### 6.2 Spending suggestions
- Compare each category with the user's *own* baseline (median, with outliers removed) and with their goals. Peer benchmarks can be added later, opt-in only and clearly labeled.
- Rank suggestions by how much they move a goal, not by size alone.
- Each suggestion shows the data window, the baseline, the delta and the effect on the goal. "Consider spending more" is also valid, for example when someone is underfunding an emergency buffer while holding excess cash.

### 6.3 Investment research (quant assistant)
| Layer | What it computes | How it's shown |
|---|---|---|
| **Historical** | CAGR, volatility, max drawdown, Sharpe/Sortino, beta, correlation with existing holdings, valuation multiples, revenue and margin trends | Labeled **"Historical: past performance does not predict future results"** |
| **Scenario ranges** | Monte Carlo or block bootstrap of returns, plus explicit bear, base and bull scenarios with stated drivers (multiple compression, earnings growth band) | Fan chart with P5–P95, plus a table of assumptions |
| **Portfolio fit** | Position weight after the addition, sector or factor concentration, ETF holdings overlap, blended expense ratio, change in portfolio volatility | "Adding X increases your top-5 concentration from 34% to 41%" |
| **Allocation exploration** | Several candidate mixes (for example, risk-parity-style or volatility-targeted) under the user's constraints | Shown as **options with tradeoffs**, never as "the answer" |

**Guardrails**
- Avoid point price targets. If a median is shown, it sits inside the range and is labeled as uncertain.
- Long-horizon assumptions (expected return, inflation) are conservative, documented and editable by the user.
- Every report has an "Assumptions and limitations" panel and a data date. If data is older than the defined freshness threshold, it is flagged.
- For single stocks, the report explicitly notes the idiosyncratic risk compared with diversified funds.

### 6.4 Validation and backtesting
- **Walk-forward backtests only**, with a strict point-in-time data cutoff. This prevents look-ahead and survivorship bias by using delisted securities and as-reported fundamentals.
- **Calibration:** a P90 band should contain about 90% of realized outcomes. Track coverage by horizon and by asset class.
- **Scoring:** CRPS or pinball loss for distributional forecasts, MAPE/MAE for the cash-flow median, and Brier score for "will the balance go below $X" probabilities.
- **Baselines:** each model must beat simple benchmarks, such as "same as last month" for cash flow and historical-mean or random-walk for returns. If a model can't beat the naive baseline, it doesn't ship.
- **Model governance:** versioned models, a model card for each one, independent review before release, and monitoring for drift and calibration in production.

---


### 7.3 Risk register
| Risk | Mitigation |
|---|---|
| Users treat analysis as advice | Framing and disclaimers in context, no "buy" or "sell" language, scenario-based outputs, no trade execution |
| Overconfident forecasts | Calibrated ranges, calibration reporting, wide bands with limited data |
| Wrong categorization leads to bad suggestions | Confidence scores, a review queue and easy corrections |
| LLM hallucinating numbers or facts | Structured inputs only, numeric checks on every output, refusal templates |
| Stale or missing data | Freshness badges, "incomplete data" banners and suppressed suggestions when data quality is below a threshold |
| Data breach | Controls in 7.2, incident response plan, breach notification process |
| Conflicts of interest | No affiliate-ranked products in the MVP; disclose any future partnerships |
| Vulnerable users (financial distress) | Gentle tone, links to nonprofit credit counseling resources, no upsells in distress contexts |
| Market data licensing violations | Contract review covering display, delay and redistribution terms |

### 7.4 Legal and compliance questions for expert review (US launch)
- Do personalized investment comparisons and allocation exploration make the company an **investment adviser** under the Investment Advisers Act or state laws, or does a publisher or education exclusion apply? Where exactly is the line, and would registering as an RIA be preferable?
- What applies under **GLBA** (privacy notice, Safeguards Rule) and state privacy laws such as CCPA/CPRA?
- What is the current status of the **CFPB open-banking (Section 1033) rule**, and how does it affect aggregator access and data-use limits?
- Which **UDAAP and marketing** rules apply to claims about savings or performance? Do FINRA or SEC marketing rules apply if broker deep links are added?
- What are the rules on **AI disclosures and automated decision-making** at the state level and, later, in the EU (AI Act)?
- What must the market data vendor's **licensing** terms be?
- Where should data reside and how should cross-border transfers work for a future GDPR or UK expansion?
- Are there accessibility legal obligations (ADA)?
- What should the Terms of Service, limitation-of-liability language and arbitration clauses say?

---

## 8. Testing and evaluation

| Area | Method | Target (initial, to tune) |
|---|---|---|
| Categorization | Labeled holdout set; user correction rate | ≥90% top-1 accuracy; correction rate trending down |
| Cash-flow forecast | Walk-forward backtest on consenting users' history | P10–P90 coverage between 75% and 85%; beats the naive baseline on MAE |
| Return scenarios | Walk-forward calibration across market regimes, including 2008, 2020 and 2022 | Band coverage within ±5 points of nominal |
| Explanation accuracy | Automated number matching plus human review of a sample | 0 unsupported numeric claims; reviewed sample ≥98% accurate |
| Compliance language | Linting for prohibited phrases ("guaranteed," "you should buy"), plus red-team prompts | 0 violations in release candidates |
| Accessibility | Automated checks (axe), manual screen-reader testing, sessions with disabled users | WCAG 2.2 AA |
| **User trust** | Surveys on understanding ("What does this range mean?"), trust calibration (do users trust the product *appropriately*, not blindly), use of the "why" panel, dismissal rates, complaint themes | ≥80% correctly interpret a forecast range; overreliance rated low |
| Usability | Moderated tests of the 6 key journeys | Task success ≥85% |

---

## 9. Phased roadmap

| Phase | Timing (est.) | Scope | Exit criteria |
|---|---|---|---|
| **0. Foundations** | Months 0–2 | Legal opinion on advice boundary, vendor selection, baseline, design system, data model | Signed legal position; aggregator and market data contracts in place |
| **1. Personal finance MVP** | Months 2–5 | Aggregation and upload, categorization, dashboard, budgets, recurring bills, 90-day forecast, alerts, delete flow | Closed beta with about 200 users; forecast calibration on target |
| **2. Goals and scenarios** | Months 5–7 | Goal templates, what-if engine, debt payoff comparison, explained suggestions | Goal-setting adoption ≥40% of beta users |
| **3. Investment research** | Months 7–10 | Stock and ETF reports, portfolio fit, allocation exploration, backtest reporting | Independent quant and compliance review passed |
| **4. Public launch (US)** | Months 10–12 | Hardening, SOC 2 Type II underway, pricing | Launch readiness review |
| **5. Expansion** | Year 2 | Tax-aware features, households, more asset classes, guided chat, possibly the EU/UK | Prioritized by usage data |

---

## 10. Success metrics

- **Activation:** percentage of users who connect at least one account and reach the first dashboard within 24 hours.
- **Engagement:** weekly active users, check-ins per month, and how often users open the "why" panel.
- **Outcomes** (self-reported plus observed, with consent): change in savings rate, months of emergency fund, debt reduction and goal completion rate.
- **Trust and quality:** forecast calibration, categorization accuracy, correct interpretation of ranges, NPS and complaint rate.
- **Safety:** 0 compliance incidents, 0 data breaches, and deletion requests completed within the SLA.
- **Business:** free-to-paid conversion, retention at 3 and 12 months, and cost to serve per user (aggregator and data costs per user are a key unit-economics risk).

---

## 11. Key assumptions to validate

1. Ranges and scenarios are understood and valued more than single-number predictions.
2. An education and analysis framing is both legally sound and useful enough to pay for.
3. Aggregator coverage and data quality are good enough for the target segment's banks and brokers.
4. Aggregator and market data costs per user fit within the subscription price.

## 12. Open questions to resolve before development
1. Which markets launch first, and is this a US-only MVP?
2. Is it acceptable to register as an RIA if counsel advises it, or is the product strictly education-only?
3. What business model and price point, and will there be any partnerships or affiliate revenue?
4. Which asset classes are in the MVP (stocks and ETFs only, or mutual funds too)?
5. Does the product need to use real-time or delayed market data, and what is the budget for it?
6. Will users' data ever be used for model training, and under what consent?
7. Is there a conversational chat interface in the MVP, or only guided analysis?
8. What are the retention periods and deletion SLAs?
9.  Who is the accountable owner for model risk and compliance sign-off?
10. Are there partnerships with existing institutions (for example, an employer benefit channel) that would change the target users or the data access?



I need you to creat for me what is in this: MD #attachment:financial_assistant_plan.md 

Do not stop until you have completed EVERYTHING In the plan.
You are a senior full-stack engineer and quantitative developer building **Ledgerline**, a personal financial assistant. The full product plan is in `financial_assistant_plan.md` (attached / in repo root). Read it completely before doing anything.

Ask if you have ANY Questions. - I will only ever run this on my local computer at home.