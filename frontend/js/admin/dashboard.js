// Phase 4: operations dashboard. Commerce KPIs, ML pipeline health, Fundi Bundler rules, K-Means segments
// and the fraud review queue. Every chart has a table twin; one filter row (period + branch) drives all charts.
import { adminApi, api, ApiError } from "../api.js";
import { debounce, errorMessage, html, maskPhone, mount, timeAgo, toast } from "../ui.js";
import * as viz from "./charts.js";

const KEY_STORE = "marion.adminKey";
const FILTER_STORE = "marion.ops.filters";
const TABS = ["overview", "ml", "rules", "segments", "review"];

const S = {
  key: sessionStorage.getItem(KEY_STORE) || "",
  admin: null,
  branches: [],
  filters: { days: 30, branchId: null, ...JSON.parse(sessionStorage.getItem(FILTER_STORE) || "{}") },
  rules: { q: "", min_lift: 1, sort: "lift" },
  segment: "all",
  segmentQuery: "",
  tab: "overview",
  ctrl: null,
  charts: new Map(),   // id -> { chart: () => void, table: () => void, mode: "chart" | "table" }
};

// ------------------------------------------------------------------- formatting
const SERIES_1 = "var(--series-1)";
const SERIES_2 = "var(--series-2)";
const MODEL_NAMES = {
  delivery_cost: "Delivery cost", dynamic_pricing: "Dynamic pricing", fraud: "Fraud risk",
  lead_scoring: "Lead scoring", fundi_bundler: "Fundi Bundler", product_segments: "Product segments",
};
const TASK_ICONS = { regression: "bi-graph-up-arrow", classification: "bi-funnel", association: "bi-diagram-3",
                     clustering: "bi-grid-3x3-gap" };
const dayDate = (d) => new Date(`${String(d).slice(0, 10)}T00:00:00`);
const dayShort = (d) => dayDate(d).toLocaleDateString("en-KE", { day: "numeric", month: "short" });
const dayLong = (d) => dayDate(d).toLocaleDateString("en-KE", { weekday: "short", day: "numeric", month: "short", year: "numeric" });
const num = (v, d = 2) => (v === null || v === undefined || Number.isNaN(Number(v)) ? "—" : Number(v).toFixed(d));
const human = (s) => String(s).replace(/^(num|cat)__/, "").replace(/_/g, " ");
const duration = (s) => (s === null || s === undefined ? "—" : s < 60 ? `${s.toFixed(1)} s` : `${Math.floor(s / 60)} min ${Math.round(s % 60)} s`);

function metricValue(key, v) {
  if (v === null || v === undefined) return "—";
  if (/kes/.test(key)) return viz.kesFull(v);
  if (["rules", "baskets", "k"].includes(key)) return viz.full(v);
  if (/recall|precision|accuracy/.test(key)) return viz.pct(v, 1);
  return num(v, key.includes("lift") ? 2 : 3);
}

// ------------------------------------------------------------------- shell
function setKey(key) {
  S.key = key;
  S.admin = key ? adminApi(key) : null;
  if (key) sessionStorage.setItem(KEY_STORE, key); else sessionStorage.removeItem(KEY_STORE);
  document.getElementById("signOut").hidden = !key;
  document.getElementById("tabs").hidden = !key;
}

function saveFilters() { sessionStorage.setItem(FILTER_STORE, JSON.stringify(S.filters)); }

function initTheme() {
  const btn = document.getElementById("themeToggle");
  const sync = () => {
    const dark = document.documentElement.getAttribute("data-bs-theme") === "dark";
    btn.innerHTML = `<i class="bi ${dark ? "bi-sun" : "bi-moon-stars"}"></i>`;
    document.querySelector('meta[name="theme-color"]').content = dark ? "#071315" : "#0b5563";
  };
  btn.addEventListener("click", () => {
    const next = document.documentElement.getAttribute("data-bs-theme") === "dark" ? "light" : "dark";
    document.documentElement.setAttribute("data-bs-theme", next);
    try { localStorage.setItem("marion.theme", next); } catch { /* ignore */ }
    sync();
  });
  sync();
}

function handleError(err, where) {
  if (err?.name === "AbortError" || S.ctrl?.signal.aborted) return;
  if (err instanceof ApiError && (err.status === 401 || err.status === 503)) {
    setKey("");
    renderLogin(err.status === 503 ? "Admin endpoints are disabled on this server. Set ADMIN_API_KEY and restart the API."
                                    : "That admin key was rejected. Enter it again.");
    return;
  }
  const msg = errorMessage(err);
  if (where) mount(where, html`<div class="ops-error"><i class="bi bi-exclamation-triangle"></i> ${msg}
    <button class="btn-soft btn-sm ms-2" data-retry>Retry</button></div>`);
  else if (msg) toast(msg, { type: "err" });
}

