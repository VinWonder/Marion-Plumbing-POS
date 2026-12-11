// Minimal SVG chart kit for the operations dashboard.
// Mark specs: 2px lines, >=8px markers with a 2px surface ring, bars <=24px thick with 4px rounded data-ends
// (square at the baseline) and a 2px surface gap, solid hairline grid/axes, crosshair on line charts,
// per-mark tooltips with >=24px hit targets, keyboard focus mirrors hover. All text via textContent.

const NS = "http://www.w3.org/2000/svg";

export function svgEl(tag, attrs = {}, parent = null) {
  const n = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) if (v !== undefined && v !== null) n.setAttribute(k, v);
  if (parent) parent.appendChild(n);
  return n;
}

function el(tag, cls, text) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text !== undefined) n.textContent = text;
  return n;
}

// ------------------------------------------------------------------- formatting
const nf0 = new Intl.NumberFormat("en-KE", { maximumFractionDigits: 0 });
export function compact(v) {
  const a = Math.abs(v);
  if (a >= 1e6) return `${(v / 1e6).toFixed(a >= 1e7 ? 0 : 1).replace(/\.0$/, "")}M`;
  if (a >= 1e4) return `${(v / 1e3).toFixed(a >= 1e5 ? 0 : 1).replace(/\.0$/, "")}K`;
  return nf0.format(v);
}
export const full = (v) => nf0.format(Math.round(v));
export const kesCompact = (v) => `KES ${compact(v)}`;
export const kesFull = (v) => `KES ${full(v)}`;
export const pct = (v, d = 0) => (v === null || v === undefined ? "—" : `${(v * 100).toFixed(d)}%`);

export function niceTicks(max, count = 4) {
  if (!(max > 0)) return [0, 1];
  const raw = max / count;
  const mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => s >= raw);
  const ticks = [];
  for (let v = 0; v <= max + step * 0.001; v += step) ticks.push(Number(v.toFixed(10)));
  if (ticks[ticks.length - 1] < max) ticks.push(Number((ticks[ticks.length - 1] + step).toFixed(10)));
  return ticks;
}

// ------------------------------------------------------------------- tooltip
export function tooltip(host) {
  const tip = el("div", "viz-tip");
  tip.setAttribute("role", "status");
  tip.hidden = true;
  host.appendChild(tip);
  return {
    show(x, y, title, rows) {
      tip.replaceChildren();
      if (title) tip.appendChild(el("div", "viz-tip-title", title));
      for (const r of rows) {
        const row = el("div", "viz-tip-row");
        if (r.color) { const key = el("span", "viz-tip-key"); key.style.background = r.color; row.appendChild(key); }
        row.appendChild(el("strong", "", r.value));
        if (r.label) row.appendChild(el("span", "viz-tip-label", r.label));
        tip.appendChild(row);
      }
      tip.hidden = false;
      const hw = host.clientWidth;
      const tw = tip.offsetWidth;
      tip.style.left = `${Math.min(Math.max(8, x + 14), hw - tw - 8)}px`;
      tip.style.top = `${Math.max(4, y - tip.offsetHeight - 10)}px`;
    },
    hide() { tip.hidden = true; },
  };
}

function frame(host, height, margin) {
  host.querySelector("svg.viz")?.remove();
  host.querySelector(".viz-tip")?.remove();
  const width = Math.max(240, host.clientWidth);
  const svg = svgEl("svg", { class: "viz", width, height, viewBox: `0 0 ${width} ${height}`, role: "img" });
  host.appendChild(svg);
  return { svg, width, height, iw: width - margin.l - margin.r, ih: height - margin.t - margin.b, m: margin };
}

function yAxis(g, f, ticks, scale, fmt) {
  for (const t of ticks) {
    const y = f.m.t + scale(t);
    svgEl("line", { x1: f.m.l, x2: f.m.l + f.iw, y1: y, y2: y, class: t === 0 ? "viz-base" : "viz-grid" }, g);
    const lab = svgEl("text", { x: f.m.l - 8, y: y + 4, class: "viz-tick", "text-anchor": "end" }, g);
    lab.textContent = fmt(t);
  }
}

