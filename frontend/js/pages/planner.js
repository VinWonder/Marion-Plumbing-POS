// Job planner (#/planner, #/planner/<job>): pick a job, answer a few questions, get a complete parts list built
// from today's prices and stock at the shopper's branch, and add it all to the cart in one tap.
// Quantities come from simple, explainable rules (pipe lengths, one connector per outlet, ...). Shoppers can
// untick parts they already have or change any quantity.
import { addToCart } from "../cart.js";
import { getCatalogue } from "../data.js";
import { countUp, reveal } from "../fx.js";
import { cart, state } from "../state.js";
import { track } from "../telemetry.js";
import { bumpCartBadge, errorMessage, html, kes, mount, productArt, remember, stockPill, toast } from "../ui.js";

const ceil = Math.ceil;
const pipes = (metres, length) => Math.max(1, ceil((metres * 1.1) / length));      // 10% for offcuts

/** Cheapest mix of 5000 L and 1000 L tanks that holds at least `litres`. */
function tankMix(litres, cat) {
  const p5 = cat.get("TNK-5000")?.price_kes ?? 52000;
  const p1 = cat.get("TNK-1000")?.price_kes ?? 14500;
  let best = null;
  for (let n5 = 0; n5 <= ceil(litres / 5000); n5 += 1) {
    const n1 = ceil(Math.max(0, litres - n5 * 5000) / 1000);
    const cost = n5 * p5 + n1 * p1;
    if (!best || cost < best.cost || (cost === best.cost && n5 + n1 < best.n5 + best.n1)) best = { n5, n1, cost };
  }
  return best;
}

