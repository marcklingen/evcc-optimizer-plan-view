const COLORS = {
  solarPlan: "#ffcc00",
  solarActual: "#0fde41",
  battery: "#0ba631",
  car: "#60a5fa",
  carActual: "#2563eb",
  grid: "#28293e",
  gridPlan: "#6d6e82",
  home: "#c2410c",
  homePlan: "#f0a15a",
  muted: "#93949e",
};
const state = { snapshots: [], current: null };
const $ = (id) => document.getElementById(id);

function fmtTime(iso, opts = {}) {
  return new Date(iso).toLocaleString("de-DE", { timeZone: "Europe/Berlin", ...opts });
}
function hhmm(iso) {
  return new Date(iso).toLocaleTimeString("de-DE", { timeZone: "Europe/Berlin", hour: "2-digit", minute: "2-digit" });
}
function dayLabel(iso) {
  return new Date(iso).toLocaleDateString("de-DE", { timeZone: "Europe/Berlin", weekday: "short", day: "2-digit", month: "2-digit" });
}
function kwh(wh) {
  if (wh == null || Number.isNaN(wh)) return "–";
  return (wh / 1000).toLocaleString("de-DE", { minimumFractionDigits: 2, maximumFractionDigits: 2 }) + "\u00a0kWh";
}
function power(kw) {
  if (kw == null || Number.isNaN(kw)) return "–";
  const w = kw * 1000;
  if (Math.abs(w) < 1000) return Math.round(w).toLocaleString("de-DE") + "\u00a0W";
  return kw.toLocaleString("de-DE", { minimumFractionDigits: 1, maximumFractionDigits: 1 }) + "\u00a0kW";
}
function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function bucketHours(b) { return (b.planSeconds || 900) / 3600; }
function toKW(wh, b) {
  if (wh == null) return null;
  const h = bucketHours(b);
  return h > 0 ? wh / 1000 / h : null;
}

async function loadSnapshots() {
  const res = await fetch("api/snapshots");
  const data = await res.json();
  state.snapshots = (data.snapshots || []).filter((s) => s.hasPlan);
  const days = [...new Set(state.snapshots.map((s) => s.day))];
  $("day").innerHTML = days.map((d) => `<option value="${d}">${d}</option>`).join("");
  const want = new URLSearchParams(location.search).get("snapshot");
  const chosen = state.snapshots.find((s) => s.id === want) || state.snapshots[state.snapshots.length - 1];
  if (!chosen) { $("meta").textContent = "No saved optimizer plans found."; return; }
  $("day").value = chosen.day;
  fillSnaps(chosen.day, chosen.id);
  await loadCompare(chosen.id);
}
function fillSnaps(day, selected) {
  const list = state.snapshots.filter((s) => s.day === day);
  $("snap").innerHTML = list.map((s) => {
    const t = s.capturedAt ? hhmm(s.capturedAt) : s.file;
    const u = s.planUpdated ? hhmm(s.planUpdated) : "?";
    return `<option value="${s.id}">${t}</option>`;
  }).join("");
  if (selected) $("snap").value = selected;
}
async function loadCompare(id) {
  state.current = id;
  const url = new URL(location.href);
  url.searchParams.set("snapshot", id);
  history.replaceState(null, "", url);
  const res = await fetch("api/compare?id=" + encodeURIComponent(id));
  const data = await res.json();
  if (data.error) { $("meta").textContent = data.error; return; }
  render(data);
}
function recordedMask(data) {
  const until = data.recordedUntil ? new Date(data.recordedUntil).getTime() : null;
  return data.buckets.map((b) => until != null && new Date(b.end).getTime() <= until + 1000);
}
function sumWhere(values, mask) {
  let s = 0, n = 0, missing = 0;
  (values || []).forEach((v, i) => {
    if (!mask[i]) return;
    if (v == null) { missing++; return; }
    s += v; n++;
  });
  return { sum: s, n, missing };
}

