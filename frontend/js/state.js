// Persistent client state (cart, branch, customer details, recent orders) with a tiny pub/sub.
// Storage can be unavailable (private mode, blocked cookies), so every access is guarded.

const PREFIX = "marion.";
const listeners = new Map();

function read(key, fallback) {
  try {
    const raw = localStorage.getItem(PREFIX + key);
    return raw === null ? fallback : JSON.parse(raw);
  } catch {
    return fallback;
  }
}

function write(key, value) {
  try {
    localStorage.setItem(PREFIX + key, JSON.stringify(value));
  } catch {
    /* storage unavailable: state still works for this page view */
  }
}

export function on(event, fn) {
  if (!listeners.has(event)) listeners.set(event, new Set());
  listeners.get(event).add(fn);
  return () => listeners.get(event).delete(fn);
}

export function emit(event, payload, extra) {
  listeners.get(event)?.forEach((fn) => {
    try { fn(payload, extra); } catch (err) { console.error(err); }
  });
}

function newSessionId() {
  if (crypto.randomUUID) return crypto.randomUUID();
  const b = crypto.getRandomValues(new Uint8Array(16));
  b[6] = (b[6] & 0x0f) | 0x40; b[8] = (b[8] & 0x3f) | 0x80;
  const h = [...b].map((x) => x.toString(16).padStart(2, "0")).join("");
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`;
}

let sessionId;
try {
  sessionId = sessionStorage.getItem(PREFIX + "session") || newSessionId();
  sessionStorage.setItem(PREFIX + "session", sessionId);
} catch {
  sessionId = newSessionId();
}

export const state = {
  sessionId,
  branches: [],
  config: { mpesaMode: "unknown" },

  get branchId() { return read("branch", null); },
  set branchId(id) { write("branch", id); emit("branch", id); },
  get branch() { return this.branches.find((b) => b.id === this.branchId) || this.branches[0] || null; },

  get customer() { return read("customer", { phone: "", name: "", email: "" }); },
  set customer(c) { write("customer", c); },

  /** Last 12 products this browser opened (snapshot only; prices are refreshed when shown). */
  get viewed() { return read("viewed", []); },
  rememberViewed(p) {
    const snap = { id: p.id, sku: p.sku, slug: p.slug, name: p.name, category: p.category, brand: p.brand,
                   size_spec: p.size_spec, price_kes: p.price_kes, base_price_kes: p.base_price_kes };
    write("viewed", [snap, ...this.viewed.filter((v) => v.id !== p.id)].slice(0, 12));
  },
  forgetViewed() { write("viewed", []); },

  /** Products saved for later (ids only, newest first, max 24, the batch endpoint's limit). */
  get saved() { return read("saved", []); },
  isSaved(id) { return this.saved.includes(id); },
  toggleSaved(id) {
    const now = !this.isSaved(id);
    write("saved", now ? [id, ...this.saved].slice(0, 24) : this.saved.filter((s) => s !== id));
    emit("saved", this.saved);
    return now;
  },

  /** Signed-in account: {token, expires_at, customer}. Null when signed out or the token has expired. */
  get session() {
    const s = read("session", null);
    return s && s.token && new Date(s.expires_at).getTime() > Date.now() ? s : null;
  },
  signIn(session) {
    write("session", session);
    const c = session.customer;
    // Checkout prefills from these; keep the rest of the saved delivery preferences.
    write("customer", { ...this.customer, phone: "0" + c.phone.slice(-9), name: c.full_name, email: c.email || "" });
    emit("session", session);
  },
  updateCustomer(customer) {
    const s = this.session;
    if (!s) return;
    write("session", { ...s, customer });
    emit("session", this.session);
  },
  signOut(reason = "user") {
    if (!read("session", null)) return;
    try { localStorage.removeItem(PREFIX + "session"); } catch { /* ignore */ }
    emit("session", null, reason);
  },

  get orders() { return read("orders", []); },
  rememberOrder(order) {
    const list = this.orders.filter((o) => o.number !== order.number);
    list.unshift(order);
    write("orders", list.slice(0, 10));
    emit("orders", this.orders);
  },
};

// ------------------------------------------------------------------- cart
export const cart = {
  items() { return read("cart", []); },
  count() { return this.items().reduce((n, i) => n + i.qty, 0); },
  get(id) { return this.items().find((i) => i.id === id); },
  save(items) { write("cart", items); emit("cart", items); },
  add(product, qty = 1) {
    const items = this.items();
    const line = items.find((i) => i.id === product.id);
    const snap = { name: product.name, sku: product.sku, slug: product.slug, category: product.category,
                   brand: product.brand, price_kes: product.price_kes };
    if (line) { line.qty = Math.min(10000, line.qty + qty); line.snap = snap; }
    else items.push({ id: product.id, qty: Math.min(10000, qty), snap });
    this.save(items);
  },
  setQty(id, qty) {
    const items = this.items();
    const line = items.find((i) => i.id === id);
    if (!line) return;
    if (qty <= 0) return this.remove(id);
    line.qty = Math.min(10000, Math.floor(qty));
    this.save(items);
  },
  remove(id) { this.save(this.items().filter((i) => i.id !== id)); },
  clear() { this.save([]); },
};
