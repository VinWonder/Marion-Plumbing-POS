// One-page checkout: contact -> fulfilment -> payment, with a live signed quote on the right.
import { api } from "../api.js";
import { getBranches, getLocations } from "../data.js";
import { openPaymentFlow } from "../pay.js";
import { cart, state } from "../state.js";
import { track } from "../telemetry.js";
import { debounce, errorMessage, html, kes, mount, toast } from "../ui.js";

const PHONE = /^(?:\+?254|0)?[17]\d{8}$/;
const cleanPhone = (v) => String(v || "").replace(/[\s\-()]/g, "");

export async function render(page) {
  const items = cart.items();
  if (!items.length) {
    mount(page, html`<div class="container-xl empty"><i class="bi bi-bag"></i><h1 class="h4 mt-3">Your cart is empty</h1>
      <a class="btn-brand d-inline-block mt-2" href="#/">Browse products</a></div>`);
    return;
  }
  track("checkout_start", { lines: items.length });
  const session = state.session;
  const [counties, branches, lastAddress] = await Promise.all([getLocations().catch(() => []), getBranches().catch(() => []),
    session ? api.myAddresses().then((a) => a[0] || null).catch(() => null) : null]);
  // Signed in: details come from the account; a first checkout on this device also gets the latest address.
  const saved = { ...state.customer };
  if (session) {
    const c = session.customer;
    Object.assign(saved, { phone: "0" + c.phone.slice(-9), name: c.full_name, email: c.email || "" });
    if (!saved.subCountyId && lastAddress) {
      Object.assign(saved, { subCountyId: lastAddress.sub_county_id, address: lastAddress.address_line, landmark: lastAddress.landmark || "" });
    } else if (!saved.subCountyId && c.default_sub_county_id) {
      saved.subCountyId = c.default_sub_county_id;
    }
  }
  const savedArea = saved.subCountyId || null;
  const savedCounty = counties.find((c) => c.sub_counties.some((s) => s.id === savedArea))?.county_id || "";

  mount(page, html`<div class="container-xl">
    <div class="page-title checkout-head"><div><h1>Checkout</h1><div class="sub">Secure, one page, about a minute.</div></div>
      <ol class="stepper" aria-label="Checkout progress">
        <li class="done"><a href="#/cart"><span class="n"><i class="bi bi-check-lg"></i></span>Cart</a></li>
        <li class="current" aria-current="step"><span class="n">2</span>Details &amp; payment</li>
        <li><span class="n">3</span>Done</li></ol></div>
    <form class="checkout" id="coForm" novalidate>
      <div>
        <section class="panel step">
          <h2><span class="n">1</span> Your details</h2>
          ${session ? html`<div class="signed-in-note"><i class="bi bi-person-check"></i><span>Signed in as <strong>${session.customer.full_name}</strong>.
              This order will appear in <a href="#/account/orders">your account</a>.</span></div>`
            : html`<div class="signed-in-note guest"><i class="bi bi-person"></i><span>Have an account? <a href="#/account/sign-in?next=%2Fcheckout">Sign in</a>
              for faster checkout, or continue as a guest.</span></div>`}
          <div class="row g-3">
            <div class="col-md-6"><label class="form-label" for="phone">M-Pesa phone number</label>
              <input class="form-control" id="phone" name="phone" inputmode="tel" autocomplete="tel" placeholder="0712 345 678" value="${saved.phone}" ${session ? "readonly" : ""} required>
              ${session ? html`<div class="form-text">Your account number. <a href="#/account/security">Not you?</a></div>` : ""}
              <div class="invalid-feedback" data-err="phone"></div></div>
            <div class="col-md-6"><label class="form-label" for="name">Full name</label>
              <input class="form-control" id="name" name="name" autocomplete="name" placeholder="e.g. Wanjiku Kamau" value="${saved.name}" required>
              <div class="invalid-feedback" data-err="name"></div></div>
            <div class="col-12"><label class="form-label" for="email">Email <span class="muted fw-normal">(optional, for receipts)</span></label>
              <input class="form-control" id="email" name="email" type="email" autocomplete="email" value="${saved.email}">
              <div class="invalid-feedback" data-err="email"></div></div>
          </div>
        </section>

        <section class="panel step">
          <h2><span class="n">2</span> Delivery or pickup</h2>
          <div class="segmented mb-3" role="radiogroup" aria-label="Fulfilment">
            <input type="radio" name="ftype" id="fDelivery" value="delivery" ${saved.ftype !== "pickup" ? "checked" : ""}>
            <label for="fDelivery"><i class="bi bi-truck"></i><span><strong>Deliver to site</strong><small>Priced by distance, load &amp; fuel</small></span></label>
            <input type="radio" name="ftype" id="fPickup" value="pickup" ${saved.ftype === "pickup" ? "checked" : ""}>
            <label for="fPickup"><i class="bi bi-shop"></i><span><strong>Pick up</strong><small>Free · ready in about 30 min</small></span></label>
          </div>
          <div id="deliveryFields" class="row g-3">
            <div class="col-md-6"><label class="form-label" for="county">County</label>
              <select class="form-select" id="county"><option value="">Select county…</option>
                ${counties.map((c) => html`<option value="${c.county_id}" ${c.county_id === savedCounty ? "selected" : ""}>${c.county}</option>`)}</select></div>
            <div class="col-md-6"><label class="form-label" for="area">Area / sub-county</label>
              <select class="form-select" id="area" name="area"><option value="">Select area…</option></select>
              <div class="invalid-feedback" data-err="area"></div></div>
            <div class="col-md-8"><label class="form-label" for="address">Street, building or plot</label>
              <input class="form-control" id="address" name="address" autocomplete="street-address" placeholder="e.g. Plot 12, Kamiti Rd" value="${saved.address || ""}">
              <div class="invalid-feedback" data-err="address"></div></div>
            <div class="col-md-4"><label class="form-label" for="landmark">Landmark</label>
              <input class="form-control" id="landmark" placeholder="Near…" value="${saved.landmark || ""}"></div>
            <div class="col-12"><button type="button" class="btn-soft btn-sm" id="locateBtn"><i class="bi bi-crosshair"></i> Use my exact location</button>
              <span class="small muted ms-2" id="locateNote"></span></div>
          </div>
          <div id="pickupFields" class="row g-2" hidden>
            ${branches.map((b) => html`<div class="col-md-6"><div class="segmented">
              <input type="radio" name="branch" id="br${b.id}" value="${b.id}" ${b.id === (saved.pickupBranch || state.branchId || branches[0]?.id) ? "checked" : ""}>
              <label for="br${b.id}"><i class="bi bi-geo-alt"></i><span><strong>${b.name}</strong><small>${b.street_address}</small></span></label></div></div>`)}
          </div>
        </section>

        <section class="panel step">
          <h2><span class="n">3</span> Payment</h2>
          <div class="segmented mb-3" role="radiogroup" aria-label="Payment method">
            <input type="radio" name="pay" id="pStk" value="mpesa_stk" ${saved.pay !== "whatsapp" ? "checked" : ""}>
            <label for="pStk"><i class="bi bi-phone" style="color:#2e9e3f"></i><span><strong>M-Pesa prompt</strong><small>We send an STK push — just enter your PIN</small></span></label>
            <input type="radio" name="pay" id="pWa" value="whatsapp" ${saved.pay === "whatsapp" ? "checked" : ""}>
            <label for="pWa"><i class="bi bi-whatsapp" style="color:#1faa59"></i><span><strong>Finalise on WhatsApp</strong><small>Send the priced order to the branch, pay by Paybill</small></span></label>
          </div>
          <div id="payerRow">
            <div class="form-check"><input class="form-check-input" type="checkbox" id="otherPayer">
              <label class="form-check-label" for="otherPayer">Pay from a different M-Pesa number</label></div>
            <div class="mt-2" id="payerWrap" hidden><input class="form-control" id="payer" inputmode="tel" placeholder="07xx xxx xxx" aria-label="Payer phone">
              <div class="invalid-feedback" data-err="payer"></div></div>
          </div>
        </section>
      </div>

      <aside class="panel summary" aria-live="polite">
        <div class="d-flex justify-content-between align-items-center"><h2 class="mb-0">Order summary</h2>
          <span class="quote-timer" id="quoteTimer"></span></div>
        <div id="sumLines">${items.map((i) => html`<div class="sum-line"><span class="name">${i.qty} × ${i.snap.name}</span>
          <span class="sk" style="width:70px;height:16px"></span><span class="meta">&nbsp;</span></div>`)}</div>
        <div id="deliveryBox"><div class="delivery-card sk"></div></div>
        <div class="mt-3" id="sumTotals">
          <div class="sum-row"><span>Subtotal</span><span class="sk" style="width:80px;height:16px"></span></div>
          <div class="sum-row"><span>Delivery</span><span class="sk" style="width:60px;height:16px"></span></div>
          <div class="sum-row total"><span>Total</span><span class="sk" style="width:110px;height:24px"></span></div>
        </div>
        <div id="quoteAlert" class="mt-3"></div>
        <button class="btn-brand w-100 mt-3 d-flex justify-content-center align-items-center gap-2" id="placeBtn" type="submit" disabled>
          <span>Place order</span></button>
        <div class="secure-note"><i class="bi bi-shield-lock"></i> Prices locked for 15 minutes · stock reserved while you pay</div>
      </aside>
    </form></div>`);

  const $ = (s) => page.querySelector(s);
  const form = $("#coForm");
  let quote = null;
  let quoteCtrl = null;
  let geo = null;
  let submitting = false;

  // ---------------------------------------------------------------- area select
  const fillAreas = (countyId, selected) => {
    const county = counties.find((c) => c.county_id === Number(countyId));
    mount($("#area"), html`<option value="">Select area…</option>${(county?.sub_counties || []).map((s) =>
      html`<option value="${s.id}" ${s.id === selected ? "selected" : ""}>${s.name}</option>`)}`);
  };
  fillAreas(savedCounty, savedArea);

  const ftype = () => form.ftype.value;
  const payMethod = () => form.pay.value;
  const setErr = (name, msg) => {
    const box = page.querySelector(`[data-err="${name}"]`);
    const input = form.querySelector(`#${name}`);
    if (box) box.textContent = msg || "";
    input?.classList.toggle("is-invalid", Boolean(msg));
  };

  function syncFulfilment() {
    $("#deliveryFields").hidden = ftype() !== "delivery";
    $("#pickupFields").hidden = ftype() !== "pickup";
    $("#payerRow").hidden = payMethod() !== "mpesa_stk";
  }
  syncFulfilment();

  // ---------------------------------------------------------------- quoting
  function quoteBody() {
    const phone = cleanPhone(form.phone.value);
    const body = { items: cart.items().map((i) => ({ product_id: i.id, quantity: i.qty })),
                   customer_phone: PHONE.test(phone) ? phone : null,
                   channel: payMethod() === "whatsapp" ? "whatsapp" : "web" };
    if (ftype() === "pickup") {
      body.fulfilment = { type: "pickup", branch_id: Number(form.branch?.value || branches[0]?.id) };
    } else {
      const area = Number($("#area").value);
      if (!area) return null;
      body.fulfilment = { type: "delivery", sub_county_id: area,
        address_line: form.address.value.trim() || "To be confirmed", landmark: form.landmark.value.trim() || null,
        lat: geo?.lat ?? null, lng: geo?.lng ?? null };
    }
    return body;
  }

  function renderQuote(q) {
    mount("#sumLines", q.lines.map((l) => html`<div class="sum-line">
      <span class="name">${l.quantity} × ${l.name}</span><strong class="kes">${kes(l.line_total_kes)}</strong>
      <span class="meta">${kes(l.unit_price_kes)} each${l.unit_price_kes < l.base_price_kes - 0.5 ? " · bulk price" : ""} · ${l.stock_message}</span></div>`));
    mount("#deliveryBox", q.delivery ? html`<div class="delivery-card"><i class="bi bi-truck"></i>
        <strong>${q.delivery.eta_text}</strong>
        <span>${q.delivery.vehicle_class} · ${q.delivery.distance_km} km from ${q.branch_name}</span>
        <span class="muted">${q.delivery.destination_name} · ${q.delivery.package_weight_kg} kg</span></div>`
      : html`<div class="delivery-card"><i class="bi bi-shop"></i><strong>Pickup at ${q.branch_name}</strong>
        <span>Ready in about 30 minutes after payment</span><span class="muted">Bring your order number</span></div>`);
    mount("#sumTotals", html`
      <div class="sum-row"><span>Subtotal</span><span class="kes">${kes(q.subtotal_kes)}</span></div>
      <div class="sum-row"><span>Delivery</span><span class="kes">${q.delivery_fee_kes ? kes(q.delivery_fee_kes) : "Free"}</span></div>
      <div class="sum-row total"><span>Total</span><span class="kes">${kes(q.total_kes)}</span></div>`);
    mount("#quoteAlert", "");
    $("#placeBtn").disabled = false;
    mount($("#placeBtn"), html`<span>${payMethod() === "whatsapp" ? "Continue on WhatsApp" : "Pay"} ${kes(q.total_kes)}</span><i class="bi bi-arrow-right"></i>`);
  }

  function renderQuoteError(err) {
    $("#placeBtn").disabled = true;
    if (err.code === "insufficient_stock") {
      const names = new Map(cart.items().map((i) => [i.id, i.snap.name]));
      const shortages = err.details?.shortages || [];
      const alt = err.details?.branches_with_stock || [];
      mount("#quoteAlert", html`<div class="alert-soft warn"><strong>${err.message}</strong>
        <ul class="mb-2 mt-1 ps-3">${shortages.map((s) => html`<li>${names.get(s.product_id) || "Item"}: ${s.available} available (you need ${s.requested})</li>`)}</ul>
        <button type="button" class="btn-soft btn-sm" data-fix>Use available quantities</button>
        ${alt.map((b) => html` <button type="button" class="btn-soft btn-sm" data-branch-pick="${b.id}">Pick up at ${b.name}</button>`)}</div>`);
      page.querySelector("[data-fix]")?.addEventListener("click", () => {
        shortages.forEach((s) => cart.setQty(s.product_id, s.available));
        if (!cart.items().length) { location.hash = "#/"; return; }
        requote();
      });
      page.querySelectorAll("[data-branch-pick]").forEach((b) => b.addEventListener("click", () => {
        const radio = page.querySelector(`#br${b.dataset.branchPick}`);
        if (radio) { radio.checked = true; requote(); }
      }));
    } else {
      mount("#quoteAlert", html`<div class="alert-soft err">${errorMessage(err)}</div>`);
    }
  }

  async function fetchQuote() {
    const body = quoteBody();
    if (!body) {
      $("#placeBtn").disabled = true;
      mount("#quoteAlert", html`<div class="alert-soft warn"><i class="bi bi-geo-alt"></i> Choose your delivery area to see the delivery fee.</div>`);
      mount("#deliveryBox", html`<div class="delivery-card"><i class="bi bi-truck"></i><strong>Delivery fee</strong><span class="muted">Select an area</span><span></span></div>`);
      return null;
    }
    quoteCtrl?.abort();
    quoteCtrl = new AbortController();
    $("#placeBtn").disabled = true;
    try {
      quote = await api.quote(body, { signal: quoteCtrl.signal });
      renderQuote(quote);
      return quote;
    } catch (err) {
      if (err.name === "AbortError") return null;
      quote = null;
      renderQuoteError(err);
      return null;
    }
  }
  const requote = debounce(fetchQuote, 350);

  const timer = setInterval(() => {
    if (!quote) { mount("#quoteTimer", ""); return; }
    const left = Math.round((new Date(quote.expires_at).getTime() - Date.now()) / 1000);
    if (left <= 30 && !submitting) { quote = null; fetchQuote(); return; }
    mount("#quoteTimer", html`<i class="bi bi-lock"></i> Price locked ${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}`);
  }, 1000);

  // ---------------------------------------------------------------- events
  form.addEventListener("change", (e) => {
    if (e.target.id === "county") { fillAreas(e.target.value, null); geo = null; }
    if (e.target.id === "area") { geo = null; mount("#locateNote", ""); }
    if (e.target.id === "otherPayer") $("#payerWrap").hidden = !e.target.checked;
    syncFulfilment();
    if (["county", "area", "fDelivery", "fPickup", "pStk", "pWa"].includes(e.target.id) || e.target.name === "branch") requote();
  });
  form.phone.addEventListener("input", debounce(() => { if (PHONE.test(cleanPhone(form.phone.value))) requote(); }, 500));
  form.phone.addEventListener("blur", () => setErr("phone", form.phone.value && !PHONE.test(cleanPhone(form.phone.value))
    ? "Enter a Safaricom/Airtel number like 0712 345 678" : ""));

  $("#locateBtn").addEventListener("click", () => {
    if (!navigator.geolocation) return mount("#locateNote", "Location isn't available on this device");
    mount("#locateNote", "Locating…");
    navigator.geolocation.getCurrentPosition((pos) => {
      const { latitude: lat, longitude: lng } = pos.coords;
      if (lat < -5 || lat > 5.5 || lng < 33.5 || lng > 42.5) return mount("#locateNote", "You appear to be outside Kenya");
      geo = { lat: Number(lat.toFixed(5)), lng: Number(lng.toFixed(5)) };
      mount("#locateNote", html`<i class="bi bi-check-circle text-success"></i> Pinned (±${Math.round(pos.coords.accuracy)} m)`);
      requote();
    }, () => mount("#locateNote", "Couldn't get your location"), { enableHighAccuracy: true, timeout: 10000 });
  });

  function validate() {
    let ok = true;
    const phone = cleanPhone(form.phone.value);
    const check = (name, cond, msg) => { setErr(name, cond ? "" : msg); if (!cond) ok = false; };
    check("phone", PHONE.test(phone), "Enter a valid Kenyan mobile number");
    check("name", $("#name").value.trim().length >= 2, "Enter your name");
    check("email", !form.email.value.trim() || /^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(form.email.value.trim()), "Check the email address");
    if (ftype() === "delivery") {
      check("area", Boolean($("#area").value), "Choose your area");
      check("address", form.address.value.trim().length >= 3, "Tell the rider where to deliver");
    }
    if (payMethod() === "mpesa_stk" && $("#otherPayer").checked) {
      check("payer", PHONE.test(cleanPhone($("#payer").value)), "Enter the paying M-Pesa number");
    }
    if (!ok) page.querySelector(".is-invalid")?.focus();
    return ok;
  }

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (submitting || !validate()) return;
    submitting = true;
    const btn = $("#placeBtn");
    btn.disabled = true;
    mount(btn, html`<span class="spinner-border spinner-border-sm"></span><span>Placing order…</span>`);
    try {
      // Address text is part of the signed quote, so always re-quote with the final details.
      const fresh = await fetchQuote();
      if (!fresh) return;
      const phone = cleanPhone(form.phone.value);
      const payer = payMethod() === "mpesa_stk" && $("#otherPayer").checked ? cleanPhone($("#payer").value) : null;
      const res = await api.checkout({
        quote_token: fresh.quote_token,
        customer: { phone, full_name: $("#name").value.trim(), email: form.email.value.trim() || null },
        payment_method: payMethod(), payer_phone: payer, device_fingerprint: deviceId(),
      });
      state.customer = { phone, name: $("#name").value.trim(), email: form.email.value.trim(), ftype: ftype(),
        pay: payMethod(), subCountyId: Number($("#area").value) || null, address: form.address.value.trim(),
        landmark: form.landmark.value.trim(), pickupBranch: Number(form.branch?.value) || null };
      state.rememberOrder({ number: res.order_number, token: res.order_token, total: res.total_kes, placed: new Date().toISOString() });
      cart.clear();
      if (payMethod() === "whatsapp") track("whatsapp_export", { order: res.order_number });
      const e164 = "+254" + phone.slice(-9);
      openPaymentFlow({
        number: res.order_number, token: res.order_token, total: res.total_kes, payer: payer ? "+254" + payer.slice(-9) : e164,
        expires: res.reservation_expires_at, paybill: res.payment?.paybill || state.config.paybill,
        whatsappUrl: res.whatsapp_url, checkoutId: res.payment?.checkout_request_id,
        mode: payMethod() === "whatsapp" ? "whatsapp" : "stk",
        initial: res.status === "held_for_review" ? { view: "review" }
          : res.payment?.status === "failed" ? { view: "failed", arg: res.payment.error } : undefined,
      });
    } catch (err) {
      if (err.code === "token_expired") { toast("Prices were refreshed — please confirm your order.", { type: "info" }); fetchQuote(); }
      else if (err.code === "insufficient_stock") renderQuoteError(err);
      else toast(errorMessage(err), { type: "err" });
    } finally {
      submitting = false;
      if (quote) renderQuote(quote);
    }
  });

  fetchQuote();
  return () => { clearInterval(timer); quoteCtrl?.abort(); };
}

function deviceId() {
  try {
    let id = localStorage.getItem("marion.device");
    if (!id) {
      id = "fp_" + Array.from(crypto.getRandomValues(new Uint8Array(12)), (b) => b.toString(16).padStart(2, "0")).join("");
      localStorage.setItem("marion.device", id);
    }
    return id;
  } catch {
    return null;
  }
}
