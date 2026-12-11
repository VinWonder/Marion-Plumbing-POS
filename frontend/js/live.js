// Live inventory: one EventSource for the whole app; every element rendered with
// data-stock="<product>" data-branch="<branch>" updates in place (text + colour only, so no layout shift).
import { api } from "./api.js";
import { emit } from "./state.js";
import { compactStock, stockState } from "./ui.js";

let source = null;

function apply(ev) {
  const selector = `[data-stock="${CSS.escape(ev.product_id)}"][data-branch="${ev.branch_id}"]`;
  document.querySelectorAll(selector).forEach((node) => {
    node.className = `stock ${stockState(ev.available, ev.message)}`;
    void node.offsetWidth; // restart flash animation
    node.classList.add("flash");
    const txt = node.querySelector(".txt");
    if (txt) txt.textContent = node.dataset.compact ? compactStock(ev.message) : ev.message;
    node.title = ev.message;
    const card = node.closest("[data-product]");
    const btn = card?.querySelector("[data-add]");
    if (btn) btn.disabled = ev.available <= 0;
  });
}

export function startLive() {
  if (source || !("EventSource" in window)) return;
  source = new EventSource(api.streamUrl());
  source.addEventListener("stock", (e) => {
    try {
      const ev = JSON.parse(e.data);
      apply(ev);
      emit("stock", ev);
    } catch (err) {
      console.warn("bad stock event", err);
    }
  });
  // EventSource reconnects by itself (server sends retry: 5000).
}
