"use strict";

const app = document.querySelector("#app");
const CONSENT_VERSION = "1.1";
const CONSENT_STORAGE_KEY = "ledgerline-consent-v1.1";
const CURRENCY = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 0 });
const CURRENCY_CENTS = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });
const NAV = [
  ["portfolio", "◉", "Portfolio"],
  ["dashboard", "◫", "Overview"],
  ["transactions", "↕", "Transactions"],
  ["budgets", "▤", "Budgets"],
  ["goals", "◎", "Goals"],
  ["scenarios", "◇", "Scenarios"],
  ["research", "⌁", "Investment research"],
  ["settings", "⚙", "Data & settings"],
];
let activePage = "portfolio";
let cachedSummary = null;
let categories = [];
let lastFreshness = "Local storage · no imported data";
let noticeTimer;

const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (char) => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
}[char]));
const pageRoot = () => document.querySelector("#page-content") || app;
const slug = (value) => String(value).toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
const money = (value, cents = false) => (cents ? CURRENCY_CENTS : CURRENCY).format(Number(value || 0));
const shortDate = (value) => {
  if (!value) return "Not available";
  const parsed = new Date(value.includes("T") ? value : `${value}T12:00:00`);
  return Number.isNaN(parsed.valueOf()) ? "Not available" : parsed.toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" });
};
const pct = (value, digits = 0) => value == null || value === "" || !Number.isFinite(Number(value))
  ? "—"
  : `${(Number(value) * 100).toFixed(digits)}%`;
const titleCase = (value) => String(value || "").replaceAll("_", " ").replace(/\b\w/g, (letter) => letter.toUpperCase());

async function api(path, options = {}) {
  const response = await fetch(path, { cache: "no-store", ...options });
  const contentType = response.headers.get("content-type") || "";
  const payload = contentType.includes("application/json") ? await response.json() : null;
  if (!response.ok) throw new Error(payload?.detail || `Request failed (${response.status}).`);
  return payload;
}

function toast(message, error = false) {
  document.querySelector(".notification")?.remove();
  const element = document.createElement("div");
  element.className = `notification${error ? " error" : ""}`;
  element.setAttribute("role", error ? "alert" : "status");
  element.textContent = message;
  document.body.append(element);
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => element.remove(), 4800);
}

function submitMessage(form, message, error = false) {
  const output = form.querySelector(".form-result");
  if (!output) return;
  output.className = `${error ? "error-message" : "success-message"} form-result`;
  output.textContent = message;
}

function pageHeading(title, subtitle, freshness = "") {
  return `<div class="page-heading"><div><div class="eyebrow">Ledgerline / ${esc(title)}</div><h1>${esc(title)}</h1><p class="subtitle">${esc(subtitle)}</p></div><div class="data-freshness">${esc(freshness || lastFreshness)}</div></div>`;
}

function card(title, subtitle, content, extraClass = "") {
  return `<section class="card ${extraClass}"><div class="section-head"><div><h2>${esc(title)}</h2>${subtitle ? `<p>${esc(subtitle)}</p>` : ""}</div></div>${content}</section>`;
}

function metricCard(label, value, note, source) {
  return `<article class="card metric-card"><div class="metric-label">${esc(label)} <span aria-hidden="true">ⓘ</span></div><div class="metric-value">${esc(value)}</div><div class="metric-note">${esc(note)} · Source: ${esc(source)}</div></article>`;
}

function emptyState(title, message, actionLabel = "", action = "") {
  return `<div class="empty-state"><div class="empty-icon" aria-hidden="true">✦</div><h3>${esc(title)}</h3><p>${esc(message)}</p>${actionLabel ? `<button class="button button-primary" data-action="${esc(action)}">${esc(actionLabel)}</button>` : ""}</div>`;
}

function transactionRow(item, editable = false) {
  const categoryCell = editable
    ? `<div class="tx-category"><label class="visually-hidden" for="category-${esc(item.id)}">Category for ${esc(item.merchant)}</label><select id="category-${esc(item.id)}" data-category-select="${esc(item.id)}">${categories.map((category) => `<option value="${esc(category)}"${item.category === category ? " selected" : ""}>${esc(category)}</option>`).join("")}</select></div>`
    : `<span class="category-tag">${esc(item.category)}</span>`;
  return `<div class="transaction-row">
    <div><div class="merchant">${esc(item.merchant)}</div><div class="tx-meta">${esc(shortDate(item.date))} · ${esc(item.category_source)} · ${Math.round((item.confidence || 0) * 100)}% confidence</div></div>
    <div class="tx-account tx-meta">${esc(item.account_name || "Local account")}</div>
    ${categoryCell}
    <div class="amount ${item.amount > 0 ? "positive" : "negative"}">${item.amount > 0 ? "+" : "−"}${money(Math.abs(item.amount), true)}</div>
    ${editable ? `<button class="button button-small" data-action="save-category" data-id="${esc(item.id)}">Save</button>` : ""}
  </div>`;
}

function chartMarkup(forecast) {
  if (!forecast?.available || forecast.paths.length < 2) {
    return `<div class="empty-state"><div class="empty-icon" aria-hidden="true">⌁</div><h3>Forecast needs a little history</h3><p>${esc(forecast?.message || "Import transaction history to see a 90-day range.")}</p><button class="button button-primary" data-page="transactions">Import transactions</button></div>`;
  }
  const points = forecast.paths;
  const values = points.flatMap((point) => [point.p05, point.p95]);
  const low = Math.min(...values, 0);
  const high = Math.max(...values, 1);
  const span = Math.max(high - low, 1);
  const x = (index) => 38 + (index / (points.length - 1)) * 560;
  const y = (value) => 12 + ((high - value) / span) * 150;
  const upper = points.map((point, index) => `${x(index)},${y(point.p95)}`).join(" ");
  const lower = [...points].reverse().map((point, index) => `${x(points.length - 1 - index)},${y(point.p05)}`).join(" ");
  const likelyUpper = points.map((point, index) => `${x(index)},${y(point.p75)}`).join(" ");
  const likelyLower = [...points].reverse().map((point, index) => `${x(points.length - 1 - index)},${y(point.p25)}`).join(" ");
  const median = points.map((point, index) => `${x(index)},${y(point.p50)}`).join(" ");
  const table = points.map((point) => `<tr><td>Day ${point.day}</td><td>${money(point.p05, true)}</td><td>${money(point.p10, true)}</td><td>${money(point.p25, true)}</td><td>${money(point.p50, true)}</td><td>${money(point.p75, true)}</td><td>${money(point.p90, true)}</td><td>${money(point.p95, true)}</td></tr>`).join("");
  return `<div class="chart-wrap">
    <svg class="forecast-svg" viewBox="0 0 620 195" role="img" aria-labelledby="forecast-title forecast-desc">
      <title id="forecast-title">90-day cash-flow projection ranges</title>
      <desc id="forecast-desc">The shaded bands show the middle 50 percent and middle 90 percent of simulated outcomes. The dashed median is not a prediction.</desc>
      <line class="chart-grid" x1="38" y1="50" x2="598" y2="50"></line><line class="chart-grid" x1="38" y1="105" x2="598" y2="105"></line><line class="chart-grid" x1="38" y1="161" x2="598" y2="161"></line>
      <polygon class="chart-band" points="${upper} ${lower}"></polygon>
      <polygon class="chart-likely" points="${likelyUpper} ${likelyLower}"></polygon>
      <polyline class="forecast-p50" points="${median}"></polyline>
      <text class="chart-axis" x="38" y="185">Today</text><text class="chart-axis" x="312" y="185">45 days</text><text class="chart-axis" x="568" y="185">90 days</text>
      <text class="chart-axis" x="0" y="18">${esc(money(high))}</text><text class="chart-axis" x="0" y="163">${esc(money(low))}</text>
    </svg>
    <div class="chart-legend"><span class="legend-chip"><i class="legend-band"></i>P5–P95 · plausible 90%</span><span class="legend-chip"><i class="legend-likely"></i>P25–P75 · likely 50%</span><span class="legend-chip"><i class="legend-line projection"></i>P50 median (not a prediction)</span></div>
    <p class="disclaimer">${esc(forecast.message)} Model ${esc(forecast.model_version)} · Data through ${esc(shortDate(forecast.data_as_of))}. Educational estimate only.</p>
    <details><summary class="text-link">View the 90-day data table</summary><div class="table-wrap"><table><caption class="visually-hidden">All 90 daily cash-flow projection percentile values</caption><thead><tr><th>Horizon</th><th>P5</th><th>P10</th><th>P25</th><th>P50 median</th><th>P75</th><th>P90</th><th>P95</th></tr></thead><tbody>${table}</tbody></table></div></details>
    <p class="small muted">Estimated probability of dropping below $0: ${esc(pct(forecast.probability_below_zero))} · Below $${esc(forecast.low_balance_threshold)}: ${esc(pct(forecast.probability_below_500))} · Source: your imported transaction history and account balances.</p>
  </div>`;
}

