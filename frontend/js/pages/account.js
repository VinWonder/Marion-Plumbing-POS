// Customer accounts: sign in / create account (#/account/sign-in, #/account/register) and the
// account area (#/account, /orders, /details, /security). Accounts are phone + password; orders are
// linked by phone number, so guest orders placed with the same number show up here too.
import { api } from "../api.js";
import { getLocations } from "../data.js";
import { cart, on, state } from "../state.js";
import { errorMessage, html, kes, mount, plural, productArt, remember, toast } from "../ui.js";

const PHONE = /^(?:\+?254|0)?[17]\d{8}$/;
const cleanPhone = (v) => String(v || "").replace(/[\s\-()]/g, "");
const prettyPhone = (e164) => "0" + e164.slice(-9).replace(/(\d{3})(\d{3})(\d{3})/, "$1 $2 $3");
const safeNext = (n) => (n && n.startsWith("/") && !n.startsWith("//") && !n.startsWith("/account/sign") ? n : "/account");

const KIND_LABEL = { retail: "Retail", fundi: "Fundi (trade)", contractor: "Contractor (trade)", corporate: "Corporate" };
const STATUS_TONE = {
  paid: "ok", processing: "ok", dispatched: "ok", delivered: "ok", completed: "ok",
  pending: "wait", awaiting_payment: "wait", held_for_review: "wait",
  cancelled: "bad", refunded: "bad", failed: "bad", returned: "bad",
};
const STATUS_LABEL = (s) => s.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase());

