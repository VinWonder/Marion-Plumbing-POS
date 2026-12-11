// Small pages: my orders, saved for later, branches, 404.
import { api } from "../api.js";
import { getBranches } from "../data.js";
import { on, state } from "../state.js";
import { errorMessage, html, kes, mount, plural, productCard, remember, skeletons, timeAgo, toast } from "../ui.js";

export function renderOrders(page) {
  if (state.session) { location.replace("#/account/orders"); return; }
  const orders = state.orders;
  mount(page, html`<div class="container-xl"><div class="page-head"><div><h1>My orders</h1>
    <div class="sub">Orders placed on this device. Use the link in your receipt on other devices.</div></div></div>
    <div class="signed-in-note guest mb-4"><i class="bi bi-person"></i><span><a href="#/account/sign-in?next=%2Faccount%2Forders">Sign in</a> or
      <a href="#/account/register?next=%2Faccount%2Forders">create an account</a> to see every order placed with your phone number, on any device.</span></div>
    ${orders.length ? html`<div class="row g-3">${orders.map((o) => html`<div class="col-md-6 col-lg-4">
        <a class="panel p-4 d-block h-100" href="#/order/${o.number}?t=${o.token}">
          <div class="d-flex justify-content-between"><strong>${o.number}</strong><span class="muted small">${timeAgo(o.placed)}</span></div>
          <div class="fs-5 fw-bold kes mt-2" style="color:var(--text)">${kes(o.total)}</div>
          <span class="small">Track order <i class="bi bi-arrow-right"></i></span></a></div>`)}</div>`
      : html`<div class="empty"><i class="bi bi-receipt"></i><p class="mt-3">No orders yet on this device.</p>
        <a class="btn-brand d-inline-block" href="#/">Start shopping</a></div>`}</div>`);
}

/** Saved for later: ids live in this browser; prices and stock are fetched live for the current branch. */
export async function renderSaved(page) {
  document.title = "Saved for later · Marion Plumbing";
  const ids = state.saved;
  mount(page, html`<div class="container-xl">
    <nav class="crumbs" aria-label="Breadcrumb"><a href="#/">Home</a><i class="bi bi-chevron-right"></i><span>Saved for later</span></nav>
    <div class="page-title"><h1>Saved for later</h1><span class="count" id="savedTotal">${plural(ids.length, "product")}</span></div>
    <div class="grid-products" id="savedGrid">${ids.length ? skeletons(Math.min(ids.length, 10)) : ""}</div></div>`);
  const empty = html`<div class="empty" style="grid-column:1/-1"><i class="bi bi-heart"></i><h2 class="h5 mt-3">Nothing saved yet</h2>
    <p class="muted">Tap the heart on any product to keep it here, with live prices and stock.</p>
    <a class="btn-pill" href="#/products">Browse products</a></div>`;
  if (!ids.length) { mount("#savedGrid", empty); return; }
  try {
    const items = remember(await api.productsByIds(ids, state.branchId));
    mount("#savedGrid", items.length ? items.map(productCard) : empty);
  } catch (err) {
    mount("#savedGrid", html`<div class="empty" style="grid-column:1/-1"><p>${errorMessage(err)}</p></div>`);
  }
  // Un-saving from this page removes the card straight away.
  const off = on("saved", (list) => {
    page.querySelectorAll("[data-product]").forEach((card) => { if (!list.includes(card.dataset.product)) card.remove(); });
    mount("#savedTotal", plural(list.length, "product"));
    if (!list.length) mount("#savedGrid", empty);
  });
  return off;
}

export async function renderBranches(page) {
  mount(page, html`<div class="container-xl"><div class="page-head"><div><h1>Branches</h1>
    <div class="sub">Mon–Sat 7:30am–6:30pm · Sun 9am–2pm</div></div></div><div class="row g-3" id="brList">
    ${[1, 2, 3, 4].map(() => html`<div class="col-md-6"><div class="panel p-4" style="height:190px"><div class="sk sk-line w-60"></div><div class="sk sk-line w-80"></div></div></div>`)}</div></div>`);
  try {
    const branches = await getBranches();
    mount("#brList", branches.map((b) => html`<div class="col-md-6"><div class="panel p-4 h-100" style="min-height:190px">
      <div class="d-flex justify-content-between align-items-start gap-2"><h2 class="h5 mb-1">${b.name}</h2>
        ${state.branchId === b.id || (!state.branchId && b.code === "NYM") ? html`<span class="badge text-bg-success">Your branch</span>` : ""}</div>
      <p class="muted mb-3"><i class="bi bi-geo-alt"></i> ${b.street_address}</p>
      <div class="d-flex flex-wrap gap-2">
        <a class="btn-soft" target="_blank" rel="noopener" href="https://www.google.com/maps/search/?api=1&query=${b.lat},${b.lng}"><i class="bi bi-map"></i> Directions</a>
        <a class="btn-wa" target="_blank" rel="noopener" href="https://wa.me/${b.whatsapp_e164.replace("+", "")}"><i class="bi bi-whatsapp"></i> Chat</a>
        <button class="btn-soft" data-set-branch="${b.id}">Shop this branch</button></div></div></div>`));
    if (!page.dataset.bound) {
      page.dataset.bound = "1";
      page.addEventListener("click", (e) => {
        const btn = e.target.closest("[data-set-branch]");
        if (!btn) return;
        state.branchId = Number(btn.dataset.setBranch);
        toast("Prices and stock now show this branch", { type: "ok" });
        renderBranches(page);
      });
    }
  } catch (err) {
    mount("#brList", html`<p>${errorMessage(err)}</p>`);
  }
}

export function renderNotFound(page) {
  mount(page, html`<div class="container-xl empty"><i class="bi bi-signpost-split"></i><h1 class="h4 mt-3">Page not found</h1>
    <a class="btn-brand d-inline-block mt-2" href="#/">Go home</a></div>`);
}