// ------------------------------------------------------------------- login
function renderLogin(message = "") {
  const main = document.getElementById("main");
  mount(main, html`<section class="ops-login panel fade-in">
    <div class="state-icon wait"><i class="bi bi-key"></i></div>
    <h1 class="h4 mt-3">Operations dashboard</h1>
    <p class="muted">Enter the server's <code>ADMIN_API_KEY</code>. It is kept only for this browser tab.</p>
    <form id="loginForm" class="w-100" novalidate>
      <label class="form-label" for="adminKey">Admin key</label>
      <input class="form-control" id="adminKey" type="password" autocomplete="current-password" required minlength="1">
      <div class="invalid-feedback" id="loginError">${message}</div>
      <button class="btn-brand w-100 mt-2" type="submit">Open dashboard</button>
    </form>
  </section>`);
  const form = document.getElementById("loginForm");
  form.querySelector("input").focus();
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const key = form.adminKey.value.trim();
    if (!key) return;
    const btn = form.querySelector("button");
    btn.disabled = true;
    try {
      await adminApi(key).reviewQueue();
      setKey(key);
      route();
    } catch (err) {
      btn.disabled = false;
      document.getElementById("loginError").textContent =
        err instanceof ApiError && err.status === 401 ? "That key was rejected." :
        err instanceof ApiError && err.status === 503 ? "Admin endpoints are disabled on this server (ADMIN_API_KEY is unset)." :
        errorMessage(err);
    }
  });
}

// ------------------------------------------------------------------- chart cards with a table twin
function card(id, title, sub = "", { tall = false, table = true, actions = "" } = {}) {
  return html`<section class="ops-card panel" aria-labelledby="${id}-t">
    <header class="ops-card-head">
      <div><h2 id="${id}-t">${title}</h2>${sub ? html`<p>${sub}</p>` : ""}</div>
      <div class="ops-card-actions">${actions}${table ? html`<button class="btn-view" data-view="${id}" aria-pressed="false"
        title="Show as table"><i class="bi bi-table"></i><span>Table</span></button>` : ""}</div>
    </header>
    <div class="ops-viz ${tall ? "tall" : ""}" id="${id}"><div class="sk ops-sk"></div></div>
  </section>`;
}

// Charts are drawn to their container width; each host is watched so a late stylesheet, a scrollbar
// appearing or a window resize redraws it at the right size.
const resizer = new ResizeObserver((entries) => {
  for (const e of entries) {
    const entry = S.charts.get(e.target.id);
    if (entry?.mode === "chart" && Math.abs(Math.round(e.contentRect.width) - (entry.width || 0)) >= 4) redraw(e.target.id);
  }
});
const pending = new Set();
function redraw(id) {
  if (pending.has(id)) return;
  pending.add(id);
  requestAnimationFrame(() => { pending.delete(id); draw(id); });
}

function register(id, chart, table) {
  const entry = S.charts.get(id) || { mode: "chart" };
  Object.assign(entry, { chart, table });
  S.charts.set(id, entry);
  const host = document.getElementById(id);
  if (host) resizer.observe(host);
  draw(id);
}

function draw(id) {
  const entry = S.charts.get(id);
  const host = document.getElementById(id);
  if (!entry || !host) return;
  host.replaceChildren();
  entry.width = Math.round(host.getBoundingClientRect().width);
  (entry.mode === "table" && entry.table ? entry.table : entry.chart)(host);
  const btn = document.querySelector(`[data-view="${id}"]`);
  if (btn) {
    const table = entry.mode === "table";
    btn.setAttribute("aria-pressed", String(table));
    btn.innerHTML = `<i class="bi ${table ? "bi-bar-chart" : "bi-table"}"></i><span>${table ? "Chart" : "Table"}</span>`;
    btn.title = table ? "Show as chart" : "Show as table";
  }
}

function empty(host, text) {
  host.replaceChildren();
  const d = document.createElement("div");
  d.className = "ops-empty";
  d.textContent = text;
  host.appendChild(d);
}

// ------------------------------------------------------------------- filter row
function filterRow({ branch = true } = {}) {
  const periods = [[7, "7 days"], [30, "30 days"], [90, "90 days"], [365, "12 months"]];
  return html`<div class="ops-filters" role="group" aria-label="Dashboard filters">
    <div class="ops-seg" role="radiogroup" aria-label="Period">${periods.map(([d, label]) => html`
      <button role="radio" aria-checked="${S.filters.days === d}" class="${S.filters.days === d ? "on" : ""}" data-days="${d}">${label}</button>`)}
    </div>
    ${branch ? html`<select class="form-select ops-select" id="branchFilter" aria-label="Branch">
      <option value="">All branches</option>
      ${S.branches.map((b) => html`<option value="${b.id}" ${b.id === S.filters.branchId ? "selected" : ""}>${b.name}</option>`)}
    </select>` : ""}
    <button class="btn-icon ms-auto" data-refresh title="Refresh"><i class="bi bi-arrow-clockwise"></i><span class="d-none d-sm-inline">Refresh</span></button>
  </div>`;
}

// ------------------------------------------------------------------- overview
function kpiTile(label, value, delta, { goodWhenUp = true, sub = "", points = false } = {}) {
  let d = "";
  if (delta !== null && delta !== undefined && Number.isFinite(delta)) {
    const up = delta > 0.0005; const down = delta < -0.0005;
    const good = up ? goodWhenUp : down ? !goodWhenUp : null;
    d = html`<span class="kpi-delta ${good === true ? "good" : good === false ? "bad" : ""}">
      <i class="bi ${up ? "bi-arrow-up-right" : down ? "bi-arrow-down-right" : "bi-dash"}" aria-hidden="true"></i>
      ${up ? "+" : ""}${(delta * 100).toFixed(1)}${points ? " pts" : "%"}<span class="visually-hidden"> versus previous period</span></span>`;
  }
  return html`<div class="kpi panel"><div class="kpi-label">${label}</div><div class="kpi-value">${value}</div>
    <div class="kpi-foot">${d}<span class="muted">${sub}</span></div></div>`;
}