/** Rounded data-end, square baseline. Vertical when `vertical`, otherwise horizontal (grows right). */
function barPath(x, y, w, h, vertical) {
  const r = Math.min(4, vertical ? w / 2 : h / 2, vertical ? h : w);
  if (vertical) {
    return `M${x},${y + h}V${y + r}Q${x},${y} ${x + r},${y}H${x + w - r}Q${x + w},${y} ${x + w},${y + r}V${y + h}Z`;
  }
  return `M${x},${y}H${x + w - r}Q${x + w},${y} ${x + w},${y + r}V${y + h - r}Q${x + w},${y + h} ${x + w - r},${y + h}H${x}Z`;
}

// ------------------------------------------------------------------- line (+ area wash) with crosshair
export function lineChart(host, { points, yFormat = compact, valueFormat = full, xFormat, label, color = "var(--series-1)" }) {
  const f = frame(host, 240, { t: 16, r: 16, b: 30, l: 56 });
  const tip = tooltip(host);
  f.svg.setAttribute("aria-label", label);
  const max = Math.max(...points.map((p) => p.y), 0);
  const ticks = niceTicks(max);
  const top = ticks[ticks.length - 1] || 1;
  const sy = (v) => f.ih - (v / top) * f.ih;
  const sx = (i) => (points.length === 1 ? f.iw / 2 : (i / (points.length - 1)) * f.iw);
  const g = svgEl("g", {}, f.svg);
  yAxis(g, f, ticks, sy, yFormat);
  const every = Math.max(1, Math.ceil(points.length / Math.max(2, Math.floor(f.iw / 70))));
  points.forEach((p, i) => {
    if (i % every !== 0 && i !== points.length - 1) return;
    const t = svgEl("text", { x: f.m.l + sx(i), y: f.height - 8, class: "viz-tick", "text-anchor": "middle" }, g);
    t.textContent = xFormat(p.x);
  });
  const coords = points.map((p, i) => [f.m.l + sx(i), f.m.t + sy(p.y)]);
  const d = coords.map(([x, y], i) => `${i ? "L" : "M"}${x},${y}`).join("");
  svgEl("path", { d: `${d}L${coords.at(-1)[0]},${f.m.t + f.ih}L${coords[0][0]},${f.m.t + f.ih}Z`, fill: color, class: "viz-area" }, g);
  svgEl("path", { d, stroke: color, class: "viz-line" }, g);
  // direct label: the last value at the line end
  const [ex, ey] = coords.at(-1);
  svgEl("circle", { cx: ex, cy: ey, r: 4, fill: color, class: "viz-dot" }, g);
  const cross = svgEl("line", { y1: f.m.t, y2: f.m.t + f.ih, class: "viz-cross", visibility: "hidden" }, g);
  const hot = svgEl("circle", { r: 5, fill: color, class: "viz-dot", visibility: "hidden" }, g);
  const hit = svgEl("rect", { x: f.m.l, y: f.m.t, width: f.iw, height: f.ih, fill: "transparent", tabindex: 0,
                              class: "viz-hit", "aria-label": `${label}: use arrow keys to read values` }, f.svg);
  let idx = points.length - 1;
  const showAt = (i) => {
    idx = Math.max(0, Math.min(points.length - 1, i));
    const [x, y] = coords[idx];
    cross.setAttribute("x1", x); cross.setAttribute("x2", x); cross.setAttribute("visibility", "visible");
    hot.setAttribute("cx", x); hot.setAttribute("cy", y); hot.setAttribute("visibility", "visible");
    tip.show(x, y, xFormat(points[idx].x, true), [{ color, value: valueFormat(points[idx].y), label }]);
  };
  const hide = () => { cross.setAttribute("visibility", "hidden"); hot.setAttribute("visibility", "hidden"); tip.hide(); };
  hit.addEventListener("pointermove", (e) => {
    const box = f.svg.getBoundingClientRect();
    const rel = (e.clientX - box.left - f.m.l) / f.iw;
    showAt(Math.round(rel * (points.length - 1)));
  });
  hit.addEventListener("pointerleave", hide);
  hit.addEventListener("focus", () => showAt(idx));
  hit.addEventListener("blur", hide);
  hit.addEventListener("keydown", (e) => {
    if (e.key === "ArrowLeft" || e.key === "ArrowRight") { e.preventDefault(); showAt(idx + (e.key === "ArrowRight" ? 1 : -1)); }
  });
}