// ------------------------------------------------------------------- sign in / register
export function renderAuth(page, mode, query) {
  const next = safeNext(query.get("next"));
  if (state.session) { location.replace(`#${next}`); return; }
  const register = mode === "register";
  document.title = `${register ? "Create account" : "Sign in"} · Marion Plumbing`;
  const other = `#/account/${register ? "sign-in" : "register"}${query.get("next") ? `?next=${encodeURIComponent(next)}` : ""}`;

  mount(page, html`<div class="container-xl">
    <div class="auth-split">
      <aside class="auth-side">
        <img src="img/stock/service.webp" alt="" class="auth-photo" width="900" height="675">
        <div class="auth-side-copy">
          <span class="eyebrow">Marion account</span>
          <h2>Every order from your number, in one place.</h2>
          <ul class="auth-perks">
            <li><i class="bi bi-receipt"></i><span><strong>Track every order</strong>Orders placed with your phone number, on any device.</span></li>
            <li><i class="bi bi-lightning-charge"></i><span><strong>Faster checkout</strong>Your details and last delivery address, filled in.</span></li>
            <li><i class="bi bi-arrow-repeat"></i><span><strong>Buy again in one tap</strong>Re-order a whole job's fittings from your history.</span></li>
            <li><i class="bi bi-person-badge"></i><span><strong>Trade pricing</strong>Fundi or contractor? Ask your branch to mark your account.</span></li>
          </ul>
        </div>
      </aside>

      <section class="auth-card">
        <div class="auth-tabs" role="tablist">
          <a href="#/account/sign-in${query.get("next") ? `?next=${encodeURIComponent(next)}` : ""}" role="tab" aria-selected="${!register}" class="${register ? "" : "on"}">Sign in</a>
          <a href="#/account/register${query.get("next") ? `?next=${encodeURIComponent(next)}` : ""}" role="tab" aria-selected="${register}" class="${register ? "on" : ""}">Create account</a>
        </div>
        <h1>${register ? "Create your account" : "Welcome back"}</h1>
        <p class="muted">${register ? "Use the M-Pesa number you shop with. Orders already placed with it are linked to your account."
                                   : "Sign in with your phone number and password."}</p>
        <form id="authForm" novalidate class="auth-form">
          <div><label class="form-label" for="aPhone">Phone number</label>
            <input class="form-control" id="aPhone" name="phone" inputmode="tel" autocomplete="tel" placeholder="0712 345 678" value="${state.customer.phone || ""}" required>
            <div class="invalid-feedback" data-err="phone"></div></div>
          ${register ? html`
          <div><label class="form-label" for="aName">Full name</label>
            <input class="form-control" id="aName" name="full_name" autocomplete="name" placeholder="e.g. Wanjiku Kamau" value="${state.customer.name || ""}" required>
            <div class="invalid-feedback" data-err="full_name"></div></div>
          <div><label class="form-label" for="aEmail">Email <span class="muted fw-normal">(optional, for receipts)</span></label>
            <input class="form-control" id="aEmail" name="email" type="email" autocomplete="email" value="${state.customer.email || ""}">
            <div class="invalid-feedback" data-err="email"></div></div>` : ""}
          <div><label class="form-label" for="aPass">Password</label>
            <div class="pw-wrap"><input class="form-control" id="aPass" name="password" type="password" required
                autocomplete="${register ? "new-password" : "current-password"}" ${register ? html`minlength="8" placeholder="At least 8 characters"` : ""}>
              <button type="button" class="pw-toggle" data-pw aria-label="Show password"><i class="bi bi-eye"></i></button></div>
            <div class="invalid-feedback d-block" data-err="password"></div></div>
          <div id="claimRow" hidden><label class="form-label" for="aClaim">One of your order numbers</label>
            <input class="form-control" id="aClaim" name="claim_order_number" placeholder="MPS-100123" autocapitalize="characters">
            <div class="form-text">This number has ordered from us before. Enter an order number from your M-Pesa or WhatsApp receipt so we know it's yours.</div>
            <div class="invalid-feedback" data-err="claim_order_number"></div></div>
          ${register ? html`<div class="form-check"><input class="form-check-input" type="checkbox" id="aMkt" name="marketing_opt_in">
            <label class="form-check-label small" for="aMkt">Send me bulk deals and new stock by SMS or email</label></div>` : ""}
          <div id="authAlert"></div>
          <button class="btn-pill lg w-100" type="submit" id="authBtn"><span>${register ? "Create account" : "Sign in"}</span><i class="bi bi-arrow-right"></i></button>
        </form>
        <p class="auth-switch">${register ? "Already have an account?" : "New to Marion?"} <a href="${other}">${register ? "Sign in" : "Create an account"}</a></p>
        ${register ? "" : html`<p class="auth-help"><i class="bi bi-question-circle"></i> Forgot your password? Message your branch on WhatsApp and staff will send you a temporary one.</p>`}
        <p class="auth-guest"><a href="#/checkout"><i class="bi bi-bag-check"></i> Or check out as a guest</a></p>
      </section>
    </div></div>`);

  const form = page.querySelector("#authForm");
  const setErr = (name, msg) => {
    const box = form.querySelector(`[data-err="${name}"]`);
    if (box) box.textContent = msg || "";
    form.elements[name]?.classList.toggle("is-invalid", Boolean(msg));
  };
  form.querySelector("[data-pw]").addEventListener("click", (e) => {
    const input = form.elements.password;
    const show = input.type === "password";
    input.type = show ? "text" : "password";
    e.currentTarget.innerHTML = `<i class="bi ${show ? "bi-eye-slash" : "bi-eye"}"></i>`;
    e.currentTarget.setAttribute("aria-label", show ? "Hide password" : "Show password");
  });

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    ["phone", "full_name", "email", "password", "claim_order_number"].forEach((n) => setErr(n, ""));
    mount("#authAlert", "");
    const phone = cleanPhone(form.elements.phone.value);
    let ok = true;
    const check = (name, cond, msg) => { if (!cond) { setErr(name, msg); ok = false; } };
    check("phone", PHONE.test(phone), "Enter a Kenyan mobile number like 0712 345 678");
    const password = form.elements.password.value;
    if (register) {
      check("full_name", form.elements.full_name.value.trim().length >= 2, "Enter your name");
      const email = form.elements.email.value.trim();
      check("email", !email || /^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email), "Check the email address");
      check("password", password.length >= 8, "Use at least 8 characters");
    } else {
      check("password", password.length > 0, "Enter your password");
    }
    if (!ok) { form.querySelector(".is-invalid")?.focus(); return; }

    const btn = page.querySelector("#authBtn");
    btn.disabled = true;
    mount(btn, html`<span class="spinner-border spinner-border-sm"></span><span>${register ? "Creating account…" : "Signing in…"}</span>`);
    try {
      const res = register
        ? await api.register({ phone, password, full_name: form.elements.full_name.value.trim(),
            email: form.elements.email.value.trim() || null,
            claim_order_number: form.elements.claim_order_number.value.trim() || null,
            marketing_opt_in: form.elements.marketing_opt_in.checked })
        : await api.login(phone, password);
      state.signIn(res);
      toast(html`${register ? "Account created" : "Signed in"}. Welcome, <strong>${res.customer.full_name.split(" ")[0]}</strong>.`, { type: "ok" });
      location.hash = `#${next}`;
    } catch (err) {
      if (err.code === "claim_required") {
        page.querySelector("#claimRow").hidden = false;
        if (err.details?.provided) setErr("claim_order_number", "That order number doesn't belong to this phone number");
        else mount("#authAlert", html`<div class="alert-soft warn">${err.message}</div>`);
        form.elements.claim_order_number.focus();
      } else if (err.code === "account_exists") {
        mount("#authAlert", html`<div class="alert-soft warn">${err.message} <a href="#/account/sign-in?next=${encodeURIComponent(next)}">Sign in</a></div>`);
      } else if (err.code === "email_taken") {
        setErr("email", err.message);
      } else if (err.code === "validation_error") {
        (err.details || []).forEach((d) => setErr(d.field, d.message));
        if (!err.details?.length) mount("#authAlert", html`<div class="alert-soft err">${err.message}</div>`);
      } else {
        mount("#authAlert", html`<div class="alert-soft err">${errorMessage(err)}</div>`);
      }
    } finally {
      btn.disabled = false;
      mount(btn, html`<span>${register ? "Create account" : "Sign in"}</span><i class="bi bi-arrow-right"></i>`);
    }
  });
  return undefined;
}

