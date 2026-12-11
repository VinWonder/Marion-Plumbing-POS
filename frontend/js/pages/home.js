// Home: rounded hero carousel, trust strip, shop by category (photo cards), shop by brand (live counts),
// live deals, recently viewed, ML shelves from the K-Means segmentation (/api/storefront) split by a
// bulk-pricing promo, "explore more" feature cards and the branch strip.
import { api } from "../api.js";
import { getBrands, getCatalogue, getCategories, topCategories } from "../data.js";
import { autoRails, reveal, splitCountdown, startCountdowns } from "../fx.js";
import { state } from "../state.js";
import { CAT_ICONS, categoryArt, errorMessage, html, mount, plural, productCard, productPhotos, remember, skeletons } from "../ui.js";
import { jobCard, plannerJobs } from "./planner.js";

// Jobs worth suggesting from each category's flyout (the planner turns them into full parts lists).
const CAT_JOBS = {
  "pipes-fittings": ["water-line", "drain"], valves: ["water-line", "tank"], "water-heating": ["shower"],
  sanitaryware: ["toilet", "basin"], "taps-mixers": ["basin", "leaky-tap"], "adhesives-sealants": ["leaky-tap", "drain"],
  connectors: ["leaky-tap", "kitchen-sink"], "tanks-pumps": ["tank"], drainage: ["drain", "kitchen-sink"], tools: ["water-line"],
};

const SHELF_COPY = {
  "Top Trending": "What fundis are buying right now.",
  "Bulk Contractor Deals": "Priced for site quantities: the more you buy, the less you pay.",
  "Essential Repair Items": "The small parts every job needs.",
  "Big-Ticket Upgrades": "Showers, sanitaryware, tanks and pumps.",
  "Seasonal Picks": "In demand this time of year.",
  "Steady Sellers": "Reliable favourites.",
};

const SLIDES = [
  { img: "img/stock/hero.webp", tone: "mint", eyebrow: "Marion Plumbing Services", title: "Every fitting for the job.",
    text: "Live stock at every branch. Pay with one M-Pesa prompt, or send the whole cart on WhatsApp.",
    cta: ["Shop all products", "#/products"], alt: ["Book a plumber", "#/service"] },
  { img: "img/stock/cat-water-heating.webp", tone: "warm", eyebrow: "Water heating", title: "Hot water in seconds.",
    text: "Instant showers and kitchen heaters from Lorenzetti and Marion Pro, with the fittings to install them.",
    cta: ["Shop water heating", "#/category/water-heating"] },
  { img: "img/stock/cat-pvc.webp", tone: "slate", eyebrow: "Contractors & fundis", title: "Bulk prices that drop as you buy.",
    text: "Price breaks at 10 and 25 units, applied automatically in your cart. No codes, no haggling.",
    cta: ["See bulk deals", "#/shelf/Bulk%20Contractor%20Deals"], alt: ["Pipes & fittings", "#/category/pipes-fittings"] },
  { img: "img/stock/cat-taps-mixers.webp", tone: "sand", eyebrow: "Kitchen & bathroom", title: "Taps and mixers for every sink.",
    text: "Pillar taps, basin mixers and swivel sink mixers from brands plumbers trust.",
    cta: ["Shop taps & mixers", "#/category/taps-mixers"] },
];

const TRUST = [
  ["bi-truck", "Delivery priced upfront", "See the fee for your area before you pay"],
  ["bi-phone", "Pay by M-Pesa", "One prompt to your phone, or order on WhatsApp"],
  ["bi-broadcast", "Live stock", "Real counts at every branch, updated live"],
  ["bi-boxes", "Fundi bundles", "Fittings plumbers usually buy together"],
];

function sectionHead(title, sub, link, id) {
  return html`<div class="sec-head"><div><h2 ${id ? html`id="${id}"` : ""}>${title}</h2>${sub ? html`<p>${sub}</p>` : ""}</div>
    ${link ? html`<a class="view-all" href="${link}">View all <i class="bi bi-arrow-right"></i></a>` : ""}</div>`;
}

