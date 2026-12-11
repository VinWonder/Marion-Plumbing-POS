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