const change = (cur, prev) => (prev ? (cur - prev) / prev : null);

const PAYMENT_PARTS = [
  { keys: ["success"], label: "Paid", color: "var(--st-good)", icon: "bi-check-circle" },
  { keys: ["initiated", "pending"], label: "In progress", color: "var(--st-neutral)", icon: "bi-hourglass-split" },
  { keys: ["cancelled"], label: "Cancelled by customer", color: "var(--st-warning)", ink: "#0b0b0b", icon: "bi-x-circle" },
  { keys: ["timeout"], label: "Timed out", color: "var(--st-serious)", ink: "#0b0b0b", icon: "bi-clock-history" },
  { keys: ["failed", "reversed"], label: "Failed / reversed", color: "var(--st-critical)", icon: "bi-exclamation-octagon" },
];

async function renderOverview(main, signal) {
  mount(main, html`${filterRow()}
    <div class="kpi-grid" id="kpis">${Array.from({ length: 6 }, () => html`<div class="kpi panel"><div class="sk" style="height:84px"></div></div>`)}</div>
    <div class="ops-grid two">
      ${card("revenueDaily", "Revenue per day", "Paid, processing, dispatched and delivered orders")}
      ${card("ordersDaily", "Orders per day", "All orders placed, any status")}
    </div>
    <div class="ops-grid three">
      ${card("payMix", "M-Pesa payment outcomes", "Share of payment attempts in the period", { table: true })}
      ${card("channels", "Orders by channel", "Web checkout vs WhatsApp hand-off and walk-ins")}
      ${card("topProducts", "Top products by revenue", "Realised orders only")}
    </div>`);
  const d = await S.admin.overview(S.filters.days, S.filters.branchId, { signal });
  const k = d.kpis; const p = d.previous;
  const label = S.filters.days === 365 ? "previous 12 months" : `previous ${S.filters.days} days`;
  mount("#kpis", html`
    ${kpiTile("Revenue", viz.kesCompact(k.revenue), change(k.revenue, p.revenue), { sub: `vs ${label}` })}
    ${kpiTile("Paid orders", viz.full(k.paid_orders), change(k.paid_orders, p.paid_orders), { sub: `${viz.full(k.orders)} placed` })}
    ${kpiTile("Average order", viz.kesFull(k.aov), change(k.aov, p.aov))}
    ${kpiTile("Payment success", viz.pct(k.payment_success_rate, 1),
              k.payment_success_rate !== null && p.payment_success_rate ? k.payment_success_rate - p.payment_success_rate : null,
              { sub: "of settled M-Pesa prompts", points: true })}
    ${kpiTile("Held for review", viz.full(k.held), change(k.held, p.held), { goodWhenUp: false, sub: "fraud gate" })}
    ${kpiTile("Service leads", viz.full(d.leads.leads), null, { sub: `${viz.full(d.leads.high)} high priority` })}`);

  const daily = d.daily.map((r) => ({ x: r.day, y: r.revenue, orders: r.orders }));
  const dailyTable = (host) => viz.table(host, [
    { key: "x", label: "Day", format: (v) => dayLong(v) },
    { key: "orders", label: "Orders", num: true, format: viz.full },
    { key: "y", label: "Revenue", num: true, format: viz.kesFull }], [...daily].reverse());
  register("revenueDaily", (host) => (daily.some((r) => r.y > 0)
    ? viz.lineChart(host, { points: daily, label: "Revenue", yFormat: viz.compact, valueFormat: viz.kesFull,
                            xFormat: (x, long) => (long ? dayLong(x) : dayShort(x)), color: SERIES_1 })
    : empty(host, "No paid orders in this period.")), dailyTable);
  register("ordersDaily", (host) => viz.columnChart(host, {
    data: daily.map((r) => ({ label: r.x, value: r.orders })), label: "Orders", color: SERIES_2,
    xFormat: (r, long) => (long ? dayLong(r.label) : dayShort(r.label)) }), dailyTable);

  const parts = PAYMENT_PARTS.map((part) => ({ ...part, value: part.keys.reduce((s, key) => s + (d.payment_outcomes[key] || 0), 0) }));
  register("payMix", (host) => (parts.some((x) => x.value)
    ? viz.segmentedBar(host, { parts, label: "Payment outcomes" })
    : empty(host, "No M-Pesa prompts in this period.")),
  (host) => viz.table(host, [{ key: "label", label: "Outcome" }, { key: "value", label: "Payments", num: true, format: viz.full }], parts));

  register("channels", (host) => (d.channels.length
    ? viz.barList(host, { data: d.channels.map((c) => ({ label: c.channel, value: c.orders,
        extra: [{ value: viz.kesFull(c.revenue), label: "revenue" }] })), label: "orders", color: SERIES_1 })
    : empty(host, "No orders in this period.")),
  (host) => viz.table(host, [{ key: "channel", label: "Channel" }, { key: "orders", label: "Orders", num: true, format: viz.full },
                             { key: "revenue", label: "Revenue", num: true, format: viz.kesFull }], d.channels));

  register("topProducts", (host) => (d.top_products.length
    ? viz.barList(host, { data: d.top_products.map((t) => ({ label: t.name, value: t.revenue,
        extra: [{ value: viz.full(t.units), label: "units" }] })), valueFormat: viz.kesCompact, label: "revenue", color: SERIES_1 })
    : empty(host, "No realised sales in this period.")),
  (host) => viz.table(host, [{ key: "sku", label: "SKU" }, { key: "name", label: "Product" },
                             { key: "units", label: "Units", num: true, format: viz.full },
                             { key: "revenue", label: "Revenue", num: true, format: viz.kesFull }], d.top_products));
}