// ------------------------------------------------------------------- columns (time bands or histogram bins)
export function columnChart(host, { data, yFormat = compact, valueFormat = full, label, color = "var(--series-1)",
                                    xFormat = (d) => d.label, tickEvery, marker }) {
  const f = frame(host, 240, { t: marker ? 30 : 16, r: 16, b: 30, l: 48 });
  const tip = tooltip(host);
  f.svg.setAttribute("aria-label", label);
  const max = Math.max(...data.map((d) => d.value), 0);
  const ticks = niceTicks(max);
  const top = ticks[ticks.length - 1] || 1;
  const sy = (v) => f.ih - (v / top) * f.ih;
  const band = f.iw / data.length;
  const bw = Math.max(2, Math.min(24, band - 2));          // 2px surface gap between touching columns
  const g = svgEl("g", {}, f.svg);
  yAxis(g, f, ticks, sy, yFormat);
  const every = tickEvery || Math.max(1, Math.ceil(data.length / Math.max(2, Math.floor(f.iw / 64))));
  data.forEach((d, i) => {
    const x = f.m.l + i * band + (band - bw) / 2;
    const h = f.ih - sy(d.value);
    if (d.value > 0) svgEl("path", { d: barPath(x, f.m.t + sy(d.value), bw, h, true), fill: color, class: "viz-bar" }, g);
    if (i % every === 0) {
      const t = svgEl("text", { x: x + bw / 2, y: f.height - 8, class: "viz-tick", "text-anchor": "middle" }, g);
      t.textContent = xFormat(d, false);
    }
    const hit = svgEl("rect", { x: f.m.l + i * band, y: f.m.t, width: Math.max(band, 1), height: f.ih,
                                fill: "transparent", tabindex: 0, class: "viz-hit",
                                "aria-label": `${xFormat(d, true)}: ${valueFormat(d.value)}` }, f.svg);
    const show = () => { hit.classList.add("on"); tip.show(x + bw / 2, f.m.t + sy(d.value), xFormat(d, true), [{ color, value: valueFormat(d.value), label }]); };
    const hide = () => { hit.classList.remove("on"); tip.hide(); };
    hit.addEventListener("pointerenter", show); hit.addEventListener("pointerleave", hide);
    hit.addEventListener("focus", show); hit.addEventListener("blur", hide);
  });
  if (marker) {   // e.g. the fraud review threshold, positioned in band units
    const x = f.m.l + marker.position * band;
    svgEl("line", { x1: x, x2: x, y1: f.m.t - 6, y2: f.m.t + f.ih, class: "viz-marker" }, g);
    const t = svgEl("text", { x: Math.min(x, f.m.l + f.iw - 4), y: f.m.t - 12, class: "viz-marker-label",
                              "text-anchor": x > f.m.l + f.iw * 0.7 ? "end" : "start" }, g);
    t.textContent = marker.label;
  }
}

// ------------------------------------------------------------------- horizontal ranked bars
export function barList(host, { data, valueFormat = full, label, color = "var(--series-1)" }) {
  host.querySelector(".viz-bars")?.remove();
  host.querySelector(".viz-tip")?.remove();
  const tip = tooltip(host);
  const wrap = el("div", "viz-bars");
  wrap.setAttribute("role", "list");
  wrap.setAttribute("aria-label", label);
  const max = Math.max(...data.map((d) => d.value), 1);
  for (const d of data) {
    const row = el("div", "viz-bar-row");
    row.setAttribute("role", "listitem");
    row.tabIndex = 0;
    const name = el("div", "viz-bar-name", d.label);
    name.title = d.label;
    const track = el("div", "viz-bar-track");
    const bar = el("div", "viz-bar-fill");
    bar.style.width = `${Math.max(0.5, (d.value / max) * 100)}%`;
    bar.style.background = color;
    track.appendChild(bar);
    const val = el("div", "viz-bar-value", valueFormat(d.value));
    row.append(name, track, val);
    const show = () => {
      const r = row.getBoundingClientRect(); const h = host.getBoundingClientRect();
      tip.show(r.left - h.left + track.offsetLeft + bar.offsetWidth, r.top - h.top + 6, d.label,
               [{ color, value: valueFormat(d.value), label }, ...(d.extra || [])]);
    };
    row.addEventListener("pointerenter", show); row.addEventListener("pointerleave", () => tip.hide());
    row.addEventListener("focus", show); row.addEventListener("blur", () => tip.hide());
    wrap.appendChild(row);
  }
  host.appendChild(wrap);
}