function renderPortfolio(data) {
  const report = data.report;
  const freshness = report
    ? `Saved review · ${shortDate(report.reviewed_at)}`
    : "No saved price review";
  const refresh = data.holdings.length
    ? `<div class="button-row"><button class="button button-primary" data-action="refresh-portfolio">Refresh delayed prices</button><span class="field-help">Sends saved ticker symbols to price providers only when clicked.</span></div>`
    : "";
  const targets = data.holdings.length
    ? `<form id="portfolio-targets-form" class="form-grid">${data.holdings.map((item) => `<div class="field"><label for="target-${esc(item.ticker)}">${esc(item.ticker)} target (%)</label><input id="target-${esc(item.ticker)}" name="${esc(item.ticker)}" type="number" min="0" max="100" step="0.01" value="${esc(data.targets[item.ticker] ?? "")}" required></div>`).join("")}<div class="full-width"><button class="button" type="submit">Save targets</button><div class="form-result" aria-live="polite"></div></div></form>`
    : `<p class="muted small">Add holdings before setting targets.</p>`;
  const insights = data.insights.length
    ? `<div class="alert-list">${data.insights.slice(0, 3).map((item) => `<article class="alert-item"><div class="alert-symbol" aria-hidden="true">i</div><div><strong>${esc(item.title)} · ${esc(item.priority)}</strong><p>${esc(item.detail)}</p><p>${esc(item.risk)}</p></div></article>`).join("")}</div>${data.insights.length > 3 ? `<details><summary class="text-link">Show ${data.insights.length - 3} more insights</summary><div class="alert-list">${data.insights.slice(3).map((item) => `<article class="alert-item"><div class="alert-symbol" aria-hidden="true">i</div><div><strong>${esc(item.title)} · ${esc(item.priority)}</strong><p>${esc(item.detail)}</p><p>${esc(item.risk)}</p></div></article>`).join("")}</div></details>` : ""}`
    : `<p class="muted small">${data.allocations.length ? "No target differences of one percentage point or more to review." : "Refresh prices and set targets to see portfolio insights."}</p>`;
  const rows = (report?.holdings || data.holdings).map((item) => `<tr><td><strong>${esc(item.ticker)}</strong>${item.asset_class ? `<small> ${esc(item.asset_class)}</small>` : ""}</td><td>${esc(item.quantity)}</td><td>${item.price == null ? "Unavailable" : money(item.price, true)}</td><td>${item.market_value == null ? "Unavailable" : money(item.market_value, true)}</td><td>${pct(item.weight, 1)}</td><td>${item.unrealized_gain_loss == null ? "Unknown" : money(item.unrealized_gain_loss, true)}</td><td>${esc(shortDate(item.price_as_of))}</td></tr>`).join("");
  const allocations = data.allocations.length
    ? `<div class="spending-list">${data.allocations.map((item) => `<div><div class="goal-top"><strong>${esc(item.ticker)}</strong><span>${pct(item.current, 1)} current · ${pct(item.target, 1)} target</span></div><div class="bar-track" role="img" aria-label="${esc(item.ticker)}: ${pct(item.current, 1)} current, ${pct(item.target, 1)} target"><div class="bar-fill" style="width:${Math.min(100, item.current * 100)}%"></div></div></div>`).join("")}</div><div class="table-wrap"><table><caption class="visually-hidden">Current and target allocations</caption><thead><tr><th>Holding</th><th>Current</th><th>Target</th><th>Difference</th><th>Target value</th><th>Value to target</th></tr></thead><tbody>${data.allocations.map((item) => `<tr><td>${esc(item.ticker)}</td><td>${pct(item.current, 1)}</td><td>${pct(item.target, 1)}</td><td>${(item.drift * 100).toFixed(1)} pp</td><td>${money(item.target_value, true)}</td><td>${money(item.difference, true)}</td></tr>`).join("")}</tbody></table></div><p class="disclaimer">Value to target is target value minus current value at the saved portfolio value. It is not a trade instruction and excludes taxes and fees.</p>`
    : `<p class="muted small">Allocation comparisons require targets totaling 100% and current prices for every holding.</p>`;
  const mix = report?.asset_mix.length
    ? `<div class="spending-list">${report.asset_mix.map((item) => `<div class="spending-row"><span class="spending-name">${esc(item.asset_class)}</span><div class="bar-track" role="img" aria-label="${esc(item.asset_class)} ${pct(item.weight, 1)} of priced holdings"><div class="bar-fill" style="width:${Math.min(100, (item.weight || 0) * 100)}%"></div></div><span class="amount">${pct(item.weight, 1)}</span></div>`).join("")}</div><p class="disclaimer">Approximate ticker labels, not fund look-through; unclassified holdings are shown separately.</p>`
    : `<p class="muted small">No priced asset mix available.</p>`;
  const summary = report
    ? `<div class="grid metric-grid">${metricCard("Priced holdings", money(report.market_value, true), `${report.priced_count} of ${report.holding_count} holdings priced`, "delayed daily closes")}${metricCard("Gain/loss on entered basis", report.cost_basis_coverage > 0 ? money(report.known_unrealized_gain_loss, true) : "Unknown", `Basis coverage ${pct(report.cost_basis_coverage)}`, "not personal return")}${metricCard("Largest position", pct(report.largest_position_weight, 1), "Share of priced holdings", "saved review")}${metricCard("Historical volatility", report.portfolio_history?.observations >= 64 ? pct(report.portfolio_history.metrics.volatility, 1) : "Unavailable", "Needs 63 returns; not account performance", "historical proxy")}</div>`
    : `<div class="card">${emptyState(data.holdings.length ? "No price review yet" : "Start your portfolio", data.holdings.length ? "Refresh delayed prices to see the value and allocation of your saved holdings." : "Add holdings in Investment research, then return here for a portfolio snapshot.")}${data.holdings.length ? "" : `<div class="button-row"><button class="button button-primary" data-page="research">Add holdings</button></div>`}</div>`;
  pageRoot().innerHTML = `${pageHeading("Portfolio", "Your holdings, allocation and the most important items to review.", freshness)}
    <div class="stack">${refresh}${summary}
    ${report ? `<p class="disclaimer">Prices dated ${esc(shortDate(report.oldest_price_as_of))} – ${esc(shortDate(report.data_as_of))}. Values exclude unpriced positions; each holding shows its price date. Saved review ${esc(shortDate(report.reviewed_at))}.</p>` : ""}
    ${card("Actions to consider", "Data quality and differences from your targets, not trading advice.", insights)}
    <div class="grid two-col">${card("Current versus target", "Targets are your own choices, not suggested allocations.", allocations)}${card("Approximate asset mix", "Share of priced holdings", mix)}</div>
    ${card("Holdings", "Gain/loss requires entered total cost basis and excludes dividends and taxes.", rows ? `<div class="table-wrap"><table><thead><tr><th>Holding</th><th>Units</th><th>Price</th><th>Value</th><th>Weight</th><th>Gain / loss</th><th>Price date</th></tr></thead><tbody>${rows}</tbody></table></div><button class="text-link" data-page="research">Manage holdings and view detailed research</button>` : `<p class="muted small">Add holdings to see the table.</p><button class="text-link" data-page="research">Manage holdings</button>`)}
    ${card("Your allocation targets", "Enter a percentage for every holding; the total must equal 100%.", targets)}
    <p class="disclaimer">Educational decision support only, not investment or tax advice. This portfolio is separate from manually entered account balances. No trades are placed.</p></div>`;
}

function renderDashboard(summary) {
  cachedSummary = summary;
  lastFreshness = summary.data_as_of ? `Imported through ${shortDate(summary.data_as_of)}` : "No imported financial data";
  const freshness = summary.data_as_of ? `Updated from your data · ${shortDate(summary.data_as_of)}` : "No financial data imported yet";
  const metrics = `<div class="grid metric-grid">
    ${metricCard("Net worth", money(summary.net_worth), "Assets less debt balances", "local accounts")}
    ${metricCard("Income this month", money(summary.income_this_month), "Money received this calendar month", "imported transactions")}
    ${metricCard("Spending this month", money(summary.spending_this_month), "Outflows this calendar month", "imported transactions")}
    ${metricCard("Monthly cash flow", money(summary.net_cash_flow), "Income less spending", "imported transactions")}
  </div>`;
  const top = summary.category_spending.slice(0, 6);
  const maxAmount = Math.max(1, ...top.map((item) => item.amount));
  const spending = top.length
    ? `<div class="spending-list">${top.map((item) => `<div class="spending-row"><span class="spending-name">${esc(item.category)}</span><div class="bar-track" role="img" aria-label="${esc(item.category)} spending: ${esc(money(item.amount))}"><div class="bar-fill" style="width:${Math.min(100, item.amount / maxAmount * 100)}%"></div></div><span class="amount">${esc(money(item.amount))}</span></div>`).join("")}</div><p class="disclaimer">Calendar-month totals · Source: imported transactions, categorized by rules and your corrections.</p>`
    : emptyState("No spending to show", "Your spending categories will appear after importing transactions.");
  const recent = summary.recent_transactions.length
    ? `<div class="transaction-list">${summary.recent_transactions.slice(0, 5).map((item) => transactionRow(item)).join("")}</div>`
    : emptyState("Start with a statement", "Import a bank or card CSV, OFX, QFX, or supported PDF. The file stays on this computer.", "Import transactions", "transactions");
  const alerts = summary.alerts.length
    ? `<div class="alert-list">${summary.alerts.map((item) => `<div class="alert-item"><div class="alert-symbol" aria-hidden="true">i</div><div><strong>${esc(item.title)}</strong><p>${esc(item.detail)}</p></div></div>`).join("")}</div>`
    : `<p class="muted small">No alerts right now. Budget, bill, and cash-buffer notices appear when your data supports them.</p>`;
  const suggestions = renderSuggestions(summary.suggestions || []);
  const accounts = summary.accounts.length
    ? `<div class="stack">${summary.accounts.slice(0, 4).map((account) => `<div class="account-row"><div><strong>${esc(account.name)}</strong><div class="account-source">${esc(account.kind)} · as of ${esc(shortDate(account.as_of))}</div></div><span class="amount">${esc(money(account.balance, true))}</span></div>`).join("")}<button class="text-link" data-page="settings">Manage local accounts</button></div>`
    : emptyState("Your accounts will show here", "Import statement transactions or add your balance in Data & settings.");
  const bills = summary.recurring.length
    ? `<div class="stack">${summary.recurring.slice(0, 5).map((bill) => `<div class="account-row"><div><strong>${esc(bill.merchant)}</strong><div class="account-source">${esc(bill.cadence)} · about ${Math.round(bill.confidence * 100)}% pattern confidence</div></div><div class="amount">${money(bill.amount)} · ${esc(shortDate(bill.next_date))}</div></div>`).join("")}</div><p class="disclaimer">Estimated from repeated transactions; dates and amounts can change.</p>`
    : `<p class="muted small">Monthly bills appear after at least two similar outflows. Estimates are based on your imported history.</p>`;
  const accountMix = summary.account_mix.length
    ? `<div class="spending-list">${summary.account_mix.map((item) => `<div class="spending-row"><span class="spending-name">${esc(item.kind)}</span><div class="bar-track" role="img" aria-label="${esc(item.kind)} ${money(item.amount)}, ${pct(item.share)} of positive assets"><div class="bar-fill" style="width:${Math.min(100, item.share * 100)}%"></div></div><span class="amount">${money(item.amount)} · ${pct(item.share)}</span></div>`).join("")}</div><p class="disclaimer">Account-type mix only; this is not security-level or asset-class allocation. Source: local account balances.</p>`
    : `<p class="muted small">Add current cash or investment balances to see the account mix.</p>`;
  pageRoot().innerHTML = `${pageHeading("Overview", "A clear view of where you are, built from the data you choose to import.", freshness)}
    ${metrics}
    <div class="grid two-col">${card("Cash-flow outlook", "A 90-day range from your own transaction history, not a single-point forecast.", chartMarkup(summary.forecast))}${card("Spending by category", "This calendar month · outflows only", spending)}</div>
    <div class="grid two-col">${card("Recent activity", "Your latest imported transactions", recent)}${card("Heads-up", "Informational notices based on your data", alerts)}</div>
    ${card("A thought to consider", "Suggestions compare your spending only with your own history. Adjust, dismiss, or mark one not relevant.", suggestions)}
    <div class="grid two-col">${card("Upcoming bills", "Recurring outflows detected from your own history.", bills)}${card("Account mix", "Cash and investment account balances; not a securities allocation.", accountMix)}</div>
    <div class="grid two-col">${card("Accounts", "Balances are local and can be corrected in settings.", accounts)}${card("Goals", "Progress and timelines use the contribution amounts you enter.", renderGoalPreview(summary.goals))}</div>
    <p class="disclaimer">Ledgerline is a local decision-support tool, not financial, tax, or investment advice. Every projection is uncertain. <a href="#" data-page="settings">Data and limitations</a></p>`;
}