// ------------------------------------------------------------------- account area
const SECTIONS = [
  ["", "bi-grid-1x2", "Overview"],
  ["orders", "bi-receipt", "Orders"],
  ["details", "bi-person", "My details"],
  ["security", "bi-shield-lock", "Password & sign out"],
];

export async function renderAccount(page, section = "") {
  const session = state.session;
  if (!session) {
    location.replace(`#/account/sign-in?next=${encodeURIComponent(`/account${section ? "/" + section : ""}`)}`);
    return undefined;
  }
  const c = session.customer;
  const title = SECTIONS.find(([s]) => s === section)?.[2] || "Overview";
  document.title = `${title} · My account · Marion Plumbing`;

  mount(page, html`<div class="container-xl">
    <nav class="crumbs" aria-label="Breadcrumb"><a href="#/">Home</a><i class="bi bi-chevron-right"></i>
      ${section ? html`<a href="#/account">My account</a><i class="bi bi-chevron-right"></i><span>${title}</span>` : html`<span>My account</span>`}</nav>
    <div class="account-layout">
      <aside class="account-nav">
        <div class="account-id"><span class="avatar">${initials(c.full_name)}</span>
          <div><strong id="accName">${c.full_name}</strong><small>${prettyPhone(c.phone)}</small></div></div>
        <nav>${SECTIONS.map(([s, icon, label]) => html`<a href="#/account${s ? "/" + s : ""}" class="${s === section ? "on" : ""}"
            ${s === section ? html`aria-current="page"` : ""}><i class="bi ${icon}"></i> ${label}</a>`)}
          <a href="#/saved"><i class="bi bi-heart"></i> Saved for later</a></nav>
        <button class="account-signout" data-signout><i class="bi bi-box-arrow-right"></i> Sign out</button>
      </aside>
      <section class="account-main" id="accMain">${loadingBlock()}</section>
    </div></div>`);

  page.querySelector("[data-signout]").addEventListener("click", signOut);
  const main = page.querySelector("#accMain");
  const ctrl = new AbortController();
  const renderers = { "": overview, orders: ordersSection, details: detailsSection, security: securitySection };
  try {
    await (renderers[section] || overview)(main, ctrl.signal);
  } catch (err) {
    if (err.name === "AbortError") return undefined;
    if (err.status === 401) {
      location.replace(`#/account/sign-in?next=${encodeURIComponent(`/account${section ? "/" + section : ""}`)}`);
      return undefined;
    }
    mount(main, html`<div class="empty"><i class="bi bi-wifi-off"></i><p class="mt-3">${errorMessage(err)}</p>
      <button class="btn-pill-outline sm" onclick="location.reload()">Try again</button></div>`);
  }
  return () => ctrl.abort();
}

