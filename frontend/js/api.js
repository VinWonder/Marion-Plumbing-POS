// Thin client for the Marion API. Every non-2xx response becomes an ApiError carrying the
// server's {error: {code, message, details}} envelope.

import { state } from "./state.js";

const BASE = (document.querySelector('meta[name="marion-api"]')?.content || "").replace(/\/$/, "");

export class ApiError extends Error {
  constructor(status, code, message, details) {
    super(message);
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

async function request(method, path, { query, body, signal, keepalive, headers, timeout = 20000, auth = false } = {}) {
  const token = auth ? state.session?.token : null;
  const url = new URL(BASE + path, window.location.origin);
  if (query) {
    for (const [k, v] of Object.entries(query)) {
      if (v !== undefined && v !== null && v !== "") url.searchParams.set(k, v);
    }
  }
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(new DOMException("timeout", "TimeoutError")), timeout);
  signal?.addEventListener("abort", () => ctrl.abort(signal.reason), { once: true });
  let res;
  try {
    res = await fetch(url, {
      method,
      signal: ctrl.signal,
      keepalive,
      headers: { ...(body ? { "Content-Type": "application/json" } : {}), ...(token ? { Authorization: `Bearer ${token}` } : {}),
                 ...(headers || {}) },
      body: body ? JSON.stringify(body) : undefined,
    });
  } catch (err) {
    if (signal?.aborted) throw err;
    throw new ApiError(0, "network", "We couldn't reach the server. Check your connection and try again.");
  } finally {
    clearTimeout(timer);
  }
  const data = res.status === 204 ? null : await res.json().catch(() => null);
  if (!res.ok) {
    const e = data?.error || {};
    // A rejected session (expired, or the password changed on another device) signs this browser out.
    if (token && res.status === 401) state.signOut("expired");
    throw new ApiError(res.status, e.code || "http_" + res.status, e.message || res.statusText, e.details);
  }
  return data;
}

const get = (path, query, opts) => request("GET", path, { ...opts, query });
const post = (path, body, opts) => request("POST", path, { ...opts, body });
const aget = (path, query, opts) => request("GET", path, { ...opts, query, auth: true });
const apost = (path, body, opts) => request("POST", path, { ...opts, body, auth: true });

export const api = {
  health: () => get("/api/health"),
  categories: () => get("/api/categories"),
  branches: () => get("/api/branches"),
  brands: () => get("/api/brands"),
  locations: () => get("/api/locations"),
  storefront: (branchId, perShelf = 10) => get("/api/storefront", { branch_id: branchId, per_shelf: perShelf }),
  search: (q, { limit = 24, category, branchId, signal } = {}) =>
    get("/api/search", { q, limit, category, branch_id: branchId }, { signal }),
  products: (params, opts) => get("/api/products", params, opts),
  productsByIds: (ids, branchId, opts) => get("/api/products/batch", { ids: ids.join(","), branch_id: branchId }, opts),
  product: (slug, branchId) => get(`/api/products/${encodeURIComponent(slug)}`, { branch_id: branchId }),
  recommendations: (ids, limit, branchId) =>
    get("/api/recommendations", { product_ids: ids.join(","), limit, branch_id: branchId }),
  pricing: (items, branchId, customerKind, opts) =>
    post("/api/dynamic-pricing", { items, branch_id: branchId, customer_kind: customerKind || "retail" }, opts),
  deliveryQuote: (subCountyId, items, opts) => post("/api/delivery-quote", { sub_county_id: subCountyId, items }, opts),
  quote: (body, opts) => post("/api/checkout/quote", body, opts),
  checkout: (body) => post("/api/checkout", body, { timeout: 45000 }),
  order: (number, token) => get(`/api/orders/${encodeURIComponent(number)}`, { token }),
  pay: (number, token, payerPhone) => post(`/api/orders/${encodeURIComponent(number)}/pay`,
    { order_token: token, payer_phone: payerPhone || null }, { timeout: 45000 }),
  lead: (body) => post("/api/leads", body),
  events: (batch) => post("/api/events", batch, { keepalive: true }),
  simulateStk: (checkoutRequestId, resultCode) =>
    request("POST", `/api/payments/simulate/stk/${encodeURIComponent(checkoutRequestId)}`, { query: { result_code: resultCode } }),
  simulateC2b: (orderNumber, amount, phone) =>
    post("/api/payments/simulate/c2b", { order_number: orderNumber, amount_kes: amount, phone }),
  register: (body) => post("/api/account/register", body),
  login: (phone, password) => post("/api/account/login", { phone, password }),
  me: (opts) => aget("/api/account/me", null, opts),
  updateMe: (body) => apost("/api/account/me", body),
  changePassword: (current, next) => apost("/api/account/password", { current_password: current, new_password: next }),
  myOrders: (opts) => aget("/api/account/orders", { limit: 100 }, opts),
  myAddresses: (opts) => aget("/api/account/addresses", null, opts),
  flashSales: (branchId, limit = 24, opts) => get("/api/flash-sales", { branch_id: branchId, limit }, opts),
  // Reviews send the session when signed in (so the API can say whether you may review); never required to read.
  reviews: (slug, { limit = 10, offset = 0, sort = "recent" } = {}) =>
    request("GET", `/api/products/${encodeURIComponent(slug)}/reviews`, { query: { limit, offset, sort }, auth: !!state.session }),
  writeReview: (slug, body) => apost(`/api/products/${encodeURIComponent(slug)}/reviews`, body),
  deleteReview: (slug) => request("DELETE", `/api/products/${encodeURIComponent(slug)}/reviews`, { auth: true }),
  stockAlert: (slug, phone, branchId) =>
    request("POST", `/api/products/${encodeURIComponent(slug)}/stock-alert`,
            { body: { phone, branch_id: branchId }, auth: !!state.session }),
  streamUrl: () => new URL(BASE + "/api/inventory/stream", window.location.origin).toString(),
};

/** Operator endpoints. Every call carries the X-Admin-Key the operator entered for this browser session. */
export function adminApi(key) {
  const headers = { "X-Admin-Key": key };
  const aget = (path, query, opts) => request("GET", path, { ...opts, query, headers });
  const apost = (path, body, opts) => request("POST", path, { ...opts, body, headers });
  return {
    overview: (days, branchId, opts) => aget("/api/admin/analytics/overview", { days, branch_id: branchId }, opts),
    ml: (days, branchId, opts) => aget("/api/admin/analytics/ml", { days, branch_id: branchId }, opts),
    rules: (params, opts) => aget("/api/admin/analytics/rules", params, opts),
    segments: (opts) => aget("/api/admin/analytics/segments", null, opts),
    reviewQueue: (opts) => aget("/api/admin/orders/review-queue", { limit: 100 }, opts),
    review: (number, decision, notes) =>
      apost(`/api/admin/orders/${encodeURIComponent(number)}/review`, { decision, notes: notes || null }),
    reloadModels: () => apost("/api/admin/models/reload", {}),
  };
}
