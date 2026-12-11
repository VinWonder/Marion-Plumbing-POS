// Quick look: the essentials of a product in a modal (photo, price, tiers, stock, quantity, add to cart)
// without leaving the shelf. Opened by any [data-quick="<slug>"] button.
import { addToCart } from "./cart.js";
import { api } from "./api.js";
import { splitCountdown, startCountdowns, stars } from "./fx.js";
import { state } from "./state.js";
import { errorMessage, html, kes, mount, productArt, qtyStepper, remember, stockPill } from "./ui.js";

let modal = null;
let current = null;

function body(p) {
  const off = p.price_kes < p.base_price_kes - 0.5;
  const out = p.stock.available <= 0;
  return html`<div class="qv-body" data-product="${p.id}">
    <div class="qv-media">${productArt(p)}
      ${off ? html`<span class="badge-pill ${p.flash ? "flash" : "off"}">${p.flash ? html`<i class="bi bi-lightning-charge-fill"></i> ` : ""}-${Math.round((1 - p.price_kes / p.base_price_kes) * 100)}%</span>` : ""}</div>
    <div class="qv-info">
      <span class="pdp-brand">${p.brand || ""}</span>
      <h2 id="qvTitle">${p.name}</h2>
      ${stars(p.rating_avg, p.rating_count)}
      <div class="pdp-price"><span class="price kes">${kes(p.price_kes)}</span>
        ${off ? html`<span class="price-was kes">${kes(p.base_price_kes)}</span>` : ""}<span class="muted">per ${p.unit_of_measure}</span></div>
      ${p.flash ? html`<div class="qv-flash"><i class="bi bi-lightning-charge-fill"></i> Flash sale ${splitCountdown(p.flash.ends_at)}</div>` : ""}
      ${p.price_tiers.length > 1 && p.price_tiers.at(-1).unit_price_kes < p.price_tiers[0].unit_price_kes
        ? html`<div class="qv-tiers">${p.price_tiers.map((t) => html`<span><small>${t.min_quantity}+</small> <strong class="kes">${kes(t.unit_price_kes)}</strong></span>`)}</div>` : ""}
      <div class="mb-3">${stockPill(p.id, p.stock.branch_id, p.stock.available, p.stock.message)}</div>
      <div class="buy-row">${qtyStepper("qv", 1)}
        <button class="btn-pill" id="qvAdd" ${out ? "disabled" : ""}><i class="bi bi-cart-plus"></i> <span>${out ? "Out of stock" : "Add to cart"}</span></button></div>
      <p class="qv-desc">${p.description}</p>
      <a class="view-all" href="#/product/${p.slug}">Full details, reviews and delivery <i class="bi bi-arrow-right"></i></a>
    </div></div>`;
}

export async function openQuickView(slug) {
  const el = document.getElementById("quickView");
  modal ??= new bootstrap.Modal(el);
  current = slug;
  const box = el.querySelector(".modal-body");
  mount(box, html`<div class="qv-loading"><span class="spinner-border"></span></div>`);
  modal.show();
  try {
    const p = await api.product(slug, state.branchId);
    if (current !== slug) return;
    remember([p]);
    mount(box, body(p));
    startCountdowns();
    const qty = () => Math.max(1, Math.min(10000, Math.floor(Number(box.querySelector('[data-qty="qv"] input').value) || 1)));
    box.querySelector('[data-qty="qv"]').addEventListener("click", (e) => {
      const step = e.target.closest("[data-step]");
      if (step) { const i = box.querySelector('[data-qty="qv"] input'); i.value = Math.max(1, qty() + Number(step.dataset.step)); }
    });
    box.querySelector("#qvAdd").addEventListener("click", (e) => addToCart(p, qty(), e.currentTarget));
    box.querySelector("a.view-all").addEventListener("click", () => modal.hide());
  } catch (err) {
    mount(box, html`<div class="empty"><i class="bi bi-exclamation-circle"></i><p class="mt-2">${errorMessage(err)}</p></div>`);
  }
}

export function initQuickView() {
  document.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-quick]");
    if (!btn) return;
    e.preventDefault();
    openQuickView(btn.dataset.quick);
  });
  window.addEventListener("hashchange", () => modal?.hide());
}