function rail(title, products, { skeleton = false, sub, link = true, extra = "", tone = "" } = {}) {
  const href = link === true ? `#/shelf/${encodeURIComponent(title)}` : link;
  return html`<section class="home-sec shelf reveal ${tone}" aria-label="${title}">
    <div class="sec-head"><div><h2>${title}</h2><p>${sub ?? SHELF_COPY[title] ?? ""}</p></div>
      <div class="d-flex align-items-center gap-3">${extra}${!skeleton && link ? html`<a class="view-all" href="${href}">View all <i class="bi bi-arrow-right"></i></a>` : ""}</div></div>
    <div class="rail-wrap">
      <button class="rail-nav prev" aria-label="Scroll left" data-rail="-1"><i class="bi bi-chevron-left"></i></button>
      <div class="rail">${skeleton ? skeletons(5) : products.map(productCard)}</div>
      <button class="rail-nav next" aria-label="Scroll right" data-rail="1"><i class="bi bi-chevron-right"></i></button>
    </div></section>`;
}

const branchShort = (b) => b.name.split(" - ")[0].replace(" Branch", "");
const waLink = (b) => `https://wa.me/${b.whatsapp_e164.replace(/\D/g, "")}`;

function branchStrip() {
  if (!state.branches.length) return "";
  return html`<section class="home-sec" aria-labelledby="branchesTitle">
    ${sectionHead("Visit or call a branch", "Prices and stock on this site follow the branch you choose.", "#/branches", "branchesTitle")}
    <div class="branch-cards">${state.branches.map((b) => html`<article class="branch-card ${b.id === state.branchId ? "current" : ""}">
      <div class="d-flex justify-content-between align-items-start gap-2"><h3>${branchShort(b)}</h3>
        ${b.id === state.branchId ? html`<span class="badge-pill trend"><i class="bi bi-check2"></i> Your branch</span>` : ""}</div>
      <p class="muted small mb-3"><i class="bi bi-geo-alt"></i> ${b.street_address}</p>
      <div class="d-flex gap-2 flex-wrap">
        ${b.id === state.branchId ? "" : html`<button class="btn-pill-outline sm" data-pick-branch="${b.id}">Shop this branch</button>`}
        <a class="btn-pill-wa sm" target="_blank" rel="noopener" href="${waLink(b)}"><i class="bi bi-whatsapp"></i> WhatsApp</a>
      </div></article>`)}</div></section>`;
}

function carousel() {
  return html`<section class="hero-carousel" aria-roledescription="carousel" aria-label="Featured">
    <div class="hero-track">${SLIDES.map((s, i) => html`<article class="hero-slide tone-${s.tone} ${i === 0 ? "on" : ""}"
        aria-roledescription="slide" aria-label="${i + 1} of ${SLIDES.length}" ${i === 0 ? "" : html`aria-hidden="true"`}>
      <div class="hero-copy">
        <span class="eyebrow">${s.eyebrow}</span>
        ${i === 0 ? html`<h1>${s.title}</h1>` : html`<h2 class="h1-like">${s.title}</h2>`}
        <p>${s.text}</p>
        <div class="hero-ctas">
          <a class="btn-pill-dark" href="${s.cta[1]}" tabindex="${i === 0 ? 0 : -1}">${s.cta[0]} <i class="bi bi-arrow-right"></i></a>
          ${s.alt ? html`<a class="btn-pill-outline" href="${s.alt[1]}" tabindex="${i === 0 ? 0 : -1}">${s.alt[0]}</a>` : ""}
        </div>
      </div>
      <div class="hero-media"><img src="${s.img}" alt="" ${i === 0 ? html`fetchpriority="high"` : html`loading="lazy"`} width="1400" height="1050"></div>
    </article>`)}</div>
    <button class="hero-arrow prev" data-slide="-1" aria-label="Previous slide"><i class="bi bi-chevron-left"></i></button>
    <button class="hero-arrow next" data-slide="1" aria-label="Next slide"><i class="bi bi-chevron-right"></i></button>
    <div class="hero-dots" role="tablist" aria-label="Choose slide">${SLIDES.map((_, i) => html`
      <button role="tab" aria-selected="${i === 0}" aria-label="Slide ${i + 1}" data-goto="${i}" class="${i === 0 ? "on" : ""}"></button>`)}</div>
  </section>`;
}