function render(data) {
  const mask = recordedMask(data);
  const elapsed = mask.filter(Boolean).length;
  $("meta").innerHTML =
    `Plan computed <b>${fmtTime(data.planUpdated, { dateStyle: "medium", timeStyle: "short" })}</b>` +
    ` · saved <b>${fmtTime(data.capturedAt, { timeStyle: "medium" })}</b>` +
    ` · covers <b>${fmtTime(data.window.start, { weekday: "short", hour: "2-digit", minute: "2-digit" })}</b>` +
    ` to <b>${fmtTime(data.window.end, { weekday: "short", hour: "2-digit", minute: "2-digit" })}</b>` +
    ` · status <b>${data.status || "?"}</b>` +
    (data.recordedUntil ? ` · actuals recorded until <b>${hhmm(data.recordedUntil)}</b>` : " · no actuals recorded yet") +
    `<br>Snapshot <code>${escapeHtml(data.id)}</code>`;

  const battery = data.devices.find((d) => d.type === "battery");
  const car = data.devices.find((d) => d.type === "vehicle");
  const cards = [];
  cards.push(statCard("Solar so far", data.planned.solar, data.actual.solar, mask, elapsed));
  if (battery) cards.push(statCard("Battery charged so far", battery.plannedChargeWh, battery.actualChargeWh, mask, elapsed, battery.plannedDischargeWh, battery.actualDischargeWh));
  if (car) cards.push(statCard("Car charged so far", car.plannedChargeWh, car.actualChargeWh || car.actualNetWh, mask, elapsed));
  cards.push(statCard("Grid import so far", data.planned.gridImport, data.actual.gridImport, mask, elapsed));
  $("summary").innerHTML = cards.join("");

  renderActions(data, mask);

  lineChart($("chart-solar"), $("legend-solar"), data, [
    { name: "Solar forecast (plan)", color: COLORS.solarPlan, values: data.planned.solar.map((v, i) => toKW(v, data.buckets[i])), kind: "line", dash: true },
    { name: "Solar actual", color: COLORS.solarActual, values: data.actual.solar.map((v, i) => toKW(v, data.buckets[i])), kind: "line", area: true, areaOpacity: 0.3 },
  ]);

  if (battery) {
    barChart($("chart-battery"), $("legend-battery"), data, [
      { name: "Battery plan", color: COLORS.battery, values: battery.plannedNetWh.map((v, i) => toKW(v, data.buckets[i])), opacity: 0.35 },
      { name: "Battery actual", color: "#076f20", values: battery.actualNetWh.map((v, i) => toKW(v, data.buckets[i])), opacity: 1 },
    ]);
    socChart($("chart-battery-soc"), $("legend-battery-soc"), data, battery, COLORS.battery, "Battery");
  } else {
    $("chart-battery").innerHTML = `<div class="empty">This plan has no home battery.</div>`;
  }

  if (car) {
    barChart($("chart-car"), $("legend-car"), data, [
      { name: car.title + " plan", color: COLORS.car, values: car.plannedNetWh.map((v, i) => toKW(v, data.buckets[i])), opacity: 0.4 },
      { name: car.title + " actual", color: COLORS.carActual, values: car.actualNetWh.map((v, i) => toKW(v, data.buckets[i])), opacity: 1 },
    ]);
    socChart($("chart-car-soc"), $("legend-car-soc"), data, car, COLORS.carActual, "Car");
  } else {
    $("chart-car").innerHTML = `<div class="empty">This plan has no vehicle.</div>`;
    $("chart-car-soc").innerHTML = "";
  }

  const gridPlan = data.planned.gridImport.map((v, i) => (v || 0) - (data.planned.gridExport[i] || 0));
  const gridAct = data.actual.gridImport.map((v, i) => v == null ? null : v - (data.actual.gridExport[i] || 0));
  lineChart($("chart-grid"), $("legend-grid"), data, [
    { name: "Grid plan", color: COLORS.gridPlan, values: gridPlan.map((v, i) => toKW(v, data.buckets[i])), kind: "line", dash: true },
    { name: "Grid actual", color: COLORS.grid, values: gridAct.map((v, i) => toKW(v, data.buckets[i])), kind: "line" },
    { name: "Home demand plan", color: COLORS.homePlan, values: data.planned.home.map((v, i) => toKW(v, data.buckets[i])), kind: "line", dash: true },
    { name: "Home actual", color: COLORS.home, values: data.actual.home.map((v, i) => toKW(v, data.buckets[i])), kind: "line" },
  ]);

  const notes = [...(data.notes || [])];
  notes.push("Planned charging and discharging come from optimizerPlan.res.batteries[].charging_power and discharging_power. Despite the name, these are watt-hours per slot. They are converted to average power with the slot duration.");
  notes.push("Actual SoC is socTemp from /api/history/energy, the value at the start of each quarter hour. Planned SoC is the optimizer state at the end of each slot, converted from Wh with the capacity in details.batteryDetails.");
  notes.push("A quarter hour that evcc did not record is left empty, not drawn as zero. Slots after the last recorded quarter hour have no actual yet.");
  notes.push("The archive stores only the optimizer plan. Loadpoint mode and live suggestions are not in the later snapshots, so the suggested action is read from the planned power itself.");
  if (car && car.planGoals && car.planGoals.length) {
    notes.push("Car plan goals stored in this snapshot: " + car.planGoals.map((g) => `${g.soc}% at ${g.time}`).join("; ") + ". Goals are shown as stored, including their timezone.");
  }
  if (car && car.actualSource) notes.push("Car actuals use " + car.actualSource + ".");
  $("notes").innerHTML = notes.map((n) => `<li>${escapeHtml(n)}</li>`).join("");
}

