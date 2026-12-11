// App shell: hash router, header widgets, global delegated handlers.
import { addToCart, initCart } from "./cart.js";
import { getBranches, getHealth, topCategories } from "./data.js";
import { startLive } from "./live.js";
import { initAccountButton, renderAccount, renderAuth } from "./pages/account.js";
import * as cartPage from "./pages/cart.js";
import * as catalog from "./pages/catalog.js";
import * as checkout from "./pages/checkout.js";
import * as flash from "./pages/flash.js";
import * as home from "./pages/home.js";
import { renderBranches, renderNotFound, renderOrders, renderSaved } from "./pages/info.js";
import * as order from "./pages/order.js";
import * as planner from "./pages/planner.js";
import * as product from "./pages/product.js";
import * as service from "./pages/service.js";
import { initHeaderScroll, initTilt, startCountdowns } from "./fx.js";
import { initQuickView } from "./quickview.js";
import { initSearch } from "./search.js";
import { cart, on, state } from "./state.js";
import { track } from "./telemetry.js";
import { CAT_ICONS, debounce, html, mount, productCache, saveButton, setProductPhotos, toast } from "./ui.js";

/** Product photos are optional: a missing or broken manifest just means illustrations everywhere. */
async function loadProductPhotos() {
  try {
    const res = await fetch("img/products/manifest.json", { cache: "no-cache" });
    if (res.ok) setProductPhotos(await res.json());
  } catch { /* keep illustrations */ }
}

const ROUTES = [
  [/^\/?$/, () => home.render],
  [/^\/search$/, () => (p, _, q) => catalog.render(p, { mode: "search" }, q)],
  [/^\/products$/, () => (p, _, q) => catalog.render(p, { mode: "all" }, q)],
  [/^\/category\/([\w-]+)$/, (m) => (p, _, q) => catalog.render(p, { mode: "category", slug: m[1] }, q)],
  [/^\/shelf\/(.+)$/, (m) => (p, _, q) => catalog.render(p, { mode: "shelf", slug: decodeURIComponent(m[1]) }, q)],
  [/^\/product\/([\w-]+)$/, (m) => (p) => product.render(p, { slug: m[1] })],
  [/^\/checkout$/, () => checkout.render],
  [/^\/order\/([\w-]+)$/, (m) => (p, _, q) => order.render(p, { number: m[1] }, q)],
  [/^\/orders$/, () => renderOrders],
  [/^\/service$/, () => service.render],
  [/^\/branches$/, () => renderBranches],
  [/^\/saved$/, () => renderSaved],
  [/^\/cart$/, () => cartPage.render],
  [/^\/flash$/, () => flash.render],
  [/^\/planner(?:\/([\w-]+))?$/, (m) => (p) => planner.render(p, { job: m[1] })],
  [/^\/account\/(sign-in|register)$/, (m) => (p, _, q) => renderAuth(p, m[1], q)],
  [/^\/account(?:\/(orders|details|security))?$/, (m) => (p) => renderAccount(p, m[1] || "")],
];

let cleanup = null;
let search;

