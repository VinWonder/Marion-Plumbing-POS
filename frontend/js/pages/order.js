// Order tracking (#/order/MPS-100001?t=token) with a status timeline and pay-again.
import { api } from "../api.js";
import { openPaymentFlow } from "../pay.js";
import { state } from "../state.js";
import { errorMessage, html, kes, mount, timeAgo } from "../ui.js";

const STEPS = [
  ["placed", "Order placed", "bi-receipt"],
  ["paid", "Payment received", "bi-cash-coin"],
  ["processing", "Packed at the branch", "bi-box-seam"],
  ["dispatched", "On the way", "bi-truck"],
  ["delivered", "Delivered", "bi-house-check"],
];
const RANK = { awaiting_payment: 0, pending: 0, held_for_review: 0, paid: 1, processing: 2, dispatched: 3, delivered: 4 };

export async function render(page, params, query) {
  const number = params.number.toUpperCase();
  const token = query.get("t") || state.orders.find((o) => o.number === number)?.token;
  if (!token) {
    mount(page, html`<div class="container-xl empty"><i class="bi bi-lock"></i><h1 class="h4 mt-3">Open this order from the link in your receipt</h1>
      <a class="btn-soft d-inline-block mt-2" href="#/orders">My orders</a></div>`);
    return;
  }
  mount(page, html`<div class="container-xl"><div class="page-head"><div><h1>Order ${number}</h1><div class="sub">&nbsp;</div></div></div>
    <div class="row g-3"><div class="col-lg-7"><div class="panel p-4" style="min-height:420px"><div class="sk sk-line w-60"></div><div class="sk sk-line w-40"></div></div></div>
    <div class="col-lg-5"><div class="panel p-4" style="min-height:420px"><div class="sk sk-line w-80"></div></div></div></div></div>`);

  let timer = null;
  const load = async () => {
    let o;
    try {
      o = await api.order(number, token);
    } catch (err) {
      clearInterval(timer);
      mount(page, html`<div class="container-xl empty"><i class="bi bi-exclamation-octagon"></i><h1 class="h4 mt-3">${errorMessage(err)}</h1></div>`);
      return;
    }
    const rank = RANK[o.status] ?? -1;
    const pickup = !o.delivery_area;
    const steps = STEPS.map(([key, label, icon], i) => {
      const lbl = pickup && key === "dispatched" ? "Ready for pickup" : pickup && key === "delivered" ? "Collected" : label;
      const cls = i === 0 || i <= rank ? "done" : i === rank + 1 && !["cancelled", "refunded", "held_for_review"].includes(o.status) ? "current" : "";
      const when = key === "placed" ? o.placed_at : key === "paid" ? o.paid_at : null;
      return html`<li class="${cls}"><span class="dot"><i class="bi ${icon}"></i></span>
        <div><strong>${lbl}</strong><small>${when ? timeAgo(when) : cls === "current" ? "In progress" : ""}</small></div></li>`;
    });
    const awaiting = o.status === "awaiting_payment";
    mount(page, html`<div class="container-xl fade-in">
      <div class="page-head"><div><h1>Order ${o.order_number}</h1><div class="sub">${o.status_message}</div></div>
        <div class="d-flex gap-2 flex-wrap">
          ${awaiting ? html`<button class="btn-brand" id="payBtn"><i class="bi bi-phone"></i> Complete payment</button>` : ""}
          ${o.whatsapp_url ? html`<a class="btn-wa" href="${o.whatsapp_url}" target="_blank" rel="noopener"><i class="bi bi-whatsapp"></i> Open in WhatsApp</a>` : ""}
        </div></div>
      <div class="row g-3">
        <div class="col-lg-7"><div class="panel p-4 h-100">
          ${o.status === "held_for_review" ? html`<div class="alert-soft warn mb-3"><i class="bi bi-shield-check"></i> We're verifying this order and will call you shortly.</div>` : ""}
          ${o.status === "cancelled" || o.status === "refunded" ? html`<div class="alert-soft err mb-3">${o.status_message}</div>` : ""}
          <h2 class="h6 text-uppercase muted">Progress</h2>
          <ol class="timeline">${steps}</ol>
          <div class="muted small">${pickup ? html`Pickup at <strong>${o.branch_name}</strong>` : html`Delivering to <strong>${o.delivery_area}</strong> from ${o.branch_name}`}</div>
        </div></div>
        <div class="col-lg-5"><div class="panel p-4 h-100">
          <h2 class="h6 text-uppercase muted">Items</h2>
          ${o.items.map((i) => html`<div class="sum-line"><span class="name">${i.quantity} × ${i.name}</span>
            <strong class="kes">${kes(i.line_total_kes)}</strong><span class="meta">${i.sku} · ${kes(i.unit_price_kes)} each</span></div>`)}
          <div class="mt-3"><div class="sum-row"><span>Subtotal</span><span class="kes">${kes(o.subtotal_kes)}</span></div>
            <div class="sum-row"><span>Delivery</span><span class="kes">${o.delivery_fee_kes ? kes(o.delivery_fee_kes) : "Free"}</span></div>
            <div class="sum-row total"><span>Total</span><span class="kes">${kes(o.total_kes)}</span></div></div>
          ${o.payments.length ? html`<h2 class="h6 text-uppercase muted mt-4">Payments</h2>${o.payments.map((p) => html`
            <div class="d-flex justify-content-between small py-1"><span>${p.method === "mpesa_stk" ? "M-Pesa prompt" : p.method === "mpesa_c2b" ? "Paybill" : p.method}
              · <span class="${p.status === "success" ? "text-success" : p.status === "pending" ? "" : "text-danger"}">${p.status}</span>
              ${p.receipt ? html` · ${p.receipt}` : ""}</span><span class="kes">${kes(p.amount_kes)}</span></div>`)}` : ""}
        </div></div>
      </div></div>`);
    page.querySelector("#payBtn")?.addEventListener("click", () => {
      const lastStk = [...o.payments].reverse().find((p) => p.method === "mpesa_stk");
      openPaymentFlow({ number: o.order_number, token, total: o.total_kes, payer: state.customer.phone ? "+254" + state.customer.phone.slice(-9) : "",
        expires: o.reservation_expires_at, paybill: state.config.paybill, whatsappUrl: o.whatsapp_url,
        mode: o.channel === "whatsapp" && !lastStk ? "whatsapp" : "stk",
        initial: o.channel === "whatsapp" && !lastStk ? { view: "whatsapp" } : { view: "failed", arg: "Tap below to receive a new M-Pesa prompt." } });
    });
    if (!["awaiting_payment", "paid", "processing", "dispatched", "held_for_review"].includes(o.status)) clearInterval(timer);
  };
  await load();
  timer = setInterval(load, 10000);
  return () => clearInterval(timer);
}