function statCard(title, planned, actual, mask, elapsed, plannedDis, actualDis) {
  const p = sumWhere(planned || [], mask);
  const a = sumWhere(actual || [], mask);
  let extra = "";
  if (plannedDis) {
    const pd = sumWhere(plannedDis, mask);
    const ad = sumWhere(actualDis || [], mask);
    extra = `<div class="d">discharged: plan ${kwh(pd.sum)}, actual ${kwh(ad.sum)}</div>`;
  }
  const diff = a.sum - p.sum;
  const miss = a.missing ? ` · ${a.missing} recorded quarter hour${a.missing === 1 ? "" : "s"} missing` : "";
  return `<div class="stat"><div class="k">${title}</div><div class="v">${kwh(a.n ? a.sum : null)}</div><div class="d">planned ${kwh(p.sum)} · difference ${a.n ? (diff >= 0 ? "+" : "") + kwh(diff) : "–"}</div><div class="d">over ${elapsed} recorded quarter hour${elapsed === 1 ? "" : "s"} of this plan${miss}</div>${extra}</div>`;
}

function periods(values, buckets, threshold) {
  const out = [];
  let cur = null;
  values.forEach((v, i) => {
    const on = v != null && v > threshold;
    if (on && cur && cur.endIdx === i - 1) {
      cur.endIdx = i;
      cur.wh += v;
    } else {
      if (cur) out.push(cur);
      cur = on ? { startIdx: i, endIdx: i, wh: v } : null;
    }
  });
  if (cur) out.push(cur);
  return out.map((p) => ({ ...p, start: buckets[p.startIdx].start, end: buckets[p.endIdx].end }));
}

function outcome(period, actual, mask) {
  let got = 0, known = 0, unknown = 0;
  for (let i = period.startIdx; i <= period.endIdx; i++) {
    if (!mask[i] || !actual || actual[i] == null) { unknown++; continue; }
    known++;
    got += Math.abs(actual[i]);
  }
  if (known === 0) return { cls: "later", text: "not yet recorded" };
  if (unknown > 0) {
    return got > 20 ? { cls: "part", text: "partly recorded, happened so far" } : { cls: "part", text: "partly recorded, not seen so far" };
  }
  if (got > Math.max(50, 0.2 * Math.abs(period.wh))) return { cls: "ok", text: "happened" };
  if (got > 20) return { cls: "part", text: "partly happened" };
  return { cls: "miss", text: "did not happen" };
}