function heroSide() {
  const b = state.branch;
  return html`<div class="hero-side">
    <a class="side-tile plan" href="#/planner"><span class="side-ic"><i class="bi bi-clipboard2-check"></i></span>
      <span><strong>Plan a job</strong><small>Get the full parts list for a toilet, shower, tank and more</small></span></a>
    <a class="side-tile flash" href="#/flash" id="sideFlash"><span class="side-ic"><i class="bi bi-lightning-charge-fill"></i></span>
      <span><strong>Flash sales</strong><small id="sideFlashTxt">Limited units at big savings</small></span></a>
    ${b?.whatsapp_e164 ? html`<a class="side-tile wa" target="_blank" rel="noopener" href="${waLink(b)}?text=${encodeURIComponent(`Hello Marion ${branchShort(b)}, I'd like to order:`)}">
      <span class="side-ic"><i class="bi bi-whatsapp"></i></span><span><strong>Order on WhatsApp</strong><small>Send a list, the branch prices it</small></span></a>`
      : html`<a class="side-tile" href="#/service"><span class="side-ic"><i class="bi bi-person-gear"></i></span><span><strong>Book a plumber</strong><small>Vetted fundis near you</small></span></a>`}
  </div>`;
}

function quickLinks() {
  const links = [["#/flash", "bi-lightning-charge-fill", "Flash sales", "flash"], ["#/planner", "bi-clipboard2-check", "Plan a job", "plan"],
    ["#/shelf/Bulk%20Contractor%20Deals", "bi-tags", "Bulk deals", ""], ["#/service", "bi-person-gear", "Book a plumber", ""],
    ["#/branches", "bi-geo-alt", "Branches", ""], ["#/saved", "bi-heart", "Saved", ""]];
  return html`<nav class="quick-links" aria-label="Shortcuts">${links.map(([href, icon, label, tone]) => html`
    <a href="${href}" class="${tone}"><span><i class="bi ${icon}"></i></span>${label}</a>`)}</nav>`;
}

async function fillHeroCats(root) {
  const [tops, all] = await Promise.all([topCategories(), getCategories()]);
  const jobs = new Map(plannerJobs.map((j) => [j.slug, j]));
  mount(root.querySelector("#heroCats"), html`<ul>${tops.map((c) => {
    const subs = all.filter((x) => x.parent_slug === c.slug);
    const related = (CAT_JOBS[c.slug] || []).map((s) => jobs.get(s)).filter(Boolean);
    return html`<li><a href="#/category/${c.slug}" class="hc-link"><i class="bi ${CAT_ICONS[c.slug] || "bi-grid"}"></i>
        <span>${c.name}</span><i class="bi bi-chevron-right hc-more"></i></a>
      <div class="hc-fly" role="group" aria-label="${c.name}">
        <div class="hc-fly-col"><h3>${c.name}</h3><a href="#/category/${c.slug}" class="hc-all">Shop all ${plural(c.total, "product")} <i class="bi bi-arrow-right"></i></a>
          ${subs.length ? html`<ul>${subs.map((x) => html`<li><a href="#/category/${x.slug}">${x.name} <small>${x.product_count}</small></a></li>`)}</ul>` : ""}
          ${related.length ? html`<h4>Plan a job</h4><ul>${related.map((j) => html`<li><a href="#/planner/${j.slug}"><i class="bi ${j.icon}"></i> ${j.title}</a></li>`)}</ul>` : ""}</div>
        <a class="hc-fly-photo" href="#/category/${c.slug}" tabindex="-1">${categoryArt(c.slug)}</a></div></li>`;
  })}<li><a href="#/products" class="hc-link all"><i class="bi bi-grid"></i><span>All products</span></a></li></ul>`);
}

function flashBand(res) {
  if (res.items.length) {
    return html`<section class="flash-band reveal" aria-labelledby="flashTitle">
      <header class="flash-head"><h2 id="flashTitle"><i class="bi bi-lightning-charge-fill"></i> Flash sales</h2>
        ${splitCountdown(res.ends_at, "Ends in")}<a href="#/flash" class="flash-all">See all <i class="bi bi-arrow-right"></i></a></header>
      <div class="rail-wrap"><button class="rail-nav prev" aria-label="Scroll left" data-rail="-1"><i class="bi bi-chevron-left"></i></button>
        <div class="rail">${res.items.map(productCard)}</div>
        <button class="rail-nav next" aria-label="Scroll right" data-rail="1"><i class="bi bi-chevron-right"></i></button></div></section>`;
  }
  if (res.next_starts_at) {
    return html`<a class="flash-soon reveal" href="#/flash"><i class="bi bi-lightning-charge-fill"></i>
      <strong>Next flash sale</strong> ${splitCountdown(res.next_starts_at, "starts in")}<i class="bi bi-arrow-right"></i></a>`;
  }
  return "";
}