function renderGoalPreview(goals) {
  if (!goals.length) return emptyState("No goals set", "Choose a goal and track progress at your own pace.", "Create a goal", "goals");
  return `<div class="stack">${goals.slice(0, 3).map((goal) => `<div><div class="goal-top"><strong>${esc(goal.name)}</strong><span class="goal-kind">${esc(titleCase(goal.kind))}</span></div><div class="progress-track" role="img" aria-label="${esc(pct(goal.progress))} complete"><div class="progress-fill" style="width:${Math.max(0, Math.min(100, goal.progress * 100))}%"></div></div><div class="goal-numbers"><span>${money(goal.current_amount)} saved · source: your entry</span><strong>${money(goal.target_amount)}</strong></div></div>`).join("")}<button class="text-link" data-page="goals">View all goals</button></div>`;
}

function renderSuggestions(suggestions) {
  const dismissed = JSON.parse(localStorage.getItem("ledgerline-dismissed-suggestions") || "[]");
  const visible = suggestions.filter((item) => !dismissed.includes(`${item.category}:${item.month}`));
  if (!visible.length) {
    return `<p class="muted small">${suggestions.length ? "You’ve dismissed the current suggestions. They can reappear when your spending changes." : "Suggestions appear after six months of transaction history, using only your own median spending."}</p>`;
  }
  return `<div class="stack">${visible.map((item) => `<article class="alert-item"><div class="alert-symbol" aria-hidden="true">↗</div><div><strong>${esc(item.message)}</strong><p>Returning toward your own baseline frees about ${money(item.difference)} per month. ${item.goal_weeks_saved == null ? "Add a monthly goal contribution to estimate a timeline change." : `For ${esc(item.goal_name)}, this could move the goal about ${item.goal_weeks_saved} weeks earlier.`} Window: ${esc(item.window)}.</p><div class="button-row" style="margin-top:9px"><button class="button button-small" data-action="adjust-suggestion" data-category="${esc(item.category)}" data-baseline="${esc(item.baseline)}">Adjust budget</button><button class="text-link small" data-action="dismiss-suggestion" data-category="${esc(item.category)}" data-month="${esc(item.month)}">Dismiss</button><button class="text-link small" data-action="irrelevant-suggestion" data-category="${esc(item.category)}" data-month="${esc(item.month)}">Not relevant</button></div></div></article>`).join("")}</div>`;
}

async function renderTransactions() {
  const [response, meta] = await Promise.all([api("/api/transactions?limit=500"), api("/api/meta")]);
  categories = meta.categories;
  const rows = response.items.length
    ? `<div class="transaction-list">${response.items.map((item) => transactionRow(item, true)).join("")}</div>`
    : emptyState("Your ledger is ready", "Choose a CSV, OFX, QFX, or supported text-based PDF export. Signed amounts: expenses are negative and income is positive.", "Choose a statement file", "choose-import");
  const content = `<div class="grid two-col">
    ${card("Import a statement", "Files are parsed on this device and never uploaded to a financial provider.", `<form id="import-form" class="stack"><div class="field"><label for="statement-file">CSV, OFX, QFX, or text-based PDF file</label><input id="statement-file" name="file" type="file" accept=".csv,.ofx,.qfx,.pdf,text/csv,application/x-ofx,application/pdf" required><span class="field-help">PDFs must contain selectable text, with one transaction per line and explicitly signed amounts. Scanned PDFs and ambiguous layouts are not supported. CSV headers: date, amount, merchant. Optional: account, account_type, category. Debit/credit columns also work.</span></div><div class="form-grid"><div class="field"><label for="pdf-account-name">PDF account name (optional)</label><input id="pdf-account-name" name="pdf_account_name" maxlength="100" placeholder="e.g. Everyday checking"></div><div class="field"><label for="pdf-account-type">PDF account type</label><select id="pdf-account-type" name="pdf_account_type"><option value="cash">Cash / bank</option><option value="investment">Investment</option><option value="debt">Debt / liability</option></select></div><div class="field"><label for="pdf-password">PDF password (if required)</label><input id="pdf-password" name="pdf_password" type="password" autocomplete="off"></div></div><div class="button-row"><button class="button button-primary" type="submit">Import locally</button><a class="button" href="/template.csv" download>Download CSV template</a></div><div class="form-result" aria-live="polite"></div></form>`)}
    ${card("How categorization works", "Simple rules first. Your corrections become local rules.", `<ul class="small"><li>Known merchant patterns get a suggested category.</li><li>Unknown transactions are marked low confidence for your review.</li><li>Changing and saving a category teaches a rule for future imports.</li><li>Duplicate rows in a repeated import are skipped.</li></ul><p class="disclaimer">Amounts use USD. Outflows should be negative, inflows positive. Transfers are not treated as income unless you categorize them that way.</p>`)}
  </div>
  ${card(`Transactions (${response.total})`, "The newest 500 rows are shown. Change a category and press Save to remember your correction.", rows)}`;
  pageRoot().innerHTML = `${pageHeading("Transactions", "Review, correct, and learn from your imported activity.", cachedSummary?.data_as_of ? `Last transaction · ${shortDate(cachedSummary.data_as_of)}` : "Your data stays on this device")}${content}`;
}

async function renderBudgets() {
  const rows = await api("/api/budgets");
  categories = rows.map((row) => row.category);
  const content = rows.map((row) => {
    const limit = row.monthly_limit;
    const percent = limit ? Math.min(100, row.spent / limit * 100) : 0;
    return `<div class="budget-row"><strong>${esc(row.category)}</strong><div class="budget-progress">${limit ? `<div class="progress-track" role="img" aria-label="${esc(pct(percent / 100))} of budget used"><div class="progress-fill ${percent >= 100 ? "complete" : ""}" style="width:${percent}%"></div></div><span class="field-help">${money(row.spent)} of ${money(limit)} spent this month</span>` : `<span class="field-help">${money(row.spent)} spent · no limit set</span>`}</div><label class="visually-hidden" for="budget-${slug(row.category)}">Monthly ${esc(row.category)} budget in dollars</label><input id="budget-${slug(row.category)}" type="number" min="0" step="1" value="${limit ?? ""}" placeholder="Set limit"><button class="button button-small" data-action="save-budget" data-category="${esc(row.category)}">Save</button></div>`;
  }).join("");
  pageRoot().innerHTML = `${pageHeading("Budgets", "Set monthly guideposts without judgment. Spending is based on calendar-month outflows.")}
    ${card("Category budgets", "A zero/empty limit removes the budget. The notice threshold is 80%.", `<div>${content}</div><div class="disclaimer">Source: imported, categorized transactions this month. Transfers and income are excluded from spending totals.</div>`)}`;
}

