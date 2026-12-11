// Rendering helpers: an auto-escaping html`` tag, product artwork, cards, skeletons, stock pills, toasts.
import { stars } from "./fx.js";
import { cart, state } from "./state.js";

// ------------------------------------------------------------------- safe templating
class Raw {
  constructor(s) { this.s = s; }
  toString() { return this.s; }
}
export const raw = (s) => new Raw(String(s));
const ESC = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
export const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ESC[c]);
function fmt(v) {
  if (v instanceof Raw) return v.s;
  if (Array.isArray(v)) return v.map(fmt).join("");
  if (v === null || v === undefined || v === false) return "";
  return esc(v);
}
/** Interpolations are HTML-escaped unless wrapped in raw() or produced by another html``. */
export function html(strings, ...values) {
  let out = "";
  strings.forEach((s, i) => { out += s + (i < values.length ? fmt(values[i]) : ""); });
  return new Raw(out);
}
export function mount(target, content) {
  const node = typeof target === "string" ? document.querySelector(target) : target;
  // Arrays of fragments are concatenated (String(array) would join them with commas).
  if (node) node.innerHTML = Array.isArray(content) ? content.map(fmt).join("") : fmt(content);
  return node;
}

// ------------------------------------------------------------------- formatting
const nf = new Intl.NumberFormat("en-KE", { maximumFractionDigits: 0 });
export const kes = (n) => `KES ${nf.format(Math.round(Number(n) || 0))}`;
export const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
export function debounce(fn, ms) {
  let t;
  return (...args) => { clearTimeout(t); t = setTimeout(() => fn(...args), ms); };
}
export function maskPhone(e164) {
  const d = String(e164 || "").replace(/\D/g, "");
  return d.length >= 12 ? `0${d.slice(3, 6)} ${d.slice(6, 9)} ${d.slice(9)}` : e164;
}
export function timeAgo(iso) {
  const s = Math.max(1, Math.round((Date.now() - new Date(iso).getTime()) / 1000));
  if (s < 60) return `${s}s ago`;
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return new Date(iso).toLocaleDateString("en-KE", { day: "numeric", month: "short" });
}

