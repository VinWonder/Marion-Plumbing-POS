// Cart drawer: instant render from local snapshots, then live re-pricing (bulk-aware dynamic pricing)
// and Fundi Bundler suggestions for the whole cart.
import { api } from "./api.js";
import { flyToCart } from "./fx.js";
import { cart, on, state } from "./state.js";
import { track } from "./telemetry.js";
import { bumpCartBadge, debounce, html, kes, mount, productArt, qtyStepper, remember, toast } from "./ui.js";

let priced = new Map();       // product_id -> priced line from /api/dynamic-pricing
let pricingCtrl = null;
let recsKey = "";
let recsHtml = null;

function render() {
  const items = cart.items();
  document.getElementById("cartCount").textContent = cart.count();
  const body = document.getElementById("cartBody");
  const footer = document.getElementById("cartFooter");
  if (!items.length) {
    mount(body, html`<div class="empty"><i class="bi bi-bag-x"></i><h3 class="h5 mt-3">Your cart is empty</h3>
      <p class="muted">Search for a part or browse the shelves to get started.</p>
      <a class="btn-brand d-inline-block mt-2" href="#/">Start shopping</a></div>`);
    mount(footer, "");
    footer.hidden = true;
    return;
  }
  footer.hidden = false;
  mount(body, html`
    <div id="cartLines">${items.map((i) => {
      const p = priced.get(i.id);
      const unit = p ? p.unit_price_kes : i.snap.price_kes;
      return html`<div class="cart-line" data-line="${i.id}">
        <a href="#/product/${i.snap.slug}">${productArt({ ...i.snap, id: i.id })}</a>
        <div>
          <a class="name d-block" href="#/product/${i.snap.slug}">${i.snap.name}</a>
          <div class="unit">${kes(unit)} each${p?.flash ? html` · <span class="flash-tag"><i class="bi bi-lightning-charge-fill"></i> flash price</span>`
            : p && p.unit_price_kes < i.snap.price_kes - 0.5 ? html` · <span class="text-success fw-semibold">bulk price</span>` : ""}</div>
          <div class="d-flex align-items-center gap-2 mt-2">${qtyStepper(i.id, i.qty, true)}
            <button class="remove" data-remove="${i.id}"><i class="bi bi-trash3"></i> Remove</button></div>
        </div>
        <div class="line-total kes">${kes(unit * i.qty)}</div>
      </div>`;
    })}</div>
    <div class="cart-recs" id="cartRecs"></div>`);
  const subtotal = items.reduce((s, i) => s + (priced.get(i.id)?.unit_price_kes ?? i.snap.price_kes) * i.qty, 0);
  mount(footer, html`
    <div class="sum-row"><span>Subtotal (${cart.count()} items)</span><strong class="kes">${kes(subtotal)}</strong></div>
    <div class="sum-row muted"><span>Delivery</span><span>Calculated at checkout</span></div>
    <a class="btn-brand w-100 mt-3 d-flex justify-content-center align-items-center gap-2" href="#/checkout">
      Checkout <i class="bi bi-arrow-right"></i></a>
    <a class="btn-pill-outline w-100 mt-2" href="#/cart">View full cart</a>
    <div class="secure-note"><i class="bi bi-shield-lock"></i> Pay with M-Pesa or finalise on WhatsApp</div>`);
  loadRecs(items.map((i) => i.id));
}

const reprice = debounce(async () => {
  const items = cart.items();
  if (!items.length) return;
  pricingCtrl?.abort();
  pricingCtrl = new AbortController();
  try {
    const res = await api.pricing(items.map((i) => ({ product_id: i.id, quantity: i.qty })), state.branchId,
                                  state.session?.customer.kind, { signal: pricingCtrl.signal });
    priced = new Map(res.lines.map((l) => [l.product_id, l]));
    render();
  } catch (err) {
    if (err.code === "product_not_found") {
      const gone = new Set(err.details?.product_ids || []);
      cart.save(cart.items().filter((i) => !gone.has(i.id)));
      toast("Some items are no longer available and were removed from your cart.", { type: "warn" });
    }
  }
}, 300);

async function loadRecs(ids) {
  const key = ids.slice().sort().join(",");
  const box = document.getElementById("cartRecs");
  if (!box) return;
  if (key === recsKey && recsHtml !== null) { box.innerHTML = recsHtml; return; }
  recsKey = key;
  recsHtml = null;
  try {
    const res = await api.recommendations(ids, 3, state.branchId);
    remember(res.items);
    const content = res.items.length ? String(html`<h3>Complete the job</h3>${res.items.map((p) => html`
      <div class="mini-rec">${productArt(p)}<div><div class="name">${p.name}</div>
        <div class="why">${p.recommendation.reason}</div></div>
        <button class="btn-mini" data-add="${p.id}" aria-label="Add ${p.name}"><i class="bi bi-plus-lg"></i></button></div>`)}`) : "";
    if (recsKey !== key) return;
    recsHtml = content;
    const current = document.getElementById("cartRecs");
    if (current) current.innerHTML = content;
  } catch { /* suggestions are optional */ }
}

export function initCart() {
  const drawer = document.getElementById("cartDrawer");
  on("cart", () => { render(); reprice(); });
  on("branch", () => { priced.clear(); reprice(); });
  on("session", () => { priced.clear(); reprice(); });
  drawer.addEventListener("show.bs.offcanvas", (e) => {
    // Bootstrap re-shows any ".offcanvas.show" on window load. If the customer closed the drawer
    // (e.g. clicked Checkout) before load fired, the element is still mid-hide: veto that re-open.
    if (drawer.classList.contains("hiding")) { e.preventDefault(); return; }
    render();
    reprice();
  });
  drawer.addEventListener("click", (e) => {
    // Links navigate normally; close the drawer ourselves (covers links to the current route too).
    if (e.target.closest("a[href^='#']")) { bootstrap.Offcanvas.getInstance(drawer)?.hide(); return; }
    const rm = e.target.closest("[data-remove]");
    if (rm) {
      const line = cart.get(rm.dataset.remove);
      cart.remove(rm.dataset.remove);
      track("remove_from_cart", { productId: rm.dataset.remove });
      if (line) toast(html`Removed ${line.snap.name}`, { action: { label: "Undo", onClick: () => cart.add({ id: line.id, ...line.snap }, line.qty) } });
      return;
    }
    const step = e.target.closest("[data-step]");
    if (step) {
      const id = step.closest("[data-qty]").dataset.qty;
      cart.setQty(id, (cart.get(id)?.qty || 0) + Number(step.dataset.step));
    }
  });
  drawer.addEventListener("change", (e) => {
    const box = e.target.closest("[data-qty]");
    if (box) cart.setQty(box.dataset.qty, Math.max(1, Number(e.target.value) || 1));
  });
  render();
}

export function addToCart(product, qty = 1, button = null) {
  cart.add(product, qty);
  bumpCartBadge();
  track("add_to_cart", { productId: product.id, qty });
  if (button) {
    flyToCart(button);
    button.classList.add("done");
    const label = button.querySelector("span");
    const before = label?.textContent;
    if (label) label.textContent = "Added";
    setTimeout(() => { button.classList.remove("done"); if (label) label.textContent = before; }, 1400);
  }
  toast(html`<strong>${product.name}</strong> added to cart`, {
    type: "ok",
    action: { label: "View cart", onClick: () => {
      if (location.hash.startsWith("#/cart")) return;
      bootstrap.Offcanvas.getOrCreateInstance("#cartDrawer").show();
    } },
  });
}
