// Small interaction layer: live countdowns, reveal-on-scroll, fly-to-cart, star ratings, count-up numbers.
// Everything respects prefers-reduced-motion.
import { html } from "./ui.js";

export const reducedMotion = () => matchMedia("(prefers-reduced-motion: reduce)").matches;

// ------------------------------------------------------------------- countdowns
// Any element with data-countdown="<ISO time>" shows the time left (HH:MM:SS, or "2d 04:10:00").
// One shared timer for the whole page; when a countdown hits zero the element gets .ended and
// a "countdown:end" event bubbles from it (pages re-load the affected section).
let tick = null;
const pad = (n) => String(n).padStart(2, "0");

export function formatLeft(ms) {
  const s = Math.max(0, Math.floor(ms / 1000));
  const d = Math.floor(s / 86400);
  const hms = `${pad(Math.floor((s % 86400) / 3600))}:${pad(Math.floor((s % 3600) / 60))}:${pad(s % 60)}`;
  return d ? `${d}d ${hms}` : hms;
}

function paintCountdowns() {
  const nodes = document.querySelectorAll("[data-countdown]:not(.ended)");
  if (!nodes.length) { clearInterval(tick); tick = null; return; }
  const now = Date.now();
  nodes.forEach((el) => {
    const left = new Date(el.dataset.countdown).getTime() - now;
    if (el.dataset.split) {
      const s = Math.max(0, Math.floor(left / 1000));
      const parts = [Math.floor(s / 3600), Math.floor((s % 3600) / 60), s % 60];
      el.querySelectorAll("b").forEach((b, i) => { const v = pad(parts[i]); if (b.textContent !== v) b.textContent = v; });
    } else {
      el.textContent = formatLeft(left);
    }
    if (left <= 0) {
      el.classList.add("ended");
      el.dispatchEvent(new CustomEvent("countdown:end", { bubbles: true }));
    }
  });
}

export function startCountdowns() {
  paintCountdowns();
  if (!tick) tick = setInterval(paintCountdowns, 1000);
}

/** Big "HH : MM : SS" boxes for banners. */
export const splitCountdown = (iso, label = "Ends in") => html`<span class="cd-split" aria-label="${label}">
  <span class="cd-label">${label}</span>
  <span class="cd-boxes" data-countdown="${iso}" data-split="1"><b>--</b><i>:</i><b>--</b><i>:</i><b>--</b></span></span>`;

// ------------------------------------------------------------------- reveal on scroll
let observer = null;
export function reveal(root = document) {
  const items = root.querySelectorAll(".reveal:not(.in)");
  if (reducedMotion() || !("IntersectionObserver" in window)) { items.forEach((el) => el.classList.add("in")); return; }
  observer ??= new IntersectionObserver((entries) => {
    entries.forEach((e) => {
      if (e.isIntersecting) { e.target.classList.add("in"); observer.unobserve(e.target); }
    });
  }, { rootMargin: "0px 0px -8% 0px", threshold: 0.06 });
  items.forEach((el) => observer.observe(el));
}

// ------------------------------------------------------------------- fly to cart
/** Send a copy of the product picture from the clicked card to the cart icon. */
export function flyToCart(fromEl) {
  if (!fromEl || reducedMotion()) return;
  const target = [...document.querySelectorAll(".cart-btn, .bn-cart")].find((el) => el.offsetParent !== null);
  const src = fromEl.closest("[data-product], .pdp, .qv-body, .planner")?.querySelector(".art");
  if (!target || !src) return;
  const a = src.getBoundingClientRect();
  const b = target.getBoundingClientRect();
  if (!a.width) return;
  const ghost = src.cloneNode(true);
  ghost.classList.add("fly-ghost");
  Object.assign(ghost.style, { left: `${a.left}px`, top: `${a.top}px`, width: `${a.width}px`, height: `${a.height}px` });
  document.body.appendChild(ghost);
  const dx = b.left + b.width / 2 - (a.left + a.width / 2);
  const dy = b.top + b.height / 2 - (a.top + a.height / 2);
  ghost.animate([
    { transform: "translate(0,0) scale(1)", opacity: 0.95 },
    { transform: `translate(${dx * 0.5}px, ${dy * 0.5 - 80}px) scale(.45)`, opacity: 0.9, offset: 0.55 },
    { transform: `translate(${dx}px, ${dy}px) scale(.08)`, opacity: 0.2 },
  ], { duration: 720, easing: "cubic-bezier(.5,0,.3,1)" }).finished.finally(() => {
    ghost.remove();
    target.classList.remove("cart-pop");
    void target.offsetWidth;
    target.classList.add("cart-pop");
  });
}

// ------------------------------------------------------------------- stars
/** Read-only stars (half steps). Shows nothing when there are no reviews yet. */
export function stars(avg, count, { size = "", showCount = true, link = "" } = {}) {
  if (!count) return "";
  const full = Math.floor(avg);
  const half = avg - full >= 0.25 && avg - full < 0.75;
  const rounded = avg - full >= 0.75 ? full + 1 : full;
  const icons = Array.from({ length: 5 }, (_, i) => {
    if (i < (half ? full : rounded)) return "bi-star-fill";
    if (half && i === full) return "bi-star-half";
    return "bi-star";
  });
  const body = html`<span class="stars ${size}" aria-label="Rated ${avg.toFixed(1)} out of 5 from ${count} review${count === 1 ? "" : "s"}">
    ${icons.map((c) => html`<i class="bi ${c}" aria-hidden="true"></i>`)}
    ${showCount ? html`<span class="stars-n">${avg.toFixed(1)} (${count})</span>` : ""}</span>`;
  return link ? html`<a class="stars-link" href="${link}">${body}</a>` : body;
}