async function renderGoals() {
  const [goals, debts, comparisons] = await Promise.all([
    api("/api/goals"),
    api("/api/debts"),
    api("/api/debt/comparisons"),
  ]);
  const items = goals.length
    ? `<div class="grid three-col">${goals.map((goal) => `<article class="goal-card"><div class="goal-top"><div><strong>${esc(goal.name)}</strong><div class="goal-kind">${esc(titleCase(goal.kind))}</div></div><button class="button button-small button-danger" data-action="delete-goal" data-id="${esc(goal.id)}" aria-label="Delete ${esc(goal.name)}">Remove</button></div><div class="progress-track" role="img" aria-label="${esc(pct(goal.progress))} complete"><div class="progress-fill ${goal.progress >= 1 ? "complete" : ""}" style="width:${Math.max(0, Math.min(100, goal.progress * 100))}%"></div></div><div class="goal-numbers"><span><strong>${money(goal.current_amount)}</strong> saved</span><span>Target ${money(goal.target_amount)}</span></div><p class="small muted">Your contribution: ${money(goal.monthly_contribution)}/month · ${goal.months_remaining === null ? "Add a contribution to estimate timing" : `${goal.months_remaining} months at that rate`}</p><p class="field-help">Timeline is simple target gap ÷ monthly contribution; no interest or investment growth is assumed.</p><details><summary class="text-link">Update progress or target</summary><form class="goal-update-form stack" data-id="${esc(goal.id)}"><div class="field"><label for="goal-current-${esc(goal.id)}">Saved so far (USD)</label><input id="goal-current-${esc(goal.id)}" name="current_amount" type="number" min="0" max="${goal.target_amount}" step="0.01" value="${goal.current_amount}" required></div><div class="field"><label for="goal-target-${esc(goal.id)}">Target amount (USD)</label><input id="goal-target-${esc(goal.id)}" name="target_amount" type="number" min="1" step="0.01" value="${goal.target_amount}" required></div><div class="field"><label for="goal-contribution-${esc(goal.id)}">Monthly contribution (USD)</label><input id="goal-contribution-${esc(goal.id)}" name="monthly_contribution" type="number" min="0" step="0.01" value="${goal.monthly_contribution}" required></div><div class="button-row"><button class="button button-small" type="submit">Save progress</button><div class="form-result" aria-live="polite"></div></div></form></details></article>`).join("")}</div>`
    : emptyState("Give a goal a name", "Start with an emergency buffer, debt payoff, or a major purchase.", "", "");
  const form = `<form id="goal-form" class="form-grid">
    <div class="field"><label for="goal-name">Goal name</label><input id="goal-name" name="name" required maxlength="120" placeholder="Emergency buffer"></div>
    <div class="field"><label for="goal-kind">Template</label><select id="goal-kind" name="kind"><option value="emergency_fund">Emergency fund</option><option value="debt_payoff">Debt payoff</option><option value="major_purchase">Major purchase</option><option value="custom">Custom</option></select></div>
    <div class="field"><label for="goal-target">Target amount (USD)</label><input id="goal-target" name="target_amount" type="number" min="1" step="0.01" required></div>
    <div class="field"><label for="goal-current">Already saved (USD)</label><input id="goal-current" name="current_amount" type="number" min="0" step="0.01" value="0" required></div>
    <div class="field"><label for="goal-contribution">Monthly contribution (USD)</label><input id="goal-contribution" name="monthly_contribution" type="number" min="0" step="0.01" value="0" required><span class="field-help">Used only for the simple timeline estimate.</span></div>
    <div class="field"><label for="goal-date">Optional target date</label><input id="goal-date" name="target_date" type="date"></div>
    <div class="full-width"><button class="button button-primary" type="submit">Save goal</button><div class="form-result" aria-live="polite"></div></div>
  </form>`;
  const debtAccounts = debts.length
    ? `<ul class="small">${debts.map((debt) => `<li>${esc(debt.name)}: ${money(debt.balance)} owed · ${pct(debt.apr, 1)} APR · minimum ${money(debt.minimum_payment)}/month</li>`).join("")}</ul>`
    : `<p class="muted small">Add debt accounts in Data &amp; settings to compare payoff strategies.</p>`;
  const comparisonRows = comparisons.length
    ? `<div class="table-wrap"><table><thead><tr><th>Compared</th><th>Avalanche</th><th>Snowball</th><th>Saved interest with avalanche</th></tr></thead><tbody>${comparisons.map((item) => {
      const avalanche = item.result.results.avalanche;
      const snowball = item.result.results.snowball;
      const interestSaved = avalanche.months != null && snowball.months != null ? money(snowball.total_interest - avalanche.total_interest) : "Not paid within modeled horizon";
      return `<tr><td>${esc(shortDate(item.created_at))} · ${money(item.extra_monthly)} extra</td><td>${avalanche.months == null ? "> 50 years" : `${avalanche.months} months · ${money(avalanche.total_interest)} interest`}</td><td>${snowball.months == null ? "> 50 years" : `${snowball.months} months · ${money(snowball.total_interest)} interest`}</td><td>${interestSaved}</td></tr>`;
    }).join("")}</tbody></table></div>`
    : `<p class="muted small">Debt comparisons are saved locally for later review.</p>`;
  const debtForm = `<form id="debt-compare-form" class="button-row"><div class="field"><label for="debt-extra">Extra available each month (USD)</label><input id="debt-extra" name="extra_monthly" type="number" min="0" step="25" value="0" required></div><button class="button button-primary" type="submit">Compare avalanche and snowball</button><div class="form-result" aria-live="polite"></div></form>`;
  pageRoot().innerHTML = `${pageHeading("Goals", "Build a practical timeline from the amounts you choose, and adjust it when life changes.")}
    <div class="stack">${card("Your goals", "Progress is based on amounts you enter; no growth or return is assumed.", items)}${card("Create a goal", "A starting point, not a promise about what will happen.", form)}
    ${card("Debt payoff comparison", "Compare two common payoff orders using the balances, APRs, and minimums you enter.", `${debtAccounts}${debtForm}<div class="settings-section"><h3>Saved comparisons</h3>${comparisonRows}</div><p class="disclaimer">Assumes fixed APRs and minimum payments, with freed minimums rolled forward. Fees and changing rates are not modeled. An estimate, not advice.</p>`)}</div>`;
}

async function renderScenarios() {
  const saved = await api("/api/scenarios");
  const history = saved.length
    ? `<div class="table-wrap"><table><thead><tr><th>Scenario</th><th>Monthly change</th><th>New monthly cash flow</th><th>Saved</th><th></th></tr></thead><tbody>${saved.map((scenario) => `<tr><td>${esc(scenario.name)}</td><td class="${scenario.result.monthly_change >= 0 ? "positive" : ""}">${money(scenario.result.monthly_change)}</td><td>${money(scenario.result.scenario_monthly_surplus)}</td><td>${esc(shortDate(scenario.created_at))}</td><td><button class="button button-small" data-action="replay-scenario" data-id="${esc(scenario.id)}">Replay</button></td></tr>`).join("")}</tbody></table></div>`
    : `<p class="muted small">No saved comparisons yet.</p>`;
  const form = `<form id="scenario-form" class="form-grid">
    <div class="field full-width"><label for="scenario-name">Scenario name</label><input id="scenario-name" name="name" required maxlength="100" placeholder="Rent increase and salary change"></div>
    <div class="field"><label for="income-change">Monthly income change (USD)</label><input id="income-change" name="monthly_income_change" type="number" step="25" value="0"><span class="field-help">A raise is positive.</span></div>
    <div class="field"><label for="rent-change">Monthly rent increase (USD)</label><input id="rent-change" name="monthly_rent_change" type="number" step="25" value="0"><span class="field-help">An increase is positive.</span></div>
    <div class="field"><label for="spending-change">Other monthly spending increase (USD)</label><input id="spending-change" name="monthly_spending_change" type="number" step="25" value="0"><span class="field-help">An increase is positive.</span></div>
    <div class="field"><label for="contribution-change">Extra monthly goal contribution (USD)</label><input id="contribution-change" name="monthly_contribution_change" type="number" step="25" value="0"></div>
    <div class="full-width button-row"><button class="button button-primary" type="submit">Compare and save</button><div class="form-result" aria-live="polite"></div></div>
  </form>`;
  pageRoot().innerHTML = `${pageHeading("What-if scenarios", "Change one or more monthly amounts and compare with your recent baseline.")}
    <div class="grid two-col">${card("Build a scenario", "Uses the latest calendar month's income and expenses as the baseline.", form)}${card("Saved comparisons", "Saved locally with an input hash and model version for reproducibility.", history)}</div>
    <div class="notice">A scenario is a simplified arithmetic comparison, not a forecast. It assumes the latest month's income and spending repeat and does not model taxes, interest, inflation, or market returns.</div>`;
}

