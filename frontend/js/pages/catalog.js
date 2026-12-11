// Catalogue: category, shelf (segment) and search results with a filter panel (category, brand, price, stock).
// All filter state lives in the URL hash so results are shareable and the back button works.
import { api } from "../api.js";
import { getBrands, getCategories, topCategories } from "../data.js";
import { state } from "../state.js";
import { track } from "../telemetry.js";
import { errorMessage, html, kes, mount, plural, productCard, remember, skeletons } from "../ui.js";

const PAGE_SIZE = 24;

function hashWith(base, query, changes) {
  const q = new URLSearchParams(query);
  for (const [k, v] of Object.entries(changes)) {
    if (v === null || v === "" || v === false) q.delete(k); else q.set(k, v);
  }
  const s = q.toString();
  return `#${base}${s ? "?" + s : ""}`;
}

export async function render(page, params, query) {
  const mode = params.mode;                         // "category" | "shelf" | "search" | "all"
  const q = (query.get("q") || "").trim();
  const category = mode === "category" ? params.slug : query.get("category");
  const segment = mode === "shelf" ? params.slug : null;
  const base = mode === "search" ? "/search" : mode === "all" ? "/products" : `/${mode}/${encodeURIComponent(params.slug)}`;
  const sort = query.get("sort") || "popular";
  const inStock = query.get("in_stock") === "1";
  const min = query.get("min") || "";
  const max = query.get("max") || "";
  const brand = query.get("brand") || "";
  const [cats, allCats, brands] = await Promise.all([topCategories().catch(() => []), getCategories().catch(() => []),
    getBrands().catch(() => [])]);
  const catName = allCats.find((c) => c.slug === category)?.name;
  const title = mode === "search" ? html`Results for “${q}”` : mode === "shelf" ? segment
    : mode === "all" ? (catName || brand || "All products") : catName || "Products";

  const current = allCats.find((c) => c.slug === category);
  const parentSlug = current?.parent_slug || category;
  const parent = current?.parent_slug ? allCats.find((c) => c.slug === current.parent_slug) : null;
  const family = allCats.filter((c) => c.parent_slug === parentSlug && c.product_count > 0);
  const catLink = (slug) => (mode === "category" ? (slug ? `#/category/${slug}` : "#/products") : hashWith(base, query, { category: slug }));

  // Removable chips for every active filter.
  const active = [
    mode === "category" && current ? [current.name, "#/products"] : null,
    mode !== "category" && category && catName ? [catName, hashWith(base, query, { category: null })] : null,
    brand ? [brand, hashWith(base, query, { brand: null })] : null,
    min || max ? [`${min ? kes(min) : "Any"} – ${max ? kes(max) : "any"}`, hashWith(base, query, { min: null, max: null })] : null,
    inStock ? ["In stock", hashWith(base, query, { in_stock: null })] : null,
  ].filter(Boolean);

  const head = html`<nav class="crumbs" aria-label="Breadcrumb"><a href="#/">Home</a><i class="bi bi-chevron-right"></i>
      ${parent ? html`<a href="#/category/${parent.slug}">${parent.name}</a><i class="bi bi-chevron-right"></i>` : ""}
      <span>${mode === "search" ? "Search" : mode === "shelf" ? segment : catName || "All products"}</span></nav>
    <div class="page-title">
      <div class="d-flex align-items-baseline flex-wrap gap-3"><h1>${title}</h1><span class="count" id="resultCount">&nbsp;</span></div>
      ${mode !== "search" ? html`<select class="form-select sort-pill" id="sortSel" aria-label="Sort products">
        ${[["popular", "Most popular"], ["price_asc", "Price: low to high"], ["price_desc", "Price: high to low"], ["name", "Name A–Z"]]
          .map(([v, l]) => html`<option value="${v}" ${v === sort ? "selected" : ""}>${l}</option>`)}
      </select>` : ""}
    </div>
    <div id="interpreted"></div>
    ${family.length && mode === "category" ? html`<div class="sub-cats">
      <a class="${category === parentSlug ? "on" : ""}" href="#/category/${parentSlug}">All ${allCats.find((c) => c.slug === parentSlug)?.name || ""}</a>
      ${family.map((c) => html`<a class="${category === c.slug ? "on" : ""}" href="#/category/${c.slug}">${c.name} <small>${c.product_count}</small></a>`)}</div>` : ""}
    ${active.length ? html`<div class="active-filters">${active.map(([label, href]) => html`<a class="filter-chip" href="${href}"
      aria-label="Remove filter ${label}">${label} <i class="bi bi-x"></i></a>`)}
      ${active.length > 1 ? html`<a class="clear-all" href="#${mode === "category" ? "/products" : base}">Clear all</a>` : ""}</div>` : ""}`;

  mount(page, html`<div class="container-xl">
    ${head}
    <div class="catalog">
      <details class="filters" id="filters" open>
        <summary class="d-lg-none"><i class="bi bi-sliders"></i> Filters${active.length ? html` <span class="hdr-count">${active.length}</span>` : ""}</summary>
        <h3>Category</h3>
        <div class="chip-list">
          <a class="chip ${!category ? "active" : ""}" href="${catLink(null)}">All</a>
          ${cats.map((c) => html`<a class="chip ${parentSlug === c.slug ? "active" : ""}" href="${catLink(c.slug)}">${c.name} <small>${c.total}</small></a>`)}
        </div>
        ${mode !== "search" ? html`
          ${brands.length ? html`<h3>Brand</h3>
          <div class="chip-list">${brands.map((b) => html`<a class="chip ${brand.toLowerCase() === b.name.toLowerCase() ? "active" : ""}"
            href="${hashWith(base, query, { brand: brand.toLowerCase() === b.name.toLowerCase() ? null : b.name })}">${b.name} <small>${b.product_count}</small></a>`)}</div>` : ""}
          <h3>Price (KES)</h3>
          <form class="price-form" id="priceForm">
            <input class="form-control" name="min" type="number" min="0" placeholder="Min" value="${min}" aria-label="Minimum price">
            <input class="form-control" name="max" type="number" min="0" placeholder="Max" value="${max}" aria-label="Maximum price">
            <button class="btn-pill sm" aria-label="Apply price filter">Go</button>
          </form>
          <h3>Availability</h3>
          <div class="form-check form-switch">
            <input class="form-check-input" type="checkbox" role="switch" id="inStock" ${inStock ? "checked" : ""}>
            <label class="form-check-label" for="inStock">In stock at ${state.branch?.name.split(" - ")[0] || "my branch"}</label>
          </div>` : ""}
      </details>
      <section aria-live="polite">
        <div class="grid-products" id="grid">${skeletons(12)}</div>
        <div class="load-more" id="more"></div>
      </section>
    </div></div>`);

  if (window.matchMedia("(max-width: 991.98px)").matches) page.querySelector("#filters").removeAttribute("open");
  page.querySelector("#sortSel")?.addEventListener("change", (e) => { location.hash = hashWith(base, query, { sort: e.target.value }); });
  page.querySelector("#inStock")?.addEventListener("change", (e) => { location.hash = hashWith(base, query, { in_stock: e.target.checked ? "1" : null }); });
  page.querySelector("#priceForm")?.addEventListener("submit", (e) => {
    e.preventDefault();
    const f = new FormData(e.target);
    location.hash = hashWith(base, query, { min: f.get("min"), max: f.get("max") });
  });

  const grid = page.querySelector("#grid");
  const ctrl = new AbortController();

  if (mode === "search") {
    if (q.length < 2) {
      mount(grid, html`<div class="empty" style="grid-column:1/-1"><i class="bi bi-search"></i><p class="mt-3">Type at least two characters to search.</p></div>`);
      return () => ctrl.abort();
    }
    try {
      const res = await api.search(q, { limit: 48, category, branchId: state.branchId, signal: ctrl.signal });
      remember(res.results);
      mount("#resultCount", plural(res.results.length, "product"));
      if (res.interpreted_as) {
        mount("#interpreted", html`<span class="interpreted"><i class="bi bi-magic"></i> Showing results for <strong>${res.interpreted_as}</strong></span>`);
      }
      mount(grid, res.results.length ? res.results.map(productCard) : html`<div class="empty" style="grid-column:1/-1">
        <i class="bi bi-emoji-neutral"></i><h3 class="h5 mt-3">No products match “${q}”</h3>
        ${res.did_you_mean ? html`<p>Did you mean <a href="#/search?q=${encodeURIComponent(res.did_you_mean)}">${res.did_you_mean}</a>?</p>` : ""}
        <p class="muted">Try a size (e.g. “20mm”), a brand, or describe the part. Or <a href="#/service">ask a plumber</a>.</p></div>`);
      track("search", { query: q, results: res.results.length });
    } catch (err) {
      if (err.name !== "AbortError") mount(grid, html`<div class="empty" style="grid-column:1/-1"><p>${errorMessage(err)}</p></div>`);
    }
    return () => ctrl.abort();
  }

  let pageNo = 1;
  const load = async () => {
    const params = { category, segment, brand: brand || null, sort, in_stock: inStock ? "true" : null, min_price: min || null,
                     max_price: max || null, page: pageNo, page_size: PAGE_SIZE, branch_id: state.branchId };
    const res = await api.products(params, { signal: ctrl.signal });
    remember(res.items);
    return res;
  };
  try {
    const res = await load();
    mount("#resultCount", plural(res.total, "product"));
    mount(grid, res.items.length ? res.items.map(productCard) : html`<div class="empty" style="grid-column:1/-1">
      <i class="bi bi-funnel"></i><h3 class="h5 mt-3">Nothing matches these filters</h3>
      <a class="btn-pill-outline d-inline-flex mt-2" href="#${base}">Clear filters</a></div>`);
    const moreBox = page.querySelector("#more");
    const renderMore = (shown, total) => {
      mount(moreBox, shown < total ? html`<button class="btn-pill-outline" id="moreBtn">Show more (${total - shown} left)</button>` : "");
      moreBox.querySelector("#moreBtn")?.addEventListener("click", async (e) => {
        e.target.disabled = true;
        pageNo += 1;
        grid.insertAdjacentHTML("beforeend", String(skeletons(4)));
        try {
          const next = await load();
          grid.querySelectorAll(".card-product[aria-hidden]").forEach((n) => n.remove());
          grid.insertAdjacentHTML("beforeend", String(html`${next.items.map(productCard)}`));
          renderMore(grid.querySelectorAll("[data-product]").length, next.total);
        } catch (err) {
          grid.querySelectorAll(".card-product[aria-hidden]").forEach((n) => n.remove());
          e.target.disabled = false;
          pageNo -= 1;
        }
      });
    };
    renderMore(res.items.length, res.total);
  } catch (err) {
    if (err.name !== "AbortError") mount(grid, html`<div class="empty" style="grid-column:1/-1"><p>${errorMessage(err)}</p></div>`);
  }
  return () => ctrl.abort();
}