async function route() {
  const raw = location.hash.replace(/^#/, "") || "/";
  const [path, qs = ""] = raw.split("?");
  const query = new URLSearchParams(qs);
  if (typeof cleanup === "function") { try { cleanup(); } catch { /* ignore */ } }
  cleanup = null;

  const main = document.getElementById("main");
  const page = document.createElement("div");
  main.replaceChildren(page);
  window.scrollTo({ top: 0, behavior: "instant" });
  document.title = "Marion Plumbing Services";
  search?.close();
  if (path === "/search") search?.setValue(query.get("q") || "");

  document.getElementById("accountBtn")?.classList.toggle("on", path.startsWith("/account"));
  syncBottomNav(path);
  document.querySelectorAll("#categoryBar a").forEach((a) => a.classList.toggle("active", a.getAttribute("href") === `#${path}`));
  bootstrap.Offcanvas.getInstance("#cartDrawer")?.hide();

  let handler = renderNotFound;
  for (const [re, make] of ROUTES) {
    const m = path.match(re);
    if (m) { handler = make(m); break; }
  }
  track("page_view", { path });
  try {
    cleanup = await handler(page, {}, query);
  } catch (err) {
    console.error(err);
    mount(page, html`<div class="container-xl empty"><i class="bi bi-bug"></i><h1 class="h5 mt-3">Something went wrong loading this page</h1>
      <button class="btn-soft mt-2" onclick="location.reload()">Reload</button></div>`);
  }
  if (main.contains(page)) main.focus({ preventScroll: true });
  startCountdowns();
}

// ------------------------------------------------------------------- mobile bottom bar
function syncBottomNav(path = (location.hash.replace(/^#/, "") || "/").split("?")[0]) {
  const section = path === "/" ? "home" : path.startsWith("/planner") ? "planner" : path.startsWith("/account") ? "account"
    : path.startsWith("/cart") || path.startsWith("/checkout") ? "cart"
    : /^\/(products|category|shelf|search|product|flash)/.test(path) ? "shop" : "";
  document.querySelectorAll(".bottom-nav [data-bn]").forEach((a) => {
    const on = a.dataset.bn === section;
    a.classList.toggle("on", on);
    if (on) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
  });
}

/** Cart counts everywhere: header, bottom bar, and the little "in cart" bubble on each product card. */
function syncCartCounts() {
  const n = cart.count();
  const bn = document.getElementById("bnCartCount");
  if (bn) { bn.textContent = n; bn.hidden = n === 0; }
  const qty = new Map(cart.items().map((i) => [i.id, i.qty]));
  document.querySelectorAll("[data-incart]").forEach((el) => {
    const q = qty.get(el.dataset.incart) || 0;
    if (el.textContent !== String(q)) el.textContent = q;      // unchanged text = no mutation = no observer loop
    if (el.hidden !== (q === 0)) el.hidden = q === 0;
  });
}

function syncAccountTab() {
  const s = state.session;
  const tab = document.querySelector('.bottom-nav [data-bn="account"]');
  if (!tab) return;
  tab.href = s ? "#/account" : "#/account/sign-in";
  tab.querySelector("span").textContent = s ? s.customer.full_name.split(" ")[0].slice(0, 10) : "Account";
}

// ------------------------------------------------------------------- header widgets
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

async function initBranches() {
  try {
    state.branches = await getBranches();
  } catch {
    return;
  }
  if (!state.branches.some((b) => b.id === state.branchId)) {
    const def = state.branches.find((b) => b.code === "NYM") || state.branches[0];
    if (def) state.branchId = def.id;
  }
  const renderMenu = () => {
    const current = state.branch;
    document.getElementById("branchLabel").textContent = current ? current.name.split(" - ")[0].replace(" Branch", "") : "Branch";
    mount("#branchMenu", html`<li><h6 class="dropdown-header">Shop prices &amp; stock at</h6></li>${state.branches.map((b) => html`
      <li><button class="dropdown-item ${b.id === current?.id ? "active" : ""}" data-branch="${b.id}">${b.name}<small>${b.street_address}</small></button></li>`)}`);
  };
  renderMenu();
  document.getElementById("branchMenu").addEventListener("click", (e) => {
    const btn = e.target.closest("[data-branch]");
    if (!btn) return;
    state.branchId = Number(btn.dataset.branch);
    renderMenu();
    toast(html`Now showing prices and stock for <strong>${state.branch.name}</strong>`, { type: "ok" });
    route();
  });
}

function initOrdersMenu() {
  const render = () => {
    const orders = state.orders;
    mount("#ordersMenu", html`<li><h6 class="dropdown-header">Recent orders</h6></li>
      ${orders.length ? orders.slice(0, 5).map((o) => html`<li><a class="dropdown-item" href="#/order/${o.number}?t=${o.token}">${o.number}
        <small>KES ${Math.round(o.total).toLocaleString("en-KE")}</small></a></li>`) : html`<li><span class="dropdown-item-text muted small px-3">No orders yet</span></li>`}
      <li><hr class="dropdown-divider"></li><li><a class="dropdown-item" href="${state.session ? "#/account/orders" : "#/orders"}">All my orders</a></li>
      ${state.session ? "" : html`<li><a class="dropdown-item" href="#/account/sign-in?next=%2Faccount%2Forders">Sign in to see every order</a></li>`}
      <li><a class="dropdown-item" href="#/service">Book a plumber</a></li>`);
  };
  on("orders", render);
  on("session", render);
  render();
}

async function initCategories() {
  const bar = document.getElementById("categoryBar");
  mount(bar, html`${Array.from({ length: 9 }, () => html`<span class="sk placeholder-chip"></span>`)}`);
  try {
    const cats = await topCategories();
    mount(bar, html`<a href="#/products"><i class="bi bi-grid"></i> All products</a>
      ${cats.map((c) => html`<a href="#/category/${c.slug}" data-cat><i class="bi ${CAT_ICONS[c.slug] || "bi-grid"}"></i> ${c.name}</a>`)}
      <span class="cat-bar-gap"></span>
      <a href="#/flash" class="cat-bar-extra flash"><i class="bi bi-lightning-charge-fill"></i> Flash sales</a>
      <a href="#/planner" class="cat-bar-extra plan"><i class="bi bi-clipboard2-check"></i> Plan a job</a>`);
    fitCategoryBar();
    mount("#footerCategories", cats.slice(0, 6).map((c) => html`<li><a href="#/category/${c.slug}">${c.name}</a></li>`));
  } catch {
    mount(bar, "");
  }
}

// On desktop the bar never scrolls: categories that don't fit move, last first, into a "More" menu.
// Below 992px it stays a swipeable row.
let fitBound = false;
function fitCategoryBar() {
  const bar = document.getElementById("categoryBar");
  const more = document.getElementById("catMore");
  const menu = document.getElementById("catMoreMenu");
  const cats = [...bar.querySelectorAll("a[data-cat]")];
  const fit = () => {
    cats.forEach((a) => { a.hidden = false; });
    more.hidden = true;
    menu.replaceChildren();
    if (window.innerWidth < 992) return;
    const overflowing = () => bar.scrollWidth > bar.clientWidth + 1;
    if (!overflowing()) return;
    more.hidden = false;
    const moved = [];
    for (let i = cats.length - 1; i > 0 && overflowing(); i -= 1) { cats[i].hidden = true; moved.unshift(cats[i]); }
    mount(menu, html`${moved.map((a) => html`<li><a class="dropdown-item" href="${a.getAttribute("href")}">${a.textContent.trim()}</a></li>`)}`);
  };
  fit();
  if (!fitBound) {
    fitBound = true;
    window.addEventListener("resize", debounce(fit, 120));
    document.fonts?.ready.then(fit);
  }
}

// Floating WhatsApp button: always messages the branch the shopper picked, mentioning the page they're on.
function initWhatsAppFab() {
  const fab = document.getElementById("waFab");
  if (!fab) return;
  const sync = () => {
    const b = state.branch;
    fab.hidden = !b?.whatsapp_e164;
    if (!b?.whatsapp_e164) return;
    const where = document.title.replace(/ · Marion Plumbing.*$/, "");
    const text = `Hello Marion ${b.name.split(" - ")[0]}, I need help with: ${where}\n${location.href}`;
    fab.href = `https://wa.me/${b.whatsapp_e164.replace(/\D/g, "")}?text=${encodeURIComponent(text)}`;
    fab.querySelector("span").textContent = `Chat with ${b.name.split(" - ")[0].replace(" Branch", "")}`;
  };
  on("branch", sync);
  window.addEventListener("hashchange", () => setTimeout(sync, 300));
  fab.addEventListener("pointerenter", sync);
  fab.addEventListener("focus", sync);
  sync();
}

// ------------------------------------------------------------------- saved for later
function syncSavedCount() {
  const n = state.saved.length;
  const badge = document.getElementById("savedCount");
  badge.textContent = n;
  badge.hidden = n === 0;
}

// ------------------------------------------------------------------- global handlers
document.addEventListener("click", (e) => {
  const save = e.target.closest("[data-save]");
  if (save) {
    e.preventDefault();
    const id = save.dataset.save;
    const now = state.toggleSaved(id);
    // Every heart for this product on the page (cards in several shelves, the product page) flips together.
    document.querySelectorAll(`[data-save="${CSS.escape(id)}"]`).forEach((b) => {
      b.outerHTML = String(saveButton(id, now, [...b.classList].filter((c) => !["btn-save", "on"].includes(c)).join(" ")));
    });
    toast(now ? html`Saved. Find it under <a href="#/saved">Saved for later</a>.` : "Removed from saved", { type: now ? "ok" : "info", timeout: 2600 });
    return;
  }
  const add = e.target.closest("[data-add]");
  if (add) {
    e.preventDefault();
    const p = productCache.get(add.dataset.add);
    if (p) addToCart(p, 1, add);
  }
});

async function boot() {
  document.getElementById("year").textContent = new Date().getFullYear();
  initTheme();
  search = initSearch();
  initCart();
  initOrdersMenu();
  initAccountButton();
  initCategories();
  syncSavedCount();
  on("saved", syncSavedCount);
  initQuickView();
  initTilt();
  initHeaderScroll();
  syncCartCounts();
  on("cart", syncCartCounts);
  syncAccountTab();
  on("session", syncAccountTab);
  // Product cards are rendered by many pages: keep their "in cart" bubbles right whenever new ones appear.
  let countsQueued = false;
  new MutationObserver(() => {
    if (countsQueued) return;
    countsQueued = true;
    requestAnimationFrame(() => { countsQueued = false; syncCartCounts(); });
  }).observe(document.getElementById("main"), { childList: true, subtree: true });
  getHealth().then((h) => { state.config.mpesaMode = h.mpesa_mode; state.config.paybill = h.paybill; }).catch(() => {});
  await Promise.all([initBranches(), loadProductPhotos()]);
  initWhatsAppFab();
  window.addEventListener("hashchange", route);
  await route();
  startLive();
}

boot();