const JOBS = [
  {
    slug: "toilet", title: "Fit a new toilet", icon: "bi-badge-wc", photo: "img/stock/cat-sanitaryware.webp",
    blurb: "A close-coupled suite with everything to connect it: pan connector, supply hose, isolating valve and sealant.",
    time: "2–3 hours", level: "Fundi job",
    inputs: [
      { id: "count", type: "stepper", label: "How many toilets?", min: 1, max: 10, value: 1 },
      { id: "seat", type: "toggle", label: "Soft-close seat", hint: "Quieter and it never slams", value: true },
      { id: "valve", type: "toggle", label: "Isolating stop cock", hint: "Shut off just this toilet for repairs", value: true },
    ],
    build: (v) => [
      ["SAN-WC-CC", v.count, "The suite: pan, cistern and flush"],
      ["SAN-PC", v.count, "Joins the pan to the 110mm soil pipe"],
      ["CON-FX30", v.count, "Water supply to the cistern"],
      v.valve && ["VAL-SC12", v.count, "Isolates this toilet"],
      v.seat && ["SAN-SEAT", v.count, "Soft-close seat"],
      ["ADH-SIL", ceil(v.count / 2), "Seals the pan to the floor"],
      ["ADH-PTFE", 1, "Thread tape for the connections"],
      ["TL-WP", 1, "Fixes the pan and cistern"],
    ],
  },
  {
    slug: "shower", title: "Install an instant shower", icon: "bi-thermometer-sun", photo: "img/stock/cat-water-heating.webp",
    blurb: "Hot water in seconds: the shower heater plus the PPR pipe, elbows and adaptor to bring water to it.",
    time: "2–4 hours", level: "Fundi + electrician", note: "Instant showers need their own electrical circuit. Have a qualified electrician wire it.",
    inputs: [
      { id: "model", type: "choice", label: "Which shower?", value: "WH-LZ-AD", options: [
        ["WH-IS-MP", "4500W", "Budget, one temperature"], ["WH-LZ-AD", "5500W", "Lorenzetti, popular"], ["WH-LZ-DU", "7500W", "Multi-temperature"]] },
      { id: "metres", type: "range", label: "Pipe from the nearest water point", unit: "m", min: 1, max: 20, value: 4 },
      { id: "valve", type: "toggle", label: "Stop cock for the shower", hint: "Recommended", value: true },
    ],
    build: (v) => {
      const n = pipes(v.metres, 4);
      return [
        [v.model, 1, "The shower heater"],
        ["PPR-P20", n, `${n} × 4m lengths for about ${v.metres}m of pipe`],
        ["PPR-E20", 2 + Math.floor(v.metres / 3), "Elbows for corners and the drop to the shower"],
        n > 1 && ["PPR-S20", n - 1, "Sockets to join the lengths"],
        ["PPR-FA20", 1, "Threaded adaptor for the shower inlet"],
        v.valve && ["VAL-SC12", 1, "Isolates the shower"],
        ["ADH-PTFE", 1, "Thread tape"],
        ["TL-WP", 1, "Mounts the heater to the wall"],
      ];
    },
  },
  {
    slug: "basin", title: "Plumb a wash basin", icon: "bi-droplet-half", photo: "img/stock/cat-taps-mixers.webp",
    blurb: "Basin and pedestal, your choice of tap, the flexible connectors, bottle trap and waste pipe.",
    time: "2–3 hours", level: "Fundi job",
    inputs: [
      { id: "tap", type: "choice", label: "Tap", value: "mixer", options: [["mixer", "Single-lever mixer", "One tap, hot and cold"], ["pillar", "Two pillar taps", "Classic and cheaper"]] },
      { id: "metres", type: "range", label: "Waste pipe to the drain", unit: "m", min: 1, max: 12, value: 2 },
    ],
    build: (v) => [
      ["SAN-BAS", 1, "Basin with pedestal"],
      v.tap === "mixer" ? ["TAP-BM", 1, "Single-lever basin mixer"] : ["TAP-PT", 2, "Hot and cold pillar taps"],
      ["CON-FX30", 2, "Hot and cold supply to the tap"],
      ["DRN-BT", 1, "Bottle trap stops drain smells"],
      ["PVC-P2", pipes(v.metres, 6), "2\" waste pipe"],
      ["PVC-B2", 2, "Bends for the waste run"],
      ["ADH-TAN", 1, "Solvent cement for the PVC joints"],
      ["ADH-SIL", 1, "Seals the basin to the wall"],
    ],
  },
  {
    slug: "kitchen-sink", title: "Fit a kitchen sink", icon: "bi-cup-hot", photo: "img/stock/cat-drainage.webp",
    blurb: "Stainless sink, swivel mixer, braided hoses, trap and waste, with an optional instant hot-water tap.",
    time: "2–3 hours", level: "Fundi job",
    inputs: [
      { id: "metres", type: "range", label: "Waste pipe to the drain", unit: "m", min: 1, max: 12, value: 3 },
      { id: "hot", type: "toggle", label: "Instant hot-water tap", hint: "Hot water at the sink without a boiler", value: false },
    ],
    build: (v) => [
      ["DRN-SINK", 1, "Single-bowl stainless sink"],
      ["TAP-SM", 1, "Swivel-spout sink mixer"],
      ["CON-FX50", 2, "Longer hoses reach under the sink"],
      v.hot && ["WH-INL", 1, "Instant hot-water tap"],
      ["DRN-BT", 1, "Trap for the sink waste"],
      ["PVC-P2", pipes(v.metres, 6), "2\" waste pipe"],
      ["PVC-B2", 2, "Bends for the waste run"],
      ["ADH-TAN", 1, "Solvent cement"],
      ["ADH-SIL", 1, "Seals the sink edge"],
    ],
  },
  {
    slug: "tank", title: "Set up water storage", icon: "bi-water", photo: "img/stock/cat-tanks-pumps.webp",
    blurb: "Tell us your household and we'll size the tanks, then add the connectors, valves and pipe to the house.",
    time: "Half a day", level: "Fundi job",
    inputs: [
      { id: "people", type: "stepper", label: "People in the home", min: 1, max: 40, value: 5 },
      { id: "use", type: "choice", label: "Water use", value: "50", options: [["30", "Basic", "About 30 L a day each"], ["50", "Typical", "About 50 L a day each"], ["80", "Comfort", "About 80 L a day each"]] },
      { id: "days", type: "range", label: "Days of water to store", unit: "days", min: 1, max: 7, value: 2 },
      { id: "metres", type: "range", label: "Pipe from tank to house", unit: "m", min: 1, max: 40, value: 6 },
      { id: "pump", type: "toggle", label: "Pressure pump", hint: "Good pressure upstairs and in showers", value: false },
    ],
    summary: (v, cat) => {
      const litres = v.people * Number(v.use) * v.days;
      const mix = tankMix(litres, cat);
      const parts = [mix.n5 && `${mix.n5} × 5000 L`, mix.n1 && `${mix.n1} × 1000 L`].filter(Boolean).join(" + ");
      return html`<div class="plan-calc"><i class="bi bi-calculator"></i><div><strong>${litres.toLocaleString("en-KE")} litres</strong>
        for ${v.people} ${v.people === 1 ? "person" : "people"} over ${v.days} day${v.days === 1 ? "" : "s"}.
        Cheapest fit: <strong>${parts}</strong>.</div></div>`;
    },
    build: (v, cat) => {
      const mix = tankMix(v.people * Number(v.use) * v.days, cat);
      const tanks = mix.n5 + mix.n1;
      return [
        mix.n5 && ["TNK-5000", mix.n5, "5000 L storage"],
        mix.n1 && ["TNK-1000", mix.n1, "1000 L storage"],
        ["CON-TK1", tanks, "One outlet connector per tank"],
        ["VAL-FV12", tanks, "Float valve stops each tank overflowing"],
        ["VAL-GV1", 1, "Gate valve on the outlet"],
        ["PPR-P25", pipes(v.metres, 4), `25mm pipe for about ${v.metres}m`],
        v.pump && ["PMP-SF", 1, "0.5HP surface pump"],
        v.pump && ["PMP-PS", 1, "Switches the pump on when you open a tap"],
        ["ADH-PTFE", 2, "Thread tape"],
      ];
    },
  },
  {
    slug: "water-line", title: "Run a new water line", icon: "bi-bezier2", photo: "img/stock/cat-ppr.webp",
    blurb: "PPR pipe, sockets, elbows, tees and tap adaptors worked out from the length and layout of your run.",
    time: "Depends on length", level: "Fundi job",
    inputs: [
      { id: "metres", type: "range", label: "Total pipe length", unit: "m", min: 2, max: 100, value: 12 },
      { id: "bends", type: "stepper", label: "Corners (90° bends)", min: 0, max: 40, value: 4 },
      { id: "tees", type: "stepper", label: "Branches (tees)", min: 0, max: 20, value: 1 },
      { id: "outlets", type: "stepper", label: "Tap or appliance points", min: 1, max: 20, value: 2 },
      { id: "valve", type: "toggle", label: "Stop valve at the start", hint: "Recommended", value: true },
      { id: "welder", type: "toggle", label: "PPR welding machine", hint: "Only if you don't have one", value: false },
    ],
    build: (v) => {
      const n = pipes(v.metres, 4);
      return [
        ["PPR-P20", n, `${n} × 4m lengths (10% extra for offcuts)`],
        n > 1 && ["PPR-S20", n - 1, "Sockets to join the lengths"],
        v.bends && ["PPR-E20", v.bends, "One elbow per corner"],
        v.tees && ["PPR-T20", v.tees, "One tee per branch"],
        ["PPR-FA20", v.outlets, "Threaded adaptor at each tap point"],
        v.valve && ["PPR-V20", 1, "Shuts the whole line off"],
        v.welder && ["TL-PPRW", 1, "Welds PPR joints 20–63mm"],
        ["ADH-PTFE", ceil(v.outlets / 4), "Thread tape for the adaptors"],
      ];
    },
  },
  {
    slug: "drain", title: "Lay a drain line", icon: "bi-funnel", photo: "img/stock/cat-pvc.webp",
    blurb: "4-inch PVC pipe, bends, branches and floor gullies for a bathroom, yard or outside drain.",
    time: "Half a day", level: "Fundi job",
    inputs: [
      { id: "metres", type: "range", label: "Drain length", unit: "m", min: 1, max: 60, value: 9 },
      { id: "bends", type: "stepper", label: "Bends", min: 0, max: 20, value: 2 },
      { id: "tees", type: "stepper", label: "Branches joining in", min: 0, max: 10, value: 1 },
      { id: "gullies", type: "stepper", label: "Floor gullies", min: 0, max: 10, value: 1 },
    ],
    build: (v) => {
      const n = pipes(v.metres, 6);
      return [
        ["PVC-P4", n, `${n} × 6m lengths of 4" pipe`],
        v.bends && ["PVC-B4", v.bends, "4\" bends"],
        v.tees && ["PVC-T4", v.tees, "4\" tees for branches"],
        v.gullies && ["DRN-FG", v.gullies, "Floor gully traps"],
        ["ADH-TAN", Math.max(1, ceil((n + v.bends + v.tees) / 8)), "Solvent cement (one tin per ~8 joints)"],
      ];
    },
  },
  {
    slug: "leaky-tap", title: "Fix a leaking tap", icon: "bi-droplet", photo: "img/stock/cat-connectors.webp",
    blurb: "Washers and tape for a quick repair, or new pillar taps if the old ones are past saving.",
    time: "30 minutes", level: "DIY friendly",
    inputs: [
      { id: "count", type: "stepper", label: "Taps to fix", min: 1, max: 10, value: 1 },
      { id: "replace", type: "toggle", label: "Replace the taps instead", hint: "When the body is cracked or worn", value: false },
      { id: "wrench", type: "toggle", label: "Pipe wrench", hint: "Only if you don't have one", value: false },
    ],
    build: (v) => [
      v.replace ? ["TAP-PT", v.count, "New chrome pillar tap"] : ["CON-WK", 1, "Assorted washers fit most taps"],
      ["ADH-PTFE", 1, "Thread tape stops thread leaks"],
      v.replace && ["CON-FX30", v.count, "Fresh supply hose for each tap"],
      v.wrench && ["TL-PW", 1, "14\" pipe wrench"],
    ],
  },
];