// ------------------------------------------------------------------- ML pipeline
function statusChip(status) {
  const map = { success: ["good", "bi-check-circle-fill", "Success"], failed: ["critical", "bi-x-octagon-fill", "Failed"],
                running: ["neutral", "bi-arrow-repeat", "Running"] };
  const [cls, icon, label] = map[status] || ["neutral", "bi-question-circle", status];
  return html`<span class="st-chip ${cls}"><i class="bi ${icon}" aria-hidden="true"></i>${label}</span>`;
}

function modelCard(m) {
  const a = m.active;
  if (!a) {
    return html`<article class="model-card panel"><header><i class="bi ${TASK_ICONS[m.task] || "bi-cpu"}"></i>
      <h3>${MODEL_NAMES[m.name] || m.name}</h3></header><p class="muted">No active version.</p></article>`;
  }
  const drivers = Object.entries(m.top_features || {}).slice(0, 6);
  const signed = m.name === "fraud";
  return html`<article class="model-card panel">
    <header><span class="model-icon"><i class="bi ${TASK_ICONS[m.task] || "bi-cpu"}" aria-hidden="true"></i></span>
      <div><h3>${MODEL_NAMES[m.name] || m.name}</h3><small class="muted">${a.algorithm}</small></div>
      <span class="spark" data-spark="${m.name}" title="${a.headline[0]?.label || ""} across ${m.versions.length} versions"></span></header>
    <dl class="model-metrics">${a.headline.map((h) => html`<div><dt>${h.label}</dt><dd>${metricValue(h.key, h.value)}</dd></div>`)}</dl>
    <div class="model-meta muted"><span><i class="bi bi-tag"></i> ${a.version}</span>
      <span><i class="bi bi-clock"></i> trained ${timeAgo(a.trained_at)}</span>
      <span><i class="bi bi-database"></i> ${viz.full(a.training_rows || 0)} rows</span>
      <span><i class="bi bi-layers"></i> ${m.versions.length} versions</span></div>
    ${drivers.length ? html`<details class="model-drivers"><summary>Top drivers${signed ? " (coefficients)" : ""}</summary>
      <div class="drivers" data-drivers="${m.name}"></div>
      ${signed ? html`<p class="muted small mb-0"><i class="bi bi-arrow-up"></i> raises risk · <i class="bi bi-arrow-down"></i> lowers risk</p>` : ""}
    </details>` : ""}
  </article>`;
}