async function renderResearch() {
  const [holdings, reports] = await Promise.all([api("/api/holdings"), api("/api/reports")]);
  const savedReports = reports.length
    ? `<div class="table-wrap"><table><thead><tr><th>Ticker</th><th>Data as of</th><th>Saved</th><th>Model</th><th></th></tr></thead><tbody>${reports.map((report) => `<tr><td><strong>${esc(report.ticker)}</strong></td><td>${esc(shortDate(report.data_as_of))}</td><td>${esc(shortDate(report.created_at))}</td><td>${esc(report.model_version)}</td><td><button class="button button-small" data-action="open-report" data-id="${esc(report.id)}">Open report</button></td></tr>`).join("")}</tbody></table></div>`
    : `<p class="muted small">Research reports you run are saved here with the data date, model version, and input hash.</p>`;
  const list = holdings.length
    ? `<div class="table-wrap"><table><thead><tr><th>Ticker</th><th>Units</th><th>Cost basis</th><th>Expense ratio</th><th></th></tr></thead><tbody>${holdings.map((item) => `<tr><td><strong>${esc(item.ticker)}</strong></td><td>${esc(item.quantity)}</td><td>${money(item.cost_basis)}</td><td>${item.expense_ratio == null ? "Not entered" : pct(item.expense_ratio, 2)}</td><td><div class="button-row"><button class="button button-small" data-action="edit-holding" data-ticker="${esc(item.ticker)}" data-quantity="${esc(item.quantity)}" data-cost-basis="${esc(item.cost_basis)}" data-expense-ratio="${esc(item.expense_ratio ?? "")}" aria-label="Edit ${esc(item.ticker)} holding">Edit</button><button class="button button-small button-danger" data-action="delete-holding" data-ticker="${esc(item.ticker)}">Remove</button></div></td></tr>`).join("")}</tbody></table></div>`
    : `<p class="muted small">No holdings recorded. Add positions you already own to see basic concentration estimates.</p>`;
  const form = `<form id="research-form" class="form-grid">
    <div class="field"><label for="ticker">US ticker</label><input id="ticker" name="ticker" required maxlength="12" pattern="[A-Za-z0-9.^-]{1,12}" placeholder="e.g. VTI"></div>
    <div class="field"><label for="research-amount">Amount to compare (USD)</label><input id="research-amount" name="proposed_amount" type="number" min="0" max="10000000" step="100" value="1000"></div>
    <div class="field"><label for="horizon">Scenario horizon</label><select id="horizon" name="horizon_years"><option value="1">1 year</option><option value="5">5 years</option><option value="10" selected>10 years</option><option value="20">20 years</option><option value="30">30 years</option></select></div>
    <div class="field"><span class="field-label">Data connection</span><span class="field-help">No lookup occurs until you submit. The requested ticker, SPY, and saved holding tickers are sent to public price providers for delayed daily prices; quantities and account data stay local.</span></div>
    <div class="full-width"><button class="button button-primary" type="submit">Run educational analysis</button><div class="form-result" aria-live="polite"></div></div>
  </form>`;
  const addHolding = `<form id="holding-form" class="form-grid">
    <div class="field"><label for="holding-ticker">Ticker</label><input id="holding-ticker" name="ticker" required maxlength="12"></div>
    <div class="field"><label for="holding-quantity">Units owned</label><input id="holding-quantity" name="quantity" type="number" min="0" step="any" required></div>
    <div class="field"><label for="holding-cost">Total cost basis (USD)</label><input id="holding-cost" name="cost_basis" type="number" min="0" step="0.01" value="0"></div>
    <div class="field"><label for="holding-fee">Expense ratio (optional)</label><input id="holding-fee" name="expense_ratio" type="number" min="0" max="1" step="0.0001" placeholder="e.g. 0.0003"><span class="field-help">Enter as a decimal: 0.0003 = 0.03%. Check values saved in older versions; they may have been rounded.</span></div>
    <div class="full-width button-row"><button class="button" type="submit" data-holding-submit>Save holding locally</button><button class="button" type="button" data-action="cancel-holding-edit" hidden>Cancel edit</button><div class="form-result" aria-live="polite"></div></div>
  </form>`;
  const portfolioReview = holdings.length
    ? `<p>When you click below, each saved ticker is looked up for delayed prices. Only symbols are sent to Stooq/Yahoo; units, cost basis, account balances, and transactions stay on this computer.</p><button class="button button-primary" data-action="review-portfolio">Review current portfolio</button>`
    : `<p class="muted small">Add your current holdings to review value, concentration, historical risk, and entered fees.</p>`;
  pageRoot().innerHTML = `${pageHeading("Investment research", "Historical metrics and uncertain scenario ranges. Analysis only; there are no trade actions.")}
    <div class="stack">${card("Explore a ticker", "Run a historical report on a ticker you are considering. The report also looks up saved holding tickers and SPY for comparison.", form)}
    <div id="research-results" aria-live="polite"></div>
    ${card("Saved reports", "Reopen a local, reproducible snapshot without contacting the market-data source.", savedReports)}
    <div class="grid two-col">${card("Your entered holdings", "Positions saved locally for portfolio analysis.", list)}${card("Add or update a holding", "Expense ratio is optional and user-entered. No account connection.", addHolding)}</div>
    ${card("Review your current portfolio", "A separate overview of the holdings you already own—not a proposed ticker fit report.", portfolioReview)}
    <div id="portfolio-review-results" aria-live="polite"></div></div>
    <p class="disclaimer">Research data source: Stooq delayed daily prices. Check source, freshness, and the limitations in every report. Educational analysis only; not a recommendation.</p>`;
}

async function renderSettings() {
  const [accounts, summary] = await Promise.all([api("/api/accounts"), api("/api/summary")]);
  cachedSummary = summary;
  const accountList = accounts.length
    ? accounts.map((account) => `<div class="settings-section"><form class="account-row account-form" data-id="${esc(account.id)}"><div><strong>${esc(account.name)}</strong><div class="account-source">${esc(account.kind)} · ${esc(account.balance_source)} · updated ${esc(shortDate(account.as_of))}</div></div><label class="visually-hidden" for="account-${esc(account.id)}">${esc(account.name)} current balance</label><input class="account-input" id="account-${esc(account.id)}" name="balance" type="number" step="0.01" value="${Number(account.balance).toFixed(2)}" required><button class="button button-small account-save" type="submit">Update balance</button><div class="form-result full-width" aria-live="polite"></div></form>${account.kind === "debt" ? `<form class="debt-terms-form form-grid" data-id="${esc(account.id)}"><div class="field"><label for="apr-${esc(account.id)}">${esc(account.name)} APR (%)</label><input id="apr-${esc(account.id)}" name="apr_percent" type="number" min="0" max="100" step="0.01" value="${Number(account.apr || 0) * 100}" required></div><div class="field"><label for="minimum-${esc(account.id)}">Minimum payment (USD/month)</label><input id="minimum-${esc(account.id)}" name="minimum_payment" type="number" min="0" step="0.01" value="${Number(account.minimum_payment || 0)}" required></div><div class="full-width"><button class="button button-small" type="submit">Save debt terms</button><div class="form-result" aria-live="polite"></div></div></form>` : ""}</div>`).join("")
    : `<p class="muted small">No accounts yet. Add a current balance below or import a statement.</p>`;
  const accountForm = `<form id="account-create-form" class="form-grid"><div class="field"><label for="account-name">Account name</label><input id="account-name" name="name" required maxlength="100" placeholder="Everyday checking"></div><div class="field"><label for="account-kind">Account type</label><select id="account-kind" name="kind"><option value="cash">Cash / bank</option><option value="investment">Investment</option><option value="debt">Debt / liability</option></select></div><div class="field"><label for="account-balance">Current balance (USD)</label><input id="account-balance" name="balance" type="number" step="0.01" required value="0"><span class="field-help">For debt accounts, enter the amount owed as a positive value.</span></div><div class="field debt-create-field" hidden><label for="account-apr">APR (%)</label><input id="account-apr" name="apr_percent" type="number" min="0" max="100" step="0.01" value="0"></div><div class="field debt-create-field" hidden><label for="account-minimum">Minimum payment (USD/month)</label><input id="account-minimum" name="minimum_payment" type="number" min="0" step="0.01" value="0"></div><div class="full-width"><button class="button button-primary" type="submit">Add local account</button><div class="form-result" aria-live="polite"></div></div></form>`;
  pageRoot().innerHTML = `${pageHeading("Data & settings", "Know what is stored, where it stays, and how to take it with you.")}
    <div class="stack">
      ${card("Local privacy", "Stored on this computer only", `      <div class="privacy-card"><strong>No account linking. No cloud sync. No telemetry.</strong><p>Financial records are stored in a SQLite database at <code>${esc(summary.storage_path || "~/.ledgerline/ledgerline.sqlite3")}</code>. The app binds only to 127.0.0.1. The database is not encrypted at rest; protect your computer account and disk.</p><p>Only when you explicitly run research, the requested ticker, SPY, and any saved holding tickers needed for the report are sent to Stooq or Yahoo for delayed daily prices. Quantities, cost basis, balances, and transactions stay local.</p></div><div class="settings-section"><h3>Your accounts and balance sources</h3>${accountList}${accountForm}</div>`)}
      ${card("Export your data", "Downloads a JSON file containing accounts, transactions, category rules, budgets, goals, holdings, allocation targets, saved portfolio review, scenarios, forecasts, research reports, consent records, and audit history.", `<a class="button button-primary" href="/api/data/export">Export all data as JSON</a>`)}
      ${card("Revoke consent", "Stops access to the workspace until you review the consent notice again. Existing records remain until you separately delete them.", `<button class="button" data-action="revoke-consent">Revoke local consent</button>`)}
      ${card("Delete local data", "This permanently deletes all Ledgerline data in the local database. It cannot be undone.", `<div class="button-row"><button class="button button-danger" data-action="delete-data">Delete all local data</button><span class="field-help">A deletion receipt is shown after completion.</span></div>`)}
      ${card("Limitations and controls", `<span class="small">Educational decision support only; not a financial, investment, or tax adviser. No trades, payments, or money movement. Forecasts are uncertain and may be wrong. Stooq and Yahoo price data may be delayed or incomplete; you are responsible for checking licensing and source terms for your personal use. Fundamentals, valuations, sector classifications, ETF constituent overlap, and licensed expense-ratio feeds are not provided. No personal data is used for model training.</span>`) }
      ${card("Quick glossary", "Plain-language definitions for the terms used in reports.", `<details><summary class="text-link">Show definitions</summary><dl class="small"><dt><strong>Percentile range</strong></dt><dd>A range from past sampled outcomes. P10 is a lower outcome than 90% of samples; P50 is the middle sample, not a prediction.</dd><dt><strong>Volatility</strong></dt><dd>How much daily returns moved around their average in the historical data.</dd><dt><strong>Drawdown</strong></dt><dd>A decline from a prior high to a later low in the historical price series.</dd><dt><strong>Sharpe / Sortino</strong></dt><dd>Historical return divided by overall (Sharpe) or downside (Sortino) variation. Ledgerline assumes a zero risk-free rate.</dd><dt><strong>APR</strong></dt><dd>Annual interest rate entered for a debt account. The payoff comparison applies it monthly.</dd></dl></details>`) }
    </div>`;
}