function signOut() {
  state.signOut();
  toast("You're signed out on this device.", { type: "info" });
  location.hash = "#/";
}

const initials = (name) => name.split(/\s+/).filter(Boolean).slice(0, 2).map((w) => w[0].toUpperCase()).join("");
const loadingBlock = () => html`<div class="panel p-4"><div class="sk sk-line w-60"></div><div class="sk sk-line w-80"></div><div class="sk sk-line w-40"></div></div>`;

function statusPill(o) {
  return html`<span class="status-pill ${STATUS_TONE[o.status] || "wait"}">${STATUS_LABEL(o.status)}</span>`;
}

function orderCard(o) {
  const shown = o.items.slice(0, 4);
  return html`<article class="order-card">
    <header><div><strong>${o.order_number}</strong> ${statusPill(o)}
        <div class="muted small">${new Date(o.placed_at).toLocaleDateString("en-KE", { day: "numeric", month: "short", year: "numeric" })}
          · ${o.delivery_area ? html`Delivery to ${o.delivery_area}` : html`Pickup at ${o.branch_name.split(" - ")[0]}`}</div></div>
      <div class="text-end"><div class="order-total kes">${kes(o.total_kes)}</div><div class="muted small">${plural(o.item_count, "item")}</div></div></header>
    <div class="order-items">${shown.map((it) => html`<a href="#/product/${it.slug}" title="${it.quantity} × ${it.name}">
        ${productArt({ sku: it.sku, name: it.name, id: it.product_id })}<span class="q">×${it.quantity}</span></a>`)}
      ${o.items.length > shown.length ? html`<span class="more">+${o.items.length - shown.length}</span>` : ""}
      <p class="order-names">${o.items.map((it) => it.name).join(", ")}</p></div>
    <footer><span class="muted small">${o.status_message}</span>
      <div class="d-flex gap-2"><button class="btn-pill-outline sm" data-reorder="${o.order_number}"><i class="bi bi-arrow-repeat"></i> Buy again</button>
        <a class="btn-pill sm" href="#/order/${o.order_number}?t=${o.order_token}">${o.status === "awaiting_payment" ? "Pay now" : "Track"}</a></div></footer>
  </article>`;
}

async function buyAgain(order, button) {
  button.disabled = true;
  try {
    const products = remember(await api.productsByIds(order.items.map((i) => i.product_id).slice(0, 24), state.branchId));
    const byId = new Map(products.map((p) => [p.id, p]));
    let added = 0;
    for (const it of order.items) {
      const p = byId.get(it.product_id);
      if (p) { cart.add(p, it.quantity); added += 1; }
    }
    const missing = order.items.length - added;
    toast(html`${plural(added, "item")} from ${order.order_number} added to your cart${missing ? html`. ${missing} no longer sold.` : "."}`, {
      type: added ? "ok" : "warn", action: added ? { label: "View cart", onClick: () => { location.hash = "#/cart"; } } : undefined });
  } catch (err) {
    toast(errorMessage(err), { type: "err" });