async function renderML(main, signal) {
  mount(main, html`${filterRow()}
    <div class="ops-section-head"><h2>Models in production</h2>
      <button class="btn-soft btn-sm" id="reloadModels"><i class="bi bi-arrow-repeat"></i> Hot-reload active versions</button></div>
    <div class="model-grid" id="models">${Array.from({ length: 6 }, () => html`<div class="model-card panel"><div class="sk" style="height:180px"></div></div>`)}</div>
    <div class="ops-grid two">
      ${card("fraudHist", "Fraud score distribution", "Orders scored in the period; the line is the review threshold")}
      ${card("inference", "Inference volume", "Predictions logged per model in the period")}
    </div>
    <div class="ops-grid two">
      ${card("fraudDecisions", "Fraud gate decisions", "By checkout stage", { table: false })}
      ${card("runs", "Pipeline runs", "Most recent 40 feature-build and training stages", { table: false })}
    </div>`);
  document.getElementById("reloadModels").addEventListener("click", async (e) => {
    e.currentTarget.disabled = true;
    try {
      const r = await S.admin.reloadModels();
      const errs = Object.keys(r.load_errors || {});
      toast(errs.length ? `Reloaded; unavailable: ${errs.join(", ")}` : `Reloaded ${Object.keys(r.loaded).length} models`,
            { type: errs.length ? "warn" : "ok" });
    } catch (err) { handleError(err); } finally { e.currentTarget.disabled = false; }
  });

  const d = await S.admin.ml(S.filters.days, S.filters.branchId, { signal });
  mount("#models", d.models.length ? d.models.map(modelCard)
    : html`<div class="ops-empty">No models registered yet. Run <code>python -m ml all</code>.</div>`);
  for (const m of d.models) {
    const key = m.active?.headline[0]?.key;
    const values = key ? m.versions.map((v) => v.headline.find((h) => h.key === key)?.value).filter((v) => typeof v === "number") : [];
    const spark = document.querySelector(`[data-spark="${m.name}"]`);
    if (spark) viz.sparkline(spark, values, { color: SERIES_1 });
    const host = document.querySelector(`[data-drivers="${m.name}"]`);
    if (host) {
      const signed = m.name === "fraud";
      viz.barList(host, {
        data: Object.entries(m.top_features).slice(0, 6).map(([f, v]) => ({
          label: `${signed ? (v >= 0 ? "↑ " : "↓ ") : ""}${human(f)}`, value: Math.abs(v),
          extra: signed ? [{ value: num(v, 3), label: "coefficient" }] : [] })),
        valueFormat: (v) => num(v, 3), label: signed ? "|coefficient|" : "importance", color: signed ? SERIES_2 : SERIES_1 });
    }
  }

  const fraud = d.models.find((m) => m.name === "fraud");
  const threshold = fraud?.review_threshold;
  const hist = d.fraud_histogram.map((b) => ({ ...b, label: `${b.from.toFixed(2)}`, value: b.n }));
  register("fraudHist", (host) => (hist.some((b) => b.value)
    ? viz.columnChart(host, { data: hist, label: "Orders", color: SERIES_1, tickEvery: 4,
        xFormat: (b, long) => (long ? `Score ${b.from.toFixed(2)}–${b.to.toFixed(2)}` : b.from.toFixed(1)),
        marker: typeof threshold === "number" ? { position: threshold * hist.length, label: `Review ≥ ${threshold.toFixed(2)}` } : null })
    : empty(host, "No orders were scored in this period.")),
  (host) => viz.table(host, [{ key: "label", label: "Score from", format: (_, r) => `${r.from.toFixed(2)}–${r.to.toFixed(2)}` },
                             { key: "n", label: "Orders", num: true, format: viz.full }], hist));

  register("inference", (host) => (d.inference.length
    ? viz.barList(host, { data: d.inference.map((r) => ({ label: MODEL_NAMES[r.name] || r.name, value: r.predictions })),
                          label: "predictions", color: SERIES_1 })
    : empty(host, "No predictions logged in this period.")),
  (host) => viz.table(host, [{ key: "name", label: "Model", format: (v) => MODEL_NAMES[v] || v },
                             { key: "predictions", label: "Predictions", num: true, format: viz.full }], d.inference));

  register("fraudDecisions", (host) => {
    if (!d.fraud_decisions.length) return empty(host, "No fraud decisions in this period.");
    const icon = { allow: ["good", "bi-check-circle-fill"], review: ["warning", "bi-eye-fill"], block: ["critical", "bi-slash-circle-fill"] };
    mount(host, html`<div class="viz-table-wrap"><table class="viz-table"><thead><tr><th scope="col">Stage</th>
      <th scope="col">Decision</th><th scope="col" class="num">Orders</th></tr></thead><tbody>
      ${d.fraud_decisions.map((r) => { const [cls, ic] = icon[r.decision] || ["neutral", "bi-question-circle"];
        return html`<tr><td>${human(r.stage || "—")}</td><td><span class="st-chip ${cls}"><i class="bi ${ic}" aria-hidden="true"></i>${r.decision}</span></td>
        <td class="num">${viz.full(r.n)}</td></tr>`; })}</tbody></table></div>`);
  });

  register("runs", (host) => {
    if (!d.runs.length) return empty(host, "No pipeline runs recorded yet.");
    mount(host, html`<div class="viz-table-wrap scroll"><table class="viz-table"><thead><tr><th scope="col">Stage</th>
      <th scope="col">Status</th><th scope="col" class="num">Rows</th><th scope="col" class="num">Duration</th><th scope="col">Started</th></tr></thead><tbody>
      ${d.runs.map((r) => html`<tr title="${r.error || ""}"><td>${human(r.stage)}${r.error ? html`<div class="run-error">${r.error}</div>` : ""}</td>
        <td>${statusChip(r.status)}</td><td class="num">${r.rows_processed === null ? "—" : viz.full(r.rows_processed)}</td>
        <td class="num">${duration(r.seconds)}</td><td>${timeAgo(r.started_at)}</td></tr>`)}</tbody></table></div>`);
  });
}