function renderActions(data, mask) {
  const rows = [];
  for (const dev of data.devices) {
    for (const p of periods(dev.plannedChargeWh || [], data.buckets, 20)) {
      rows.push({ who: dev.title, what: "charge", p, o: outcome(p, dev.actualChargeWh || dev.actualNetWh, mask) });
    }
    if (dev.type !== "vehicle" && dev.plannedDischargeWh) {
      for (const p of periods(dev.plannedDischargeWh, data.buckets, 20)) {
        rows.push({ who: dev.title, what: "discharge", p, o: outcome(p, dev.actualDischargeWh, mask) });
      }
    }
  }
  rows.sort((a, b) => new Date(a.p.start) - new Date(b.p.start));
  if (!rows.length) {
    $("actions").innerHTML = `<div class="empty">This plan does not schedule battery or car charging or discharging above 20 Wh in a quarter hour.</div>`;
    return;
  }
  $("actions").innerHTML = `<div class="table-scroll"><table class="actions"><thead><tr><th>When</th><th>Device</th><th>Planned</th><th>Energy planned</th><th>What happened</th></tr></thead><tbody>` +
    rows.map((r) => `<tr><td class="nowrap">${dayLabel(r.p.start)} ${hhmm(r.p.start)}–${hhmm(r.p.end)}</td><td>${escapeHtml(r.who)}</td><td>${r.what}</td><td>${kwh(Math.abs(r.p.wh))}</td><td><span class="pill ${r.o.cls}">${r.o.text}</span></td></tr>`).join("") +
    `</tbody></table></div>`;
}

