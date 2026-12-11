// Flash sale form: show what the product sells for today and link "discount %" with "flash price".
(function () {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const product = $("id_product"), branch = $("id_branch"), pct = $("id_discount_pct"), price = $("id_sale_price_kes");
  if (!price) return;                                         // price is locked once orders used the sale

  const kes = (n) => "KES " + Math.round(n).toLocaleString("en-KE");
  const root = location.pathname.split("/flashsale/")[0] + "/flashsale/";
  let info = null;      // { base_price_kes, cost_kes, branches, selling: [{name, price}], ref }
  const initialPrice = parseFloat(price.value) || 0;      // the saved flash price when editing

  const panel = document.createElement("div");
  panel.className = "mb-flash-panel";
  panel.hidden = true;
  const anchor = (pct || price).closest(".form-row") || price.parentElement;
  anchor.parentElement.insertBefore(panel, anchor);

  function sellingPrice(p) {           // during a running sale the API reports the regular price separately
    if (p.flash) return p.flash.regular_price_kes || p.base_price_kes;
    return p.price_kes;
  }

  async function load() {
    info = null;
    panel.hidden = true;
    const pid = product && product.value;
    if (!pid) return;
    panel.hidden = false;
    panel.innerHTML = '<span class="mb-muted">Looking up today’s selling price…</span>';
    try {
      const q = new URLSearchParams({ product: pid });
      if (branch && branch.value) q.set("branch", branch.value);
      const meta = await (await fetch(root + "price-info/?" + q, { credentials: "same-origin" })).json();
      const selling = await Promise.all(meta.branches.map(async (b) => {
        const r = await fetch("/api/products/" + encodeURIComponent(meta.slug) + "?branch_id=" + b.id);
        if (!r.ok) throw new Error("price lookup failed");
        return { name: b.name, price: sellingPrice(await r.json()) };
      }));
      // The sale only shows where it beats the shelf price, so work from the lowest one.
      const ref = Math.min(...selling.map((s) => s.price));
      info = { ...meta, selling, ref };
      render();
    } catch (err) {
      panel.innerHTML = '<span class="mb-muted">Couldn’t look up the selling price. You can still type the flash price.</span>';
    }
  }

  function render() {
    if (!info) return;
    const rows = info.selling.map((s) => `<tr><td>${s.name}</td><td><strong>${kes(s.price)}</strong></td></tr>`).join("");
    const p = parseFloat(price.value);
    let verdict = "";
    if (p > 0) {
      const off = (1 - p / info.ref) * 100;
      if (p >= info.base_price_kes) verdict = `<p class="mb-flash-bad">A flash price must be below the list price (${kes(info.base_price_kes)}).</p>`;
      else if (p >= info.ref) verdict = `<p class="mb-flash-bad">That isn’t cheaper than today’s price, so customers wouldn’t see a sale.</p>`;
      else {
        verdict = `<p class="mb-flash-good">Customers save ${kes(info.ref - p)} (${off.toFixed(off < 10 ? 1 : 0)}% off).</p>`;
        if (p < info.cost_kes) verdict += `<p class="mb-flash-warn">Heads up: this is below what the item cost you (${kes(info.cost_kes)}), so each one sold loses ${kes(info.cost_kes - p)}. It is still allowed.</p>`;
      }
    }
    const current = initialPrice ? `<div class="mb-flash-current">Flash price already set: <strong>${kes(initialPrice)}</strong></div>` : "";
    panel.innerHTML = `${current}
      <div class="mb-flash-head">Selling price today \u00b7 ${info.sku}</div>
      <table class="mb-flash-table">${rows}
        <tr class="mb-muted"><td>List price</td><td>${kes(info.base_price_kes)}</td></tr>
        <tr class="mb-muted"><td>What it cost you</td><td>${kes(info.cost_kes)}</td></tr>
      </table>
      <p class="mb-muted">The discount % works from ${kes(info.ref)}${info.selling.length > 1 ? " (the lowest branch price)" : ""}.
        Pick any flash price below that.</p>${verdict}`;
  }

  if (pct) {
    pct.addEventListener("input", () => {
      const v = parseFloat(pct.value);
      if (info && v > 0 && v < 100) price.value = Math.round(info.ref * (1 - v / 100));
      render();
    });
  }
  price.addEventListener("input", () => {
    const p = parseFloat(price.value);
    if (pct && info && p > 0) pct.value = ((1 - p / info.ref) * 100).toFixed(1).replace(/\.0$/, "");
    render();
  });
  // The product box may be a plain select or Django's autocomplete (which fires change via jQuery).
  [product, branch].forEach((el) => {
    if (!el) return;
    if (window.django && window.django.jQuery) window.django.jQuery(el).on("change", load);   // also sees native events
    else el.addEventListener("change", load);
  });
  load().then(() => { if (pct && info && price.value) price.dispatchEvent(new Event("input")); });
})();