// ------------------------------------------------------------------- product artwork (original line icons)
const ICONS = {
  pipe: '<path d="M6 22h26a14 14 0 0 1 14 14v22"/><path d="M6 36h22a4 4 0 0 1 4 4v18"/><path d="M6 18v22M28 58h22"/>',
  valve: '<path d="M4 40h16M44 40h16"/><circle cx="32" cy="40" r="11"/><path d="M32 29V16M22 12h20"/><path d="M20 34v12M44 34v12"/>',
  shower: '<path d="M32 4v10"/><path d="M12 30a20 16 0 0 1 40 0z"/><path d="M20 38l-3 8M32 38v10M44 38l3 8M26 38l-1.5 12M38 38l1.5 12"/>',
  toilet: '<path d="M18 6h28v18H18z"/><path d="M12 28h40v4a20 18 0 0 1-40 0z"/><path d="M24 48l-2 10h20l-2-10"/>',
  tap: '<path d="M8 26h28a12 12 0 0 1 12 12v6"/><path d="M8 34h20"/><path d="M22 26v-10M14 14h16"/><path d="M48 52c0 3-2 5-4 5s-4-2-4-5 4-8 4-8 4 5 4 8z"/>',
  sealant: '<path d="M18 16h24l4 6v32a4 4 0 0 1-4 4H22a4 4 0 0 1-4-4z"/><path d="M28 16V6h8v10M18 30h28"/>',
  hose: '<path d="M14 32c6-14 12 14 18 0s12 14 18 0"/><rect x="4" y="27" width="10" height="10" rx="2"/><rect x="50" y="27" width="10" height="10" rx="2"/>',
  tank: '<ellipse cx="32" cy="14" rx="18" ry="6"/><path d="M14 14v34c0 3.3 8 6 18 6s18-2.7 18-6V14"/><path d="M14 30c0 3.3 8 6 18 6s18-2.7 18-6"/>',
  pump: '<rect x="6" y="24" width="28" height="22" rx="4"/><circle cx="45" cy="35" r="11"/><path d="M45 24V12h12M12 30h16M12 36h16M12 52h44"/>',
  drain: '<circle cx="32" cy="32" r="24"/><circle cx="32" cy="32" r="16"/><path d="M22 26h20M20 32h24M22 38h20"/>',
  tool: '<path d="M42 6a12 12 0 0 0-11 16L8 45a5 5 0 0 0 7 7l23-23a12 12 0 0 0 16-11l-7 4-6-6 4-7z"/>',
  basin: '<path d="M8 26h48a24 18 0 0 1-48 0z"/><path d="M32 44v14M24 58h16M32 14v12M26 14h12"/>',
};
const THEMES = {
  "ppr": ["#0e7490", "#22a6b3", "pipe"], "pvc": ["#475569", "#7c93ad", "pipe"], "gi": ["#57534e", "#a8a29e", "pipe"],
  "pipes-fittings": ["#0e7490", "#22a6b3", "pipe"], "valves": ["#9a5b1c", "#e2a15b", "valve"],
  "water-heating": ["#b4471f", "#f08a4b", "shower"], "sanitaryware": ["#3f5f8a", "#87a9d6", "toilet"],
  "taps-mixers": ["#5b6b7a", "#a7b6c4", "tap"], "adhesives-sealants": ["#6b4fa0", "#a98ce0", "sealant"],
  "connectors": ["#1f7a5a", "#4fc59a", "hose"], "tanks-pumps": ["#0b5563", "#3fb6c4", "tank"],
  "drainage": ["#374151", "#6b7280", "drain"], "tools": ["#7c2d12", "#d97742", "tool"],
};
export const CAT_ICONS = { "pipes-fittings": "bi-bezier2", valves: "bi-sliders2", "water-heating": "bi-thermometer-sun",
  sanitaryware: "bi-badge-wc", "taps-mixers": "bi-droplet-half", "adhesives-sealants": "bi-paint-bucket",
  connectors: "bi-link-45deg", "tanks-pumps": "bi-water", drainage: "bi-funnel", tools: "bi-wrench-adjustable",
  ppr: "bi-bezier2", pvc: "bi-bezier2", gi: "bi-bezier2" };

// Category photos (frontend/img/stock/cat-<slug>.webp, see CREDITS.md). Categories without one use the illustration.
const CATEGORY_PHOTOS = new Set(["pipes-fittings", "ppr", "pvc", "gi", "valves", "water-heating", "sanitaryware",
  "taps-mixers", "adhesives-sealants", "connectors", "drainage", "tools", "tanks-pumps"]);
export function categoryArt(slug) {
  if (CATEGORY_PHOTOS.has(slug)) {
    return html`<img class="cat-photo" src="img/stock/cat-${slug}.webp" alt="" loading="lazy" decoding="async" width="900" height="675">`;
  }
  const [c1, c2, icon] = THEMES[slug] || ["#0b5563", "#3fb6c4", "pipe"];
  return html`<div class="cat-photo cat-illus" aria-hidden="true" style="--c1:${c1};--c2:${c2}">
    <svg viewBox="0 0 64 64">${raw(ICONS[icon])}</svg></div>`;
}

// Product photos (frontend/img/products/manifest.json, built by scripts/product_images.py), keyed by SKU.
// An entry is either the product's own photo or an illustrative stock photo of the same kind of item.
export const productPhotos = new Map();
export function setProductPhotos(manifest) {
  productPhotos.clear();
  for (const [sku, v] of Object.entries(manifest || {})) {
    productPhotos.set(sku, typeof v === "string" ? { src: v, illustrative: false } : { src: v.src, illustrative: !!v.illustrative });
  }
}
export const isIllustrative = (p) => !!productPhotos.get(p?.sku || "")?.illustrative;