const jobBySlug = (slug) => JOBS.find((j) => j.slug === slug);
const defaults = (job) => Object.fromEntries(job.inputs.map((i) => [i.id, i.value]));

/** [[sku, qty, why], ...] -> lines with the live card; unknown SKUs and zero quantities are dropped. */
function resolve(job, values, cat) {
  return job.build(values, cat).filter(Boolean).filter(([, qty]) => qty > 0)
    .map(([sku, qty, why]) => ({ sku, qty, why, p: cat.get(sku) })).filter((l) => l.p);
}

// ------------------------------------------------------------------- index
async function renderIndex(page) {
  mount(page, html`<div class="container-xl">
    <section class="plan-hero reveal">
      <div><span class="eyebrow">Only at Marion</span><h1>Plan a job</h1>
        <p>Tell us what you're fixing or building. We'll list every part you need, with today's prices and stock
          at <strong>${state.branch?.name.split(" - ")[0] || "your branch"}</strong>, ready to add to your cart in one tap.</p>
        <ul class="plan-steps"><li><b>1</b> Pick a job</li><li><b>2</b> Answer a few questions</li><li><b>3</b> Add the full list</li></ul></div>
      <div class="plan-hero-art" aria-hidden="true"><i class="bi bi-tools"></i><i class="bi bi-rulers"></i><i class="bi bi-cart-check"></i></div>
    </section>
    <div class="job-grid" id="jobGrid">${JOBS.map((j) => jobCard(j))}</div>
  </div>`);
  reveal(page);
  try {
    const cat = await getCatalogue(state.branchId);
    JOBS.forEach((j) => {
      const lines = resolve(j, defaults(j), cat);
      const total = lines.reduce((s, l) => s + l.p.price_kes * l.qty, 0);
      mount(page.querySelector(`[data-job-meta="${j.slug}"]`),
        html`<span>${lines.length} parts</span><span>from <strong>${kes(total)}</strong></span>`);
    });
  } catch { /* the cards still work without the price preview */ }
}