function niceMax(peak) {
  const p = Math.max(peak, 0.1);
  const exp = Math.pow(10, Math.floor(Math.log10(p)));
  const n = p / exp;
  const step = n <= 1 ? 1 : n <= 2 ? 2 : n <= 3 ? 3 : n <= 4 ? 4 : n <= 6 ? 6 : n <= 8 ? 8 : 10;
  return step * exp;
}
function berlinParts(iso) {
  const parts = new Intl.DateTimeFormat("en-GB", { timeZone: "Europe/Berlin", hour: "2-digit", minute: "2-digit", hourCycle: "h23", weekday: "short" }).formatToParts(new Date(iso));
  return {
    hour: Number(parts.find((p) => p.type === "hour").value),
    minute: Number(parts.find((p) => p.type === "minute").value),
    wd: parts.find((p) => p.type === "weekday").value,
  };
}
function chartFrame(el, data, yMin, yMax) {
  const W = el.clientWidth || 1000;
  const H = el.clientHeight || 280;
  const m = { top: 26, right: 42, bottom: 32, left: 8 };
  const iw = W - m.left - m.right;
  const ih = H - m.top - m.bottom;
  const n = data.buckets.length;
  return {
    W, H, m, iw, ih, n,
    x: (i) => m.left + (i + 0.5) * iw / n,
    bw: iw / n,
    y: (v) => m.top + (yMax - v) / (yMax - yMin || 1) * ih,
  };
}
function svgEl(name, attrs, text) {
  const e = document.createElementNS("http://www.w3.org/2000/svg", name);
  for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
  if (text != null) e.textContent = text;
  return e;
}
function formatTick(t, span) {
  if (span < 1) return String(Math.round(t * 1000));
  if (span <= 3) return t.toLocaleString("de-DE", { maximumFractionDigits: 1 });
  return String(Math.round(t));
}
function axes(svg, f, data, yMin, yMax, unit) {
  const span = Math.max(Math.abs(yMin), Math.abs(yMax));
  svg.appendChild(svgEl("text", { x: f.W - 4, y: 14, "text-anchor": "end", fill: COLORS.muted, "font-size": 11 }, unit));
  for (let i = 0; i <= 4; i++) {
    const t = yMin + (yMax - yMin) * i / 4;
    const yy = f.y(t);
    svg.appendChild(svgEl("line", { x1: f.m.left, x2: f.m.left + f.iw, y1: yy, y2: yy, stroke: "#e6e6ee" }));
    svg.appendChild(svgEl("text", { x: f.W - 4, y: yy + 4, "text-anchor": "end", fill: COLORS.muted, "font-size": 11 }, formatTick(t, span)));
  }
  data.buckets.forEach((b, i) => {
    const p = berlinParts(b.start);
    if (p.minute !== 0 || p.hour % 4 !== 0) return;
    if (p.hour === 0 && i > 0) {
      const bx = f.m.left + i * f.bw;
      svg.appendChild(svgEl("line", { x1: bx, x2: bx, y1: f.m.top, y2: f.m.top + f.ih, stroke: COLORS.muted, "stroke-opacity": 0.35 }));
    }
    svg.appendChild(svgEl("text", { x: f.x(i), y: f.H - 10, "text-anchor": "middle", fill: COLORS.muted, "font-size": 11 }, p.hour === 0 ? "0 " + p.wd : String(p.hour)));
  });
  if (data.recordedUntil) {
    const until = new Date(data.recordedUntil).getTime();
    const idx = data.buckets.findIndex((b) => new Date(b.start).getTime() >= until - 1000);
    if (idx > 0) {
      const xx = f.m.left + idx * f.bw;
      svg.appendChild(svgEl("line", { x1: xx, x2: xx, y1: f.m.top, y2: f.m.top + f.ih, stroke: COLORS.muted, "stroke-dasharray": "3 3", "stroke-opacity": 0.8 }));
      svg.appendChild(svgEl("text", { x: xx + 4, y: f.m.top + 10, fill: COLORS.muted, "font-size": 10 }, "actuals end"));
    }
  }
}
function legend(el, series) {
  el.innerHTML = series.map((s) => {
    const cls = s.kind === "line" ? (s.dash ? "dash" : "line") : "";
    const style = s.dash ? `color:${s.color}` : `background:${s.color};opacity:${s.opacity ?? 1}`;
    return `<span><i class="${cls}" style="${style}"></i>${escapeHtml(s.name)}</span>`;
  }).join("");
}
function ranges(series) {
  const vals = series.flatMap((s) => s.values.filter((v) => v != null));
  const peak = Math.max(0.05, ...vals.map(Math.abs));
  const unit = peak < 1 ? "W" : "kW";
  const scale = unit === "W" ? 1000 : 1;
  const scaled = series.map((s) => ({ ...s, values: s.values.map((v) => v == null ? null : v * scale) }));
  const hi = niceMax(Math.max(0.001, ...scaled.flatMap((s) => s.values.filter((v) => v != null)), 0));
  const loRaw = Math.min(0, ...scaled.flatMap((s) => s.values.filter((v) => v != null)));
  const lo = loRaw < 0 ? -niceMax(-loRaw) : 0;
  return { unit, scaled, hi, lo };
}
function stepPath(values, f) {
  let d = "", pen = false, prevY = 0;
  values.forEach((v, i) => {
    if (v == null) { pen = false; return; }
    const x0 = f.m.left + i * f.bw, x1 = x0 + f.bw, y = f.y(v);
    if (!pen) d += "M" + x0.toFixed(1) + " " + y.toFixed(1) + " ";
    else d += "L" + x0.toFixed(1) + " " + prevY.toFixed(1) + " L" + x0.toFixed(1) + " " + y.toFixed(1) + " ";
    d += "L" + x1.toFixed(1) + " " + y.toFixed(1) + " ";
    prevY = y;
    pen = true;
  });
  return d;
}
// filled step area down to (or up to) the zero line, split into contiguous runs
function stepAreaPath(values, f) {
  const y0 = f.y(0);
  let d = "", run = [];
  const flush = () => {
    if (!run.length) return;
    const first = run[0], last = run[run.length - 1];
    d += "M" + (f.m.left + first * f.bw).toFixed(1) + " " + y0.toFixed(1) + " ";
    run.forEach((i, k) => {
      const x0 = f.m.left + i * f.bw, x1 = x0 + f.bw, y = f.y(values[i]);
      d += "L" + x0.toFixed(1) + " " + y.toFixed(1) + " L" + x1.toFixed(1) + " " + y.toFixed(1) + " ";
    });
    d += "L" + (f.m.left + (last + 1) * f.bw).toFixed(1) + " " + y0.toFixed(1) + " Z ";
    run = [];
  };
  values.forEach((v, i) => { if (v == null) flush(); else run.push(i); });
  flush();
  return d;
}
function lineChart(el, leg, data, series) {
  const { unit, scaled, hi, lo } = ranges(series);
  const f = chartFrame(el, data, lo, hi);
  el.innerHTML = "";
  const svg = svgEl("svg", { viewBox: `0 0 ${f.W} ${f.H}` });
  el.appendChild(svg);
  axes(svg, f, data, lo, hi, unit);
  for (const s of scaled) {
    if (s.area) {
      svg.appendChild(svgEl("path", { d: stepAreaPath(s.values, f), fill: s.color, "fill-opacity": s.areaOpacity ?? 0.25, stroke: "none" }));
    }
    const path = svgEl("path", { d: stepPath(s.values, f), fill: "none", stroke: s.color, "stroke-width": 2, "stroke-linejoin": "round", "stroke-linecap": "round" });
    if (s.dash) path.setAttribute("stroke-dasharray", "5 4");
    svg.appendChild(path);
  }
  legend(leg, series);
  hover(el, svg, f, data, series);
}
function barChart(el, leg, data, series) {
  const { unit, scaled, hi, lo } = ranges(series);
  const f = chartFrame(el, data, lo, hi);
  el.innerHTML = "";
  const svg = svgEl("svg", { viewBox: `0 0 ${f.W} ${f.H}` });
  el.appendChild(svg);
  axes(svg, f, data, lo, hi, unit);
  scaled.forEach((s, si) => {
    const w = si === 0 ? f.bw * 0.86 : f.bw * 0.46;
    s.values.forEach((v, i) => {
      if (v == null || v === 0) return;
      const x = f.x(i) - w / 2;
      const y0 = f.y(0), y1 = f.y(v);
      svg.appendChild(svgEl("rect", {
        x: x.toFixed(2), y: Math.min(y0, y1).toFixed(2),
        width: Math.max(1, w).toFixed(2),
        height: Math.max(0.8, Math.abs(y1 - y0)).toFixed(2),
        fill: s.color, opacity: s.opacity ?? 1,
      }));
    });
  });
  legend(leg, series.map((s) => ({ ...s, kind: "bar" })));
  hover(el, svg, f, data, series);
}
function socChart(el, leg, data, dev, color, label) {
  const start = new Date(data.window.start).getTime();
  const end = new Date(data.window.end).getTime();
  const plan = (dev.plannedSoc || []).map(([t, v]) => [new Date(t).getTime(), v]);
  const act = (dev.actualSoc || []).map(([t, v]) => [new Date(t).getTime(), v]).filter(([t]) => t >= start - 15 * 60 * 1000 && t <= end);
  const series = [
    { name: label + " SoC plan", color, dash: true, kind: "line" },
    { name: label + " SoC actual", color, kind: "line" },
  ];
  const W = el.clientWidth || 1000;
  const H = el.clientHeight || 190;
  const m = { top: 22, right: 42, bottom: 30, left: 8 };
  const iw = W - m.left - m.right;
  const ih = H - m.top - m.bottom;
  const x = (t) => m.left + (Math.min(end, Math.max(start, t)) - start) / (end - start) * iw;
  const y = (v) => m.top + (100 - v) / 100 * ih;
  el.innerHTML = "";
  const svg = svgEl("svg", { viewBox: `0 0 ${W} ${H}` });
  el.appendChild(svg);
  svg.appendChild(svgEl("text", { x: W - 4, y: 14, "text-anchor": "end", fill: COLORS.muted, "font-size": 11 }, "%"));
  for (const t of [0, 25, 50, 75, 100]) {
    svg.appendChild(svgEl("line", { x1: m.left, x2: m.left + iw, y1: y(t), y2: y(t), stroke: "#93949e", "stroke-opacity": 0.18 }));
    svg.appendChild(svgEl("text", { x: W - 4, y: y(t) + 4, "text-anchor": "end", fill: COLORS.muted, "font-size": 11 }, String(t)));
  }
  data.buckets.forEach((b) => {
    const p = berlinParts(b.start);
    if (p.minute === 0 && p.hour % 4 === 0) {
      svg.appendChild(svgEl("text", { x: x(new Date(b.start).getTime()), y: H - 8, "text-anchor": "middle", fill: COLORS.muted, "font-size": 11 }, p.hour === 0 ? "0 " + p.wd : String(p.hour)));
    }
  });
  const stepD = (pts) => {
    let d = "";
    pts.forEach(([t, v], i) => {
      if (i === 0) { d += "M" + x(t).toFixed(1) + " " + y(v).toFixed(1) + " "; return; }
      d += "L" + x(t).toFixed(1) + " " + y(pts[i - 1][1]).toFixed(1) + " L" + x(t).toFixed(1) + " " + y(v).toFixed(1) + " ";
    });
    if (pts.length) d += "L" + x(Math.min(end, pts[pts.length - 1][0] + 15 * 60 * 1000)).toFixed(1) + " " + y(pts[pts.length - 1][1]).toFixed(1) + " ";
    return d;
  };
  const draw = (pts, dash) => {
    if (!pts.length) return;
    let d = stepD(pts);
    if (!dash) {
      const base = m.top + ih;
      const fill = d + "L" + x(Math.min(end, pts[pts.length - 1][0] + 15 * 60 * 1000)).toFixed(1) + " " + base.toFixed(1) + " L" + x(pts[0][0]).toFixed(1) + " " + base.toFixed(1) + " Z";
      svg.appendChild(svgEl("path", { d: fill, fill: color, "fill-opacity": 0.12, stroke: "none" }));
    }
    const path = svgEl("path", { d, fill: "none", stroke: color, "stroke-width": 2, "stroke-linejoin": "round" });
    if (dash) path.setAttribute("stroke-dasharray", "5 4");
    svg.appendChild(path);
  };
  draw(plan, true);
  draw(act, false);
  legend(leg, series);
}
function hover(el, svg, f, data, series) {
  const tip = $("tip");
  const line = svgEl("line", { stroke: COLORS.muted, "stroke-opacity": 0.45, y1: f.m.top, y2: f.m.top + f.ih, visibility: "hidden" });
  svg.appendChild(line);
  svg.addEventListener("mousemove", (ev) => {
    const rect = svg.getBoundingClientRect();
    const px = (ev.clientX - rect.left) * (f.W / rect.width);
    let i = Math.floor((px - f.m.left) / f.bw);
    i = Math.max(0, Math.min(f.n - 1, i));
    line.setAttribute("x1", f.x(i));
    line.setAttribute("x2", f.x(i));
    line.setAttribute("visibility", "visible");
    const b = data.buckets[i];
    const rows = series.map((s) => `<tr><td>${escapeHtml(s.name)}</td><td class="n">${power(s.values[i])}</td></tr>`).join("");
    tip.innerHTML = `<div class="h">${dayLabel(b.start)} ${hhmm(b.start)}–${hhmm(b.end)}</div><table>${rows}</table>`;
    tip.hidden = false;
    tip.style.left = Math.min(window.innerWidth - 240, ev.clientX + 14) + "px";
    tip.style.top = (ev.clientY + 14) + "px";
  });
  svg.addEventListener("mouseleave", () => { line.setAttribute("visibility", "hidden"); tip.hidden = true; });
}
$("day").addEventListener("change", () => { fillSnaps($("day").value); loadCompare($("snap").value); });
$("snap").addEventListener("change", () => loadCompare($("snap").value));
$("prev").addEventListener("click", () => step(-1));
$("next").addEventListener("click", () => step(1));
function step(dir) {
  const ids = state.snapshots.map((s) => s.id);
  const i = ids.indexOf(state.current);
  const j = Math.max(0, Math.min(ids.length - 1, i + dir));
  const s = state.snapshots[j];
  $("day").value = s.day;
  fillSnaps(s.day, s.id);
  loadCompare(s.id);
}
window.addEventListener("resize", () => { if (state.current) loadCompare(state.current); });
loadSnapshots();

async function loadVersion() {
  try {
    const res = await fetch("api/status");
    const data = await res.json();
    if (data.version) $("version").textContent = data.version;
    if (data.githubRepo) $("issue-link").href = data.githubRepo.replace(/\/$/, "") + "/issues/new";
  } catch (err) {
    /* keep the version already in the page */
  }
}
loadVersion();
