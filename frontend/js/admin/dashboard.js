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