function renderConsent() {
  app.innerHTML = `<div class="modal-backdrop"><section class="modal" role="dialog" aria-modal="true" aria-labelledby="consent-title">
    <div class="brand"><div class="brand-mark" aria-hidden="true">L</div><div><div class="brand-name">Ledgerline</div><div class="brand-tag">Personal finance, in context</div></div></div>
    <h1 id="consent-title">Your money stays yours.</h1>
    <p class="muted">Before you begin, review how this local tool handles your information.</p>
    <ul class="consent-list"><li>Account data is imported by you and stored in a SQLite database on this computer.</li><li>No bank login or cloud sync is used. Financial records are not uploaded.</li><li>The database is not encrypted at rest. Protect your computer account and disk.</li><li>Only when you explicitly run research, the requested ticker, SPY, and saved holding ticker symbols may be sent to Stooq or Yahoo for delayed prices. Units, cost basis, balances, and transactions stay local.</li><li>Forecasts and investment analysis are uncertain educational tools, not personalized recommendations.</li><li>You can export or delete all local records at any time in Data &amp; settings.</li></ul>
    <label class="consent-check"><input id="consent-accepted" type="checkbox"><span>I understand how local storage and optional market-price lookups work, and I want to continue.</span></label>
    <button class="button button-primary" data-action="accept-consent" disabled>Continue to my local workspace</button>
    <div class="button-row" style="margin-top:14px"><a class="button" href="/api/data/export">Export existing data</a><button class="button button-danger" data-action="delete-data">Delete existing data</button></div>
    <p class="disclaimer">Your financial records stay here. Research sends ticker symbols only, after you request it. Do not expose this local server to the internet.</p>
  </section></div>`;
}

async function renderPage() {
  if (activePage === "portfolio") {
    renderPortfolio(await api("/api/portfolio"));
  } else if (activePage === "dashboard") {
    const summary = await api("/api/summary");
    renderDashboard(summary);
  } else if (activePage === "transactions") await renderTransactions();
  else if (activePage === "budgets") await renderBudgets();
  else if (activePage === "goals") await renderGoals();
  else if (activePage === "scenarios") await renderScenarios();
  else if (activePage === "research") await renderResearch();
  else if (activePage === "settings") await renderSettings();
}

function shell() {
  app.innerHTML = `<div class="shell">
    <aside class="sidebar"><div class="brand"><div class="brand-mark" aria-hidden="true">L</div><div><div class="brand-name">Ledgerline</div><div class="brand-tag">Money, in context</div></div></div>
      <nav aria-label="Main navigation"><div class="nav-label">Workspace</div><div class="nav-list">${NAV.map(([id, icon, title]) => `<button class="nav-item" data-page="${id}"${activePage === id ? ' aria-current="page"' : ""}><span class="nav-icon" aria-hidden="true">${icon}</span>${esc(title)}</button>`).join("")}</div></nav>
      <div class="sidebar-footer"><span class="local-pill"><i class="local-dot"></i> Local & private</span><p>Just you and your data.</p></div>
    </aside>
    <main class="main"><header class="topbar"><strong>${esc(NAV.find(([id]) => id === activePage)?.[2] || "Overview")}</strong><span class="quiet">${esc(lastFreshness)} · Local workspace · USD</span></header><div class="content" id="page-content"></div></main>
  </div>`;
}

async function navigate(page) {
  activePage = page;
  try {
    const freshness = await api("/api/freshness");
    lastFreshness = freshness.data_as_of ? `Data through ${shortDate(freshness.data_as_of)}` : "No imported data";
  } catch {
    lastFreshness = "Local data freshness unavailable";
  }
  shell();
  const content = document.querySelector("#page-content");
  try {
    await renderPage();
  } catch (error) {
    content.innerHTML = `<div class="error-message" role="alert">${esc(error.message)}</div><button class="button" data-action="retry">Try again</button>`;
  }
}

async function start() {
  try {
    const health = await api("/api/health");
    if (health.status !== "ok" || health.storage !== "local") throw new Error("Local storage could not be verified.");
    const meta = await api("/api/meta");
    categories = meta.categories;
    const [freshness, consent] = await Promise.all([api("/api/freshness"), api("/api/consent")]);
    lastFreshness = freshness.data_as_of ? `Data through ${shortDate(freshness.data_as_of)}` : "No imported data";
    if (localStorage.getItem(CONSENT_STORAGE_KEY) !== "accepted" || !consent || consent.revoked_at || consent.version !== CONSENT_VERSION) {
      renderConsent();
      return;
    }
    await navigate(activePage);
  } catch (error) {
    app.innerHTML = `<main class="content"><section class="card"><h1>Ledgerline couldn't start</h1><p>${esc(error.message)}</p><p class="muted">Start the local server from this folder with <code>python3 -m ledgerline.server</code>.</p></section></main>`;
  }
}

document.addEventListener("click", async (event) => {
  const button = event.target.closest("[data-page], [data-action]");
  if (!button) return;
  if (button.dataset.page) {
    event.preventDefault();
    if (button.dataset.page === "settings") {
      try { await navigate("settings"); } catch (error) { toast(error.message, true); }
    } else await navigate(button.dataset.page);
    return;
  }
  const action = button.dataset.action;
  try {
    if (action === "accept-consent") {
      if (!document.querySelector("#consent-accepted")?.checked) return;
      await api("/api/consent", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ accepted: true, version: CONSENT_VERSION }),
      });
      localStorage.setItem(CONSENT_STORAGE_KEY, "accepted");
      await navigate("portfolio");
    } else if (action === "choose-import") {
      await navigate("transactions");
      document.querySelector("#statement-file")?.click();
    } else if (action === "save-category") {
      const category = document.querySelector(`[data-category-select="${CSS.escape(button.dataset.id)}"]`)?.value;
      await api(`/api/transactions/${encodeURIComponent(button.dataset.id)}/category`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ category }) });
      toast("Category saved. Similar transactions will use this rule.");
      await navigate("transactions");
    } else if (action === "save-budget") {
      const input = document.querySelector(`#budget-${slug(button.dataset.category)}`);
      const limit = Number(input?.value || 0);
      await api("/api/budgets", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ category: button.dataset.category, monthly_limit: limit }) });
      toast(limit ? "Budget saved." : "Budget removed.");
      await navigate("budgets");
    } else if (action === "delete-goal") {
      if (!window.confirm("Remove this goal? This will not affect your transactions.")) return;
      await api(`/api/goals/${encodeURIComponent(button.dataset.id)}`, { method: "DELETE" });
      toast("Goal removed.");
      await navigate("goals");
    } else if (action === "delete-holding") {
      await api(`/api/holdings/${encodeURIComponent(button.dataset.ticker)}`, { method: "DELETE" });
      toast("Holding removed.");
      await navigate("research");
    } else if (action === "edit-holding") {
      const form = document.querySelector("#holding-form");
      if (!form) throw new Error("The holding form is not available.");
      form.elements.namedItem("ticker").value = button.dataset.ticker;
      form.elements.namedItem("ticker").readOnly = true;
      form.elements.namedItem("quantity").value = button.dataset.quantity;
      form.elements.namedItem("cost_basis").value = button.dataset.costBasis;
      form.elements.namedItem("expense_ratio").value = button.dataset.expenseRatio;
      form.dataset.editingTicker = button.dataset.ticker;
      form.querySelector("[data-holding-submit]").textContent = "Update holding";
      form.querySelector('[data-action="cancel-holding-edit"]').hidden = false;
      form.scrollIntoView({ behavior: "smooth", block: "center" });
      form.elements.namedItem("quantity").focus();
    } else if (action === "cancel-holding-edit") {
      const form = document.querySelector("#holding-form");
      if (!form) return;
      form.reset();
      form.elements.namedItem("ticker").readOnly = false;
      delete form.dataset.editingTicker;
      form.querySelector("[data-holding-submit]").textContent = "Save holding locally";
      button.hidden = true;
    } else if (action === "open-report") {
      const saved = await api(`/api/reports/${encodeURIComponent(button.dataset.id)}`);
      document.querySelector("#research-results").innerHTML = researchResult(saved.report);
      document.querySelector("#research-results").scrollIntoView({ block: "start" });
    } else if (action === "review-portfolio") {
      const output = document.querySelector("#portfolio-review-results");
      output.innerHTML = `<section class="card" role="status">Loading delayed prices for your saved holdings…</section>`;
      output.scrollIntoView({ block: "start" });
      const report = await api("/api/portfolio/review", { method: "POST" });
      output.innerHTML = portfolioReviewResult(report);
    } else if (action === "refresh-portfolio") {
      button.disabled = true;
      button.textContent = "Refreshing delayed prices…";
      try {
        await api("/api/portfolio/review", { method: "POST" });
        await navigate("portfolio");
      } finally {
        button.disabled = false;
        button.textContent = "Refresh delayed prices";
      }
    } else if (action === "replay-scenario") {
      const result = await api(`/api/scenarios/${encodeURIComponent(button.dataset.id)}/replay`, { method: "POST" });
      toast(`Scenario replayed. Monthly cash flow: ${money(result.result.scenario_monthly_surplus)}.`);
      await navigate("scenarios");
    } else if (action === "delete-data") {
      if (!window.confirm("This permanently deletes all local Ledgerline data. This cannot be undone.")) return;
      if (window.prompt('Type DELETE to confirm removing all local Ledgerline data.') !== "DELETE") {
        toast("Deletion cancelled.");
        return;
      }
      const result = await api("/api/data", { method: "DELETE" });
      toast(`Data deleted. Receipt: ${shortDate(result.receipt.completed_at)}`);
      localStorage.removeItem(CONSENT_STORAGE_KEY);
      localStorage.removeItem("ledgerline-consent-v1");
      localStorage.removeItem("ledgerline-dismissed-suggestions");
      await start();
    } else if (action === "revoke-consent") {
      if (!window.confirm("Revoke local consent? This keeps stored records but blocks the workspace until you review consent again.")) return;
      await api("/api/consent", { method: "DELETE" });
      localStorage.removeItem(CONSENT_STORAGE_KEY);
      localStorage.removeItem("ledgerline-consent-v1");
      toast("Consent revoked. Your stored data remains on this device.");
      await start();
    } else if (action === "dismiss-suggestion" || action === "irrelevant-suggestion") {
      const dismissed = JSON.parse(localStorage.getItem("ledgerline-dismissed-suggestions") || "[]");
      const suggestionKey = `${button.dataset.category}:${button.dataset.month}`;
      if (!dismissed.includes(suggestionKey)) dismissed.push(suggestionKey);
      localStorage.setItem("ledgerline-dismissed-suggestions", JSON.stringify(dismissed));
      toast(action === "dismiss-suggestion" ? "Suggestion dismissed." : "Thanks — marked not relevant.");
      await navigate("dashboard");
    } else if (action === "adjust-suggestion") {
      const category = button.dataset.category;
      const baseline = button.dataset.baseline;
      await navigate("budgets");
      const input = document.querySelector(`#budget-${slug(category)}`);
      if (input) {
        input.value = baseline;
        input.focus();
        toast(`Budget adjusted to your six-month median for ${category}. Save to keep it.`);
      }
    } else if (action === "retry") {
      await navigate(activePage);
    }
  } catch (error) {
    toast(error.message, true);
  }
});