export function productArt(p, cls = "") {
  const sku = p.sku || "";
  const photo = productPhotos.get(sku);
  if (photo) {
    return html`<div class="art photo ${photo.illustrative ? "stock" : ""} ${cls}"><img src="${photo.src}" alt="${p.name || sku}" loading="lazy" decoding="async"
      width="900" height="900"></div>`;
  }
  const [c1, c2, icon0] = THEMES[p.category] || ["#0b5563", "#3fb6c4", "pipe"];
  const icon = sku.startsWith("PMP") ? "pump" : sku === "SAN-BAS" || sku === "DRN-SINK" ? "basin" : icon0;
  return html`<div class="art ${cls}" aria-hidden="true" style="--c1:${c1};--c2:${c2}">
    <svg viewBox="0 0 64 64">${raw(ICONS[icon])}</svg><span class="sku">${sku}</span></div>`;
}

// ------------------------------------------------------------------- product cache (for add-to-cart from any card)
export const productCache = new Map();
export function remember(products) {
  for (const p of products || []) productCache.set(p.id, { ...productCache.get(p.id), ...p });
  return products;
}

// ------------------------------------------------------------------- stock pill (live-updated by live.js)
export function stockState(available, message) {
  if (available <= 0) return "out";
  return /^Only /.test(message || "") ? "low" : "ok";
}
/** "Only 3 left at Nyamakima - Charles Rubia Branch" -> "Only 3 left at Nyamakima" (for tight card footers). */
export const compactStock = (message) => String(message || "").replace(/ - [^-]*Branch$/, "").replace(/ Branch$/, "");

export function stockPill(productId, branchId, available, message, compact = false) {
  return html`<span class="stock ${stockState(available, message)}" data-stock="${productId}" data-branch="${branchId}"
    ${compact ? raw('data-compact="1"') : ""} title="${message}">
    <span class="dot"></span><span class="txt">${compact ? compactStock(message) : message}</span></span>`;
}

// ------------------------------------------------------------------- cards
/** Heart toggle for "Saved for later"; app.js handles the click and keeps every copy on the page in sync. */
export function saveButton(id, saved, cls = "") {
  return html`<button type="button" class="btn-save ${cls} ${saved ? "on" : ""}" data-save="${id}" aria-pressed="${saved}"
    aria-label="${saved ? "Remove from saved" : "Save for later"}"><i class="bi ${saved ? "bi-heart-fill" : "bi-heart"}"></i></button>`;
}

/** Flash-sale strip for cards: units-left meter + live countdown. */
export function flashStrip(f) {
  if (!f) return "";
  const pct = f.units_cap ? Math.round((f.sold / f.units_cap) * 100) : null;
  return html`<div class="flash-strip">
    ${pct !== null ? html`<div class="flash-meter" title="${f.sold} of ${f.units_cap} sold"><span style="width:${Math.max(6, pct)}%"></span></div>
      <div class="flash-meta"><span>${f.remaining} left</span><span><i class="bi bi-stopwatch"></i> <span data-countdown="${f.ends_at}">--:--:--</span></span></div>`
    : html`<div class="flash-meta"><span><i class="bi bi-lightning-charge-fill"></i> Flash price</span><span><i class="bi bi-stopwatch"></i> <span data-countdown="${f.ends_at}">--:--:--</span></span></div>`}
  </div>`;
}

