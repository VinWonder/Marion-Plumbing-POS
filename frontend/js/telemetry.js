// Batched clickstream -> POST /api/events (feeds dynamic pricing demand and product segmentation).
import { api } from "./api.js";
import { state } from "./state.js";

const PHONE = /^(?:\+?254|0)?[17]\d{8}$/;
const queue = [];

export function track(kind, { productId, query, ...properties } = {}) {
  queue.push({
    kind,
    product_id: productId || null,
    search_query: query ? String(query).slice(0, 120) : null,
    properties,
    occurred_at: new Date().toISOString(),
  });
  if (queue.length >= 20) flush();
}

export function flush() {
  if (!queue.length) return;
  const events = queue.splice(0, 50);
  const phone = (state.customer.phone || "").replace(/[\s-]/g, "");
  api.events({ session_id: state.sessionId, customer_phone: PHONE.test(phone) ? phone : null, events })
    .catch(() => { /* telemetry is best-effort */ });
}

setInterval(flush, 5000);
document.addEventListener("visibilitychange", () => { if (document.visibilityState === "hidden") flush(); });