document.addEventListener("change", (event) => {
  if (event.target.id === "consent-accepted") {
    const button = document.querySelector('[data-action="accept-consent"]');
    if (button) button.disabled = !event.target.checked;
  }
  if (event.target.id === "account-kind") {
    document.querySelectorAll(".debt-create-field").forEach((field) => {
      field.hidden = event.target.value !== "debt";
    });
  }
});

document.addEventListener("submit", async (event) => {
  const form = event.target;
  if (!(form instanceof HTMLFormElement)) return;
  event.preventDefault();
  const data = new FormData(form);
  const values = Object.fromEntries(data.entries());
  const setBusy = (busy) => {
    const submit = form.querySelector('[type="submit"]');
    if (submit) { submit.disabled = busy; submit.setAttribute("aria-busy", String(busy)); }
  };
  setBusy(true);
  try {
    if (form.id === "portfolio-targets-form") {
      await api("/api/portfolio/targets", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ targets: values }) });
      toast("Allocation targets saved.");
      await navigate("portfolio");
    } else if (form.id === "import-form") {
      const file = form.querySelector('input[type="file"]').files[0];
      if (!file) throw new Error("Choose a statement file first.");
      const payload = new FormData();
      payload.append("file", file);
      payload.append("pdf_account_name", values.pdf_account_name || "");
      payload.append("pdf_account_type", values.pdf_account_type || "cash");
      payload.append("pdf_password", values.pdf_password || "");
      const result = await api("/api/import", { method: "POST", body: payload });
      submitMessage(form, `${result.imported} transactions imported; ${result.duplicates_skipped} duplicates skipped.`);
      toast("Import complete.");
      await navigate("transactions");
    } else if (form.id === "goal-form") {
      if (!values.target_date) delete values.target_date;
      await api("/api/goals", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(values) });
      toast("Goal saved.");
      await navigate("goals");
    } else if (form.classList.contains("goal-update-form")) {
      for (const key of ["current_amount", "target_amount", "monthly_contribution"]) values[key] = Number(values[key] || 0);
      const result = await api(`/api/goals/${encodeURIComponent(form.dataset.id)}`, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(values) });
      submitMessage(form, `${result.name} updated.`);
      toast("Goal progress updated.");
      await navigate("goals");
    } else if (form.id === "scenario-form") {
      for (const key of ["monthly_income_change", "monthly_rent_change", "monthly_spending_change", "monthly_contribution_change"]) values[key] = Number(values[key] || 0);
      const result = await api("/api/scenarios", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(values) });
      submitMessage(form, `Monthly cash flow changes by ${money(result.result.monthly_change)}. New baseline: ${money(result.result.scenario_monthly_surplus)}.`);
      toast("Scenario saved.");
      await navigate("scenarios");
    } else if (form.id === "debt-compare-form") {
      values.extra_monthly = Number(values.extra_monthly || 0);
      const result = await api("/api/debt/compare", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(values) });
      const avalanche = result.results.avalanche;
      const snowball = result.results.snowball;
      const months = (value) => value.months == null ? "not paid within 50 years" : `${value.months} months`;
      submitMessage(form, `Avalanche: ${months(avalanche)}, ${money(avalanche.total_interest)} interest. Snowball: ${months(snowball)}, ${money(snowball.total_interest)} interest.`);
      toast("Debt comparison saved.");
      await navigate("goals");
    } else if (form.id === "research-form") {
      const output = document.querySelector("#research-results");
      output.innerHTML = `<section class="card" role="status">Loading delayed price history for ${esc(values.ticker.toUpperCase())}…</section>`;
      const params = new URLSearchParams({ horizon_years: values.horizon_years, proposed_amount: values.proposed_amount || "0" });
      const result = await api(`/api/research/${encodeURIComponent(values.ticker.toUpperCase())}?${params}`);
      output.innerHTML = researchResult(result);
      form.reset();
      document.querySelector("#horizon").value = values.horizon_years;
      document.querySelector("#research-amount").value = values.proposed_amount || "0";
    } else if (form.id === "holding-form") {
      const editing = Boolean(form.dataset.editingTicker);
      if (values.expense_ratio === "") values.expense_ratio = null;
      for (const key of ["quantity", "cost_basis"]) values[key] = Number(values[key] || 0);
      if (values.expense_ratio !== null) values.expense_ratio = Number(values.expense_ratio);
      await api("/api/holdings", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(values) });
      toast(editing ? "Holding updated locally." : "Holding saved locally.");
      await navigate("research");
    } else if (form.id === "account-create-form") {
      values.balance = Number(values.balance);
      values.apr_percent = Number(values.apr_percent || 0);
      values.minimum_payment = Number(values.minimum_payment || 0);
      const result = await api("/api/accounts", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(values) });
      submitMessage(form, `${result.name} added with manually entered balance.`);
      toast("Local account added.");
      await navigate("settings");
    } else if (form.classList.contains("debt-terms-form")) {
      values.apr_percent = Number(values.apr_percent);
      values.minimum_payment = Number(values.minimum_payment);
      await api(`/api/debts/${encodeURIComponent(form.dataset.id)}`, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(values) });
      toast("Debt terms saved.");
      await navigate("settings");
    } else if (form.classList.contains("account-form")) {
      await api(`/api/accounts/${encodeURIComponent(form.dataset.id)}`, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ balance: Number(values.balance) }) });
      submitMessage(form, "Balance updated.");
      toast("Account balance updated.");
    }
  } catch (error) {
    submitMessage(form, error.message, true);
    toast(error.message, true);
  } finally {
    setBusy(false);
  }
});