// ------------------------------------------------------------------- tall segmented bar (one whole, split into parts)
export function segmentedBar(host, { parts, label, valueFormat = full }) {
  host.querySelector(".viz-seg-wrap")?.remove();
  host.querySelector(".viz-tip")?.remove();
  const tip = tooltip(host);
  const total = parts.reduce((s, p) => s + p.value, 0);
  const wrap = el("div", "viz-seg-wrap");
  const bar = el("div", "viz-seg");
  bar.setAttribute("role", "img");
  bar.setAttribute("aria-label", `${label}: ${parts.map((p) => `${p.label} ${valueFormat(p.value)}`).join(", ")}`);
  for (const p of parts) {
    if (!p.value) continue;
    const share = p.value / Math.max(total, 1);
    const block = el("div", "viz-seg-part");
    block.style.flex = `${p.value} 1 0`;
    block.style.background = p.color;
    block.style.color = p.ink || "#ffffff";
    block.tabIndex = 0;
    const text = `${Math.round(share * 100)}%`;
    block.dataset.label = text;
    const show = () => {
      const r = block.getBoundingClientRect(); const h = host.getBoundingClientRect();
      tip.show(r.left - h.left + r.width / 2, r.top - h.top, p.label, [{ color: p.color, value: valueFormat(p.value), label: `${(share * 100).toFixed(1)}% of ${valueFormat(total)}` }]);
    };
    block.addEventListener("pointerenter", show); block.addEventListener("pointerleave", () => tip.hide());
    block.addEventListener("focus", show); block.addEventListener("blur", () => tip.hide());
    bar.appendChild(block);
  }
  const legend = el("div", "viz-legend");
  for (const p of parts) {
    const item = el("span", "viz-legend-item");
    const sw = el("span", "viz-swatch"); sw.style.background = p.color;
    item.appendChild(sw);
    if (p.icon) { const i = el("i", `bi ${p.icon}`); i.setAttribute("aria-hidden", "true"); item.appendChild(i); }
    item.appendChild(el("span", "", `${p.label}`));
    item.appendChild(el("span", "viz-legend-value", valueFormat(p.value)));
    legend.appendChild(item);
  }
  wrap.append(bar, legend);
  host.appendChild(wrap);
  // Labels print inside a block only when they fit with padding (measured after layout).
  requestAnimationFrame(() => {
    for (const block of bar.children) {
      const probe = el("span", "viz-seg-label", block.dataset.label);
      block.appendChild(probe);
      if (probe.offsetWidth + 16 > block.clientWidth) probe.remove();
    }
  });
}

