// Payment flow modal: STK prompt -> poll order status -> success / review / retry, or WhatsApp + Paybill.
import { api } from "./api.js";
import { state } from "./state.js";
import { errorMessage, html, kes, maskPhone, mount, toast } from "./ui.js";

const FAILED = new Set(["failed", "cancelled", "timeout"]);
let ctx = null;

function modal() { return bootstrap.Modal.getOrCreateInstance("#payModal"); }

function countdown() {
  return ctx.expires ? html`<p class="small">Items reserved for <span class="countdown" data-countdown>--:--</span></p>` : "";
}

function devPanel(kind) {
  if (state.config.mpesaMode !== "mock") return "";
  return kind === "stk"
    ? html`<div class="dev-panel"><small><i class="bi bi-cpu"></i> Sandbox simulator</small>
        <div class="d-flex flex-wrap gap-2 justify-content-center mt-2">
          <button class="btn btn-sm btn-success" data-sim="0">PIN entered</button>
          <button class="btn btn-sm btn-outline-secondary" data-sim="1032">Cancelled</button>
          <button class="btn btn-sm btn-outline-secondary" data-sim="1">No balance</button>
          <button class="btn btn-sm btn-outline-secondary" data-sim="2001">Wrong PIN</button></div></div>`
    : html`<div class="dev-panel"><small><i class="bi bi-cpu"></i> Sandbox simulator</small>
        <div class="mt-2"><button class="btn btn-sm btn-success" data-sim-c2b>Simulate Paybill payment</button></div></div>`;
}

const VIEWS = {
  stk: () => html`<div class="pay-state">
      <div class="phone-anim"><span class="ring"></span><span class="ring"></span><i class="bi bi-phone-vibrate"></i></div>
      <h3 id="payTitle">Check your phone</h3>
      <p>Enter your M-Pesa PIN on <strong>${maskPhone(ctx.payer)}</strong> to pay</p>
      <p class="fs-4 fw-bold kes mb-2">${kes(ctx.total)}</p>
      ${countdown()}
      <div class="d-flex gap-2 mt-2"><button class="btn-soft" data-resend disabled>Resend prompt</button>
        <button class="btn-soft" data-close>Pay later</button></div>
      ${devPanel("stk")}</div>`,
  failed: (reason) => html`<div class="pay-state">
      <div class="state-icon err"><i class="bi bi-x-lg"></i></div>
      <h3 id="payTitle">Payment not completed</h3>
      <p>${reason || "The M-Pesa request was not completed."}</p>
      ${countdown()}
      <div class="d-flex flex-wrap gap-2 justify-content-center mt-3">
        <button class="btn-brand" data-resend><i class="bi bi-arrow-repeat"></i> Send prompt again</button>
        <button class="btn-soft" data-close>Close</button></div>
      ${ctx.paybill ? html`<p class="small mt-3 mb-0">Or pay via Paybill <strong>${ctx.paybill}</strong>, account <strong>${ctx.number}</strong>.</p>` : ""}</div>`,
  whatsapp: () => html`<div class="pay-state">
      <div class="state-icon" style="background:#1faa59"><i class="bi bi-whatsapp"></i></div>
      <h3 id="payTitle">Finalise on WhatsApp</h3>
      <p>Your priced order <strong>${ctx.number}</strong> is ready to send to the branch.</p>
      <a class="btn-wa my-3" href="${ctx.whatsappUrl}" target="_blank" rel="noopener" data-wa><i class="bi bi-whatsapp"></i> Open WhatsApp</a>
      <div class="panel p-3 w-100 text-start small">
        <div class="fw-semibold mb-1">Pay via M-Pesa Paybill</div>
        <div class="d-flex justify-content-between"><span>Business number</span><strong>${ctx.paybill}</strong></div>
        <div class="d-flex justify-content-between"><span>Account number</span><strong>${ctx.number}</strong></div>
        <div class="d-flex justify-content-between"><span>Amount</span><strong class="kes">${kes(ctx.total)}</strong></div>
      </div>
      ${countdown()}
      <p class="small muted mb-0"><span class="spinner-grow spinner-grow-sm text-success"></span> Waiting for payment confirmation…</p>
      ${devPanel("c2b")}</div>`,
  success: (receipt) => html`<div class="pay-state">
      <div class="state-icon ok"><i class="bi bi-check-lg"></i></div>
      <h3 id="payTitle">Payment received</h3>
      <p>Order <strong>${ctx.number}</strong> is confirmed${receipt ? html` · M-Pesa ref <strong>${receipt}</strong>` : ""}.</p>
      <p>We're preparing it at the branch now.</p>
      <button class="btn-brand mt-3" data-close>Track my order</button></div>`,
  review: () => html`<div class="pay-state">
      <div class="state-icon wait"><i class="bi bi-hourglass-split"></i></div>
      <h3 id="payTitle">Quick verification</h3>
      <p>For your security we're verifying order <strong>${ctx.number}</strong>. A team member will call you shortly —
         no need to pay again.</p>
      <button class="btn-brand mt-3" data-close>View order</button></div>`,
  expired: (reason) => html`<div class="pay-state">
      <div class="state-icon err"><i class="bi bi-clock-history"></i></div>
      <h3 id="payTitle">Order cancelled</h3><p>${reason || "The payment window has closed."}</p>
      <a class="btn-brand mt-3" href="#/checkout" data-close-only>Start again</a></div>`,
};