function researchResult(result) {
  const metrics = result.historical;
  const rows = result.history;
  const min = Math.min(...rows.map((row) => row.close));
  const max = Math.max(...rows.map((row) => row.close));
  const x = (index) => 42 + (index / Math.max(1, rows.length - 1)) * 555;
  const y = (value) => 15 + ((max - value) / Math.max(max - min, 0.0001)) * 145;
  const line = rows.map((row, index) => `${x(index)},${y(row.close)}`).join(" ");
  const priceRows = rows.map((row) => `<tr><td>${esc(shortDate(row.date))}</td><td>${money(row.close, true)}</td></tr>`).join("");
  const scenarioRows = Object.entries(result.scenario_multiples).map(([key, multiple]) => `<tr><td>${esc(key.toUpperCase())}</td><td>${pct(multiple - 1)}</td><td>${money(result.scenario_amounts[key], true)}</td></tr>`).join("");
  const holdings = result.portfolio.holdings.length
    ? `<div class="small">${result.portfolio.holdings.map((item) => `${esc(item.ticker)} ${item.market_value == null ? "price unavailable" : money(item.market_value)}`).join(" · ")}</div>`
    : `<span class="muted small">Add holdings for a concentration estimate.</span>`;
  return `<div class="stack">
    <section class="card">
      <div class="section-head"><div><div class="eyebrow">${esc(result.source)} · ${esc(result.data_as_of)}</div><h2>${esc(result.ticker)} historical research</h2><p>Retrieved ${esc(result.retrieved_at)} · Model ${esc(result.model_version)}</p></div></div>
      ${result.model_version === "ledgerline-quant-1.0" ? `<div class="notice">This older report may have misaligned beta or correlations and may treat missing fees as zero. Run a new analysis to update it.</div>` : ""}
      ${result.data_stale ? `<div class="notice">Latest market observation is more than 14 days old. Treat this report as stale.</div>` : ""}
      <div class="grid metric-grid">${metricCard("Annualized return", pct(metrics.cagr, 1), `${metrics.observations} closing prices`, result.source)}${metricCard("Annualized volatility", pct(metrics.volatility, 1), "Standard deviation of daily returns", result.source)}${metricCard("Worst drawdown", pct(metrics.max_drawdown, 1), "Largest peak-to-trough decline", result.source)}${metricCard("Sharpe ratio", metrics.sharpe_zero_rf == null ? "—" : metrics.sharpe_zero_rf.toFixed(2), "Zero risk-free-rate assumption", result.source)}${metricCard("Sortino ratio", metrics.sortino_zero_rf == null ? "—" : metrics.sortino_zero_rf.toFixed(2), "Zero risk-free-rate assumption", result.source)}${metricCard("Beta vs. SPY", result.beta_vs_spy == null ? "—" : result.beta_vs_spy.toFixed(2), "Historical relationship only", result.source)}</div>
      <svg class="forecast-svg" viewBox="0 0 620 195" role="img" aria-labelledby="research-chart-title research-chart-desc"><title id="research-chart-title">${esc(result.ticker)} historical closing prices</title><desc id="research-chart-desc">Historical daily closing prices. Past performance does not predict future results.</desc><line class="chart-grid" x1="40" y1="25" x2="600" y2="25"></line><line class="chart-grid" x1="40" y1="95" x2="600" y2="95"></line><line class="chart-grid" x1="40" y1="165" x2="600" y2="165"></line><polyline class="chart-p50" points="${line}"></polyline><text class="chart-axis" x="42" y="185">${esc(shortDate(rows[0]?.date))}</text><text class="chart-axis" x="535" y="185">${esc(shortDate(rows.at(-1)?.date))}</text><text class="chart-axis" x="0" y="18">${esc(money(max))}</text><text class="chart-axis" x="0" y="165">${esc(money(min))}</text></svg>
      <details><summary class="text-link">View historical price data</summary><div class="table-wrap" style="max-height:300px;overflow:auto"><table><caption class="visually-hidden">Historical daily closing prices used in the report</caption><thead><tr><th>Date</th><th>Closing price</th></tr></thead><tbody>${priceRows}</tbody></table></div></details>
    </section>
    <div class="grid two-col">${card("Historical bootstrap ranges", `Illustrative outcomes over ${result.scenario_horizon_years} years · proposed amount ${money(result.proposed_amount)}`, `<div class="table-wrap"><table><thead><tr><th>Range</th><th>Return from start</th><th>Value of proposed amount</th></tr></thead><tbody>${scenarioRows}</tbody></table></div><p class="disclaimer">P5/P50/P95 historical bootstrap multiples; median is not a forecast. No point price target.</p>`)}${card("Portfolio fit (limited)", "Holdings are valued using delayed price history.", `<p>Your recorded portfolio: ${money(result.portfolio.market_value)}</p><p>Proposed weight after addition: ${result.portfolio.proposed_weight_after == null ? "—" : pct(result.portfolio.proposed_weight_after)}</p><p>Top-five concentration before → after: ${result.portfolio.top_five_concentration_before == null ? "—" : pct(result.portfolio.top_five_concentration_before)} → ${result.portfolio.top_five_concentration_after == null ? "—" : pct(result.portfolio.top_five_concentration_after)}</p><p>Blended entered expense ratio: ${result.portfolio.blended_expense_ratio == null ? "Not enough fee data" : pct(result.portfolio.blended_expense_ratio, 2)} · Coverage: ${result.portfolio.fee_coverage == null ? "Not recorded" : pct(result.portfolio.fee_coverage)}</p><p>Historical correlation with recorded holdings: ${Object.entries(result.portfolio.correlation_with_recorded_holdings || {}).map(([ticker, value]) => `${esc(ticker)} ${value == null ? "—" : Number(value).toFixed(2)}`).join(" · ") || "No priced comparison holdings"}</p>${holdings}<p class="disclaimer">${esc(result.portfolio.note)}</p>`)}</div>
    ${card("Assumptions and limitations", "Review these before using any analysis.", `<ul class="small">${result.limitations.map((item) => `<li>${esc(item)}</li>`).join("")}</ul><p class="disclaimer">Source: Stooq delayed daily history. Data as of ${esc(result.data_as_of)}. Verify data freshness and source terms. Historical performance does not predict future results.</p>`) }
  </div>`;
}

function portfolioReviewResult(report) {
  const rows = report.holdings.map((holding) => {
    const historical = holding.historical;
    return `<tr>
      <td><strong>${esc(holding.ticker)}</strong><small>${esc(holding.asset_class)}</small></td>
      <td>${esc(holding.quantity)}</td>
      <td>${holding.price == null ? "—" : money(holding.price, true)}</td>
      <td>${holding.market_value == null ? "—" : money(holding.market_value)}</td>
      <td>${pct(holding.weight, 1)}</td>
      <td>${holding.cost_basis > 0 ? money(holding.cost_basis) : "Not entered"}</td>
      <td>${holding.unrealized_gain_loss == null ? "—" : money(holding.unrealized_gain_loss)}</td>
      <td>${historical ? pct(historical.cagr, 1) : "—"}</td>
      <td>${historical ? pct(historical.volatility, 1) : "—"}</td>
      <td>${historical ? pct(historical.max_drawdown, 1) : "—"}</td>
      <td>${holding.expense_ratio == null ? "Not entered" : pct(holding.expense_ratio, 3)}</td>
      <td>${holding.annual_fee_estimate == null ? "—" : money(holding.annual_fee_estimate, true)}</td>
      <td>${esc(shortDate(holding.price_as_of))}<small>${esc(holding.price_status)}</small></td>
    </tr>`;
  }).join("");
  const assetRows = report.asset_mix.map((item) => `<tr><td>${esc(item.asset_class)}</td><td>${money(item.market_value)}</td><td>${pct(item.weight, 1)}</td></tr>`).join("");
  const correlationRows = report.correlations.map((item) => `<tr><td>${esc(item.left)}</td><td>${esc(item.right)}</td><td>${item.correlation == null ? "Not enough common history" : Number(item.correlation).toFixed(2)}</td><td>${esc(item.observations)}</td></tr>`).join("");
  const proxy = report.portfolio_history;
  const knownGainLoss = report.cost_basis_coverage > 0
    ? money(report.known_unrealized_gain_loss)
    : "No cost basis entered";
  const annualFees = report.fee_coverage > 0
    ? money(report.known_annual_fee_estimate, true)
    : "No expense ratios entered";
  return `<div class="stack">
    <section class="card">
      <div class="section-head"><div><div class="eyebrow">${esc(report.source)} · Reviewed ${esc(shortDate(report.reviewed_at))}</div><h2>Current portfolio review</h2><p>Price dates ${esc(shortDate(report.oldest_price_as_of))} – ${esc(shortDate(report.data_as_of))}; each holding shows its own price date.</p></div></div>
      <div class="grid metric-grid">
        ${metricCard("Priced holdings value", money(report.market_value), "Unpriced holdings excluded", `${report.priced_count} of ${report.holding_count} holdings priced`)}
        ${metricCard("Largest position", pct(report.largest_position_weight, 1), "Share of priced portfolio", "Current position values")}
        ${metricCard("Top-five concentration", pct(report.top_five_concentration, 1), "Share of priced portfolio", "Current position values")}
        ${metricCard("Gain/loss on entered basis", knownGainLoss, `Cost-basis coverage ${pct(report.cost_basis_coverage, 0)}`, "Not a tax calculation")}
        ${metricCard("Estimated annual fund fees", annualFees, `Expense-ratio coverage ${pct(report.fee_coverage, 0)}`, "Estimate from entered ratios")}
        ${metricCard("Weighted entered expense ratio", pct(report.weighted_expense_ratio, 3), "Only positions with a ratio entered", "Based on current priced values")}
      </div>
    </section>
    ${card("Position-by-position review", "Historical metrics describe each ticker's price history, not your personal return.", `<div class="table-wrap"><table><thead><tr><th>Holding / approximate type</th><th>Units</th><th>Latest price</th><th>Market value</th><th>Weight</th><th>Cost basis</th><th>Gain / loss</th><th>Historical CAGR</th><th>Annualized volatility</th><th>Max drawdown</th><th>Expense ratio</th><th>Est. annual fee</th><th>Price date / status</th></tr></thead><tbody>${rows}</tbody></table></div>`)}
    <div class="grid two-col">
      ${card("Approximate asset mix", "Ticker-based labels only; not an analysis of funds' underlying holdings.", assetRows ? `<div class="table-wrap"><table><thead><tr><th>Group</th><th>Value</th><th>Weight</th></tr></thead><tbody>${assetRows}</tbody></table></div>` : `<p class="muted small">No holdings were priced.</p>`)}
      ${card("Historical portfolio proxy", "How today's share quantities would have moved over the shared price-history period.", proxy ? `<div class="grid metric-grid">${metricCard("Annualized return", pct(proxy.metrics.cagr, 1), `${proxy.observations} shared daily prices`, `${shortDate(proxy.start_date)} – ${shortDate(proxy.end_date)}`)}${metricCard("Annualized volatility", pct(proxy.metrics.volatility, 1), "Historical daily-return variation", `${proxy.holdings_used} priced holdings`)}${metricCard("Worst drawdown", pct(proxy.metrics.max_drawdown, 1), "Peak-to-trough decline", "Historical only")}</div><p class="disclaimer">This is a hypothetical history using today's share counts and available price history. It is not your actual account performance and does not include trades, deposits, withdrawals, or dividends.</p>` : `<p class="muted small">Not enough shared price history across priced holdings to calculate a portfolio proxy.</p>`)}
    </div>
    ${card("Holding correlations", "Daily-return correlations over overlapping dates. Higher correlation means prices tended to move together in that historical sample.", correlationRows ? `<div class="table-wrap"><table><thead><tr><th>Ticker</th><th>Ticker</th><th>Correlation</th><th>Overlapping daily returns</th></tr></thead><tbody>${correlationRows}</tbody></table></div>` : `<p class="muted small">At least two priced holdings are needed for a comparison.</p>`)}
    ${card("Limitations", "Use this as a starting point for questions, not a verdict.", `<ul class="small">${report.limitations.map((item) => `<li>${esc(item)}</li>`).join("")}</ul>`)}
  </div>`;
}

start();