// ------------------------------------------------------------------- Fundi Bundler rules
async function renderRules(main, signal) {
  if (!document.getElementById("rulesFilters")) {
    mount(main, html`<div class="ops-filters" id="rulesFilters" role="group" aria-label="Rule filters">
        <div class="search ops-search"><i class="bi bi-search" aria-hidden="true"></i>
          <input id="ruleQ" type="search" placeholder="Find a product in any rule…" aria-label="Filter rules by product" maxlength="80" value="${S.rules.q}"></div>
        <label class="ops-inline">Min lift
          <select class="form-select ops-select" id="ruleLift">${[1, 1.5, 2, 3, 5].map((v) => html`<option value="${v}" ${v === S.rules.min_lift ? "selected" : ""}>${v}×</option>`)}</select></label>
        <label class="ops-inline">Sort by
          <select class="form-select ops-select" id="ruleSort">${["lift", "confidence", "support"].map((v) => html`<option value="${v}" ${v === S.rules.sort ? "selected" : ""}>${v}</option>`)}</select></label>
      </div>
      <p class="muted" id="rulesModel">&nbsp;</p>
      ${card("rulesScatter", "Support vs confidence", "Each dot is one rule; hover for lift. Upper right = common and reliable.", { table: false })}
      ${card("rulesTable", "Association rules", "If a fundi buys the left side, they also buy the right side", { table: false })}`);
    const reload = debounce(() => load(renderRules), 250);
    document.getElementById("ruleQ").addEventListener("input", (e) => { S.rules.q = e.target.value.trim(); reload(); });
    document.getElementById("ruleLift").addEventListener("change", (e) => { S.rules.min_lift = Number(e.target.value); load(renderRules); });
    document.getElementById("ruleSort").addEventListener("change", (e) => { S.rules.sort = e.target.value; load(renderRules); });
  }
  const d = await S.admin.rules({ ...S.rules, q: S.rules.q || null, limit: 300 }, { signal });
  document.getElementById("rulesModel").textContent = d.model
    ? `Model ${d.model.version} · ${viz.full(Number(d.model.baskets || 0))} baskets mined · ${viz.full(d.model.rules)} rules in total · trained ${timeAgo(d.model.trained_at)} · showing ${d.rules.length} of ${d.total} matching`
    : "No active Fundi Bundler model. Run python -m ml all.";
  const join = (a) => (a || []).join(" + ");
  register("rulesScatter", (host) => (d.rules.length
    ? viz.scatter(host, {
        points: d.rules.map((r) => ({ x: r.support, y: r.confidence, series: "rule", label: `${join(r.if_names)} → ${join(r.then_names)}`, r })),
        series: [{ key: "rule", label: "Rule", color: SERIES_1 }], xLabel: "Support (share of baskets)", yLabel: "Confidence",
        xFormat: (v) => viz.pct(v, 1), yFormat: (v) => viz.pct(v), label: "Association rules by support and confidence",
        describe: (p) => [{ color: true, value: `${num(p.r.lift)}×`, label: "lift" },
                          { value: viz.pct(p.r.confidence, 1), label: "confidence" }, { value: viz.pct(p.r.support, 2), label: "support" }] })
    : empty(host, "No rules match these filters.")));
  register("rulesTable", (host) => (d.rules.length
    ? mount(host, html`<div class="viz-table-wrap scroll"><table class="viz-table"><thead><tr><th scope="col">If the basket has</th>
        <th scope="col" aria-label="then"></th><th scope="col">Recommend</th><th scope="col" class="num">Support</th>
        <th scope="col" class="num">Confidence</th><th scope="col" class="num">Lift</th></tr></thead><tbody>
        ${d.rules.map((r) => html`<tr><td>${join(r.if_names)}</td><td class="muted"><i class="bi bi-arrow-right"></i></td>
          <td><strong>${join(r.then_names)}</strong></td><td class="num">${viz.pct(r.support, 2)}</td>
          <td class="num">${viz.pct(r.confidence, 1)}</td><td class="num"><span class="lift">${num(r.lift)}×</span></td></tr>`)}
        </tbody></table></div>`)
    : empty(host, "No rules match these filters.")));
}

// ------------------------------------------------------------------- K-Means segments
const SEG_ICONS = { "Top Trending": "bi-fire", "Bulk Contractor Deals": "bi-boxes", "Essential Repair Items": "bi-tools",
                    "Big-Ticket Upgrades": "bi-gem", "Seasonal Picks": "bi-cloud-sun", "Steady Sellers": "bi-check2-circle" };
const mean = (xs) => (xs.length ? xs.reduce((s, v) => s + v, 0) / xs.length : null);