function show(view, arg) {
  if (!ctx) return;
  const key = `${view}:${arg || ""}`;
  if (ctx.view === key) return;
  ctx.view = key;
  mount("#payBody", VIEWS[view](arg));
  if (view === "stk") {
    const resend = document.querySelector("#payBody [data-resend]");
    setTimeout(() => { if (resend) resend.disabled = false; }, 20000);
  }
  if (["success", "review", "expired"].includes(view)) stopPolling();
  tick();
}

function tick() {
  const node = document.querySelector("#payBody [data-countdown]");
  if (!node || !ctx?.expires) return;
  const left = Math.max(0, Math.round((new Date(ctx.expires).getTime() - Date.now()) / 1000));
  node.textContent = `${String(Math.floor(left / 60)).padStart(2, "0")}:${String(left % 60).padStart(2, "0")}`;
}

async function poll() {
  if (!ctx) return;
  try {
    const o = await api.order(ctx.number, ctx.token);
    ctx.expires = o.reservation_expires_at || ctx.expires;
    if (["paid", "processing", "dispatched", "delivered"].includes(o.status)) {
      const receipt = [...o.payments].reverse().find((p) => p.status === "success")?.receipt;
      return show("success", receipt);
    }
    if (o.status === "held_for_review") return show("review");
    if (o.status === "cancelled" || o.status === "refunded") return show("expired", o.status_message);
    const last = o.payments.at(-1);
    if (ctx.mode === "whatsapp" && (!last || last.method !== "mpesa_stk")) return show("whatsapp");
    if (last && last.method === "mpesa_stk") {
      if (last.status === "pending" || last.status === "initiated") return show("stk");
      if (FAILED.has(last.status)) return show("failed", last.result_desc);
    }
  } catch (err) {
    if (err.status === 403 || err.status === 404) { stopPolling(); toast(errorMessage(err), { type: "err" }); }
  }
}

function stopPolling() {
  clearInterval(ctx?.pollTimer);
  if (ctx) ctx.pollTimer = null;
}

async function resend() {
  try {
    const res = await api.pay(ctx.number, ctx.token, ctx.payer);
    ctx.checkoutId = res.checkout_request_id;
    ctx.mode = "stk";
    if (res.status === "failed") show("failed", res.error);
    else { ctx.view = null; show("stk"); }
    if (!ctx.pollTimer) ctx.pollTimer = setInterval(poll, 2500);
  } catch (err) {
    toast(errorMessage(err), { type: err.status === 429 ? "info" : "err" });
  }
}

async function simulate(code) {
  try {
    if (code === "c2b") await api.simulateC2b(ctx.number, ctx.total, ctx.payer);
    else await api.simulateStk(ctx.checkoutId, code);
  } catch (err) {
    toast(errorMessage(err), { type: "err" });
  }
  poll();
}

/**
 * @param {{number:string, token:string, total:number, payer:string, expires?:string, paybill?:string,
 *          whatsappUrl?:string, checkoutId?:string, mode:"stk"|"whatsapp", initial?:{view:string, arg?:string}}} opts
 */
export function openPaymentFlow(opts) {
  if (ctx) stopPolling();
  ctx = { ...opts, view: null, pollTimer: null, ticker: setInterval(tick, 1000) };
  const el = document.getElementById("payModal");
  el.addEventListener("hidden.bs.modal", () => {
    const done = ctx;
    stopPolling();
    clearInterval(done?.ticker);
    ctx = null;
    if (done && !done.stayOnClose) location.hash = `#/order/${done.number}?t=${done.token}`;
  }, { once: true });
  const initial = opts.initial || { view: opts.mode === "whatsapp" ? "whatsapp" : "stk" };
  show(initial.view, initial.arg);
  if (!["success", "review", "expired"].includes(initial.view)) ctx.pollTimer = setInterval(poll, 2500);
  modal().show();
}

document.addEventListener("click", (e) => {
  if (!ctx || !e.target.closest("#payModal")) return;
  if (e.target.closest("[data-close]")) modal().hide();
  else if (e.target.closest("[data-close-only]")) { ctx.stayOnClose = true; modal().hide(); }
  else if (e.target.closest("[data-resend]")) resend();
  else if (e.target.closest("[data-sim-c2b]")) simulate("c2b");
  else if (e.target.closest("[data-sim]")) simulate(Number(e.target.closest("[data-sim]").dataset.sim));
});