export function jobCard(j, compact = false) {
  return html`<a class="job-card reveal ${compact ? "compact" : ""}" href="#/planner/${j.slug}">
    <span class="job-photo"><img src="${j.photo}" alt="" loading="lazy" width="900" height="675"><span class="job-ic"><i class="bi ${j.icon}"></i></span></span>
    <span class="job-body"><strong>${j.title}</strong>${compact ? "" : html`<small>${j.blurb}</small>`}
      <span class="job-meta" data-job-meta="${j.slug}"><span>${j.time}</span><span>${j.level}</span></span></span>
    <span class="job-go"><i class="bi bi-arrow-right"></i></span></a>`;
}
export const plannerJobs = JOBS;

// ------------------------------------------------------------------- one job
function inputHtml(i, v) {
  if (i.type === "stepper") {
    return html`<div class="plan-field"><label>${i.label}</label>
      <div class="qty" data-plan-step="${i.id}"><button type="button" data-d="-1" aria-label="Fewer"><i class="bi bi-dash"></i></button>
        <input type="number" inputmode="numeric" min="${i.min}" max="${i.max}" value="${v}" data-plan="${i.id}" aria-label="${i.label}">
        <button type="button" data-d="1" aria-label="More"><i class="bi bi-plus"></i></button></div></div>`;
  }
  if (i.type === "range") {
    return html`<div class="plan-field"><label for="pf-${i.id}">${i.label} <output data-out="${i.id}">${v} ${i.unit}</output></label>
      <input class="plan-range" type="range" id="pf-${i.id}" min="${i.min}" max="${i.max}" value="${v}" data-plan="${i.id}" data-unit="${i.unit}">
      <div class="plan-range-ends"><span>${i.min} ${i.unit}</span><span>${i.max} ${i.unit}</span></div></div>`;
  }
  if (i.type === "toggle") {
    return html`<label class="plan-toggle"><input type="checkbox" data-plan="${i.id}" ${v ? "checked" : ""}>
      <span class="sw" aria-hidden="true"></span><span><strong>${i.label}</strong>${i.hint ? html`<small>${i.hint}</small>` : ""}</span></label>`;
  }
  return html`<div class="plan-field"><label>${i.label}</label><div class="plan-choices" role="radiogroup" aria-label="${i.label}">
    ${i.options.map(([val, title, sub]) => html`<label class="plan-choice"><input type="radio" name="pf-${i.id}" value="${val}" data-plan="${i.id}" ${val === v ? "checked" : ""}>
      <span><strong>${title}</strong><small>${sub}</small></span></label>`)}</div></div>`;
}

