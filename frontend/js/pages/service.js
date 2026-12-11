// Book a plumber: service request with ML priority scoring (/api/leads).
import { api } from "../api.js";
import { getLocations } from "../data.js";
import { state } from "../state.js";
import { errorMessage, html, mount } from "../ui.js";

const SERVICES = [
  ["emergency_leak", "Burst pipe / leak", "bi-droplet-half"], ["drainage_unblock", "Blocked drain", "bi-funnel"],
  ["bathroom_renovation", "Bathroom renovation", "bi-badge-wc"], ["new_installation", "New installation", "bi-building-add"],
  ["water_tank", "Water tank", "bi-water"], ["borehole_pump", "Borehole / pump", "bi-gear-wide-connected"],
  ["bulk_supply", "Bulk site supply", "bi-truck"], ["maintenance_contract", "Maintenance contract", "bi-calendar-check"],
];
const PHONE = /^(?:\+?254|0)?[17]\d{8}$/;

export async function render(page) {
  const saved = state.customer;
  const counties = await getLocations().catch(() => []);
  mount(page, html`<div class="container-xl">
    <div class="page-head"><div><h1>Book a plumber</h1><div class="sub">Tell us what's wrong — urgent jobs are routed to the nearest technician first.</div></div></div>
    <div class="row g-4">
      <div class="col-lg-7"><form class="panel p-4" id="leadForm" novalidate>
        <h2 class="h6 text-uppercase muted">What do you need?</h2>
        <div class="service-grid mb-4" role="radiogroup">${SERVICES.map(([v, l, i], n) => html`
          <input type="radio" name="service" id="sv${v}" value="${v}" ${n === 0 ? "checked" : ""}>
          <label for="sv${v}"><i class="bi ${i}"></i><strong>${l}</strong></label>`)}</div>
        <label class="form-label" for="desc">Describe the job</label>
        <textarea class="form-control" id="desc" rows="4" maxlength="2000" placeholder="e.g. Pipe burst under the kitchen sink, water is flooding the floor" required></textarea>
        <div class="d-flex justify-content-between"><div class="invalid-feedback" data-err="desc"></div><small class="muted" id="descCount">0/2000</small></div>
        <div class="row g-3 mt-1">
          <div class="col-md-6"><label class="form-label" for="lcounty">County</label>
            <select class="form-select" id="lcounty"><option value="">Select…</option>${counties.map((c) => html`<option value="${c.county_id}">${c.county}</option>`)}</select></div>
          <div class="col-md-6"><label class="form-label" for="larea">Area</label>
            <select class="form-select" id="larea"><option value="">Select…</option></select><div class="invalid-feedback" data-err="larea"></div></div>
          <div class="col-md-6"><label class="form-label" for="lname">Your name</label>
            <input class="form-control" id="lname" value="${saved.name}"><div class="invalid-feedback" data-err="lname"></div></div>
          <div class="col-md-6"><label class="form-label" for="lphone">Phone</label>
            <input class="form-control" id="lphone" inputmode="tel" value="${saved.phone}" placeholder="0712 345 678"><div class="invalid-feedback" data-err="lphone"></div></div>
          <div class="col-md-6"><label class="form-label" for="budget">Budget (KES, optional)</label>
            <input class="form-control" id="budget" type="number" min="0" step="500"></div>
          <div class="col-md-6"><label class="form-label" for="photos">Photos you can share on WhatsApp</label>
            <select class="form-select" id="photos"><option value="0">None</option><option value="1">1</option><option value="2">2</option><option value="3">3+</option></select></div>
        </div>
        <button class="btn-brand mt-4" id="leadBtn"><i class="bi bi-send"></i> Request a plumber</button>
      </form></div>
      <div class="col-lg-5"><div class="panel p-4" id="leadResult" style="min-height:320px">
        <h2 class="h5">How it works</h2>
        <ol class="mb-0 muted"><li class="mb-2">Describe the job — the more detail, the faster we can quote.</li>
          <li class="mb-2">Our dispatch model scores urgency so emergencies jump the queue.</li>
          <li>A Marion-vetted fundi calls you, with parts already priced from our shelves.</li></ol>
      </div></div>
    </div></div>`);

  const $ = (s) => page.querySelector(s);
  const setErr = (id, msg) => { const box = page.querySelector(`[data-err="${id}"]`); if (box) box.textContent = msg || ""; $(`#${id}`).classList.toggle("is-invalid", Boolean(msg)); };
  $("#desc").addEventListener("input", (e) => { $("#descCount").textContent = `${e.target.value.length}/2000`; });
  $("#lcounty").addEventListener("change", (e) => {
    const c = counties.find((x) => x.county_id === Number(e.target.value));
    mount($("#larea"), html`<option value="">Select…</option>${(c?.sub_counties || []).map((s) => html`<option value="${s.id}">${s.name}</option>`)}`);
  });

  $("#leadForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const phone = $("#lphone").value.replace(/[\s-]/g, "");
    let ok = true;
    const check = (id, cond, msg) => { setErr(id, cond ? "" : msg); ok = ok && cond; };
    check("desc", $("#desc").value.trim().length >= 5, "Please describe the job");
    check("larea", Boolean($("#larea").value), "Choose your area");
    check("lname", $("#lname").value.trim().length >= 2, "Enter your name");
    check("lphone", PHONE.test(phone), "Enter a valid phone number");
    if (!ok) return;
    const btn = $("#leadBtn");
    btn.disabled = true;
    try {
      const res = await api.lead({
        contact_name: $("#lname").value.trim(), contact_phone: phone, sub_county_id: Number($("#larea").value),
        service_type: page.querySelector("input[name=service]:checked").value, description: $("#desc").value.trim(),
        estimated_budget_kes: $("#budget").value ? Number($("#budget").value) : null,
        attachments_count: Number($("#photos").value), channel: "web" });
      state.customer = { ...state.customer, name: $("#lname").value.trim(), phone };
      const probs = res.priority_probabilities || {};
      mount("#leadResult", html`<div class="fade-in">
        <div class="d-flex align-items-center gap-2 mb-3"><i class="bi bi-check-circle-fill text-success fs-3"></i><h2 class="h5 mb-0">Request received</h2></div>
        ${res.predicted_priority ? html`<span class="priority ${res.predicted_priority}"><i class="bi bi-lightning-charge-fill"></i> ${res.predicted_priority} priority</span>` : ""}
        <p class="mt-3 fs-5 fw-semibold">${res.response_sla}</p>
        ${["high", "medium", "low"].filter((k) => k in probs).map((k) => html`<div class="d-flex align-items-center gap-2 small mb-1">
          <span style="width:60px" class="text-capitalize">${k}</span><div class="prob-bar flex-grow-1"><span style="width:${Math.round(probs[k] * 100)}%"></span></div>
          <span style="width:38px" class="text-end">${Math.round(probs[k] * 100)}%</span></div>`)}
        <p class="small muted mt-2">Reference ${res.lead_id.slice(0, 8).toUpperCase()}</p>
        <a class="btn-wa mt-2 d-inline-block" href="${res.whatsapp_url}" target="_blank" rel="noopener"><i class="bi bi-whatsapp"></i> Send photos on WhatsApp</a></div>`);
    } catch (err) {
      mount("#leadResult", html`<div class="alert-soft err">${errorMessage(err)}</div>`);
    } finally {
      btn.disabled = false;
    }
  });
}