export function productCard(p) {
  const pct = Math.round((1 - p.price_kes / p.base_price_kes) * 100);
  const discount = p.price_kes < p.base_price_kes - 0.5 && pct >= 1;
  const out = p.stock && p.stock.available <= 0;
  const inCart = cart.get(p.id)?.qty || 0;
  // One badge, most useful first: a flash sale, a real discount, then the ML trend flag, then the bulk segment.
  const badge = p.flash ? html`<span class="badge-pill flash"><i class="bi bi-lightning-charge-fill"></i> -${pct}%</span>`
    : discount ? html`<span class="badge-pill off">-${pct}%</span>`
    : p.is_trending ? html`<span class="badge-pill trend"><i class="bi bi-graph-up-arrow"></i> Trending</span>`
    : p.segment === "Bulk Contractor Deals" ? html`<span class="badge-pill bulk">Bulk price</span>` : "";
  return html`<article class="card-product fade-in ${p.flash ? "is-flash" : ""}" data-product="${p.id}">
    <div class="card-media">
      <a href="#/product/${p.slug}" aria-label="${p.name}" data-track="${p.id}" tabindex="-1">${productArt(p)}</a>
      ${badge}
      ${saveButton(p.id, state.isSaved(p.id))}
      <button type="button" class="btn-quick" data-quick="${p.slug}" aria-label="Quick look at ${p.name}"><i class="bi bi-eye"></i><span>Quick look</span></button>
      ${out ? html`<span class="badge-out">Out of stock</span>` : ""}
    </div>
    <div class="card-body-p">
      <a class="card-title" href="#/product/${p.slug}">${p.name}</a>
      <div class="card-brand">${[p.brand, p.size_spec].filter(Boolean).join(" · ")}</div>
      ${stars(p.rating_avg, p.rating_count, { size: "sm" })}
      <div class="price-row">
        <span class="price kes">${kes(p.price_kes)}</span>
        ${discount ? html`<span class="price-was kes">${kes(p.base_price_kes)}</span>` : ""}
      </div>
      ${p.flash ? flashStrip(p.flash) : p.stock ? html`<div class="card-stock">${stockPill(p.id, p.stock.branch_id, p.stock.available, p.stock.message, true)}</div>` : ""}
      <button class="btn-add" data-add="${p.id}" ${out ? "disabled" : ""} aria-label="Add ${p.name} to cart">
        ${out ? "Out of stock" : html`<i class="bi bi-cart-plus"></i> <span>Add to cart</span>`}
        <span class="in-cart" data-incart="${p.id}" ${inCart ? "" : "hidden"}>${inCart}</span></button>
    </div>
  </article>`;
}

export function skeletonCard() {
  return html`<div class="card-product" aria-hidden="true">
    <div class="card-media"><div class="art sk"></div></div>
    <div class="card-body-p">
      <div style="height:2.5em"><div class="sk sk-line"></div><div class="sk sk-line w-60"></div></div>
      <div class="sk sk-line w-40" style="height:12px"></div>
      <div class="price-row"><div class="sk" style="width:96px;height:22px"></div></div>
      <div class="sk" style="height:42px;border-radius:999px;margin-top:10px"></div>
    </div></div>`;
}
export const skeletons = (n) => html`${Array.from({ length: n }, skeletonCard)}`;

export function qtyStepper(id, qty, small = false) {
  return html`<div class="qty ${small ? "sm" : ""}" data-qty="${id}">
    <button type="button" data-step="-1" aria-label="Decrease quantity"><i class="bi bi-dash"></i></button>
    <input type="number" inputmode="numeric" min="1" max="10000" value="${qty}" aria-label="Quantity">
    <button type="button" data-step="1" aria-label="Increase quantity"><i class="bi bi-plus"></i></button></div>`;
}

// ------------------------------------------------------------------- toasts
const TOAST_ICONS = { ok: "bi-check-circle-fill", warn: "bi-exclamation-triangle-fill", err: "bi-x-octagon-fill", info: "bi-info-circle-fill" };
export function toast(message, { type = "info", action, timeout = 4500 } = {}) {
  const stack = document.getElementById("toastStack");
  const node = document.createElement("div");
  node.className = `toast-x ${type}`;
  node.setAttribute("role", type === "err" ? "alert" : "status");
  node.innerHTML = String(html`<i class="bi ${TOAST_ICONS[type]} lead"></i><div>${message}
    ${action ? html`<div><a href="#" class="fw-semibold" data-act>${action.label}</a></div>` : ""}</div>
    <button aria-label="Dismiss"><i class="bi bi-x-lg"></i></button>`);
  const close = () => { node.classList.add("out"); setTimeout(() => node.remove(), 260); };
  node.querySelector("button").addEventListener("click", close);
  node.querySelector("[data-act]")?.addEventListener("click", (e) => { e.preventDefault(); action.onClick(); close(); });
  stack.appendChild(node);
  while (stack.children.length > 4) stack.firstElementChild.remove();
  if (timeout) setTimeout(close, timeout);
}

export function errorMessage(err) {
  if (err?.name === "AbortError") return null;
  return err?.message || "Something went wrong";
}

export function bumpCartBadge() {
  const badge = document.getElementById("cartCount");
  badge.classList.remove("bump");
  void badge.offsetWidth; // restart the animation
  badge.classList.add("bump");
}