function startCarousel(root) {
  const el = root.querySelector(".hero-carousel");
  const slides = [...el.querySelectorAll(".hero-slide")];
  const dots = [...el.querySelectorAll(".hero-dots button")];
  let i = 0;
  const show = (n) => {
    i = (n + slides.length) % slides.length;
    slides.forEach((s, k) => {
      s.classList.toggle("on", k === i);
      s.toggleAttribute("aria-hidden", k !== i);
      s.querySelectorAll("a").forEach((a) => { a.tabIndex = k === i ? 0 : -1; });
    });
    dots.forEach((d, k) => { d.classList.toggle("on", k === i); d.setAttribute("aria-selected", String(k === i)); });
  };
  el.addEventListener("click", (e) => {
    const step = e.target.closest("[data-slide]");
    const go = e.target.closest("[data-goto]");
    if (step) show(i + Number(step.dataset.slide));
    if (go) show(Number(go.dataset.goto));
  });
  // Swipe on touch screens.
  let x0 = null;
  el.addEventListener("pointerdown", (e) => { if (e.pointerType !== "mouse") x0 = e.clientX; });
  el.addEventListener("pointerup", (e) => {
    if (x0 !== null && Math.abs(e.clientX - x0) > 50) { show(i + (e.clientX < x0 ? 1 : -1)); el.dispatchEvent(new Event("click")); }
    x0 = null;
  });
  // Auto-advance every 7 s; paused on hover/focus, never when the shopper prefers reduced motion.
  // Elapsed time is counted only while playing, so the dot's progress bar (CSS) and the slide change agree.
  if (matchMedia("(prefers-reduced-motion: reduce)").matches) return () => {};
  let paused = false;
  let elapsed = 0;
  const SLIDE_MS = 7000;
  el.style.setProperty("--slide-ms", `${SLIDE_MS}ms`);
  el.addEventListener("pointerenter", (e) => { if (e.pointerType === "mouse") { paused = true; el.classList.add("paused"); } });
  el.addEventListener("pointerleave", () => { paused = false; el.classList.remove("paused"); });
  el.addEventListener("focusin", () => { paused = true; el.classList.add("paused"); });
  el.addEventListener("focusout", () => { paused = false; el.classList.remove("paused"); });
  el.addEventListener("click", () => { elapsed = 0; });
  const timer = setInterval(() => {
    if (!el.isConnected) { clearInterval(timer); return; }    // page changed before cleanup was registered
    if (paused || document.hidden) return;
    elapsed += 250;
    if (elapsed >= SLIDE_MS) { elapsed = 0; show(i + 1); }
  }, 250);
  return () => clearInterval(timer);
}

