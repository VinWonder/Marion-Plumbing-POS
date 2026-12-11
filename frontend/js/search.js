// Header search: debounced typeahead with keyboard navigation and typo interpretation.
import { api } from "./api.js";
import { state } from "./state.js";
import { track } from "./telemetry.js";
import { debounce, html, kes, mount, productArt, remember } from "./ui.js";

export function initSearch() {
  const form = document.getElementById("searchForm");
  const input = document.getElementById("searchInput");
  const box = document.getElementById("searchSuggest");
  let ctrl = null;
  let active = -1;

  const items = () => [...box.querySelectorAll(".suggest-item, .suggest-all")];
  const open = (yes) => { box.hidden = !yes; input.setAttribute("aria-expanded", String(yes)); if (!yes) active = -1; };
  const go = (q) => {
    open(false);
    if (q.trim().length >= 2) {
      track("search", { query: q.trim() });
      location.hash = `#/search?q=${encodeURIComponent(q.trim())}`;
    }
  };

  const suggest = debounce(async (q) => {
    ctrl?.abort();
    if (q.length < 2) return open(false);
    ctrl = new AbortController();
    try {
      const res = await api.search(q, { limit: 6, branchId: state.branchId, signal: ctrl.signal });
      remember(res.results);
      active = -1;
      mount(box, html`
        ${res.interpreted_as ? html`<div class="suggest-note"><i class="bi bi-magic"></i> Showing results for <strong>${res.interpreted_as}</strong></div>` : ""}
        ${res.results.length ? res.results.map((p) => html`
          <a class="suggest-item" role="option" href="#/product/${p.slug}" aria-selected="false">
            ${productArt(p)}
            <span><span class="name d-block">${p.name}</span><span class="meta">${p.sku} · ${p.stock.message}</span></span>
            <span class="fw-bold kes">${kes(p.price_kes)}</span></a>`)
          : html`<div class="suggest-note">No matches for “${q}”${res.did_you_mean ? html` — try <strong>${res.did_you_mean}</strong>` : ""}</div>`}
        <a class="suggest-all" href="#/search?q=${encodeURIComponent(q)}">See all results for “${q}” <i class="bi bi-arrow-right"></i></a>`);
      open(document.activeElement === input);
    } catch (err) {
      if (err.name !== "AbortError") open(false);
    }
  }, 160);

  input.addEventListener("input", () => suggest(input.value.trim()));
  input.addEventListener("focus", () => { if (input.value.trim().length >= 2 && box.innerHTML) open(true); });
  input.addEventListener("keydown", (e) => {
    const list = items();
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      if (box.hidden || !list.length) return;
      e.preventDefault();
      active = (active + (e.key === "ArrowDown" ? 1 : -1) + list.length) % list.length;
      list.forEach((n, i) => n.setAttribute("aria-selected", String(i === active)));
      list[active].scrollIntoView({ block: "nearest" });
    } else if (e.key === "Enter" && active >= 0 && !box.hidden) {
      e.preventDefault();
      list[active].click();
    } else if (e.key === "Escape") {
      open(false);
    }
  });
  form.addEventListener("submit", (e) => { e.preventDefault(); go(input.value); input.blur(); });
  box.addEventListener("click", (e) => {
    const link = e.target.closest("a");
    if (link) { open(false); if (link.classList.contains("suggest-all")) track("search", { query: input.value.trim() }); }
  });
  document.addEventListener("click", (e) => { if (!form.contains(e.target)) open(false); });
  document.addEventListener("keydown", (e) => {
    if (e.key === "/" && !/^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement.tagName)) {
      e.preventDefault();
      input.focus();
      input.select();
    }
  });
  return {
    setValue(v) { input.value = v; },
    close() { open(false); },
  };
}