// ------------------------------------------------------------------- count-up
export function countUp(el, to, format = (n) => String(Math.round(n)), ms = 450) {
  if (!el) return;
  const from = Number(el.dataset.value || 0);
  el.dataset.value = to;
  if (reducedMotion() || from === to) { el.textContent = format(to); return; }
  const t0 = performance.now();
  const step = (t) => {
    const k = Math.min(1, (t - t0) / ms);
    el.textContent = format(from + (to - from) * (1 - (1 - k) ** 3));
    if (k < 1) requestAnimationFrame(step);
  };
  requestAnimationFrame(step);
}

// ------------------------------------------------------------------- auto-sliding product rails
/**
 * Every .rail inside root slides one card at a time on its own, looping back to the start at the end.
 * It pauses while the shopper hovers, focuses or touches it, while it is off-screen, and while the tab is
 * hidden. A thin progress bar under each rail shows where you are.
 */
export function autoRails(root = document, interval = 3800) {
  root.querySelectorAll(".rail:not([data-auto])").forEach((rail) => {
    rail.dataset.auto = "1";
    const wrap = rail.closest(".rail-wrap") || rail;
    // progress bar
    const bar = document.createElement("div");
    bar.className = "rail-progress";
    bar.innerHTML = "<span></span>";
    wrap.after(bar);
    const paint = () => {
      const max = rail.scrollWidth - rail.clientWidth;
      bar.hidden = max <= 4;
      const view = rail.clientWidth / rail.scrollWidth;
      bar.firstChild.style.width = `${Math.max(12, view * 100)}%`;
      bar.firstChild.style.transform = `translateX(${max > 0 ? (rail.scrollLeft / max) * (100 / Math.max(view, 0.12) - 100) : 0}%)`;
    };
    rail.addEventListener("scroll", () => requestAnimationFrame(paint), { passive: true });
    new ResizeObserver(paint).observe(rail);
    paint();
    if (reducedMotion()) return;

    let paused = 0;         // timestamp until which we stay paused
    let hovering = false;
    let visible = false;
    wrap.addEventListener("pointerenter", (e) => { if (e.pointerType === "mouse") hovering = true; });
    wrap.addEventListener("pointerleave", () => { hovering = false; });
    wrap.addEventListener("focusin", () => { hovering = true; });
    wrap.addEventListener("focusout", () => { hovering = false; });
    rail.addEventListener("touchstart", () => { paused = Date.now() + 7000; }, { passive: true });
    wrap.addEventListener("click", () => { paused = Date.now() + 7000; });
    const io = new IntersectionObserver(([e]) => { visible = e.isIntersecting; }, { threshold: 0.35 });
    io.observe(rail);
    const timer = setInterval(() => {
      if (!rail.isConnected) { clearInterval(timer); io.disconnect(); return; }
      if (hovering || !visible || document.hidden || Date.now() < paused) return;
      const card = rail.firstElementChild;
      if (!card) return;
      const gap = parseFloat(getComputedStyle(rail).columnGap) || 0;
      const step = card.getBoundingClientRect().width + gap;
      const atEnd = rail.scrollLeft + rail.clientWidth >= rail.scrollWidth - 4;
      rail.scrollTo({ left: atEnd ? 0 : rail.scrollLeft + step, behavior: "smooth" });
    }, interval);
  });
}

// ------------------------------------------------------------------- card tilt + glow (mouse only)
export function initTilt() {
  if (reducedMotion() || !matchMedia("(hover: hover) and (pointer: fine)").matches) return;
  let current = null;
  document.addEventListener("pointermove", (e) => {
    const card = e.target.closest?.(".card-product, .job-card:not(.compact), .side-tile, .cat-card");
    if (current && current !== card) { current.style.removeProperty("--rx"); current.style.removeProperty("--ry"); current.classList.remove("tilting"); }
    current = card;
    if (!card) return;
    const r = card.getBoundingClientRect();
    const x = (e.clientX - r.left) / r.width;
    const y = (e.clientY - r.top) / r.height;
    card.classList.add("tilting");
    card.style.setProperty("--rx", `${(0.5 - y) * 6}deg`);
    card.style.setProperty("--ry", `${(x - 0.5) * 8}deg`);
    card.style.setProperty("--mx", `${x * 100}%`);
    card.style.setProperty("--my", `${y * 100}%`);
  }, { passive: true });
}

// ------------------------------------------------------------------- header compacts on scroll
export function initHeaderScroll() {
  const header = document.getElementById("siteHeader");
  if (!header) return;
  let last = false;
  const check = () => {
    const now = window.scrollY > 24;
    if (now !== last) { header.classList.toggle("scrolled", now); last = now; }
  };
  window.addEventListener("scroll", () => requestAnimationFrame(check), { passive: true });
  check();
}