export async function render(main) {
  const branch = state.branch;
  mount(main, html`
    <div class="container-xl">
      <div class="hero-grid">
        <nav class="hero-cats" id="heroCats" aria-label="Shop by category">${Array.from({ length: 9 }, () => html`<span class="sk sk-line"></span>`)}</nav>
        ${carousel()}
        ${heroSide()}
      </div>
      ${quickLinks()}

      <ul class="trust-strip" aria-label="Why shop with Marion">${TRUST.map(([icon, t, s]) => html`
        <li><span class="trust-ic"><i class="bi ${icon}"></i></span><div><strong>${t}</strong><span>${s}</span></div></li>`)}</ul>

      <div id="flash"></div>

      <section class="home-sec reveal" aria-labelledby="catTitle">
        ${sectionHead("Shop by category", "Everything from a 20mm elbow to a borehole pump.", "#/products", "catTitle")}
        <div class="cat-cards" id="homeCats">${Array.from({ length: 10 }, () => html`<div class="cat-card"><span class="cat-card-img sk"></span>
          <span class="cat-card-body"><span class="sk sk-line w-60"></span></span></div>`)}</div>
      </section>

      <section class="plan-band reveal" aria-labelledby="planTitle">
        <div class="plan-band-copy"><span class="eyebrow">Only at Marion</span>
          <h2 id="planTitle">Know the job, not the parts? Plan it.</h2>
          <p>Pick a job, answer two or three questions, and get every part you need at today's prices. Add the whole list in one tap.</p>
          <a class="btn-pill-light" href="#/planner">See all ${plannerJobs.length} jobs <i class="bi bi-arrow-right"></i></a></div>
        <div class="plan-band-jobs">${plannerJobs.slice(0, 4).map((j) => jobCard(j, true))}</div>
      </section>

      <div id="deals"></div>
      <div id="recent"></div>

      <section class="home-sec reveal" aria-labelledby="brandTitle">
        ${sectionHead("Shop by brand", "Genuine stock from the makers fundis ask for by name.", "#/products", "brandTitle")}
        <div class="brand-cards" id="homeBrands">${Array.from({ length: 5 }, () => html`<div class="brand-card"><span class="sk sk-line w-60"></span></div>`)}</div>
      </section>

      <div id="shelvesA">${["Top Trending", "Bulk Contractor Deals"].map((t) => rail(t, [], { skeleton: true }))}</div>

      <section class="promo-band reveal" aria-labelledby="promoTitle">
        <div>
          <span class="eyebrow">For contractors &amp; fundis</span>
          <h2 id="promoTitle">Buy for the whole site. Pay less per piece.</h2>
          <p>Bulk prices kick in at 10 and 25 units on pipes and fittings, worked out live in your cart.
            Prefer to talk? Send your list on WhatsApp and the branch prices it for you.</p>
        </div>
        <div class="promo-ctas">
          <a class="btn-pill-dark" href="#/shelf/Bulk%20Contractor%20Deals">Shop bulk deals <i class="bi bi-arrow-right"></i></a>
          ${branch?.whatsapp_e164 ? html`<a class="btn-pill-wa" target="_blank" rel="noopener" href="${waLink(branch)}"><i class="bi bi-whatsapp"></i> Send a list</a>` : ""}
        </div>
      </section>

      <div id="shelvesB"></div>

      <section class="home-sec reveal" aria-labelledby="exploreTitle">
        ${sectionHead("Explore more", "Hot water, and a plumber to fit it.", null, "exploreTitle")}
        <div class="feature-cards">
          <a class="feature-card" href="#/category/water-heating">
            <img src="img/stock/cat-water-heating.webp" alt="" loading="lazy" width="1400" height="1050">
            <div><span class="eyebrow">Water heating</span><h3>Instant showers &amp; heaters</h3>
              <span class="btn-pill-light">Shop water heating <i class="bi bi-arrow-right"></i></span></div></a>
          <a class="feature-card" href="#/service">
            <img src="img/stock/service.webp" alt="" loading="lazy" width="1400" height="1050">
            <div><span class="eyebrow">Marion Fundi Network</span><h3>Need it installed? Book a plumber.</h3>
              <p>Burst pipes and no-water emergencies go to the front of the queue.</p>
              <span class="btn-pill">Book a plumber <i class="bi bi-arrow-right"></i></span></div></a>
        </div>
      </section>

      <div id="branchStrip">${branchStrip()}</div>
    </div>`);

  const stopCarousel = startCarousel(main);
  reveal(main);
  fillHeroCats(main).catch(() => mount("#heroCats", ""));

  const loadFlash = () => api.flashSales(state.branchId, 12).then((res) => {
    remember(res.items);
    mount("#flash", flashBand(res));
    autoRails(main, 3200);
    const txt = main.querySelector("#sideFlashTxt");
    if (txt && res.items.length) mount(txt, html`${plural(res.items.length, "deal")} · ends in <span data-countdown="${res.ends_at}">--:--:--</span>`);
    else if (txt && res.next_starts_at) mount(txt, html`Next sale in <span data-countdown="${res.next_starts_at}">--:--:--</span>`);
    reveal(main);
    startCountdowns();
  }).catch(() => {});
  loadFlash();
  main.addEventListener("countdown:end", () => setTimeout(loadFlash, 1500));

  main.addEventListener("click", (e) => {
    const nav = e.target.closest("[data-rail]");
    if (nav) {
      const track = nav.parentElement.querySelector(".rail");
      track.scrollBy({ left: Number(nav.dataset.rail) * track.clientWidth * 0.9, behavior: "smooth" });
      return;
    }
    const pick = e.target.closest("[data-pick-branch]");
    if (pick) {   // the header's branch menu re-renders the page and announces the change
      document.querySelector(`#branchMenu [data-branch="${pick.dataset.pickBranch}"]`)?.click();
      return;
    }
    if (e.target.closest("[data-forget-viewed]")) { state.forgetViewed(); mount("#recent", ""); }
  });

  topCategories().then((tops) => {
    mount("#homeCats", tops.map((c) => html`<a class="cat-card" href="#/category/${c.slug}">
      <span class="cat-card-img">${categoryArt(c.slug)}</span>
      <span class="cat-card-body"><span><strong>${c.name}</strong><small>${plural(c.total, "product")}</small></span>
        <i class="bi bi-arrow-right"></i></span></a>`));
  }).catch(() => mount("#homeCats", ""));

  Promise.all([getBrands(), getCatalogue(state.branchId).catch(() => new Map())]).then(([brands, catalogue]) => {
    // Each brand shows a photo of one of its own products (its own photo first, then an illustrative one);
    // brands without any photo fall back to their category's picture.
    const pictureFor = (b) => {
      const items = [...catalogue.values()].filter((p) => p.brand === b.name);
      const own = items.find((p) => productPhotos.get(p.sku) && !productPhotos.get(p.sku).illustrative);
      const any = own || items.find((p) => productPhotos.get(p.sku));
      return any ? html`<img src="${productPhotos.get(any.sku).src}" alt="" loading="lazy" decoding="async" width="420" height="240">`
        : categoryArt(b.top_category);
    };
    // Endless strip: the list is rendered twice and slid by half its width, so it loops without a jump.
    const chips = brands.map((b) => html`<a class="brand-chip" href="#/products?brand=${encodeURIComponent(b.name)}">
      <span class="brand-pic">${pictureFor(b)}</span>
      <span class="brand-body"><span class="wordmark">${b.name}</span><small>${plural(b.product_count, "product")}</small></span></a>`);
    const box = main.querySelector("#homeBrands");
    box.className = "brand-marquee";
    mount(box, html`<div class="marquee-track">${chips}<span class="marquee-copy" aria-hidden="true">${chips}</span></div>`);
    box.querySelectorAll(".marquee-copy a").forEach((a) => { a.tabIndex = -1; });
  }).catch(() => mount("#homeBrands", ""));

  const viewed = state.viewed.slice(0, 10);
  if (viewed.length >= 2) {
    api.productsByIds(viewed.map((v) => v.id), state.branchId).then((items) => {
      if (items.length < 2) return;
      remember(items);
      mount("#recent", rail("Recently viewed", items, { sub: "Pick up where you left off, with today's prices and stock.",
        link: false, extra: html`<button class="btn-link-x" data-forget-viewed>Clear</button>` }));
      reveal(main);
      autoRails(main);
    }).catch(() => {});
  }

  try {
    const data = await api.storefront(state.branchId, 10);
    data.shelves.forEach((s) => remember(s.products));
    // Deals = products the live pricing model currently prices below list, biggest saving first (no fake timers).
    const seen = new Set();
    const deals = data.shelves.flatMap((s) => s.products)
      .filter((p) => !seen.has(p.id) && seen.add(p.id) && !p.flash && p.price_kes < p.base_price_kes - 0.5
        && (!p.stock || p.stock.available > 0))
      .sort((a, b) => (a.price_kes / a.base_price_kes) - (b.price_kes / b.base_price_kes))
      .slice(0, 12);
    if (deals.length >= 3) {
      mount("#deals", rail("Today's best prices", deals, { tone: "deals", link: "#/products",
        sub: "Live prices below the usual list price at your branch." }));
    }
    const shelves = data.shelves.filter((s) => s.products.length);
    mount("#shelvesA", shelves.slice(0, 2).map((s) => rail(s.title, s.products)));
    mount("#shelvesB", shelves.slice(2).map((s) => rail(s.title, s.products)));
    reveal(main);
    autoRails(main);
  } catch (err) {
    mount("#shelvesA", html`<div class="empty"><i class="bi bi-wifi-off"></i><p class="mt-3">${errorMessage(err)}</p>
      <button class="btn-pill-outline" onclick="location.reload()">Retry</button></div>`);
  }
  return stopCarousel;
}
