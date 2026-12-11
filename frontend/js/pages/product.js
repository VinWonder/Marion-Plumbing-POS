// Product detail: live stock per branch, bulk price tiers, delivery estimator, Fundi Bundler bundle.
import { addToCart } from "../cart.js";
import { api } from "../api.js";
import { getLocations } from "../data.js";
import { reveal, splitCountdown, startCountdowns, stars } from "../fx.js";
import { cart, state } from "../state.js";
import { track } from "../telemetry.js";
import { bumpCartBadge, debounce, errorMessage, html, isIllustrative, kes, mount, productArt, qtyStepper, remember,
         saveButton, stockPill, timeAgo, toast } from "../ui.js";

function skeleton() {
  return html`<div class="container-xl"><div class="crumbs"><span class="sk d-inline-block" style="width:240px;height:14px"></span></div>
    <div class="pdp"><div class="pdp-media"><div class="art sk"></div></div>
    <div class="pdp-info"><div class="sk sk-line w-40"></div><div class="sk" style="height:38px;width:85%;margin:12px 0"></div>
      <div class="sk" style="height:42px;width:160px;margin:18px 0"></div>
      <div class="tiers">${[1, 2, 3].map(() => html`<div class="sk" style="height:58px;border-radius:14px"></div>`)}</div>
      <div class="sk" style="height:46px;width:70%;border-radius:999px;margin:18px 0"></div>
      <div class="sk" style="height:180px;border-radius:18px"></div></div></div></div>`;
}

const specLabel = (k) => k.replace(/_months$/, "").replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase());
function specValue(k, v) {
  if (k === "warranty_months") return Number(v) > 0 ? `${v} months` : "No manufacturer warranty";
  return typeof v === "string" ? v.replace(/^\w/, (c) => c.toUpperCase()) : v;
}

/** "1–9 units" / "10–24 units" / "25+ units", derived from the tiers the API returns. */
function tierLabel(t, next) {
  if (!next) return `${t.min_quantity}+ units`;
  const top = next.min_quantity - 1;
  return top === t.min_quantity ? `${top} unit${top === 1 ? "" : "s"}` : `${t.min_quantity}–${top} units`;
}

const tierFor = (tiers, qty) => [...tiers].reverse().find((t) => qty >= t.min_quantity) || tiers[0];