async function renderJob(page, slug) {
  const job = jobBySlug(slug);
  if (!job) { location.hash = "#/planner"; return; }
  document.title = `${job.title} · Plan a job · Marion Plumbing`;
  const values = defaults(job);
  const overrides = new Map();     // sku -> qty typed by the shopper
  const skipped = new Set();       // skus the shopper already has

  mount(page, html`<div class="container-xl planner">
    <nav class="crumbs" aria-label="Breadcrumb"><a href="#/">Home</a><i class="bi bi-chevron-right"></i>
      <a href="#/planner">Plan a job</a><i class="bi bi-chevron-right"></i><span>${job.title}</span></nav>
    <div class="plan-layout">
      <section class="plan-form">
        <div class="plan-title"><span class="job-ic lg"><i class="bi ${job.icon}"></i></span>
          <div><h1>${job.title}</h1><p>${job.blurb}</p>
            <div class="plan-chips"><span><i class="bi bi-clock"></i> ${job.time}</span><span><i class="bi bi-person-gear"></i> ${job.level}</span></div></div></div>
        <div class="plan-inputs">${job.inputs.map((i) => inputHtml(i, values[i.id]))}</div>
        <div id="planSummary"></div>
        ${job.note ? html`<div class="plan-note"><i class="bi bi-exclamation-triangle"></i> ${job.note}</div>` : ""}
        <a class="plan-fitter" href="#/service"><i class="bi bi-person-check"></i><span><strong>Rather not do it yourself?</strong>
          <small>Book a vetted Marion fundi to fit it.</small></span><i class="bi bi-arrow-right"></i></a>
      </section>
      <aside class="plan-list" aria-labelledby="planListTitle">
        <div class="plan-list-head"><h2 id="planListTitle">Your parts list</h2><button class="btn-link-x" id="planReset" hidden>Reset changes</button></div>
        <div id="planLines"><div class="plan-loading"><span class="spinner-border spinner-border-sm"></span> Pricing at your branch…</div></div>
        <div class="plan-total"><div><small id="planCount">&nbsp;</small><strong class="kes" id="planTotal">KES 0</strong></div>
          <button class="btn-pill lg" id="planAdd" disabled><i class="bi bi-cart-plus"></i> <span>Add all to cart</span></button></div>
        <a class="plan-wa" id="planWa" target="_blank" rel="noopener" hidden><i class="bi bi-whatsapp"></i> Send this list to the branch</a>
      </aside>
    </div></div>`);

  let cat;
  try {
    cat = await getCatalogue(state.branchId);
  } catch (err) {
    mount("#planLines", html`<div class="empty small"><i class="bi bi-wifi-off"></i><p class="mt-2">${errorMessage(err)}</p></div>`);
    return;
  }
  remember([...cat.values()]);

  let lines = [];
  const draw = () => {
    lines = resolve(job, values, cat).map((l) => ({ ...l, qty: overrides.get(l.sku) ?? l.qty }));
    const summary = job.summary?.(values, cat);
    mount("#planSummary", summary || "");
    page.querySelector("#planReset").hidden = !overrides.size && !skipped.size;
    mount("#planLines", lines.map((l) => {
      const out = l.p.stock && l.p.stock.available <= 0;
      const on = !skipped.has(l.sku) && !out;
      return html`<div class="plan-line ${on ? "" : "off"}" data-product="${l.p.id}">
        <label class="plan-check" title="${out ? "Out of stock at this branch" : "Untick if you already have it"}">
          <input type="checkbox" data-skip="${l.sku}" ${on ? "checked" : ""} ${out ? "disabled" : ""} aria-label="Include ${l.p.name}"></label>
        <a href="#/product/${l.p.slug}" class="plan-thumb">${productArt(l.p)}</a>
        <div class="plan-line-info"><a href="#/product/${l.p.slug}" class="name">${l.p.name}</a><small>${l.why}</small>
          ${l.p.stock ? stockPill(l.p.id, l.p.stock.branch_id, l.p.stock.available, l.p.stock.message, true) : ""}</div>
        <div class="plan-line-qty"><div class="qty sm" data-line-qty="${l.sku}">
          <button type="button" data-d="-1" aria-label="Fewer"><i class="bi bi-dash"></i></button>
          <input type="number" inputmode="numeric" min="1" max="10000" value="${l.qty}" aria-label="Quantity of ${l.p.name}">
          <button type="button" data-d="1" aria-label="More"><i class="bi bi-plus"></i></button></div>
          <strong class="kes">${kes(l.p.price_kes * l.qty)}</strong></div></div>`;
    }));
    const picked = lines.filter((l) => !skipped.has(l.sku) && !(l.p.stock && l.p.stock.available <= 0));
    const total = picked.reduce((s, l) => s + l.p.price_kes * l.qty, 0);
    countUp(page.querySelector("#planTotal"), total, kes);
    mount("#planCount", `${picked.length} of ${lines.length} parts · ${picked.reduce((n, l) => n + l.qty, 0)} items`);
    const add = page.querySelector("#planAdd");
    add.disabled = !picked.length;
    const b = state.branch;
    const wa = page.querySelector("#planWa");
    if (b?.whatsapp_e164 && picked.length) {
      const text = [`Hello Marion ${b.name.split(" - ")[0]}, please price this list for "${job.title}":`,
        ...picked.map((l) => `• ${l.qty} × ${l.p.name} (${l.p.sku})`), `Website total: ${kes(total)}`].join("\n");
      wa.href = `https://wa.me/${b.whatsapp_e164.replace(/\D/g, "")}?text=${encodeURIComponent(text)}`;
      wa.hidden = false;
    } else wa.hidden = true;
    return picked;
  };

  const setValue = (id, raw) => {
    const def = job.inputs.find((i) => i.id === id);
    if (def.type === "toggle") values[id] = !!raw;
    else if (def.type === "choice") values[id] = raw;
    else values[id] = Math.max(def.min, Math.min(def.max, Math.round(Number(raw) || def.min)));
    if (def.type === "range") mount(page.querySelector(`[data-out="${id}"]`), `${values[id]} ${def.unit}`);
    draw();
  };
  const form = page.querySelector(".plan-form");
  form.addEventListener("input", (e) => {
    const el = e.target.closest("[data-plan]");
    if (el) setValue(el.dataset.plan, el.type === "checkbox" ? el.checked : el.value);
  });
  form.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-plan-step] [data-d]");
    if (!btn) return;
    const box = btn.closest("[data-plan-step]");
    const input = box.querySelector("input");
    setValue(box.dataset.planStep, Number(input.value) + Number(btn.dataset.d));
    input.value = values[box.dataset.planStep];
  });

  const list = page.querySelector(".plan-list");
  const setLineQty = (sku, qty) => {
    const base = resolve(job, values, cat).find((l) => l.sku === sku)?.qty;
    const q = Math.max(1, Math.min(10000, Math.round(Number(qty) || 1)));
    if (q === base) overrides.delete(sku); else overrides.set(sku, q);
    draw();
  };
  list.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-line-qty] [data-d]");
    if (btn) {
      const box = btn.closest("[data-line-qty]");
      setLineQty(box.dataset.lineQty, Number(box.querySelector("input").value) + Number(btn.dataset.d));
    }
  });
  list.addEventListener("change", (e) => {
    const skip = e.target.closest("[data-skip]");
    if (skip) { if (skip.checked) skipped.delete(skip.dataset.skip); else skipped.add(skip.dataset.skip); draw(); return; }
    const box = e.target.closest("[data-line-qty]");
    if (box) setLineQty(box.dataset.lineQty, e.target.value);
  });
  page.querySelector("#planReset").addEventListener("click", () => { overrides.clear(); skipped.clear(); draw(); });
  page.querySelector("#planAdd").addEventListener("click", (e) => {
    const picked = draw();
    if (!picked.length) return;
    picked.slice(1).forEach((l) => {
      cart.add(l.p, l.qty);
      track("add_to_cart", { productId: l.p.id, qty: l.qty, source: "planner", job: job.slug });
    });
    addToCart(picked[0].p, picked[0].qty, e.currentTarget);      // first line animates + toasts (and tracks)
    bumpCartBadge();
    toast(html`Added the <strong>${job.title.toLowerCase()}</strong> list: ${picked.length} parts.`, {
      type: "ok", action: { label: "Go to cart", onClick: () => { location.hash = "#/cart"; } } });
  });
  draw();
}

export function render(page, params) {
  return params.job ? renderJob(page, params.job) : renderIndex(page);
}
