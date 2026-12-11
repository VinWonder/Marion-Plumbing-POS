// Full cart page (#/cart): every line with live bulk-aware pricing and branch stock, save for later,
// an order summary, and "complete the job" suggestions. The slide-out drawer stays for quick edits.
import { api } from "../api.js";
import { cart, on, state } from "../state.js";
import { track } from "../telemetry.js";
import { debounce, html, kes, mount, plural, productArt, productCard, qtyStepper, remember, toast } from "../ui.js";

export function render(page) {
  document.title = "Cart · Marion Plumbing";
  let priced = new Map();
  let pricedBranch = "";
  let ctrl = null;
  let recsKey = "";

  mount(page, html`<div class="container-xl">
    <nav class="crumbs" aria-label="Breadcrumb"><a href="#/">Home</a><i class="bi bi-chevron-right"></i><span>Cart</span></nav>
    <div class="page-title"><div><h1>Your cart</h1><div class="sub" id="cartSub"></div></div>
      <ol class="stepper" aria-label="Checkout progress">
        <li class="current" aria-current="step"><span class="n">1</span>Cart</li>
        <li><span class="n">2</span>Details &amp; payment</li>
        <li><span class="n">3</span>Done</li></ol></div>
    <div id="cartPage"></div>
    <section class="home-sec" id="cartRecsSec" hidden><div class="sec-head"><div><h2>Complete the job</h2>
      <p>Fittings other fundis buy with what's in your cart.</p></div></div><div class="grid-products" id="cartRecsGrid"></div></section>
  </div>`);

  const $ = (s) => page.querySelector(s);

  function draw() {
    const items = cart.items();
    mount("#cartSub", items.length ? html`${plural(cart.count(), "item")} · prices and stock for <strong>${state.branch?.name || "your branch"}</strong>` : "");
    if (!items.length) {
      mount("#cartPage", html`<div class="panel cart-empty"><i class="bi bi-cart3"></i><h2>Your cart is empty</h2>
        <p class="muted">Search for a part or browse the shelves. Bulk prices apply automatically from 10 units.</p>
        <div class="d-flex flex-wrap gap-2 justify-content-center"><a class="btn-pill" href="#/products">Browse products</a>
          ${state.saved.length ? html`<a class="btn-pill-outline" href="#/saved"><i class="bi bi-heart"></i> Saved for later (${state.saved.length})</a>` : ""}</div></div>`);
      $("#cartRecsSec").hidden = true;
      return;
    }
    const line = (i) => {
      const p = priced.get(i.id);
      const unit = p ? p.unit_price_kes : i.snap.price_kes;
      const base = p ? p.base_price_kes : i.snap.price_kes;
      const bulk = unit < base - 0.5;
      const avail = p?.available_at_branch;
      const short = avail !== undefined && avail < i.qty;
      return html`<li class="cart-row" data-line="${i.id}">
        <a class="cart-row-art" href="#/product/${i.snap.slug}">${productArt({ ...i.snap, id: i.id })}</a>
        <div class="cart-row-info">
          <a class="name" href="#/product/${i.snap.slug}">${i.snap.name}</a>
          <div class="meta">${i.snap.brand ? html`${i.snap.brand} · ` : ""}SKU ${i.snap.sku}</div>
          <div class="unit">${kes(unit)} each${bulk ? html` <s class="muted">${kes(base)}</s> ${p?.flash
            ? html`<span class="flash-tag"><i class="bi bi-lightning-charge-fill"></i> Flash price</span>`
            : html`<span class="bulk-tag">Bulk price</span>`}` : ""}</div>
          ${avail === undefined ? "" : short
            ? html`<div class="stock-note warn"><i class="bi bi-exclamation-triangle"></i> Only ${avail} at this branch. Checkout can pick another branch or adjust.</div>`
            : html`<div class="stock-note ok"><i class="bi bi-check-circle"></i> In stock at ${state.branch?.name.split(" - ")[0] || "your branch"}</div>`}
          <div class="cart-row-actions">
            <button data-later="${i.id}"><i class="bi bi-heart"></i> Save for later</button>
            <button data-remove="${i.id}"><i class="bi bi-trash3"></i> Remove</button></div>
        </div>
        <div class="cart-row-qty">${qtyStepper(i.id, i.qty)}</div>
        <div class="cart-row-total kes">${kes(unit * i.qty)}</div>
      </li>`;
    };
    const subtotal = items.reduce((s, i) => s + (priced.get(i.id)?.unit_price_kes ?? i.snap.price_kes) * i.qty, 0);
    const listTotal = items.reduce((s, i) => s + (priced.get(i.id)?.base_price_kes ?? i.snap.price_kes) * i.qty, 0);
    const savings = Math.max(0, listTotal - subtotal);
    const toBulk = items.filter((i) => i.qty < 10).length;
    const session = state.session;
    mount("#cartPage", html`<div class="cart-layout">
      <div>
        <div class="panel cart-table">
          <div class="cart-head"><span>Product</span><span>Quantity</span><span>Total</span></div>
          <ul class="list-unstyled m-0">${items.map(line)}</ul>
          <div class="cart-table-foot"><a href="#/products"><i class="bi bi-arrow-left"></i> Continue shopping</a>
            <button data-clear><i class="bi bi-x-circle"></i> Empty cart</button></div>
        </div>
        ${toBulk ? html`<div class="bulk-hint"><i class="bi bi-tags"></i><span><strong>Buying for a site?</strong>
          Bulk prices apply automatically from 10 units of an item.</span></div>` : ""}
      </div>
      <aside class="panel cart-summary">
        <h2>Order summary</h2>
        <div class="sum-row"><span>Items (${cart.count()})</span><span class="kes">${kes(subtotal + savings)}</span></div>
        ${savings >= 1 ? html`<div class="sum-row save"><span>Bulk savings</span><span class="kes">−${kes(savings)}</span></div>` : ""}
        <div class="sum-row"><span>Delivery</span><span class="muted">Priced at checkout</span></div>
        <div class="sum-row total"><span>Subtotal</span><span class="kes">${kes(subtotal)}</span></div>
        <a class="btn-pill lg w-100 mt-3" href="#/checkout">Checkout <i class="bi bi-arrow-right"></i></a>
        ${session ? html`<p class="cart-acct"><i class="bi bi-person-check"></i> Signed in as <strong>${session.customer.full_name}</strong></p>`
          : html`<p class="cart-acct"><a href="#/account/sign-in?next=%2Fcheckout">Sign in</a> for faster checkout, or continue as a guest.</p>`}
        <ul class="cart-assure">
          <li><i class="bi bi-phone"></i> Pay with one M-Pesa prompt, or finalise on WhatsApp</li>
          <li><i class="bi bi-lock"></i> Prices locked for 15 minutes at checkout</li>
          <li><i class="bi bi-shop"></i> Free pickup at any branch</li></ul>
      </aside></div>`);
  }

  const reprice = debounce(async () => {
    const items = cart.items();
    if (!items.length) return;
    ctrl?.abort();
    ctrl = new AbortController();
    try {
      const res = await api.pricing(items.map((i) => ({ product_id: i.id, quantity: i.qty })), state.branchId,
                                    state.session?.customer.kind, { signal: ctrl.signal });
      priced = new Map(res.lines.map((l) => [l.product_id, l]));
      pricedBranch = String(state.branchId);
      draw();
    } catch (err) {
      if (err.name === "AbortError") return;
      if (err.code === "product_not_found") {
        const gone = new Set(err.details?.product_ids || []);
        cart.save(cart.items().filter((i) => !gone.has(i.id)));
        toast("Some items are no longer sold and were removed from your cart.", { type: "warn" });
      }
    }
  }, 250);

  async function loadRecs() {
    const ids = cart.items().map((i) => i.id);
    const key = ids.slice().sort().join(",") + "|" + state.branchId;
    if (!ids.length || key === recsKey) return;
    recsKey = key;
    try {
      const res = await api.recommendations(ids, 5, state.branchId);
      if (recsKey !== key) return;
      const recs = remember(res.items);
      $("#cartRecsSec").hidden = !recs.length;
      mount("#cartRecsGrid", recs.map(productCard));
    } catch { /* suggestions are optional */ }
  }

  page.addEventListener("click", (e) => {
    const rm = e.target.closest("[data-remove]");
    if (rm) {
      const line = cart.get(rm.dataset.remove);
      cart.remove(rm.dataset.remove);
      track("remove_from_cart", { productId: rm.dataset.remove });
      if (line) toast(html`Removed ${line.snap.name}`, { action: { label: "Undo", onClick: () => cart.add({ id: line.id, ...line.snap }, line.qty) } });
      return;
    }
    const later = e.target.closest("[data-later]");
    if (later) {
      const id = later.dataset.later;
      const line = cart.get(id);
      if (!state.isSaved(id)) state.toggleSaved(id);
      cart.remove(id);
      toast(html`${line?.snap.name || "Item"} moved to <a href="#/saved">Saved for later</a>`, { type: "ok" });
      return;
    }
    if (e.target.closest("[data-clear]")) {
      const before = cart.items();
      cart.clear();
      toast("Cart emptied", { action: { label: "Undo", onClick: () => cart.save(before) } });
      return;
    }
    const step = e.target.closest("[data-step]");
    if (step) {
      const id = step.closest("[data-qty]").dataset.qty;
      cart.setQty(id, (cart.get(id)?.qty || 0) + Number(step.dataset.step));
    }
  });
  page.addEventListener("change", (e) => {
    const box = e.target.closest("[data-qty]");
    if (box) cart.setQty(box.dataset.qty, Math.max(1, Number(e.target.value) || 1));
  });

  draw();
  reprice();
  loadRecs();
  const offs = [
    on("cart", () => { draw(); reprice(); loadRecs(); }),
    on("branch", () => { if (pricedBranch !== String(state.branchId)) { priced.clear(); draw(); reprice(); loadRecs(); } }),
    on("session", () => { draw(); reprice(); }),
  ];
  return () => { ctrl?.abort(); offs.forEach((off) => off()); };
}