async function renderSegments(main, signal) {
  mount(main, html`<div class="ops-grid two">
      ${card("segSizes", "Products per segment", "K-Means clusters, labelled by their defining trait")}
      ${card("segProfiles", "Segment profiles", "Mean of each clustering feature (raw scale)", { table: false })}
    </div>
    ${card("segProducts", "Products", "", { table: false })}`);
  const rows = await S.admin.segments({ signal });
  if (!rows.length) { empty(document.getElementById("segSizes"), "No active segmentation model. Run python -m ml all."); return; }
  const groups = new Map();
  for (const r of rows) { if (!groups.has(r.segment_label)) groups.set(r.segment_label, []); groups.get(r.segment_label).push(r); }
  const summary = [...groups].map(([label, items]) => ({
    label, products: items.length,
    trending: items.filter((i) => i.features.is_trending).length,
    view_to_purchase: mean(items.map((i) => i.features.view_to_purchase_ratio ?? 0)),
    cart_rate: mean(items.map((i) => i.features.cart_rate ?? 0)),
    units_per_line: mean(items.map((i) => Math.expm1(i.features.log_units_per_line ?? 0))),
    trend: mean(items.map((i) => i.features.trend_90d ?? 0)),
    returns: mean(items.map((i) => i.features.return_rate ?? 0)),
    price: mean(items.map((i) => Math.expm1(i.features.log_base_price ?? 0))),
  })).sort((a, b) => b.products - a.products);

  register("segSizes", (host) => viz.barList(host, {
    data: summary.map((s) => ({ label: s.label, value: s.products, extra: [{ value: viz.full(s.trending), label: "flagged trending" }] })),
    label: "products", color: SERIES_1 }),
  (host) => viz.table(host, [{ key: "label", label: "Segment" }, { key: "products", label: "Products", num: true },
                             { key: "trending", label: "Trending", num: true }], summary));

  register("segProfiles", (host) => viz.table(host, [
    { key: "label", label: "Segment" },
    { key: "price", label: "Avg price", num: true, format: (v) => viz.kesFull(v) },
    { key: "view_to_purchase", label: "View→buy", num: true, format: (v) => viz.pct(v, 1) },
    { key: "cart_rate", label: "Cart rate", num: true, format: (v) => viz.pct(v, 1) },
    { key: "units_per_line", label: "Units/line", num: true, format: (v) => num(v, 1) },
    { key: "trend", label: "90d trend", num: true, format: (v) => num(v, 2) },
    { key: "returns", label: "Returns", num: true, format: (v) => viz.pct(v, 1) }], summary));

  const productsHost = document.getElementById("segProducts");
  const drawProducts = () => {
    const q = S.segmentQuery.toLowerCase();
    const list = rows.filter((r) => (S.segment === "all" || r.segment_label === S.segment)
      && (!q || r.name.toLowerCase().includes(q) || r.sku.toLowerCase().includes(q)));
    mount(productsHost, html`<div class="ops-filters">
        <div class="chip-list" role="radiogroup" aria-label="Segment">
          ${["all", ...groups.keys()].map((g) => html`<button class="chip ${S.segment === g ? "active" : ""}" role="radio"
            aria-checked="${S.segment === g}" data-seg="${g}">${g === "all" ? "All" : html`<i class="bi ${SEG_ICONS[g] || "bi-circle"}"></i> ${g}`}</button>`)}
        </div>
        <div class="search ops-search ms-auto"><i class="bi bi-search" aria-hidden="true"></i>
          <input id="segQ" type="search" placeholder="Filter products…" aria-label="Filter products" value="${S.segmentQuery}"></div>
      </div>
      <div class="viz-table-wrap scroll"><table class="viz-table"><thead><tr><th scope="col">SKU</th><th scope="col">Product</th>
        <th scope="col">Segment</th><th scope="col" class="num">Trend score</th><th scope="col" class="num">View→buy</th>
        <th scope="col" class="num">Distance to centroid</th></tr></thead><tbody>
        ${list.map((r) => html`<tr><td class="muted">${r.sku}</td><td>${r.name}${r.features.is_trending ? html` <span class="badge-soft badge-trend">Trending</span>` : ""}</td>
          <td><i class="bi ${SEG_ICONS[r.segment_label] || "bi-circle"}" aria-hidden="true"></i> ${r.segment_label}</td>
          <td class="num">${num(r.features.trend_score, 2)}</td><td class="num">${viz.pct(r.features.view_to_purchase_ratio, 1)}</td>
          <td class="num">${num(r.centroid_distance, 2)}</td></tr>`)}
      </tbody></table></div><p class="muted small mt-2 mb-0">${list.length} of ${rows.length} products</p>`);
    productsHost.querySelector("#segQ").addEventListener("input", debounce((e) => {
      S.segmentQuery = e.target.value.trim(); drawProducts();
      const input = productsHost.querySelector("#segQ"); input.focus(); input.setSelectionRange(input.value.length, input.value.length);
    }, 200));
  };
  productsHost.addEventListener("click", (e) => {
    const b = e.target.closest("[data-seg]");
    if (b) { S.segment = b.dataset.seg; drawProducts(); }
  });
  drawProducts();
}

// ------------------------------------------------------------------- fraud review queue
function updateReviewCount(n) {
  const badge = document.getElementById("reviewCount");
  badge.hidden = !n;
  badge.textContent = n > 99 ? "99+" : String(n);
}

const SIGNAL_LABELS = {
  is_new_account: "New account", ip_far_from_destination: "IP far from delivery", payer_mismatch: "Different payer",
  failed_attempts: "Failed payments", phone_attempts_24h: "Attempts 24 h", device_customers: "Accounts on device",
  is_night: "Night order", amount_vs_history: "Amount vs history",
};

function signalChips(signals) {
  return Object.entries(signals || {}).filter(([, v]) => v !== null && v !== 0 && v !== false).map(([k, v]) => {
    const flag = v === true || v === 1;
    return html`<span class="signal">${SIGNAL_LABELS[k] || human(k)}${flag ? "" : html`<strong>${typeof v === "number" ? num(v, v % 1 ? 2 : 0) : v}</strong>`}</span>`;
  });
}