export async function render(page, params) {
  mount(page, skeleton());
  let p;
  try {
    p = await api.product(params.slug, state.branchId);
  } catch (err) {
    mount(page, html`<div class="container-xl empty"><i class="bi bi-question-circle"></i>
      <h1 class="h4 mt-3">${err.status === 404 ? "We couldn't find that product" : errorMessage(err)}</h1>
      <a class="btn-soft d-inline-block mt-2" href="#/">Back to the shop</a></div>`);
    return;
  }
  remember([p, ...p.frequently_bought_together]);
  track("product_view", { productId: p.id });
  state.rememberViewed(p);
  document.title = `${p.name} · Marion Plumbing`;

  // During a capped flash sale bigger tiers can cost more than the sale price: only show tiers that save money.
  const showTiers = p.price_tiers.filter((t, i) => i === 0 || t.unit_price_kes < p.price_tiers[0].unit_price_kes);
  const best = p.price_tiers.reduce((a, b) => (b.unit_price_kes < a.unit_price_kes ? b : a), p.price_tiers[0]);
  const specs = Object.entries(p.specs || {}).filter(([, v]) => v !== null && v !== "");
  const recs = p.frequently_bought_together;

  mount(page, html`<div class="container-xl fade-in">
    <nav class="crumbs" aria-label="Breadcrumb"><a href="#/">Home</a><i class="bi bi-chevron-right"></i>
      <a href="#/category/${p.category}">${p.category_name}</a><i class="bi bi-chevron-right"></i><span>${p.name}</span></nav>
    <div class="pdp">
      <div class="pdp-media">${productArt(p)}
        <div class="pdp-badges">${p.price_kes < p.base_price_kes - 0.5
            ? html`<span class="badge-pill off">-${Math.round((1 - p.price_kes / p.base_price_kes) * 100)}%</span>` : ""}
          ${p.is_trending ? html`<span class="badge-pill trend">Trending</span>` : ""}
          ${p.segment ? html`<span class="badge-pill neutral">${p.segment}</span>` : ""}</div>
        ${isIllustrative(p) ? html`<span class="photo-note"><i class="bi bi-info-circle"></i> Photo for illustration. Check size and finish in the specs.</span>` : ""}
      </div>
      <div class="pdp-info">
        <a class="pdp-brand" href="#/products?brand=${encodeURIComponent(p.brand)}">${p.brand}</a>
        <h1>${p.name}</h1>
        <div class="pdp-sku">SKU ${p.sku}${p.size_spec ? ` · ${p.size_spec}` : ""}
          ${p.rating_count ? html` · ${stars(p.rating_avg, p.rating_count, { link: "#reviews" })}` : ""}</div>
        ${p.flash ? html`<div class="pdp-flash"><div class="pdp-flash-top"><span><i class="bi bi-lightning-charge-fill"></i> Flash sale</span>
            ${splitCountdown(p.flash.ends_at, "Ends in")}</div>
          ${p.flash.units_cap ? html`<div class="flash-meter lg"><span style="width:${Math.max(6, Math.round((p.flash.sold / p.flash.units_cap) * 100))}%"></span></div>
            <small>${p.flash.remaining} of ${p.flash.units_cap} left at this price</small>` : ""}</div>` : ""}
        <div class="pdp-price"><span class="price kes" id="unitPrice">${kes(p.price_kes)}</span>
          ${p.price_kes < p.base_price_kes - 0.5 ? html`<span class="price-was kes">${kes(p.base_price_kes)}</span>` : ""}
          <span class="muted">per ${p.unit_of_measure}</span></div>
        ${showTiers.length > 1 ? html`<div class="opt-label">Buy more, pay less <span class="muted">· tap a tier to set the quantity</span></div>` : ""}
        ${p.flash?.units_cap ? html`<div class="muted small mb-2"><i class="bi bi-info-circle"></i> The flash price covers up to ${p.flash.remaining} units per order. Larger orders pay the normal price.</div>` : ""}
        <div class="tiers" role="list" aria-label="Bulk pricing" ${showTiers.length > 1 ? "" : "hidden"}>${showTiers.map((t, i, all) => html`
          <div class="tier ${t === best && best.min_quantity > 1 ? "best" : ""}" role="listitem" data-tier="${t.min_quantity}">
            <small>${tierLabel(t, all[i + 1])}</small>
            <strong class="kes">${kes(t.unit_price_kes)}</strong>
            ${t.min_quantity > 1 && t.unit_price_kes < all[0].unit_price_kes
              ? html`<span class="tier-save">save ${Math.round((1 - t.unit_price_kes / all[0].unit_price_kes) * 100)}%</span>` : ""}
            <i class="bi bi-check-circle-fill tier-check" aria-hidden="true"></i></div>`)}</div>
        <div class="mb-2">${stockPill(p.id, p.stock.branch_id, p.stock.available, p.stock.message)}</div>
        <div class="buy-row">
          ${qtyStepper("pdp", 1)}
          <button class="btn-pill lg" id="addBtn" ${p.stock.available <= 0 ? "disabled" : ""}><i class="bi bi-cart-plus"></i> <span>Add to cart</span></button>
          <button class="btn-pill-dark lg" id="buyNow" ${p.stock.available <= 0 ? "disabled" : ""}>Buy now</button>
          ${saveButton(p.id, state.isSaved(p.id), "lg")}
        </div>
        <div class="muted small mb-3" id="lineTotal">&nbsp;</div>
        ${p.stock.available <= 0 ? html`<form class="notify-box" id="notifyForm" novalidate>
          <div><strong><i class="bi bi-bell"></i> Out of stock at ${p.stock.branch_name.split(" - ")[0]}</strong>
            <span>Leave your number and we'll WhatsApp you when it's back.</span></div>
          <div class="notify-row"><input class="form-control" type="tel" inputmode="tel" name="phone" placeholder="07XX XXX XXX"
              value="${state.customer.phone || ""}" aria-label="Your phone number" required>
            <button class="btn-pill-dark" type="submit">Notify me</button></div>
          <div class="notify-msg" id="notifyMsg" role="status"></div></form>` : ""}

        <div class="trust-grid">
          <div class="trust-cell wide"><span class="trust-ic"><i class="bi bi-truck"></i></span><div class="flex-grow-1">
            <strong>Delivery to your area</strong>
            <div class="d-flex gap-2 flex-wrap align-items-center mt-1">
              <select class="form-select form-select-sm w-auto" id="estArea" aria-label="Delivery area"><option value="">Choose your area…</option></select>
              <span class="small" id="estOut" style="min-height:1.4em"></span></div></div></div>
          <div class="trust-cell"><span class="trust-ic"><i class="bi bi-phone"></i></span><div><strong>Pay by M-Pesa</strong>
            <span>One prompt to your phone, or finish the order on WhatsApp</span></div></div>
          <div class="trust-cell"><span class="trust-ic"><i class="bi bi-shop"></i></span><div><strong>Collect at a branch</strong>
            <span>Free pickup, usually ready in about 30 minutes</span></div></div>
          ${state.branch?.whatsapp_e164 ? html`<a class="trust-cell" target="_blank" rel="noopener"
            href="https://wa.me/${state.branch.whatsapp_e164.replace(/\D/g, "")}?text=${encodeURIComponent(
              `Hello ${state.branch.name.split(" - ")[0]}, is this in stock?\n${p.name} (SKU ${p.sku})\n${location.href}`)}">
            <span class="trust-ic wa"><i class="bi bi-whatsapp"></i></span><div><strong>Ask the branch <i class="bi bi-arrow-right"></i></strong>
            <span>Check sizes or stock with ${state.branch.name.split(" - ")[0]} on WhatsApp</span></div></a>` : ""}
          <div class="trust-cell"><span class="trust-ic"><i class="bi bi-patch-check"></i></span><div><strong>${
            specs.find(([k]) => k === "warranty_months") && Number(p.specs.warranty_months) > 0 ? `${p.specs.warranty_months}-month warranty` : "Sold by Marion branches"}</strong>
            <span>${p.brand} · full specifications below</span></div></div>
        </div>

        <details class="branch-avail" open>
          <summary><i class="bi bi-broadcast"></i> Availability by branch <span class="live-tag">Live</span></summary>
          <ul class="branch-stock">${p.stock_by_branch.map((b) => html`<li><span>${b.branch_name}</span>
            ${stockPill(p.id, b.branch_id, b.available, b.available <= 0 ? "Out of stock" : b.stock_state === "low_stock" ? `Only ${b.available} left` : `${b.available} in stock`)}</li>`)}</ul>
        </details>
      </div>
    </div>

    ${recs.length ? html`<section class="bundle" aria-labelledby="bundleTitle">
      <div class="sec-head"><div><h2 id="bundleTitle">Fundi bundle</h2>
        <p>Plumbers who bought this usually also needed:</p></div><span class="tag">Frequently bought together</span></div>
      <div class="bundle-row">${recs.map((r) => html`<label class="bundle-item">
          ${productArt(r)}
          <span><span class="name d-block">${r.name}</span>
            <span class="d-flex justify-content-between align-items-center gap-2">
              <strong class="kes small">${kes(r.price_kes)}</strong>
              <input class="form-check-input m-0" type="checkbox" data-bundle="${r.id}" checked aria-label="Include ${r.name}">
            </span>
            <span class="why d-block">${r.recommendation.lift ? `${r.recommendation.lift}× more likely together` : r.recommendation.reason}</span></span>
        </label>`)}</div>
      <div class="bundle-foot"><span>Bundle total: <strong class="kes" id="bundleTotal"></strong></span>
        <button class="btn-pill" id="addBundle"><i class="bi bi-cart-plus"></i> Add bundle to cart</button></div>
    </section>` : ""}

    <section class="reviews reveal" id="reviews" aria-labelledby="reviewsTitle">
      <div class="sec-head"><div><h2 id="reviewsTitle">Customer reviews</h2><p>From customers who bought this from Marion.</p></div></div>
      <div id="reviewsBody"><div class="sk" style="height:140px;border-radius:18px"></div></div>
    </section>

    <section class="row g-3 pdp-more">
      <div class="col-lg-7"><div class="panel p-4 h-100"><h2 class="h5">About this product</h2><p class="mb-0">${p.description}</p></div></div>
      <div class="col-lg-5"><div class="panel p-4 h-100"><h2 class="h5">Specifications</h2>
        <dl class="specs mb-0"><dt>SKU</dt><dd>${p.sku}</dd><dt>Brand</dt><dd>${p.brand}</dd>
          ${p.size_spec ? html`<dt>Size</dt><dd>${p.size_spec}</dd>` : ""}<dt>Weight</dt><dd>${p.weight_kg} kg</dd>
          ${specs.filter(([k]) => k !== "size").map(([k, v]) => html`<dt>${specLabel(k)}</dt><dd>${specValue(k, v)}</dd>`)}</dl></div></div>
    </section></div>`);

  // ---- quantity + tiered unit price
  const qtyBox = page.querySelector('[data-qty="pdp"]');
  const qtyInput = qtyBox.querySelector("input");
  const getQty = () => Math.max(1, Math.min(10000, Math.floor(Number(qtyInput.value) || 1)));
  const refreshLine = () => {
    const qty = getQty();
    const tier = tierFor(p.price_tiers, qty);
    mount("#unitPrice", kes(tier.unit_price_kes));
    const next = p.price_tiers.find((t) => t.min_quantity > qty);
    // Nudge only when the next break is close enough to be a realistic top-up (at most double the current quantity).
    const nudge = next && next.unit_price_kes < tier.unit_price_kes && next.min_quantity <= Math.max(qty * 2, 5)
      ? html`<div class="tier-nudge"><i class="bi bi-lightbulb"></i> Add <strong>${next.min_quantity - qty}</strong> more
          to pay <strong>${kes(next.unit_price_kes)}</strong> each. You'd save
          <strong>${kes(qty * tier.unit_price_kes - qty * next.unit_price_kes)}</strong> on the ${qty} you're buying.
          <button type="button" class="btn-link-x" data-settier="${next.min_quantity}">Make it ${next.min_quantity}</button></div>`
      : "";
    mount("#lineTotal", html`${qty} × ${kes(tier.unit_price_kes)} = <strong>${kes(qty * tier.unit_price_kes)}</strong>
      ${tier.min_quantity > 1 ? html` · <span class="text-success fw-semibold">bulk price applied</span>` : ""}${nudge}`);
    page.querySelectorAll("[data-tier]").forEach((el) => el.classList.toggle("current", Number(el.dataset.tier) === tier.min_quantity));
    estimate();
  };
  page.addEventListener("click", (e) => {
    const set = e.target.closest("[data-settier], [data-tier]");
    if (!set) return;
    qtyInput.value = set.dataset.settier || set.dataset.tier;
    refreshLine();
  });

  // ---- photo zoom (real product photos only): the zoom follows the pointer
  const photo = page.querySelector(".pdp-media .art.photo");
  if (photo) {
    photo.classList.add("zoomable");
    photo.addEventListener("pointermove", (e) => {
      const r = photo.getBoundingClientRect();
      photo.style.setProperty("--zx", `${((e.clientX - r.left) / r.width) * 100}%`);
      photo.style.setProperty("--zy", `${((e.clientY - r.top) / r.height) * 100}%`);
    });
  }
  qtyBox.addEventListener("click", (e) => {
    const step = e.target.closest("[data-step]");
    if (step) { qtyInput.value = getQty() + Number(step.dataset.step) || 1; refreshLine(); }
  });
  qtyInput.addEventListener("input", debounce(refreshLine, 200));

  page.querySelector("#addBtn").addEventListener("click", (e) => addToCart(p, getQty(), e.currentTarget));
  page.querySelector("#buyNow").addEventListener("click", () => { addToCart(p, getQty()); location.hash = "#/checkout"; });

  // ---- bundle
  const bundleTotal = () => {
    const picked = recs.filter((r) => page.querySelector(`[data-bundle="${r.id}"]`)?.checked);
    mount("#bundleTotal", kes(p.price_kes + picked.reduce((s, r) => s + r.price_kes, 0)));
    return picked;
  };
  if (recs.length) {
    bundleTotal();
    page.querySelector(".bundle-row").addEventListener("change", bundleTotal);
    page.querySelector("#addBundle").addEventListener("click", () => {
      const picked = bundleTotal();
      if (!cart.get(p.id)) cart.add(p, 1);
      picked.forEach((r) => { cart.add(r, 1); track("add_to_cart", { productId: r.id, qty: 1, source: "bundle" }); });
      bumpCartBadge();
      toast(html`Added a bundle of <strong>${picked.length + 1}</strong> items`, {
        type: "ok", action: { label: "View cart", onClick: () => bootstrap.Offcanvas.getOrCreateInstance("#cartDrawer").show() } });
    });
  }

  // ---- delivery estimate (delivery-cost model)
  const areaSel = page.querySelector("#estArea");
  let estCtrl = null;
  async function estimate() {
    const sc = Number(areaSel.value);
    if (!sc) return;
    estCtrl?.abort();
    estCtrl = new AbortController();
    mount("#estOut", html`<span class="muted"><span class="spinner-border spinner-border-sm"></span> Calculating…</span>`);
    try {
      const q = await api.deliveryQuote(sc, [{ product_id: p.id, quantity: getQty() }], { signal: estCtrl.signal });
      mount("#estOut", html`<strong class="kes">${kes(q.fee_kes)}</strong> · ${q.eta_text} · <span class="muted">${q.vehicle_class}, ${q.distance_km} km from ${q.origin_branch_name.split(" - ")[0]}</span>`);
    } catch (err) {
      if (err.name !== "AbortError") mount("#estOut", html`<span class="text-danger">${errorMessage(err)}</span>`);
    }
  }
  getLocations().then((counties) => {
    let preferred = 0;
    try { preferred = Number(localStorage.getItem("marion.estArea") || 0); } catch { /* ignore */ }
    areaSel.insertAdjacentHTML("beforeend", String(html`${counties.map((c) => html`<optgroup label="${c.county}">
      ${c.sub_counties.map((s) => html`<option value="${s.id}" ${s.id === preferred ? "selected" : ""}>${s.name}</option>`)}</optgroup>`)}`));
    if (preferred) estimate();
