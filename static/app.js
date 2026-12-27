const COLORS = {
  solarPlan: "#ffcc00",
  solarActual: "#0fde41",
  battery: "#0ba631",
  car: "var(--car)",
  carActual: "var(--car-actual)",
  grid: "var(--evcc-grid)",
  gridPlan: "var(--grid-plan)",
  home: "var(--home)",
  homePlan: "var(--home-plan)",
  muted: "var(--muted)",
};
const state = { snapshots: [], current: null, timeZone: "Europe/Berlin" };
const $ = (id) => document.getElementById(id);

function fmtTime(iso, opts = {}) {
  return new Date(iso).toLocaleString("de-DE", { timeZone: state.timeZone, ...opts });
}
function hhmm(iso) {
  return new Date(iso).toLocaleTimeString("de-DE", { timeZone: state.timeZone, hour: "2-digit", minute: "2-digit" });
}
function dayLabel(iso) {
  return new Date(iso).toLocaleDateString("de-DE", { timeZone: state.timeZone, weekday: "short", day: "2-digit", month: "2-digit" });
}
function kwh(wh) {
  if (wh == null || Number.isNaN(wh)) return "–";
  return (wh / 1000).toLocaleString("de-DE", { minimumFractionDigits: 2, maximumFractionDigits: 2 }) + "<span class=\"unit\">\u00a0kWh</span>";
}
function priceCt(v) {
  if (v == null || Number.isNaN(v)) return "–";
  return v.toLocaleString("de-DE", { minimumFractionDigits: 1, maximumFractionDigits: 1 }) + "\u00a0ct/kWh";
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


function dayOptionLabel(day) {
  const [y, m, d] = String(day).split("-").map(Number);
  if (!y || !m || !d) return day;
  const date = new Date(Date.UTC(y, m - 1, d, 12));
  const opts = { day: "numeric", month: "short", timeZone: "UTC" };
  if (!window.matchMedia("(max-width: 359px)").matches) opts.year = "numeric";
  return date.toLocaleDateString("en-GB", opts);
}

async function loadSnapshots() {
  const res = await fetch("api/snapshots");
  const data = await res.json();
  state.snapshots = (data.snapshots || []).filter((s) => s.hasPlan);
  const days = [...new Set(state.snapshots.map((s) => s.day))];
  $("day").innerHTML = days.map((d) => `<option value="${d}">${dayOptionLabel(d)}</option>`).join("");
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
const COMPARE_CACHE_KEY = "optimizer-plan-view-compare";
const COMPARE_CACHE_LIMIT = 80;

function readCompareCache() {
  try {
    const raw = localStorage.getItem(COMPARE_CACHE_KEY);
    const parsed = raw ? JSON.parse(raw) : {};
    return parsed && typeof parsed === "object" ? parsed : {};
  } catch (err) {
    return {};
  }
}

function writeCompareCache(id, data) {
  try {
    const cache = readCompareCache();
    cache[id] = { at: Date.now(), data };
    const ids = Object.keys(cache).sort((a, b) => (cache[b].at || 0) - (cache[a].at || 0));
    for (const extra of ids.slice(COMPARE_CACHE_LIMIT)) delete cache[extra];
    localStorage.setItem(COMPARE_CACHE_KEY, JSON.stringify(cache));
  } catch (err) {}
}

async function loadCompare(id) {
  state.current = id;
  const url = new URL(location.href);
  url.searchParams.set("snapshot", id);
  history.replaceState(null, "", url);
  const cached = readCompareCache()[id];
  if (cached && cached.data && !cached.data.error) render(cached.data);
  try {
    const res = await fetch("api/compare?id=" + encodeURIComponent(id));
    const data = await res.json();
    if (state.current !== id) return;
    if (data.error) {
      if (!(cached && cached.data)) $("meta").textContent = data.error;
      return;
    }
    writeCompareCache(id, data);
    render(data);
  } catch (err) {
    if (state.current !== id) return;
    if (!(cached && cached.data)) $("meta").textContent = "The plan could not be loaded.";
  }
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
    `Plan computed ${fmtTime(data.planUpdated, { dateStyle: "medium", timeStyle: "short" })}` +
    ` · saved ${fmtTime(data.capturedAt, { timeStyle: "medium" })}` +
    ` · covers ${fmtTime(data.window.start, { weekday: "short", hour: "2-digit", minute: "2-digit" })}` +
    ` to ${fmtTime(data.window.end, { weekday: "short", hour: "2-digit", minute: "2-digit" })}` +
    ` · status ${data.status || "?"}` +
    (data.recordedUntil ? ` · actuals recorded until ${hhmm(data.recordedUntil)}` : " · no actuals recorded yet") +
    (data.historyError ? ` · actuals unavailable: ${escapeHtml(data.historyError)}` : "") +
    `<br>Snapshot <code>${escapeHtml(data.id)}</code>`;

  const battery = data.devices.find((d) => d.type === "battery");
  const car = data.devices.find((d) => d.type === "vehicle");
  const rows = [];
  rows.push(overviewRow("Solar", data.planned.solar, data.actual.solar, mask, "solar"));
  if (battery) {
    rows.push(overviewRow("Battery charged", battery.plannedChargeWh, battery.actualChargeWh, mask, "battery"));
    rows.push(overviewRow("Battery discharged", battery.plannedDischargeWh, battery.actualDischargeWh, mask, "battery"));
  }
  if (car) rows.push(overviewRow("Car charged", car.plannedChargeWh, car.actualChargeWh || car.actualNetWh, mask, "car"));
  rows.push(overviewRow("Grid import", data.planned.gridImport, data.actual.gridImport, mask, "grid"));
  rows.push(overviewRow("Home consumption", data.planned.home, data.actual.home, mask, "home"));
  for (const demand of data.demands || []) {
    const label = demand.type === "heating"
      ? (demand.title ? `Heating (${demand.title})` : "Heating")
      : (demand.title ? `Other load (${demand.title})` : "Other load");
    rows.push(overviewRow(label, demand.plannedWh, demand.actualWh, mask, demand.type === "heating" ? "heating" : "load"));
  }
  const from = hhmm(data.window.start);
  const until = data.recordedUntil ? hhmm(data.recordedUntil) : from;
  const span = `${from}–${until}`;
  const fullSpan = overviewSpan(data.window.start, data.window.end);
  $("summary").innerHTML =
    `<div class="overview"><h2>Overview</h2>` +
    `<table><thead><tr><th class="overview-unit">kWh</th><th>Full plan (${fullSpan})</th><th class="elapsed-start">Plan (${span})</th><th>Actual (${span})</th><th>Difference</th></tr></thead><tbody>${rows.map((row) => row.html).join("")}</tbody></table></div>`;

  lineChart($("chart-solar"), $("legend-solar"), data, [
    { name: "Solar forecast (plan)", color: COLORS.solarPlan, values: data.planned.solar.map((v, i) => toKW(v, data.buckets[i])), kind: "line", dash: true },
    { name: "Solar actual", color: COLORS.solarActual, values: data.actual.solar.map((v, i) => toKW(v, data.buckets[i])), kind: "line", area: true, areaOpacity: 0.3 },
  ]);

  if (battery) {
    barChart($("chart-battery"), $("legend-battery"), data, [
      { name: "Battery plan", color: COLORS.battery, values: battery.plannedNetWh.map((v, i) => toKW(v, data.buckets[i])), opacity: 0.35 },
      { name: "Battery actual", color: "var(--battery-actual)", values: battery.actualNetWh.map((v, i) => toKW(v, data.buckets[i])), opacity: 1 },
    ]);
    socChart($("chart-battery-soc"), $("legend-battery-soc"), data, battery, COLORS.battery, "Battery");
  } else {
    $("chart-battery").innerHTML = `<div class="empty">This plan has no home battery.</div>`;
    clearChartChrome($("chart-battery"));
    $("chart-battery-soc").innerHTML = "";
    clearChartChrome($("chart-battery-soc"));
  }

  if (car) {
    barChart($("chart-car"), $("legend-car"), data, [
      { name: car.title + " plan", color: COLORS.car, values: car.plannedNetWh.map((v, i) => toKW(v, data.buckets[i])), opacity: 0.4 },
      { name: car.title + " actual", color: COLORS.carActual, values: car.actualNetWh.map((v, i) => toKW(v, data.buckets[i])), opacity: 1 },
    ]);
    socChart($("chart-car-soc"), $("legend-car-soc"), data, car, COLORS.carActual, "Car");
  } else {
    $("chart-car").innerHTML = `<div class="empty">This plan has no vehicle.</div>`;
    clearChartChrome($("chart-car"));
    $("chart-car-soc").innerHTML = "";
    clearChartChrome($("chart-car-soc"));
  }

  const gridPlan = data.planned.gridImport.map((v, i) => (v || 0) - (data.planned.gridExport[i] || 0));
  const gridAct = data.actual.gridImport.map((v, i) => v == null ? null : v - (data.actual.gridExport[i] || 0));
  lineChart($("chart-grid"), $("legend-grid"), data, [
    { name: "Grid plan", color: COLORS.gridPlan, values: gridPlan.map((v, i) => toKW(v, data.buckets[i])), kind: "line", dash: true },
    { name: "Grid actual", color: COLORS.grid, values: gridAct.map((v, i) => toKW(v, data.buckets[i])), kind: "line" },
    { name: "Home demand plan", color: COLORS.homePlan, values: data.planned.home.map((v, i) => toKW(v, data.buckets[i])), kind: "line", dash: true },
    { name: "Home actual", color: COLORS.home, values: data.actual.home.map((v, i) => toKW(v, data.buckets[i])), kind: "line" },
    ...(data.demands || []).flatMap((demand) => {
      const name = demand.title || (demand.type === "heating" ? "Heating" : "Other load");
      return [
        { name: name + " plan", color: COLORS.homePlan, values: (demand.plannedWh || []).map((v, i) => toKW(v, data.buckets[i])), kind: "line", dash: true },
        { name: name + " actual", color: COLORS.home, values: (demand.actualWh || []).map((v, i) => toKW(v, data.buckets[i])), kind: "line" },
      ];
    }),
  ]);

  const priceSeries = [
    { name: "Grid Import", color: "var(--evcc-price)", values: data.planned.priceCt || [], kind: "line" },
  ];
  const feedIn = data.planned.feedInPriceCt || [];
  if (feedIn.some((v) => v != null)) {
    priceSeries.push({ name: "Grid Export", color: "var(--evcc-export)", values: feedIn, kind: "line" });
  }
  lineChart($("chart-price"), $("legend-price"), data, priceSeries, { unit: "ct/kWh", showActualsEnd: false, format: priceCt });


}

function overviewSpan(startIso, endIso) {
  const day = (iso) => new Date(iso).toLocaleDateString("en-CA", { timeZone: state.timeZone });
  if (day(startIso) === day(endIso)) return `${hhmm(startIso)}–${hhmm(endIso)}`;
  const stamp = (iso) => fmtTime(iso, { weekday: "short", hour: "2-digit", minute: "2-digit" });
  return `${stamp(startIso)}–${stamp(endIso)}`;
}


const ROW_ICONS = {
  solar: `<svg viewBox="0 0 48 48" aria-hidden="true"><path fill="currentColor" d="M24 34c5.514 0 10-4.486 10-10s-4.486-10-10-10-10 4.486-10 10 4.486 10 10 10m6-10c0 3.309-2.691 6-6 6s-6-2.691-6-6 2.691-6 6-6 6 2.691 6 6M22 4h4v6h-4zM22 38h4v6h-4zM4 22h6v4H4zM38 22h6v4h-6zM12.268 7.68l3.464-2 3 5.196-3.464 2zM29.267 37.122l3.465-2 3 5.196-3.465 2zM5.68 32.267l5.195-3 2 3.465-5.195 3zM35.125 15.269l5.196-3 2 3.466-5.196 3zM5.68 15.732l2-3.465 5.196 3-2 3.465zM35.124 32.734l2-3.465 5.196 3-2 3.465zM12.267 40.32l3-5.197 3.464 2-3 5.196zM29.269 10.875l3-5.195 3.465 2-3 5.196z"/></svg>`,
  battery: `<svg viewBox="0 0 48 48" aria-hidden="true"><path fill="currentColor" d="M35 9.996h-3v-4a2 2 0 00-2-2H18a2 2 0 00-2 2v4h-3a2 2 0 00-2 2v30a2 2 0 002 2h22a2 2 0 002-2v-30a2 2 0 00-2-2zm-15-2h8v2h-8v-2zm13 32H15v-26h18v26z"/><path fill="currentColor" d="M30 38H18v-12h12v12z"/></svg>`,
  car: `<svg viewBox="0 0 48 48" aria-hidden="true"><circle fill="currentColor" cx="16" cy="26" r="2"/><circle fill="currentColor" cx="32" cy="26" r="2"/><path fill="currentColor" d="M42 18h-3.8c-.5-4.5-4.3-8.1-9-8.1H18.8c-4.7 0-8.5 3.6-9 8.1H6c-1.1 0-2 .9-2 2s.9 2 2 2h2.4c-.3.6-.4 1.3-.4 2v10.4c.2 2 1.9 3.6 4 3.6s3.8-1.6 4-3.6V34h16v.4c.2 2 1.9 3.6 4 3.6s3.8-1.6 4-3.6V24c0-.7-.1-1.4-.3-2H42c1.1 0 2-.9 2-2s-.9-2-2-2m-23.2-4.1h10.5c2.4 0 4.5 1.7 4.9 4.1H13.8c.5-2.4 2.5-4.1 5-4.1M14 30c-1.1 0-2-.9-2-2v-4c0-1.1.9-2 2-2h20c1.1 0 2 .9 2 2v4c0 1.1-.9 2-2 2z"/></svg>`,
  grid: `<svg viewBox="0 0 48 48" aria-hidden="true"><path fill="currentColor" d="m43.109 14.336-12-8a2 2 0 0 0-.151-.08 2 2 0 0 0-.19-.1 2 2 0 0 0-.255-.079c-.04-.011-.077-.027-.118-.035A2 2 0 0 0 29.981 6h-12a2 2 0 0 0-.378.039c-.05.01-.1.029-.145.042a1.4 1.4 0 0 0-.49.211c-.027.016-.055.025-.081.043h-.008L4.891 14.336A2 2 0 0 0 6 18h10v5.528L8.211 39.106a2 2 0 0 0 2.649 2.7L24 35.549l13.14 6.258a2 2 0 0 0 2.649-2.7L32 23.528V18h10a2 2 0 0 0 1.109-3.664M20 10h8v4h-8Zm-7.394 4L16 11.738V14Zm16.158 12 1.151 2.3L24 31.119 18.085 28.3l1.151-2.3Zm-14.375 9.7 1.911-3.819 3.052 1.453Zm14.263-2.362 3.048-1.457 1.911 3.819ZM28 22h-8v-4h8Zm4-8v-2.263L35.4 14Z"/></svg>`,
  home: `<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M12 3.2 2.5 11.2a1 1 0 0 0 .65 1.76H4.5V20a1 1 0 0 0 1 1H10v-5.2h4V21h4.5a1 1 0 0 0 1-1v-7.04h1.35a1 1 0 0 0 .65-1.76L12 3.2z"/></svg>`,
  heating: `<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M12 22q-3.35 0-5.675-2.325Q4 17.35 4 14q0-2.825 1.675-5.425q1.675-2.6 4.6-4.55q.55-.375 1.138-.038Q12 4.325 12 5v1.3q0 .85.588 1.425q.587.575 1.437.575q.425 0 .813-.187q.387-.188.687-.538q.2-.25.513-.313q.312-.062.587.138Q18.2 8.525 19.1 10.275q.9 1.75.9 3.725q0 3.35-2.325 5.675Q15.35 22 12 22Zm-6-8q0 1.3.525 2.462q.525 1.163 1.5 2.038Q8 18.375 8 18.275v-.225q0-.8.3-1.5t.875-1.275L12 12.5l2.825 2.775q.575.575.875 1.275q.3.7.3 1.5v.225q0 .1-.025.225q.975-.875 1.5-2.038Q18 15.3 18 14q0-1.25-.462-2.363q-.463-1.112-1.338-1.987q-.5.325-1.05.487q-.55.163-1.125.163q-1.55 0-2.687-1.025Q10.2 8.25 10.025 6.75q-1.95 1.65-2.987 3.512Q6 12.125 6 14Zm6 1.3l-1.425 1.4q-.275.275-.425.625q-.15.35-.15.725q0 .8.588 1.375Q11.175 20 12 20t1.413-.575Q14 18.85 14 18.05q0-.4-.15-.738q-.15-.337-.425-.612Z"/></svg>`,
  load: `<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M18 15v-2h2q.425 0 .712.287q.288.288.288.713t-.288.712Q20.425 15 20 15Zm0 4v-2h2q.425 0 .712.288q.288.287.288.712t-.288.712Q20.425 19 20 19Zm-4 1q-.825 0-1.412-.587Q12 18.825 12 18h-2v-4h2q0-.825.588-1.413Q13.175 12 14 12h2q.425 0 .712.287q.288.288.288.713v6q0 .425-.288.712Q16.425 20 16 20Zm-7-3q-1.65 0-2.825-1.175Q3 14.65 3 13q0-1.65 1.175-2.825Q5.35 9 7 9h1.5q.625 0 1.062-.438Q10 8.125 10 7.5t-.438-1.062Q9.125 6 8.5 6H5q-.425 0-.713-.287Q4 5.425 4 5t.287-.713Q4.575 4 5 4h3.5q1.45 0 2.475 1.025Q12 6.05 12 7.5q0 1.45-1.025 2.475Q9.95 11 8.5 11H7q-.825 0-1.412.587Q5 12.175 5 13q0 .825.588 1.412Q6.175 15 7 15h2v2Z"/></svg>`,
};

function overviewRow(label, planned, actual, mask, icon) {
  const full = sumWhere(planned || [], (planned || []).map(() => true));
  const p = sumWhere(planned || [], mask);
  const a = sumWhere(actual || [], mask);
  const diff = a.sum - p.sum;
  const actualText = a.n ? kwh(a.sum) : "–";
  const diffText = a.n ? (diff >= 0 ? "+" : "") + kwh(diff) : "–";
  return {
    missing: a.missing || 0,
    html: `<tr><th scope="row"><span class="row-label">${icon && ROW_ICONS[icon] ? `<span class="row-icon">${ROW_ICONS[icon]}</span>` : ""}${label}</span></th><td>${kwh(full.sum)}</td><td class="elapsed-start">${kwh(p.sum)}</td><td>${actualText}</td><td>${diffText}</td></tr>`,
  };
}

function niceMax(peak) {
  const p = Math.max(peak, 0.1);
  const exp = Math.pow(10, Math.floor(Math.log10(p)));
  const n = p / exp;
  const step = n <= 1 ? 1 : n <= 2 ? 2 : n <= 3 ? 3 : n <= 4 ? 4 : n <= 6 ? 6 : n <= 8 ? 8 : 10;
  return step * exp;
}
function berlinParts(iso) {
  const parts = new Intl.DateTimeFormat("en-GB", { timeZone: state.timeZone, hour: "2-digit", minute: "2-digit", hourCycle: "h23", weekday: "short" }).formatToParts(new Date(iso));
  return {
    hour: Number(parts.find((p) => p.type === "hour").value),
    minute: Number(parts.find((p) => p.type === "minute").value),
    wd: parts.find((p) => p.type === "weekday").value,
  };
}

const MIN_SLOT_PX = 12;

function ensureChartShell(el) {
  if (el.parentElement && el.parentElement.classList.contains("chart-shell")) return el.parentElement;
  const shell = document.createElement("div");
  shell.className = "chart-shell";
  el.parentNode.insertBefore(shell, el);
  shell.appendChild(el);
  return shell;
}

function clearChartChrome(el) {
  const shell = el.parentElement && el.parentElement.classList.contains("chart-shell") ? el.parentElement : null;
  if (shell) {
    const old = shell.querySelector(":scope > .chart-axis-fixed");
    if (old) old.remove();
  }
  el.classList.remove("chart-scroll");
}

function chartDrawWidth(el, n, marginLeft, marginRight) {
  const available = el.clientWidth || 1000;
  const needed = marginLeft + marginRight + Math.max(n, 1) * MIN_SLOT_PX;
  const smallScreen = window.matchMedia("(max-width: 1100px), (orientation: landscape) and (max-height: 500px)").matches;
  if (!smallScreen) return available;
  return Math.max(available, Math.ceil(needed));
}

function presentChart(el, svg, W, H) {
  const shell = ensureChartShell(el);
  const old = shell.querySelector(":scope > .chart-axis-fixed");
  if (old) old.remove();
  const available = el.clientWidth;
  const scroll = W > available + 1;
  el.classList.toggle("chart-scroll", scroll);
  if (!scroll) {
    svg.style.width = "";
    svg.style.height = "";
    svg.style.maxWidth = "";
    return;
  }
  svg.style.width = W + "px";
  svg.style.height = H + "px";
  svg.style.maxWidth = "none";
  const labels = [...svg.querySelectorAll("text.y-tick")];
  const axisW = 48;
  const axis = svgEl("svg", { class: "chart-axis-fixed", viewBox: "0 0 " + axisW + " " + H, "aria-hidden": "true" });
  axis.style.width = axisW + "px";
  axis.style.height = H + "px";
  axis.appendChild(svgEl("rect", { x: 0, y: 0, width: axisW, height: H, fill: "var(--box)" }));
  for (const label of labels) {
    const copy = label.cloneNode(true);
    copy.setAttribute("x", String(axisW - 4));
    copy.removeAttribute("visibility");
    axis.appendChild(copy);
    label.setAttribute("visibility", "hidden");
  }
  shell.appendChild(axis);
}
function chartFrame(el, data, yMin, yMax) {
  const H = el.clientHeight || 280;
  const m = { top: 26, right: 42, bottom: 32, left: 8 };
  const n = data.buckets.length;
  const W = chartDrawWidth(el, n, m.left, m.right);
  const iw = W - m.left - m.right;
  const ih = H - m.top - m.bottom;
  return {
    W, H, m, iw, ih, n,
    x: (i) => m.left + (i + 0.5) * iw / n,
    bw: iw / n,
    y: (v) => m.top + (yMax - v) / (yMax - yMin || 1) * ih,
  };
}
function svgEl(name, attrs, text) {
  const e = document.createElementNS("http://www.w3.org/2000/svg", name);
  for (const [k, v] of Object.entries(attrs)) {
    if ((k === "fill" || k === "stroke") && String(v).startsWith("var(")) e.style.setProperty(k, v);
    else e.setAttribute(k, v);
  }
  if (text != null) e.textContent = text;
  return e;
}
function formatTick(t, span) {
  if (span < 1) return String(Math.round(t * 1000));
  if (span <= 3) return t.toLocaleString("de-DE", { maximumFractionDigits: 1 });
  return String(Math.round(t));
}
function axes(svg, f, data, yMin, yMax, unit, showActualsEnd = true) {
  const span = Math.max(Math.abs(yMin), Math.abs(yMax));
  svg.appendChild(svgEl("text", { class: "y-tick", x: f.W - 4, y: 14, "text-anchor": "end", fill: COLORS.muted, "font-size": 11 }, unit));
  for (let i = 0; i <= 4; i++) {
    const t = yMin + (yMax - yMin) * i / 4;
    const yy = f.y(t);
    svg.appendChild(svgEl("line", { x1: f.m.left, x2: f.m.left + f.iw, y1: yy, y2: yy, stroke: "var(--line)" }));
    svg.appendChild(svgEl("text", { class: "y-tick", x: f.W - 4, y: yy + 4, "text-anchor": "end", fill: COLORS.muted, "font-size": 11 }, formatTick(t, span)));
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
  if (showActualsEnd && data.recordedUntil) {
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
function priceRanges(series, unit) {
  const vals = series.flatMap((s) => s.values.filter((v) => v != null));
  const hi = niceMax(Math.max(0.1, ...vals, 0));
  const loRaw = Math.min(0, ...vals, 0);
  const lo = loRaw < 0 ? -niceMax(-loRaw) : 0;
  return { unit, scaled: series, hi, lo };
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
function lineChart(el, leg, data, series, opts = {}) {
  const { unit, scaled, hi, lo } = opts.unit ? priceRanges(series, opts.unit) : ranges(series);
  const f = chartFrame(el, data, lo, hi);
  el.innerHTML = "";
  const svg = svgEl("svg", { viewBox: `0 0 ${f.W} ${f.H}` });
  el.appendChild(svg);
  axes(svg, f, data, lo, hi, unit, opts.showActualsEnd !== false);
  for (const s of scaled) {
    if (s.area) {
      svg.appendChild(svgEl("path", { d: stepAreaPath(s.values, f), fill: s.color, "fill-opacity": s.areaOpacity ?? 0.25, stroke: "none" }));
    }
    const path = svgEl("path", { d: stepPath(s.values, f), fill: "none", stroke: s.color, "stroke-width": 2, "stroke-linejoin": "round", "stroke-linecap": "round" });
    if (s.dash) path.setAttribute("stroke-dasharray", "5 4");
    svg.appendChild(path);
  }
  legend(leg, series);
  hover(el, svg, f, data, series, opts.format);
  presentChart(el, svg, f.W, f.H);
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
  presentChart(el, svg, f.W, f.H);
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
  const H = el.clientHeight || 190;
  const m = { top: 22, right: 42, bottom: 30, left: 8 };
  const W = chartDrawWidth(el, data.buckets.length, m.left, m.right);
  const iw = W - m.left - m.right;
  const ih = H - m.top - m.bottom;
  const x = (t) => m.left + (Math.min(end, Math.max(start, t)) - start) / (end - start) * iw;
  const y = (v) => m.top + (100 - v) / 100 * ih;
  el.innerHTML = "";
  const svg = svgEl("svg", { viewBox: `0 0 ${W} ${H}` });
  el.appendChild(svg);
  svg.appendChild(svgEl("text", { class: "y-tick", x: W - 4, y: 14, "text-anchor": "end", fill: COLORS.muted, "font-size": 11 }, "%"));
  for (const t of [0, 25, 50, 75, 100]) {
    svg.appendChild(svgEl("line", { x1: m.left, x2: m.left + iw, y1: y(t), y2: y(t), stroke: "#93949e", "stroke-opacity": 0.18 }));
    svg.appendChild(svgEl("text", { class: "y-tick", x: W - 4, y: y(t) + 4, "text-anchor": "end", fill: COLORS.muted, "font-size": 11 }, String(t)));
  }
  data.buckets.forEach((b) => {
    const p = berlinParts(b.start);
    if (p.minute === 0 && p.hour % 4 === 0) {
      svg.appendChild(svgEl("text", { x: x(new Date(b.start).getTime()), y: H - 8, "text-anchor": "middle", fill: COLORS.muted, "font-size": 11 }, p.hour === 0 ? "0 " + p.wd : String(p.hour)));
    }
  });
  if (data.recordedUntil) {
    const until = new Date(data.recordedUntil).getTime();
    if (until > start && until < end) {
      const xx = x(until);
      svg.appendChild(svgEl("line", { x1: xx, x2: xx, y1: m.top, y2: m.top + ih, stroke: COLORS.muted, "stroke-dasharray": "3 3", "stroke-opacity": 0.8 }));
      svg.appendChild(svgEl("text", { x: xx + 4, y: m.top + 10, fill: COLORS.muted, "font-size": 10 }, "actuals end"));
    }
  }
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
  const socAt = (pts, t0, t1) => {
    let before = null;
    let inside = null;
    for (const [t, v] of pts) {
      if (t <= t0) before = v;
      else if (t < t1) { if (inside == null) inside = v; }
      else break;
    }
    return before != null ? before : inside;
  };
  const bucketSoc = (pts) => data.buckets.map((b) => {
    if (!pts.length) return null;
    const t0 = new Date(b.start).getTime();
    const t1 = new Date(b.end).getTime();
    const drawnUntil = pts[pts.length - 1][0] + 15 * 60 * 1000;
    if (t0 >= drawnUntil || t1 <= pts[0][0]) return null;
    return socAt(pts, t0, t1);
  });
  series[0].values = bucketSoc(plan);
  series[1].values = bucketSoc(act);
  const n = data.buckets.length;
  hover(el, svg, { W, m, ih, n, bw: iw / n, x: (i) => m.left + (i + 0.5) * iw / n }, data, series, (v) => {
    if (v == null || Number.isNaN(v)) return "–";
    return v.toLocaleString("de-DE", { maximumFractionDigits: 1 }) + "\u00a0%";
  });
  presentChart(el, svg, W, H);
}
function hideHoverCards() {
  const tip = $("tip");
  if (tip) tip.hidden = true;
  document.querySelectorAll(".hover-line").forEach((line) => line.setAttribute("visibility", "hidden"));
}
window.addEventListener("scroll", hideHoverCards, { passive: true, capture: true });
document.addEventListener("touchstart", () => hideHoverCards(), { passive: true, capture: true });

function hover(el, svg, f, data, series, format) {
  const tip = $("tip");
  const line = svgEl("line", { class: "hover-line", stroke: COLORS.muted, "stroke-opacity": 0.45, y1: f.m.top, y2: f.m.top + f.ih, visibility: "hidden" });
  svg.appendChild(line);
  const showAt = (clientX, clientY, touch) => {
    const rect = svg.getBoundingClientRect();
    const px = (clientX - rect.left) * (f.W / rect.width);
    let i = Math.floor((px - f.m.left) / f.bw);
    i = Math.max(0, Math.min(f.n - 1, i));
    line.setAttribute("x1", f.x(i));
    line.setAttribute("x2", f.x(i));
    line.setAttribute("visibility", "visible");
    const b = data.buckets[i];
    const fmt = format || power;
    const rows = series.map((s) => `<tr><td>${escapeHtml(s.name)}</td><td class="n">${fmt(s.values[i])}</td></tr>`).join("");
    tip.innerHTML = `<div class="h">${dayLabel(b.start)} ${hhmm(b.start)}–${hhmm(b.end)}</div><table>${rows}</table>`;
    tip.hidden = false;
    const tipW = tip.offsetWidth || 220;
    const tipH = tip.offsetHeight || 80;
    let left = touch ? clientX - tipW / 2 : clientX + 14;
    let top = touch ? clientY - tipH - 56 : clientY + 14;
    if (touch && top < 8) top = clientY + 56;
    left = Math.max(8, Math.min(window.innerWidth - tipW - 8, left));
    top = Math.max(8, Math.min(window.innerHeight - tipH - 8, top));
    tip.style.left = left + "px";
    tip.style.top = top + "px";
  };
  const hide = () => { line.setAttribute("visibility", "hidden"); tip.hidden = true; };
  // Use pointer events, not mousemove. iOS Safari sends mouse events after a touch,
  // and those never get a mouseleave, which left the hover card stuck on screen.
  svg.addEventListener("pointermove", (ev) => {
    if (ev.pointerType !== "mouse") return;
    showAt(ev.clientX, ev.clientY, false);
  });
  svg.addEventListener("pointerleave", (ev) => {
    if (ev.pointerType !== "mouse") return;
    hide();
  });

  let holdTimer = null;
  let inspecting = false;
  let pointerId = null;
  let startX = 0;
  let startY = 0;
  let lastX = 0;
  let lastY = 0;
  const clearHold = () => { clearTimeout(holdTimer); holdTimer = null; };
  svg.addEventListener("pointerdown", (ev) => {
    if (ev.pointerType === "mouse") return;
    hideHoverCards();
    pointerId = ev.pointerId;
    startX = lastX = ev.clientX;
    startY = lastY = ev.clientY;
    inspecting = false;
    clearHold();
    holdTimer = setTimeout(() => {
      inspecting = true;
      try { svg.setPointerCapture(pointerId); } catch (err) {}
      showAt(lastX, lastY, true);
    }, 350);
  });
  svg.addEventListener("pointermove", (ev) => {
    if (ev.pointerType === "mouse") return;
    lastX = ev.clientX;
    lastY = ev.clientY;
    if (!inspecting) {
      if (Math.hypot(ev.clientX - startX, ev.clientY - startY) > 10) clearHold();
      return;
    }
    showAt(ev.clientX, ev.clientY, true);
  });
  const endTouch = (ev) => {
    if (ev.pointerType === "mouse") return;
    clearHold();
    if (!inspecting) return;
    inspecting = false;
    hide();
  };
  svg.addEventListener("pointerup", endTouch);
  svg.addEventListener("pointercancel", endTouch);
  svg.addEventListener("touchmove", (ev) => {
    if (inspecting) ev.preventDefault();
  }, { passive: false });
}
$("day").addEventListener("change", () => { fillSnaps($("day").value); loadCompare($("snap").value); });
$("snap").addEventListener("change", () => loadCompare($("snap").value));
$("prev").addEventListener("click", () => step(-1));
$("next").addEventListener("click", () => step(1));
$("prev-hour").addEventListener("click", () => stepByTime(-1, 60 * 60 * 1000));
$("next-hour").addEventListener("click", () => stepByTime(1, 60 * 60 * 1000));
$("prev-day").addEventListener("click", () => stepByDay(-1));
$("next-day").addEventListener("click", () => stepByDay(1));

function showSnapshot(s) {
  if (!s) return;
  $("day").value = s.day;
  fillSnaps(s.day, s.id);
  loadCompare(s.id);
}

function step(dir) {
  const ids = state.snapshots.map((s) => s.id);
  const i = ids.indexOf(state.current);
  const j = Math.max(0, Math.min(ids.length - 1, i + dir));
  showSnapshot(state.snapshots[j]);
}

function snapshotTime(s) {
  return new Date(s.capturedAt || 0).getTime();
}

function stepByTime(dir, delta) {
  const current = state.snapshots.find((s) => s.id === state.current);
  if (!current) return;
  const target = snapshotTime(current) + dir * delta;
  const candidates = state.snapshots.filter((s) => dir < 0 ? snapshotTime(s) < snapshotTime(current) : snapshotTime(s) > snapshotTime(current));
  if (!candidates.length) return;
  let best = candidates[0];
  for (const s of candidates) {
    if (Math.abs(snapshotTime(s) - target) < Math.abs(snapshotTime(best) - target)) best = s;
  }
  showSnapshot(best);
}

function dayKey(iso) {
  return new Date(iso).toLocaleDateString("en-CA", { timeZone: state.timeZone });
}

function stepByDay(dir) {
  const current = state.snapshots.find((s) => s.id === state.current);
  if (!current) return;
  const days = [...new Set(state.snapshots.map((s) => s.day))].sort();
  const i = days.indexOf(current.day);
  const nextDay = days[i + dir];
  if (!nextDay) return;
  const clock = hhmm(current.capturedAt);
  const sameDay = state.snapshots.filter((s) => s.day === nextDay);
  let best = sameDay[0];
  for (const s of sameDay) {
    if (Math.abs(minutesOf(hhmm(s.capturedAt)) - minutesOf(clock)) < Math.abs(minutesOf(hhmm(best.capturedAt)) - minutesOf(clock))) best = s;
  }
  showSnapshot(best);
}

function minutesOf(hm) {
  const [h, m] = String(hm).split(":").map(Number);
  return (h || 0) * 60 + (m || 0);
}
window.addEventListener("resize", () => { if (state.current) loadCompare(state.current); });
window.matchMedia("(max-width: 359px)").addEventListener("change", () => {
  const day = $("day").value;
  const days = [...new Set(state.snapshots.map((s) => s.day))];
  $("day").innerHTML = days.map((d) => `<option value="${d}">${dayOptionLabel(d)}</option>`).join("");
  if (day) $("day").value = day;
});

async function loadVersion() {
  try {
    const res = await fetch("api/status");
    const data = await res.json();
    if (data.version) $("version").textContent = data.version;
    if (data.timezone) state.timeZone = data.timezone;
    if (data.githubRepo) {
      const repo = data.githubRepo.replace(/\/$/, "");
      $("issue-link").href = repo + "/issues/new/choose";
      $("docs-link").href = repo;
    }
  } catch (err) {
    /* keep the version and timezone already in the page */
  }
}
loadVersion().then(loadSnapshots);

const THEME_KEY = "optimizer-plan-view-theme";
const THEME_ORDER = ["auto", "light", "dark"];
function readTheme() {
  try {
    const saved = localStorage.getItem(THEME_KEY);
    if (THEME_ORDER.includes(saved)) return saved;
  } catch (err) {}
  return "auto";
}
function applyTheme(theme) {
  const root = document.documentElement;
  root.classList.toggle("light", theme === "light");
  root.classList.toggle("dark", theme === "dark");
  const button = $("theme-toggle");
  if (!button) return;
  button.dataset.theme = theme;
  const label = theme === "auto" ? "Appearance: system" : theme === "light" ? "Appearance: light" : "Appearance: dark";
  button.title = label;
  button.setAttribute("aria-label", label);
}
applyTheme(readTheme());
$("theme-toggle").addEventListener("click", () => {
  const next = THEME_ORDER[(THEME_ORDER.indexOf(readTheme()) + 1) % THEME_ORDER.length];
  try { localStorage.setItem(THEME_KEY, next); } catch (err) {}
  applyTheme(next);
});