async function renderReview(main, signal) {
  mount(main, html`<div class="ops-section-head"><div><h2>Orders held by the fraud gate</h2>
      <p class="muted mb-0">Approving releases the order to fulfilment; rejecting cancels it and returns stock. Both write a fraud label for the next training run.</p></div>
      <button class="btn-icon" data-refresh title="Refresh"><i class="bi bi-arrow-clockwise"></i></button></div>
    <div id="queue">${Array.from({ length: 3 }, () => html`<div class="review-card panel"><div class="sk" style="height:110px"></div></div>`)}</div>`);
  const rows = await S.admin.reviewQueue({ signal });
  updateReviewCount(rows.length);
  const queue = document.getElementById("queue");
  if (!rows.length) {
    mount(queue, html`<div class="ops-empty panel"><i class="bi bi-shield-check"></i><p class="mb-0">Nothing is waiting for review.</p></div>`);
    return;
  }
  mount(queue, rows.map((o) => html`<article class="review-card panel" data-order="${o.order_number}">
    <div class="review-main">
      <div class="review-id"><strong>${o.order_number}</strong><span class="muted">${o.full_name} · ${maskPhone(o.phone_e164)}</span>
        <span class="muted small">placed ${timeAgo(o.placed_at)}${o.paid_at ? html` · <span class="text-success-emphasis">paid</span>` : " · unpaid"}</span></div>
      <div class="review-score"><span class="muted small">Risk score</span>
        <strong>${num(o.fraud_score, 2)}</strong>
        <div class="prob-bar" aria-hidden="true"><span style="width:${Math.round((o.fraud_score || 0) * 100)}%;background:var(--st-critical)"></span></div></div>
      <div class="review-total"><span class="muted small">Total</span><strong>${viz.kesFull(o.total_kes)}</strong></div>
    </div>
    ${o.status_reason ? html`<p class="small mb-2"><i class="bi bi-info-circle"></i> ${o.status_reason}</p>` : ""}
    <div class="signals">${signalChips(o.last_fraud_assessment?.signals)}</div>
    <div class="review-actions">
      <input class="form-control form-control-sm" maxlength="500" placeholder="Note (optional): e.g. called customer, confirmed" aria-label="Review note for ${o.order_number}">
      <button class="btn-soft btn-sm" data-decision="reject"><i class="bi bi-x-lg"></i> Reject</button>
      <button class="btn-brand btn-sm" data-decision="approve"><i class="bi bi-check-lg"></i> Approve</button>
    </div>
  </article>`));
}

async function decide(btn) {
  const cardEl = btn.closest("[data-order]");
  const number = cardEl.dataset.order;
  const decision = btn.dataset.decision;
  if (decision === "reject" && !confirm(`Reject ${number}? The order will be cancelled and its stock released.`)) return;
  cardEl.querySelectorAll("button").forEach((b) => { b.disabled = true; });
  try {
    await S.admin.review(number, decision, cardEl.querySelector("input").value.trim());
    toast(html`${number} <strong>${decision === "approve" ? "approved" : "rejected"}</strong>`, { type: "ok" });
    cardEl.classList.add("out");
    setTimeout(() => {
      cardEl.remove();
      const left = document.querySelectorAll("#queue [data-order]").length;
      updateReviewCount(left);
      if (!left) load(renderReview);
    }, 250);
  } catch (err) {
    cardEl.querySelectorAll("button").forEach((b) => { b.disabled = false; });
    if (err instanceof ApiError && err.status === 409) toast(err.message, { type: "warn" });
    else handleError(err);
  }
}

// ------------------------------------------------------------------- router
const RENDER = { overview: renderOverview, ml: renderML, rules: renderRules, segments: renderSegments, review: renderReview };

async function load(renderer) {
  S.ctrl?.abort();
  S.ctrl = new AbortController();
  const main = document.getElementById("main");
  try {
    await renderer(main, S.ctrl.signal);
  } catch (err) {
    handleError(err, document.querySelector("#main .ops-card .ops-viz, #main #queue, #main #models") || main);
  }
}

function route() {
  if (!S.key) { renderLogin(); return; }
  const tab = location.hash.replace(/^#/, "");
  S.tab = TABS.includes(tab) ? tab : "overview";
  document.querySelectorAll("#tabs a").forEach((a) => {
    const on = a.dataset.tab === S.tab;
    a.classList.toggle("active", on);
    if (on) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
  });
  document.title = `${document.querySelector(`#tabs a[data-tab="${S.tab}"] span`).textContent} · Marion Ops`;
  S.charts.clear();
  document.getElementById("main").replaceChildren();
  load(RENDER[S.tab]);
  if (S.tab !== "review") S.admin.reviewQueue().then((r) => updateReviewCount(r.length)).catch(() => {});
}

document.addEventListener("click", (e) => {
  const view = e.target.closest("[data-view]");
  if (view) {
    const entry = S.charts.get(view.dataset.view);
    if (entry) { entry.mode = entry.mode === "table" ? "chart" : "table"; draw(view.dataset.view); }
    return;
  }
  const days = e.target.closest("[data-days]");
  if (days) { S.filters.days = Number(days.dataset.days); saveFilters(); route(); return; }
  if (e.target.closest("[data-refresh], [data-retry]")) { route(); return; }
  const decision = e.target.closest("[data-decision]");
  if (decision) decide(decision);
});

document.addEventListener("change", (e) => {
  if (e.target.id === "branchFilter") {
    S.filters.branchId = e.target.value ? Number(e.target.value) : null;
    saveFilters();
    route();
  }
});

document.getElementById("signOut").addEventListener("click", () => { setKey(""); S.ctrl?.abort(); renderLogin(); });

async function boot() {
  initTheme();
  setKey(S.key);
  window.addEventListener("hashchange", route);
  try { S.branches = await api.branches(); } catch { S.branches = []; }
  if (S.filters.branchId && !S.branches.some((b) => b.id === S.filters.branchId)) S.filters.branchId = null;
  route();
}

boot();