// ------------------------------------------------------------------- scatter (nearest-point hover)
export function scatter(host, { points, series, xLabel, yLabel, xFormat = compact, yFormat = compact, label,
                                 describe }) {
  const f = frame(host, 300, { t: 16, r: 18, b: 44, l: 56 });
  const tip = tooltip(host);
  f.svg.setAttribute("aria-label", label);
  const xs = points.map((p) => p.x); const ys = points.map((p) => p.y);
  const xMin = Math.min(0, ...xs); const xTicks = niceTicks(Math.max(...xs, 0) - xMin);
  const xTop = xMin + xTicks[xTicks.length - 1];
  const yTicks = niceTicks(Math.max(...ys, 0));
  const yTop = yTicks[yTicks.length - 1] || 1;
  const sx = (v) => ((v - xMin) / (xTop - xMin || 1)) * f.iw;
  const sy = (v) => f.ih - (v / yTop) * f.ih;
  const g = svgEl("g", {}, f.svg);
  yAxis(g, f, yTicks, sy, yFormat);
  for (const t of xTicks) {
    const x = f.m.l + sx(xMin + t);
    const lab = svgEl("text", { x, y: f.m.t + f.ih + 18, class: "viz-tick", "text-anchor": "middle" }, g);
    lab.textContent = xFormat(xMin + t);
  }
  const xl = svgEl("text", { x: f.m.l + f.iw / 2, y: f.height - 6, class: "viz-axis-label", "text-anchor": "middle" }, g);
  xl.textContent = xLabel;
  const yl = svgEl("text", { x: 12, y: f.m.t + f.ih / 2, class: "viz-axis-label", "text-anchor": "middle",
                             transform: `rotate(-90 12 ${f.m.t + f.ih / 2})` }, g);
  yl.textContent = yLabel;
  const colorOf = Object.fromEntries(series.map((s) => [s.key, s.color]));
  const placed = points.map((p) => ({ ...p, px: f.m.l + sx(p.x), py: f.m.t + sy(p.y) }));
  for (const p of placed) svgEl("circle", { cx: p.px, cy: p.py, r: 4.5, fill: colorOf[p.series], class: "viz-dot" }, g);
  const ring = svgEl("circle", { r: 8, class: "viz-focus-ring", visibility: "hidden" }, g);
  const hit = svgEl("rect", { x: f.m.l - 12, y: f.m.t - 12, width: f.iw + 24, height: f.ih + 24, fill: "transparent",
                              tabindex: 0, class: "viz-hit", "aria-label": `${label}: arrow keys step through points` }, f.svg);
  let idx = 0;
  const order = placed.map((_, i) => i).sort((a, b) => placed[a].px - placed[b].px);
  const showPoint = (p) => {
    ring.setAttribute("cx", p.px); ring.setAttribute("cy", p.py); ring.setAttribute("visibility", "visible");
    tip.show(p.px, p.py, p.label, describe(p).map((r) => ({ ...r, color: r.color === true ? colorOf[p.series] : r.color })));
  };
  hit.addEventListener("pointermove", (e) => {
    const box = f.svg.getBoundingClientRect();
    const mx = e.clientX - box.left; const my = e.clientY - box.top;
    let best = null; let bd = Infinity;
    for (const p of placed) { const d = (p.px - mx) ** 2 + (p.py - my) ** 2; if (d < bd) { bd = d; best = p; } }
    if (best && bd <= 28 * 28) showPoint(best); else { ring.setAttribute("visibility", "hidden"); tip.hide(); }
  });
  hit.addEventListener("pointerleave", () => { ring.setAttribute("visibility", "hidden"); tip.hide(); });
  hit.addEventListener("focus", () => showPoint(placed[order[idx]]));
  hit.addEventListener("blur", () => { ring.setAttribute("visibility", "hidden"); tip.hide(); });
  hit.addEventListener("keydown", (e) => {
    if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
    e.preventDefault();
    idx = (idx + (e.key === "ArrowRight" ? 1 : -1) + order.length) % order.length;
    showPoint(placed[order[idx]]);
  });
  if (series.length > 1) {
    host.querySelector(".viz-legend")?.remove();
    const legend = el("div", "viz-legend");
    for (const s of series) {
      const item = el("span", "viz-legend-item");
      const sw = el("span", "viz-swatch dot"); sw.style.background = s.color;
      item.append(sw, el("span", "", s.label));
      legend.appendChild(item);
    }
    host.appendChild(legend);
  }
}

// ------------------------------------------------------------------- sparkline (model metric history)
export function sparkline(host, values, { color = "var(--series-1)" } = {}) {
  host.replaceChildren();
  if (values.length < 2) return;
  const w = 96; const h = 28;
  const min = Math.min(...values); const max = Math.max(...values);
  const sx = (i) => 3 + (i / (values.length - 1)) * (w - 6);
  const sy = (v) => h - 4 - ((v - min) / (max - min || 1)) * (h - 8);
  const svg = svgEl("svg", { width: w, height: h, viewBox: `0 0 ${w} ${h}`, "aria-hidden": "true" }, host);
  svgEl("path", { d: values.map((v, i) => `${i ? "L" : "M"}${sx(i)},${sy(v)}`).join(""), class: "viz-spark",
                  stroke: "var(--muted)" }, svg);
  svgEl("circle", { cx: sx(values.length - 1), cy: sy(values.at(-1)), r: 3, fill: color }, svg);
}

// ------------------------------------------------------------------- table view twin
export function table(host, columns, rows) {
  host.querySelector(".viz-table-wrap")?.remove();
  const wrap = el("div", "viz-table-wrap");
  const t = el("table", "viz-table");
  const thead = el("thead"); const tr = el("tr");
  for (const c of columns) { const th = el("th", c.num ? "num" : "", c.label); th.scope = "col"; tr.appendChild(th); }
  thead.appendChild(tr);
  const tbody = el("tbody");
  for (const r of rows) {
    const row = el("tr");
    for (const c of columns) row.appendChild(el("td", c.num ? "num" : "", c.format ? c.format(r[c.key], r) : String(r[c.key] ?? "—")));
    tbody.appendChild(row);
  }
  t.append(thead, tbody);
  wrap.appendChild(t);
  host.appendChild(wrap);
}
