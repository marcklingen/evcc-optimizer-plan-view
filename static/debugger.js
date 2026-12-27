const COLORS = {
  solarPlan: "#ffcc00",
  solarActual: "#0fde41",
  battery: "#0ba631",
  batteryActual: "var(--battery-actual)",
  car: "var(--car)",
  carActual: "var(--car-actual)",
  grid: "var(--evcc-grid)",
  gridPlan: "var(--grid-plan)",
  home: "var(--home)",
  homePlan: "var(--home-plan)",
  muted: "var(--muted)",
};
const state = { timeZone: "Europe/Berlin", data: null, choices: [] };
const $ = (id) => document.getElementById(id);

function hhmm(iso) {
  return new Date(iso).toLocaleTimeString("de-DE", { timeZone: state.timeZone, hour: "2-digit", minute: "2-digit" });
}
function fmtTime(iso, opts = {}) {
  return new Date(iso).toLocaleString("de-DE", { timeZone: state.timeZone, ...opts });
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
function net(a, b) {
  if (a == null && b == null) return null;
  return (a || 0) - (b || 0);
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
function berlinParts(iso) {
  const parts = new Intl.DateTimeFormat("en-GB", { timeZone: state.timeZone, hour: "2-digit", minute: "2-digit", hourCycle: "h23", weekday: "short" }).formatToParts(new Date(iso));
  return {
    hour: Number(parts.find((p) => p.type === "hour").value),
    minute: Number(parts.find((p) => p.type === "minute").value),
    wd: parts.find((p) => p.type === "weekday").value,
  };
}
function niceMax(peak) {
  const p = Math.max(peak, 0.1);
  const exp = Math.pow(10, Math.floor(Math.log10(p)));
  const n = p / exp;
  const step = n <= 1 ? 1 : n <= 2 ? 2 : n <= 3 ? 3 : n <= 4 ? 4 : n <= 6 ? 6 : n <= 8 ? 8 : 10;
  return step * exp;
}

function seriesFrom(data) {
  const n = data.buckets.length;
  const kw = (arr) => (arr || Array(n).fill(null)).map((v, i) => toKW(v, data.buckets[i]));
  const battery = (data.devices || []).find((d) => d.type === "battery");
  const car = (data.devices || []).find((d) => d.type === "vehicle");
  const bars = [];
  bars.push({
    key: "home",
    name: "Home",
    planColor: COLORS.homePlan,
    actualColor: COLORS.home,
    plan: kw(data.planned.home),
    actual: kw(data.actual.home),
  });
  for (const demand of data.demands || []) {
    bars.push({
      key: "demand",
      name: demand.title || (demand.type === "heating" ? "Heating" : "Other load"),
      planColor: COLORS.homePlan,
      actualColor: COLORS.home,
      plan: kw(demand.plannedWh),
      actual: kw(demand.actualWh),
    });
  }
  if (car) {
    bars.push({
      key: "car",
      name: "Car",
      planColor: COLORS.car,
      actualColor: COLORS.carActual,
      plan: kw(car.plannedNetWh),
      actual: kw(car.actualNetWh),
    });
  }
  if (battery) {
    bars.push({
      key: "battery",
      name: "Battery",
      planColor: COLORS.battery,
      actualColor: COLORS.batteryActual,
      plan: kw(battery.plannedNetWh),
      actual: kw(battery.actualNetWh),
    });
  }
  const lines = [
    {
      key: "solar",
      name: "Solar",
      planColor: COLORS.solarPlan,
      actualColor: COLORS.solarActual,
      plan: kw(data.planned.solar),
      actual: kw(data.actual.solar),
    },
    {
      key: "grid",
      name: "Grid",
      planColor: COLORS.gridPlan,
      actualColor: COLORS.grid,
      plan: data.buckets.map((_, i) => {
        const v = net(data.planned.gridImport[i], data.planned.gridExport[i]);
        return toKW(v, data.buckets[i]);
      }),
      actual: data.buckets.map((_, i) => {
        if (data.actual.gridImport[i] == null && data.actual.gridExport[i] == null) return null;
        return toKW(net(data.actual.gridImport[i], data.actual.gridExport[i]), data.buckets[i]);
      }),
    },
  ];
  return { bars, lines };
}

function stackExtent(bars, which) {
  let hi = 0, lo = 0;
  const n = bars[0] ? bars[0][which].length : 0;
  for (let i = 0; i < n; i++) {
    let pos = 0, neg = 0;
    for (const b of bars) {
      const v = b[which][i];
      if (v == null || v === 0) continue;
      if (v > 0) pos += v;
      else neg += v;
    }
    hi = Math.max(hi, pos);
    lo = Math.min(lo, neg);
  }
  return { hi, lo };
}

function scaleOf(model) {
  const planBars = stackExtent(model.bars, "plan");
  const actBars = stackExtent(model.bars, "actual");
  const lineVals = model.lines.flatMap((s) => s.plan.concat(s.actual)).filter((v) => v != null);
  const peak = Math.max(0.05, planBars.hi, actBars.hi, -planBars.lo, -actBars.lo, ...lineVals.map(Math.abs));
  const unit = peak < 1 ? "W" : "kW";
  const scale = unit === "W" ? 1000 : 1;
  const scaledBars = model.bars.map((b) => ({
    ...b,
    plan: b.plan.map((v) => v == null ? null : v * scale),
    actual: b.actual.map((v) => v == null ? null : v * scale),
  }));
  const scaledLines = model.lines.map((s) => ({
    ...s,
    plan: s.plan.map((v) => v == null ? null : v * scale),
    actual: s.actual.map((v) => v == null ? null : v * scale),
  }));
  const hiSrc = Math.max(0.001, planBars.hi * scale, actBars.hi * scale, ...lineVals.map((v) => v * scale), 0);
  const loSrc = Math.min(0, planBars.lo * scale, actBars.lo * scale, ...lineVals.map((v) => v * scale));
  return {
    unit,
    bars: scaledBars,
    lines: scaledLines,
    hi: niceMax(hiSrc),
    lo: loSrc < 0 ? -niceMax(-loSrc) : 0,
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
  const H = el.clientHeight || 340;
  const m = { top: 26, right: 46, bottom: 32, left: 8 };
  const n = data.buckets.length;
  const W = chartDrawWidth(el, n, m.left, m.right);
  const iw = W - m.left - m.right;
  const ih = H - m.top - m.bottom;
  return {
    W, H, m, iw, ih, n,
    x: (i) => m.left + (i + 0.5) * iw / n,
    bw: iw / Math.max(n, 1),
    y: (v) => m.top + (yMax - v) / (yMax - yMin || 1) * ih,
  };
}
function formatTick(t, span) {
  if (span < 1) return String(Math.round(t * 1000));
  if (span <= 3) return t.toLocaleString("de-DE", { maximumFractionDigits: 1 });
  return String(Math.round(t));
}
function axes(svg, f, data, yMin, yMax, unit) {
  const span = Math.max(Math.abs(yMin), Math.abs(yMax));
  svg.appendChild(svgEl("text", { class: "y-tick", x: f.W - 4, y: 14, "text-anchor": "end", fill: COLORS.muted, "font-size": 11 }, unit));
  for (let i = 0; i <= 4; i++) {
    const t = yMin + (yMax - yMin) * i / 4;
    const yy = f.y(t);
    svg.appendChild(svgEl("line", { x1: f.m.left, x2: f.m.left + f.iw, y1: yy, y2: yy, stroke: "var(--line)" }));
    svg.appendChild(svgEl("text", { class: "y-tick", x: f.W - 4, y: yy + 4, "text-anchor": "end", fill: COLORS.muted, "font-size": 11 }, formatTick(t, span)));
  }
  if (yMin < 0 && yMax > 0) {
    const yy = f.y(0);
    svg.appendChild(svgEl("line", { x1: f.m.left, x2: f.m.left + f.iw, y1: yy, y2: yy, stroke: COLORS.muted, "stroke-opacity": 0.55 }));
  }
  const hours = f.n > 48 ? 4 : 2;
  data.buckets.forEach((b, i) => {
    const p = berlinParts(b.start);
    if (p.minute !== 0 || p.hour % hours !== 0) return;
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

function segments(bars, which, i) {
  let pos = 0, neg = 0;
  const segs = [];
  for (const b of bars) {
    const v = b[which][i];
    if (v == null || v === 0) continue;
    const color = which === "plan" ? b.planColor : b.actualColor;
    if (v > 0) {
      segs.push({ from: pos, to: pos + v, color });
      pos += v;
    } else {
      segs.push({ from: neg, to: neg + v, color });
      neg += v;
    }
  }
  return segs;
}

function drawStack(svg, f, bars, which, i, x, w, opacity) {
  for (const seg of segments(bars, which, i)) {
    const y0 = f.y(seg.from);
    const y1 = f.y(seg.to);
    svg.appendChild(svgEl("rect", {
      x: x.toFixed(2),
      y: Math.min(y0, y1).toFixed(2),
      width: Math.max(1, w).toFixed(2),
      height: Math.max(0.8, Math.abs(y1 - y0)).toFixed(2),
      fill: seg.color,
      opacity,
    }));
  }
}

function stepPath(values, f, x0fn, x1fn) {
  let d = "", pen = false, prevY = 0;
  values.forEach((v, i) => {
    if (v == null) { pen = false; return; }
    const x0 = x0fn(i), x1 = x1fn(i), y = f.y(v);
    if (!pen) d += "M" + x0.toFixed(1) + " " + y.toFixed(1) + " ";
    else d += "L" + x0.toFixed(1) + " " + prevY.toFixed(1) + " L" + x0.toFixed(1) + " " + y.toFixed(1) + " ";
    d += "L" + x1.toFixed(1) + " " + y.toFixed(1) + " ";
    prevY = y;
    pen = true;
  });
  return d;
}
function fullSlot(f) {
  return {
    x0: (i) => f.m.left + i * f.bw,
    x1: (i) => f.m.left + (i + 1) * f.bw,
  };
}
function drawLine(svg, values, f, color, dash, slot) {
  const path = svgEl("path", {
    d: stepPath(values, f, slot.x0, slot.x1),
    fill: "none",
    stroke: color,
    "stroke-width": 2,
    "stroke-linejoin": "round",
    "stroke-linecap": "round",
  });
  if (dash) path.setAttribute("stroke-dasharray", "5 4");
  svg.appendChild(path);
}

function legend(el, items) {
  el.innerHTML = items.map((s) => {
    const cls = s.kind === "line" ? (s.dash ? "dash" : "line") : "";
    const style = s.dash ? "color:" + s.color : "background:" + s.color + ";opacity:" + (s.opacity ?? 1);
    return "<span><i class=\"" + cls + "\" style=\"" + style + "\"></i>" + escapeHtml(s.name) + "</span>";
  }).join("");
}

function legendItems(model, mode) {
  const items = [];
  for (const line of model.lines) {
    if (mode !== "actual") items.push({ name: line.name + " plan", color: line.planColor, kind: "line", dash: true });
    if (mode !== "plan") items.push({ name: line.name + " recorded", color: line.actualColor, kind: "line" });
  }
  for (const bar of model.bars) {
    if (mode !== "actual") items.push({ name: bar.name + " plan", color: bar.planColor, opacity: 0.4 });
    if (mode !== "plan") items.push({ name: bar.name + " recorded", color: bar.actualColor, opacity: 1 });
  }
  return items;
}

function powerText(kw) {
  if (kw == null || Number.isNaN(kw)) return "–";
  const w = kw * 1000;
  if (Math.abs(w) < 1000) return Math.round(w).toLocaleString("de-DE") + " W";
  return kw.toLocaleString("de-DE", { minimumFractionDigits: 1, maximumFractionDigits: 1 }) + " kW";
}

function attachHover(el, svg, f, data, model) {
  svg.addEventListener("pointermove", (ev) => {
    const rect = svg.getBoundingClientRect();
    const x = (ev.clientX - rect.left) * (f.W / rect.width);
    const i = Math.floor((x - f.m.left) / f.bw);
    if (i < 0 || i >= f.n) { $("tip").hidden = true; return; }
    const b = data.buckets[i];
    const rows = [];
    for (const line of model.lines) {
      rows.push([line.name + " plan", powerText(line.plan[i])]);
      rows.push([line.name + " recorded", powerText(line.actual[i])]);
    }
    for (const bar of model.bars) {
      rows.push([bar.name + " plan", powerText(bar.plan[i])]);
      rows.push([bar.name + " recorded", powerText(bar.actual[i])]);
    }
    const tip = $("tip");
    tip.hidden = false;
    tip.innerHTML = "<div class=\"h\">" + escapeHtml(hhmm(b.start) + "–" + hhmm(b.end)) + "</div><table>" +
      rows.map((r) => "<tr><td>" + escapeHtml(r[0]) + "</td><td class=\"n\">" + r[1] + "</td></tr>").join("") +
      "</table>";
    const tw = tip.offsetWidth, th = tip.offsetHeight;
    let left = ev.clientX + 14;
    let top = ev.clientY + 14;
    if (left + tw > window.innerWidth - 8) left = ev.clientX - tw - 14;
    if (top + th > window.innerHeight - 8) top = ev.clientY - th - 14;
    tip.style.left = left + "px";
    tip.style.top = top + "px";
  });
  svg.addEventListener("pointerleave", () => { $("tip").hidden = true; });
}

function prepare(el, data, scaled) {
  const f = chartFrame(el, data, scaled.lo, scaled.hi);
  el.innerHTML = "";
  const svg = svgEl("svg", { viewBox: "0 0 " + f.W + " " + f.H });
  el.appendChild(svg);
  axes(svg, f, data, scaled.lo, scaled.hi, scaled.unit);
  return { f, svg };
}

function drawPairs(el, leg, data, model, scaled) {
  const { f, svg } = prepare(el, data, scaled);
  for (let i = 0; i < f.n; i++) {
    const left = f.m.left + i * f.bw;
    const half = f.bw * 0.42;
    const gap = f.bw * 0.04;
    drawStack(svg, f, scaled.bars, "plan", i, left + gap, half, 0.45);
    drawStack(svg, f, scaled.bars, "actual", i, left + f.bw - gap - half, half, 0.95);
  }
  const slot = fullSlot(f);
  for (const line of scaled.lines) {
    drawLine(svg, line.plan, f, line.planColor, true, slot);
    drawLine(svg, line.actual, f, line.actualColor, false, slot);
  }
  legend(leg, legendItems(model, "both"));
  attachHover(el, svg, f, data, model);
  presentChart(el, svg, f.W, f.H);
}

function render(data) {
  state.data = data;
  const model = seriesFrom(data);
  const scaled = scaleOf(model);
  drawPairs($("chart-pairs"), $("legend-pairs"), data, model, scaled);

  const missing = data.missingPlanIntervals || 0;
  let source = "Each 15-minute plan slice is the last minute plan saved before that interval started.";
  if (missing) source += " Intervals with no such minute plan have no planned slice.";
  $("source").textContent = source;
  $("meta").innerHTML =
    "Rolled forecast for " + escapeHtml(data.day || "") +
    (data.recordedUntil ? " · actuals recorded until " + hhmm(data.recordedUntil) : " · no actuals recorded yet") +
    (data.historyError ? " · actuals unavailable" : "");
}

async function fetchJson(url) {
  const res = await fetch(url);
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || res.statusText);
  return data;
}

function fillDays(days, selected) {
  const sel = $("day");
  if (!sel) return;
  if (!days || days.length < 2) {
    sel.hidden = true;
    sel.innerHTML = "";
    return;
  }
  sel.hidden = false;
  sel.innerHTML = days.map((d) => "<option value=\"" + escapeHtml(d) + "\">" + escapeHtml(d) + "</option>").join("");
  if (selected) sel.value = selected;
}

async function loadRolled(day) {
  const url = "api/minute/rolled" + (day ? "?day=" + encodeURIComponent(day) : "");
  const data = await fetchJson(url);
  if (data.error) throw new Error(data.error);
  fillDays(data.days || [], data.day);
  render(data);
}

async function start() {
  try {
    const status = await fetchJson("api/status");
    if (status.version) $("version").textContent = status.version;
    if (status.timezone) state.timeZone = status.timezone;
  } catch (err) {}
  const want = new URLSearchParams(location.search).get("day");
  await loadRolled(want);
}

if ($("day")) {
  $("day").addEventListener("change", async () => {
    await loadRolled($("day").value);
  });
}
window.addEventListener("resize", () => { if (state.data) render(state.data); });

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

start().catch((err) => {
  $("source").textContent = "Could not load debugger data: " + err.message;
});
