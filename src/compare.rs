use std::collections::{BTreeMap, HashMap};
use std::fs;

use chrono::{DateTime, Duration};
use chrono_tz::Tz;
use regex::Regex;
use serde_json::{json, Value};

use crate::archive::{
    fetch_history, minute_snapshot_time_for, read_minute_snapshot, read_snapshot, snap_re, AppState,
};
use crate::jsonutil::{as_f64, as_f64_or, as_str_or_empty, is_truthy};
use crate::timeutil::{floor_quarter, isoformat, isoformat_auto, isoformat_fixed, overlap_seconds, parse_in_tz, parse_time};

const QUARTER_SECS: f64 = 900.0;

#[derive(Clone, Debug)]
struct Slot {
    start: DateTime<Tz>,
    end: DateTime<Tz>,
}

#[derive(Clone, Debug)]
struct BatteryPlan {
    index: usize,
    kind: String,
    title: String,
    capacity_wh: Option<f64>,
    capacity_kwh: Option<f64>,
    initial_wh: Option<Value>,
    plan_goals: Value,
    charge: Vec<Value>,
    discharge: Vec<Value>,
    soc: Vec<Value>,
}

#[derive(Clone, Debug)]
struct Plan {
    updated: Value,
    status: Value,
    slots: Vec<Slot>,
    ft: Vec<Value>,
    gt: Vec<Value>,
    price: Vec<Value>,
    feed_in_price: Vec<Value>,
    demand_details: Vec<Value>,
    grid_import: Vec<Value>,
    grid_export: Vec<Value>,
    batteries: Vec<BatteryPlan>,
    strategy: Value,
}

fn values_list(value: Option<&Value>) -> Vec<Value> {
    value.and_then(Value::as_array).cloned().unwrap_or_default()
}

fn build_plan(snap: &Value, tz: Tz) -> Plan {
    let empty = json!({});
    let plan = if is_truthy(snap.get("optimizerPlan")) {
        snap.get("optimizerPlan").unwrap()
    } else {
        &empty
    };
    let req = if is_truthy(plan.get("req")) { plan.get("req").unwrap() } else { &empty };
    let res = if is_truthy(plan.get("res")) { plan.get("res").unwrap() } else { &empty };
    let det = if is_truthy(plan.get("details")) { plan.get("details").unwrap() } else { &empty };
    let stamps = values_list(det.get("timestamp"));
    let tsr = if is_truthy(req.get("time_series")) { req.get("time_series").unwrap() } else { &empty };
    let dts = values_list(tsr.get("dt"));
    let n = stamps.len().min(dts.len());
    let mut slots = Vec::new();
    for i in 0..n {
        let Some(raw) = stamps[i].as_str() else { continue };
        let Some(start) = parse_in_tz(raw, tz) else { continue };
        let dt = as_f64(Some(&dts[i])).unwrap_or(0.0);
        let end = start + Duration::milliseconds((dt * 1000.0).round() as i64);
        slots.push(Slot { start, end });
    }

    let details = {
        let from_details = det.get("batteryDetails");
        if is_truthy(from_details) {
            values_list(from_details)
        } else {
            values_list(snap.get("optimizerBatteries"))
        }
    };
    let resb = values_list(res.get("batteries"));
    let reqb = values_list(req.get("batteries"));
    let mut batteries = Vec::new();
    for (i, b) in resb.iter().enumerate() {
        let d = details.get(i).cloned().unwrap_or_else(|| json!({}));
        let r = reqb.get(i).cloned().unwrap_or_else(|| json!({}));
        let mut cap_wh = None;
        if is_truthy(d.get("capacity")) {
            cap_wh = as_f64(d.get("capacity")).map(|v| v * 1000.0);
        } else if is_truthy(r.get("s_max")) {
            cap_wh = as_f64(r.get("s_max"));
        }
        let kind = if is_truthy(d.get("type")) {
            d.get("type").and_then(Value::as_str).unwrap_or("unknown").to_string()
        } else if as_f64_or(r.get("d_max"), 0.0) > 0.0 {
            "battery".into()
        } else {
            "unknown".into()
        };
        let title = if is_truthy(d.get("title")) {
            d.get("title").and_then(Value::as_str).unwrap_or("").to_string()
        } else if is_truthy(d.get("name")) {
            d.get("name").and_then(Value::as_str).unwrap_or("").to_string()
        } else {
            format!("battery {i}")
        };
        batteries.push(BatteryPlan {
            index: i,
            kind,
            title,
            capacity_wh: cap_wh,
            capacity_kwh: cap_wh.map(|v| v / 1000.0),
            initial_wh: r.get("s_initial").cloned(),
            plan_goals: if is_truthy(d.get("planGoals")) {
                d.get("planGoals").cloned().unwrap()
            } else {
                json!([])
            },
            charge: values_list(b.get("charging_power")),
            discharge: values_list(b.get("discharging_power")),
            soc: values_list(b.get("state_of_charge")),
        });
    }

    let price = {
        let p_n = tsr.get("p_N");
        if is_truthy(p_n) {
            values_list(p_n)
        } else {
            values_list(tsr.get("pN"))
        }
    };
    let feed_in = {
        let p_e = tsr.get("p_E");
        if is_truthy(p_e) {
            values_list(p_e)
        } else {
            values_list(tsr.get("pE"))
        }
    };

    Plan {
        updated: plan.get("updated").cloned().unwrap_or(Value::Null),
        status: res.get("status").cloned().unwrap_or(Value::Null),
        slots,
        ft: values_list(tsr.get("ft")),
        gt: values_list(tsr.get("gt")),
        price,
        feed_in_price: feed_in,
        demand_details: values_list(det.get("demandDetails")),
        grid_import: values_list(res.get("grid_import")),
        grid_export: values_list(res.get("grid_export")),
        batteries,
        strategy: req.get("strategy").cloned().unwrap_or(Value::Null),
    }
}

fn series_slots(history: &[Value], group: &str, title: Option<&str>) -> Vec<Value> {
    let mut out = Vec::new();
    for series in history {
        if series.get("group").and_then(Value::as_str) != Some(group) {
            continue;
        }
        if let Some(title) = title {
            if as_str_or_empty(series.get("title")) != title {
                continue;
            }
        }
        if let Some(data) = series.get("data").and_then(Value::as_array) {
            out.extend(data.iter().cloned());
        }
    }
    out
}

fn sum_energy_slots(slots: &[Value]) -> Vec<Value> {
    let mut by_start: HashMap<String, Value> = HashMap::new();
    let mut order = Vec::new();
    for slot in slots {
        let key = slot.get("start").map(|v| v.to_string()).unwrap_or_else(|| "null".into());
        // Use the raw start string when present so grouping matches Python dict keys.
        let key = slot
            .get("start")
            .and_then(Value::as_str)
            .map(str::to_string)
            .unwrap_or(key);
        if !by_start.contains_key(&key) {
            by_start.insert(key.clone(), slot.clone());
            order.push(key);
            continue;
        }
        let cur = by_start.get_mut(&key).unwrap();
        for field in ["energy", "returnEnergy"] {
            if slot.get(field).map(Value::is_null).unwrap_or(true) {
                continue;
            }
            let add = as_f64(slot.get(field)).unwrap_or(0.0);
            let current = as_f64_or(cur.get(field), 0.0);
            cur[field] = json!(current + add);
        }
    }
    order.into_iter().filter_map(|k| by_start.remove(&k)).collect()
}

fn add_buckets(a: Option<&[Value]>, b: Option<&[Value]>) -> Option<Vec<Value>> {
    match (a, b) {
        (None, None) => None,
        (None, Some(b)) => Some(b.to_vec()),
        (Some(a), None) => Some(a.to_vec()),
        (Some(a), Some(b)) => {
            let n = a.len().min(b.len());
            let mut out = Vec::with_capacity(n);
            for i in 0..n {
                if a[i].is_null() && b[i].is_null() {
                    out.push(Value::Null);
                } else {
                    out.push(json!(as_f64_or(Some(&a[i]), 0.0) + as_f64_or(Some(&b[i]), 0.0)));
                }
            }
            Some(out)
        }
    }
}

fn weighted_soc(devices: &[Value], key: &str) -> Vec<Value> {
    let present: Vec<&Value> = devices.iter().filter(|d| is_truthy(d.get(key))).collect();
    if present.len() <= 1 {
        return present
            .first()
            .and_then(|d| d.get(key))
            .and_then(Value::as_array)
            .cloned()
            .unwrap_or_default();
    }
    let mut weights = Vec::new();
    for d in &present {
        let cap = as_f64_or(d.get("capacityWh"), 0.0);
        weights.push(if cap != 0.0 { cap } else { 1.0 });
    }
    let mut by_time: BTreeMap<String, (f64, f64)> = BTreeMap::new();
    for (d, w) in present.iter().zip(weights) {
        if let Some(points) = d.get(key).and_then(Value::as_array) {
            for point in points {
                let Some(pair) = point.as_array() else { continue };
                if pair.len() < 2 {
                    continue;
                }
                let stamp = pair[0].as_str().unwrap_or("").to_string();
                let value = as_f64(Some(&pair[1])).unwrap_or(0.0);
                let slot = by_time.entry(stamp).or_insert((0.0, 0.0));
                slot.0 += value * w;
                slot.1 += w;
            }
        }
    }
    by_time
        .into_iter()
        .map(|(stamp, (sum, w))| json!([stamp, sum / w]))
        .collect()
}

fn soc_points_actual(slots: &[Value], tz: Tz) -> Vec<Value> {
    let mut pts = Vec::new();
    for slot in slots {
        if slot.get("socTemp").map(Value::is_null).unwrap_or(true) {
            continue;
        }
        let Some(start) = slot.get("start").and_then(Value::as_str) else { continue };
        let stamp = parse_time(start)
            .map(isoformat_fixed)
            .or_else(|| parse_in_tz(start, tz).map(isoformat_auto))
            .unwrap_or_else(|| start.to_string());
        pts.push(json!([stamp, as_f64(slot.get("socTemp")).unwrap_or(0.0)]));
    }
    pts
}

fn battery_actual_soc(history: &[Value], batteries: &[Value], tz: Tz) -> Vec<Value> {
    let series: Vec<&Value> = history
        .iter()
        .filter(|s| s.get("group").and_then(Value::as_str) == Some("battery"))
        .collect();
    if series.len() <= 1 {
        return series
            .first()
            .map(|s| soc_points_actual(&values_list(s.get("data")), tz))
            .unwrap_or_default();
    }
    let mut caps = HashMap::new();
    for b in batteries {
        for key in ["title", "name"] {
            if let Some(name) = b.get(key).and_then(Value::as_str) {
                if !name.is_empty() {
                    if let Some(cap) = as_f64(b.get("capacityWh")) {
                        if cap != 0.0 {
                            caps.insert(name.to_string(), cap);
                        }
                    }
                }
            }
        }
    }
    let mut by_time: BTreeMap<String, (f64, f64)> = BTreeMap::new();
    for s in series {
        let w = caps.get(as_str_or_empty(s.get("title"))).copied().unwrap_or(1.0);
        for point in soc_points_actual(&values_list(s.get("data")), tz) {
            let Some(pair) = point.as_array() else { continue };
            let stamp = pair[0].as_str().unwrap_or("").to_string();
            let value = as_f64(Some(&pair[1])).unwrap_or(0.0);
            let slot = by_time.entry(stamp).or_insert((0.0, 0.0));
            slot.0 += value * w;
            slot.1 += w;
        }
    }
    by_time
        .into_iter()
        .map(|(stamp, (sum, w))| json!([stamp, sum / w]))
        .collect()
}

fn aggregate_devices(devices: &[Value], kind: &str) -> Option<Value> {
    let group: Vec<&Value> = devices.iter().filter(|d| d.get("type").and_then(Value::as_str) == Some(kind)).collect();
    if group.len() <= 1 {
        return group.first().map(|d| (*d).clone());
    }
    let mut merged = group[0].clone();
    let title = group
        .iter()
        .map(|d| as_str_or_empty(d.get("title")).to_string())
        .collect::<Vec<_>>()
        .join(", ");
    merged["title"] = json!(title);
    let cap: f64 = group.iter().map(|d| as_f64_or(d.get("capacityWh"), 0.0)).sum();
    merged["capacityWh"] = if cap == 0.0 { Value::Null } else { json!(cap) };
    merged["capacityKWh"] = if cap == 0.0 { Value::Null } else { json!(cap / 1000.0) };
    for field in ["plannedNetWh", "plannedChargeWh", "plannedDischargeWh"] {
        let mut acc: Option<Vec<Value>> = None;
        let mut seen = false;
        for d in &group {
            if d.get(field).is_none() {
                continue;
            }
            seen = true;
            let next = d.get(field).and_then(Value::as_array).map(Vec::as_slice);
            acc = add_buckets(acc.as_deref(), next);
        }
        if seen {
            merged[field] = json!(acc.unwrap_or_default());
        }
    }
    if kind != "battery" {
        for field in ["actualNetWh", "actualChargeWh", "actualDischargeWh"] {
            let mut acc: Option<Vec<Value>> = None;
            let mut seen = false;
            for d in &group {
                if d.get(field).is_none() {
                    continue;
                }
                seen = true;
                let next = d.get(field).and_then(Value::as_array).map(Vec::as_slice);
                acc = add_buckets(acc.as_deref(), next);
            }
            if seen {
                merged[field] = json!(acc.unwrap_or_default());
            }
        }
    }
    let group_owned: Vec<Value> = group.iter().map(|d| (*d).clone()).collect();
    merged["plannedSoc"] = json!(weighted_soc(&group_owned, "plannedSoc"));
    if kind != "battery" {
        merged["actualSoc"] = json!(weighted_soc(&group_owned, "actualSoc"));
    }
    Some(merged)
}

fn match_loadpoint<'a>(history: &'a [Value], battery_title: &str) -> (Option<&'a Value>, Option<&'static str>) {
    let lps: Vec<&Value> = history
        .iter()
        .filter(|s| s.get("group").and_then(Value::as_str) == Some("loadpoint"))
        .collect();
    let re = Regex::new(r"\s*\([^)]*\)\s*$").unwrap();
    let prefix = re.replace(battery_title, "").trim().to_string();
    for s in &lps {
        if !prefix.is_empty() && as_str_or_empty(s.get("title")).trim() == prefix {
            return (Some(*s), Some("title"));
        }
    }
    let usable: Vec<&Value> = lps.iter().copied().filter(|s| !is_truthy(s.get("isTemp"))).collect();
    if usable.len() == 1 && lps.len() == 1 {
        return (Some(usable[0]), Some("only loadpoint"));
    }
    (None, None)
}

fn bucketize_rate(plan: &Plan, buckets: &[Slot], values: &[Value]) -> Vec<Value> {
    let mut weighted = vec![0.0; buckets.len()];
    let mut weight = vec![0.0; buckets.len()];
    if buckets.is_empty() {
        return Vec::new();
    }
    let origin = buckets[0].start;
    for (i, slot) in plan.slots.iter().enumerate() {
        if i >= values.len() || values[i].is_null() {
            continue;
        }
        let mut j = ((slot.start - origin).num_milliseconds() as f64 / 1000.0 / QUARTER_SECS).floor() as i64;
        if j < 0 {
            j = 0;
        }
        let mut j = j as usize;
        while j < buckets.len() && buckets[j].end <= slot.start {
            j += 1;
        }
        while j < buckets.len() && buckets[j].start < slot.end {
            let ov = overlap_seconds(slot.start, slot.end, buckets[j].start, buckets[j].end);
            if ov > 0.0 {
                weighted[j] += as_f64(Some(&values[i])).unwrap_or(0.0) * ov;
                weight[j] += ov;
            }
            j += 1;
        }
    }
    (0..buckets.len())
        .map(|j| {
            if weight[j] <= 0.0 {
                Value::Null
            } else {
                json!(weighted[j] / weight[j])
            }
        })
        .collect()
}

fn bucketize_plan(plan: &Plan, buckets: &[Slot], values: &[Value]) -> Vec<Value> {
    let mut res = vec![0.0; buckets.len()];
    if buckets.is_empty() {
        return Vec::new();
    }
    let origin = buckets[0].start;
    for (i, slot) in plan.slots.iter().enumerate() {
        if i >= values.len() || values[i].is_null() {
            continue;
        }
        let dur = (slot.end - slot.start).num_milliseconds() as f64 / 1000.0;
        if dur <= 0.0 {
            continue;
        }
        let mut j = ((slot.start - origin).num_milliseconds() as f64 / 1000.0 / QUARTER_SECS).floor() as i64;
        if j < 0 {
            j = 0;
        }
        let mut j = j as usize;
        while j < buckets.len() && buckets[j].end <= slot.start {
            j += 1;
        }
        while j < buckets.len() && buckets[j].start < slot.end {
            let ov = overlap_seconds(slot.start, slot.end, buckets[j].start, buckets[j].end);
            if ov > 0.0 {
                res[j] += as_f64(Some(&values[i])).unwrap_or(0.0) * ov / dur;
            }
            j += 1;
        }
    }
    res.into_iter().map(|v| json!(v)).collect()
}

fn actual_buckets(
    buckets: &[Slot],
    slots: &[Value],
    key: &str,
    plan_start: DateTime<Tz>,
    plan_end: DateTime<Tz>,
    tz: Tz,
) -> Vec<Value> {
    let mut by_start: HashMap<i64, &Value> = HashMap::new();
    for slot in slots {
        let Some(start) = slot.get("start").and_then(Value::as_str) else { continue };
        let Some(parsed) = parse_in_tz(start, tz) else { continue };
        by_start.insert(parsed.timestamp(), slot);
    }
    let mut out = Vec::new();
    for bucket in buckets {
        match by_start.get(&bucket.start.timestamp()) {
            Some(slot) if !slot.get(key).map(Value::is_null).unwrap_or(true) => {
                out.push(json!(as_f64(slot.get(key)).unwrap_or(0.0) * 1000.0));
            }
            _ => out.push(Value::Null),
        }
    }
    for (j, bucket) in buckets.iter().enumerate() {
        if out[j].is_null() {
            continue;
        }
        let full = (bucket.end - bucket.start).num_milliseconds() as f64 / 1000.0;
        let cover = overlap_seconds(plan_start, plan_end, bucket.start, bucket.end);
        if cover < full - 1.0 {
            let current = as_f64(Some(&out[j])).unwrap_or(0.0);
            out[j] = json!(current * cover / full);
        }
    }
    out
}

fn charge_or_zero(values: &[Value], i: usize) -> f64 {
    if i >= values.len() || values[i].is_null() {
        0.0
    } else {
        as_f64(Some(&values[i])).unwrap_or(0.0)
    }
}

pub fn compare_snapshot(state: &AppState, sid: &str, minute: bool) -> Result<Value, String> {
    let snap = if minute {
        read_minute_snapshot(state, sid)?
    } else {
        read_snapshot(state, sid)?
    };
    Ok(compare_with_history(state, sid, &snap))
}

fn compare_with_history(state: &AppState, sid: &str, snap: &Value) -> Value {
    let tz = state.cfg.tz;
    let plan = build_plan(snap, tz);
    let mut notes = Vec::new();
    if plan.slots.is_empty() {
        return json!({
            "id": sid,
            "error": "snapshot has no optimizer plan slots",
            "snapshot": {
                "capturedAt": snap.get("capturedAt").cloned().unwrap_or(Value::Null),
                "errors": snap.get("errors").cloned().unwrap_or(Value::Null),
            }
        });
    }
    let pstart = plan.slots[0].start;
    let pend = plan.slots.last().unwrap().end;
    let mut buckets = Vec::new();
    let mut t = floor_quarter(pstart);
    while t < pend {
        buckets.push(Slot {
            start: t,
            end: t + Duration::minutes(15),
        });
        t = t + Duration::minutes(15);
    }
    let hist_from = buckets[0].start;
    let hist_to = buckets.last().unwrap().end;
    let (history, hsrc, herr) = fetch_history(&state.cfg, hist_from, hist_to);
    if let Some(err) = &herr {
        notes.push(format!("Actuals unavailable: evcc history could not be read ({err})."));
    }

    let planned_price = bucketize_rate(&plan, &buckets, &plan.price)
        .into_iter()
        .map(|v| if v.is_null() { v } else { json!(as_f64(Some(&v)).unwrap_or(0.0) * 100000.0) })
        .collect::<Vec<_>>();
    let planned_feed = bucketize_rate(&plan, &buckets, &plan.feed_in_price)
        .into_iter()
        .map(|v| if v.is_null() { v } else { json!(as_f64(Some(&v)).unwrap_or(0.0) * 100000.0) })
        .collect::<Vec<_>>();
    let planned = json!({
        "solar": bucketize_plan(&plan, &buckets, &plan.ft),
        "home": bucketize_plan(&plan, &buckets, &plan.gt),
        "gridImport": bucketize_plan(&plan, &buckets, &plan.grid_import),
        "gridExport": bucketize_plan(&plan, &buckets, &plan.grid_export),
        "priceCt": planned_price,
        "feedInPriceCt": planned_feed,
    });
    let actual = json!({
        "solar": actual_buckets(&buckets, &sum_energy_slots(&series_slots(&history, "pv", None)), "energy", pstart, pend, tz),
        "home": actual_buckets(&buckets, &series_slots(&history, "home", None), "energy", pstart, pend, tz),
        "gridImport": actual_buckets(&buckets, &series_slots(&history, "grid", None), "energy", pstart, pend, tz),
        "gridExport": actual_buckets(&buckets, &series_slots(&history, "grid", None), "returnEnergy", pstart, pend, tz),
    });

    let mut devices = Vec::new();
    for b in &plan.batteries {
        let mut net_plan = Vec::new();
        for i in 0..plan.slots.len() {
            net_plan.push(json!(charge_or_zero(&b.charge, i) - charge_or_zero(&b.discharge, i)));
        }
        let mut soc = Vec::new();
        if let (Some(initial), Some(cap)) = (&b.initial_wh, b.capacity_wh) {
            if !initial.is_null() && cap != 0.0 {
                soc.push(json!([isoformat_auto(pstart), 100.0 * as_f64(Some(initial)).unwrap_or(0.0) / cap]));
            }
        }
        for (i, slot) in plan.slots.iter().enumerate() {
            if i < b.soc.len() {
                if let Some(cap) = b.capacity_wh {
                    if cap != 0.0 {
                        soc.push(json!([
                            isoformat_auto(slot.end),
                            100.0 * as_f64(Some(&b.soc[i])).unwrap_or(0.0) / cap
                        ]));
                    }
                }
            }
        }
        let mut dev = json!({
            "index": b.index,
            "type": b.kind,
            "title": b.title,
            "capacityKWh": b.capacity_kwh,
            "planGoals": b.plan_goals,
            "plannedNetWh": bucketize_plan(&plan, &buckets, &net_plan),
            "plannedChargeWh": bucketize_plan(&plan, &buckets, &b.charge),
            "plannedDischargeWh": bucketize_plan(&plan, &buckets, &b.discharge),
            "plannedSoc": soc,
        });
        if b.kind == "vehicle" {
            let (lp, how) = match_loadpoint(&history, &b.title);
            if lp.is_none() {
                dev["actualNetWh"] = json!(vec![Value::Null; buckets.len()]);
                dev["actualSoc"] = json!([]);
                dev["actualSource"] = Value::Null;
                notes.push(format!("No loadpoint history series could be matched to {}.", b.title));
            } else {
                let lp = lp.unwrap();
                let data = values_list(lp.get("data"));
                let charged = actual_buckets(&buckets, &data, "energy", pstart, pend, tz);
                let returned = actual_buckets(&buckets, &data, "returnEnergy", pstart, pend, tz);
                let actual_net: Vec<Value> = charged
                    .iter()
                    .zip(returned.iter())
                    .map(|(c, r)| {
                        if c.is_null() {
                            Value::Null
                        } else {
                            json!(as_f64(Some(c)).unwrap_or(0.0) - as_f64_or(Some(r), 0.0))
                        }
                    })
                    .collect();
                dev["actualNetWh"] = json!(actual_net);
                dev["actualChargeWh"] = json!(charged);
                dev["actualSoc"] = json!(soc_points_actual(&data, tz));
                dev["actualSource"] = json!(format!(
                    "loadpoint \"{}\" ({})",
                    as_str_or_empty(lp.get("title")),
                    how.unwrap_or("")
                ));
            }
            if b.discharge.iter().any(|x| as_f64_or(Some(x), 0.0) > 1.0) {
                notes.push(format!(
                    "{}: the plan contains vehicle discharging, which is shown as negative power.",
                    b.title
                ));
            }
        } else {
            let bs = sum_energy_slots(&series_slots(&history, "battery", None));
            if bs.is_empty() {
                dev["actualNetWh"] = json!(vec![Value::Null; buckets.len()]);
                dev["actualSoc"] = json!([]);
                dev["actualSource"] = Value::Null;
                if herr.is_none() {
                    notes.push("No battery series in evcc history.".into());
                }
            } else {
                let ch = actual_buckets(&buckets, &bs, "energy", pstart, pend, tz);
                let dis = actual_buckets(&buckets, &bs, "returnEnergy", pstart, pend, tz);
                let actual_net: Vec<Value> = ch
                    .iter()
                    .zip(dis.iter())
                    .map(|(c, d)| {
                        if c.is_null() {
                            Value::Null
                        } else {
                            json!(as_f64(Some(c)).unwrap_or(0.0) - as_f64_or(Some(d), 0.0))
                        }
                    })
                    .collect();
                dev["actualChargeWh"] = json!(ch);
                dev["actualDischargeWh"] = json!(dis);
                dev["actualNetWh"] = json!(actual_net);
                dev["actualSoc"] = json!(soc_points_actual(&bs, tz));
                let mut titles: Vec<String> = history
                    .iter()
                    .filter(|s| s.get("group").and_then(Value::as_str) == Some("battery"))
                    .map(|s| as_str_or_empty(s.get("title")).to_string())
                    .collect();
                titles.sort();
                titles.dedup();
                let joined = titles.iter().map(|x| format!("\"{x}\"")).collect::<Vec<_>>().join(", ");
                dev["actualSource"] = json!(format!("battery {joined}"));
            }
        }
        devices.push(dev);
    }

    let mut recorded_until: Option<DateTime<Tz>> = None;
    for group in ["pv", "grid", "loadpoint"] {
        for slot in series_slots(&history, group, None) {
            let Some(end) = slot.get("end").and_then(Value::as_str) else { continue };
            let Some(parsed) = parse_in_tz(end, tz) else { continue };
            if recorded_until.map(|cur| parsed > cur).unwrap_or(true) {
                recorded_until = Some(parsed);
            }
        }
    }

    let mut out_buckets = Vec::new();
    for bucket in &buckets {
        let cover = overlap_seconds(pstart, pend, bucket.start, bucket.end);
        let bucket_seconds = (bucket.end - bucket.start).num_milliseconds() as f64 / 1000.0;
        out_buckets.push(json!({
            "start": isoformat_auto(bucket.start),
            "end": isoformat_auto(bucket.end),
            "planSeconds": cover,
            "bucketSeconds": bucket_seconds,
            "partial": cover < bucket_seconds - 1.0,
        }));
    }
    if out_buckets.first().and_then(|b| b.get("partial")).and_then(Value::as_bool) == Some(true) {
        notes.push(format!(
            "The plan starts inside a quarter hour ({}). For that first bucket the planned energy covers only the part after the plan start, while the recorded energy for that quarter hour is scaled to the same part, assuming even power within it.",
            pstart.format("%H:%M:%S")
        ));
    }

    let batteries: Vec<Value> = devices.iter().filter(|d| d.get("type").and_then(Value::as_str) == Some("battery")).cloned().collect();
    let mut aggregated = Vec::new();
    if let Some(mut battery) = aggregate_devices(&devices, "battery") {
        let battery_series = history.iter().filter(|s| s.get("group").and_then(Value::as_str) == Some("battery")).count();
        if battery_series > 1 {
            battery["actualSoc"] = json!(battery_actual_soc(&history, &batteries, tz));
        }
        aggregated.push(battery);
    }
    if let Some(vehicle) = aggregate_devices(&devices, "vehicle") {
        aggregated.push(vehicle);
    }
    for d in &devices {
        let kind = d.get("type").and_then(Value::as_str).unwrap_or("");
        if kind != "battery" && kind != "vehicle" {
            aggregated.push(d.clone());
        }
    }

    let mut demands = Vec::new();
    for detail in &plan.demand_details {
        let kind = detail.get("type").and_then(Value::as_str).unwrap_or("");
        if kind != "heating" && kind != "unmodelled" {
            continue;
        }
        let title = as_str_or_empty(detail.get("title")).trim().to_string();
        let planned_values = bucketize_plan(&plan, &buckets, &values_list(detail.get("values")));
        let matched = history.iter().find(|s| {
            s.get("group").and_then(Value::as_str) == Some("loadpoint")
                && as_str_or_empty(s.get("title")).trim() == title
        });
        let actual_values = if let Some(matched) = matched {
            actual_buckets(&buckets, &values_list(matched.get("data")), "energy", pstart, pend, tz)
        } else {
            vec![Value::Null; buckets.len()]
        };
        demands.push(json!({
            "type": kind,
            "title": title,
            "plannedWh": planned_values,
            "actualWh": actual_values,
        }));
    }

    let mut keys: Vec<String> = snap.as_object().map(|o| o.keys().cloned().collect()).unwrap_or_default();
    keys.sort();

    json!({
        "id": sid,
        "demands": demands,
        "capturedAt": snap.get("capturedAt").cloned().unwrap_or(Value::Null),
        "planUpdated": plan.updated,
        "status": plan.status,
        "strategy": plan.strategy,
        "window": {"start": isoformat_auto(pstart), "end": isoformat_auto(pend)},
        "recordedUntil": recorded_until.map(isoformat_auto),
        "historySource": hsrc,
        "historyError": herr,
        "buckets": out_buckets,
        "planned": planned,
        "actual": actual,
        "devices": aggregated,
        "notes": notes,
        "snapshotKeys": keys,
    })
}

struct RollPlan {
    id: String,
    captured: DateTime<Tz>,
    plan: Plan,
}

fn minute_plans_for_roll(state: &AppState) -> Vec<RollPlan> {
    let mut out = Vec::new();
    let root = state.minute_archive_dir();
    if !state.cfg.minute_archive_enabled || !root.is_dir() {
        return out;
    }
    let re = snap_re();
    let mut days: Vec<_> = fs::read_dir(&root).map(|d| d.flatten().collect()).unwrap_or_default();
    days.sort_by_key(|e| e.file_name());
    for day in days {
        let ddir = day.path();
        if !ddir.is_dir() {
            continue;
        }
        let day_name = day.file_name().to_string_lossy().to_string();
        if crate::timeutil::date_from_folder(&day_name).is_none() {
            continue;
        }
        let mut files: Vec<_> = fs::read_dir(&ddir).map(|d| d.flatten().collect()).unwrap_or_default();
        files.sort_by_key(|e| e.file_name());
        for file in files {
            let name = file.file_name().to_string_lossy().to_string();
            let rel = format!("{day_name}/{name}");
            if !re.is_match(&rel) {
                continue;
            }
            let path = ddir.join(&name);
            let Some(captured) = minute_snapshot_time_for(&path, &day_name, &name, state.cfg.tz) else {
                continue;
            };
            let Ok(snap) = read_minute_snapshot(state, &rel) else {
                continue;
            };
            let plan = build_plan(&snap, state.cfg.tz);
            if plan.slots.is_empty() {
                continue;
            }
            out.push(RollPlan {
                id: format!("minute/{rel}"),
                captured,
                plan,
            });
        }
    }
    out.sort_by_key(|item| item.captured);
    out
}

fn plan_covers_bucket(plan: &Plan, bucket: &Slot) -> bool {
    plan.slots
        .iter()
        .any(|slot| overlap_seconds(slot.start, slot.end, bucket.start, bucket.end) > 0.0)
}

fn slice_value(plan: &Plan, bucket: &Slot, values: &[Value]) -> Value {
    if !plan_covers_bucket(plan, bucket) {
        return Value::Null;
    }
    let got = bucketize_plan(plan, std::slice::from_ref(bucket), values);
    got.into_iter().next().unwrap_or(Value::Null)
}

pub fn rolled_minute_compare(state: &AppState, day_text: Option<&str>) -> Result<Value, String> {
    let tz = state.cfg.tz;
    let plans = minute_plans_for_roll(state);
    let day = if let Some(text) = day_text.filter(|s| !s.is_empty()) {
        chrono::NaiveDate::parse_from_str(text, "%Y-%m-%d").map_err(|_| "invalid day".to_string())?
    } else if let Some(last) = plans.last() {
        last.captured.date_naive()
    } else {
        crate::timeutil::now_tz(tz).date_naive()
    };
    let day_start = crate::timeutil::midnight(tz, day);
    let day_end = day_start + Duration::days(1);
    let mut buckets = Vec::new();
    let mut t = day_start;
    while t < day_end {
        buckets.push(Slot {
            start: t,
            end: t + Duration::minutes(15),
        });
        t = t + Duration::minutes(15);
    }

    let mut chosen: Vec<Option<usize>> = Vec::new();
    for bucket in &buckets {
        let mut pick = None;
        for (idx, item) in plans.iter().enumerate() {
            if item.captured < bucket.start {
                pick = Some(idx);
            } else {
                break;
            }
        }
        chosen.push(pick);
    }

    let (history, hsrc, herr) = fetch_history(&state.cfg, day_start, day_end);
    let mut notes = Vec::new();
    if let Some(err) = &herr {
        notes.push(format!("Actuals unavailable: evcc history could not be read ({err})."));
    }

    let mut planned_solar = Vec::new();
    let mut planned_home = Vec::new();
    let mut planned_in = Vec::new();
    let mut planned_out = Vec::new();
    let mut sources = Vec::new();
    let mut missing = 0u64;
    for (bucket, pick) in buckets.iter().zip(chosen.iter()) {
        if pick.is_none() {
            planned_solar.push(Value::Null);
            planned_home.push(Value::Null);
            planned_in.push(Value::Null);
            planned_out.push(Value::Null);
            missing += 1;
            sources.push(json!({
                "start": isoformat_auto(bucket.start),
                "id": Value::Null,
                "capturedAt": Value::Null,
            }));
            continue;
        }
        let item = &plans[pick.unwrap()];
        planned_solar.push(slice_value(&item.plan, bucket, &item.plan.ft));
        planned_home.push(slice_value(&item.plan, bucket, &item.plan.gt));
        planned_in.push(slice_value(&item.plan, bucket, &item.plan.grid_import));
        planned_out.push(slice_value(&item.plan, bucket, &item.plan.grid_export));
        sources.push(json!({
            "start": isoformat_auto(bucket.start),
            "id": item.id,
            "capturedAt": isoformat(item.captured),
            "planUpdated": item.plan.updated,
        }));
    }

    let actual = json!({
        "solar": actual_buckets(&buckets, &sum_energy_slots(&series_slots(&history, "pv", None)), "energy", day_start, day_end, tz),
        "home": actual_buckets(&buckets, &series_slots(&history, "home", None), "energy", day_start, day_end, tz),
        "gridImport": actual_buckets(&buckets, &series_slots(&history, "grid", None), "energy", day_start, day_end, tz),
        "gridExport": actual_buckets(&buckets, &series_slots(&history, "grid", None), "returnEnergy", day_start, day_end, tz),
    });

    let mut kinds = Vec::new();
    for pick in &chosen {
        let Some(idx) = pick else { continue };
        for b in &plans[*idx].plan.batteries {
            if (b.kind == "battery" || b.kind == "vehicle") && !kinds.iter().any(|k| k == &b.kind) {
                kinds.push(b.kind.clone());
            }
        }
    }
    if !kinds.iter().any(|k| k == "vehicle") && !series_slots(&history, "loadpoint", None).is_empty() {
        kinds.push("vehicle".into());
    }
    if !kinds.iter().any(|k| k == "battery") && !series_slots(&history, "battery", None).is_empty() {
        kinds.push("battery".into());
    }

    let mut devices = Vec::new();
    for kind in kinds {
        let mut planned_net = Vec::new();
        let mut planned_charge = Vec::new();
        let mut planned_discharge = Vec::new();
        for (bucket, pick) in buckets.iter().zip(chosen.iter()) {
            let Some(idx) = pick else {
                planned_net.push(Value::Null);
                planned_charge.push(Value::Null);
                planned_discharge.push(Value::Null);
                continue;
            };
            let plan = &plans[*idx].plan;
            if !plan_covers_bucket(plan, bucket) {
                planned_net.push(Value::Null);
                planned_charge.push(Value::Null);
                planned_discharge.push(Value::Null);
                continue;
            }
            let group: Vec<&BatteryPlan> = plan.batteries.iter().filter(|b| b.kind == kind).collect();
            if group.is_empty() {
                planned_net.push(Value::Null);
                planned_charge.push(Value::Null);
                planned_discharge.push(Value::Null);
                continue;
            }
            let mut charge = 0.0;
            let mut discharge = 0.0;
            for b in group {
                let c = slice_value(plan, bucket, &b.charge);
                let d = slice_value(plan, bucket, &b.discharge);
                charge += as_f64_or(Some(&c), 0.0);
                discharge += as_f64_or(Some(&d), 0.0);
            }
            planned_charge.push(json!(charge));
            planned_discharge.push(json!(discharge));
            planned_net.push(json!(charge - discharge));
        }
        let mut dev = json!({
            "type": kind,
            "title": if kind == "battery" { "battery" } else { "car" },
            "plannedNetWh": planned_net,
            "plannedChargeWh": planned_charge,
            "plannedDischargeWh": planned_discharge,
        });
        if kind == "vehicle" {
            let summed = sum_energy_slots(&series_slots(&history, "loadpoint", None));
            let charged = if summed.is_empty() {
                vec![Value::Null; buckets.len()]
            } else {
                actual_buckets(&buckets, &summed, "energy", day_start, day_end, tz)
            };
            let returned = if summed.is_empty() {
                vec![Value::Null; buckets.len()]
            } else {
                actual_buckets(&buckets, &summed, "returnEnergy", day_start, day_end, tz)
            };
            let actual_net: Vec<Value> = charged
                .iter()
                .zip(returned.iter())
                .map(|(c, r)| {
                    if c.is_null() {
                        Value::Null
                    } else {
                        json!(as_f64(Some(c)).unwrap_or(0.0) - as_f64_or(Some(r), 0.0))
                    }
                })
                .collect();
            dev["actualChargeWh"] = json!(charged);
            dev["actualNetWh"] = json!(actual_net);
        } else {
            let bs = sum_energy_slots(&series_slots(&history, "battery", None));
            if bs.is_empty() {
                dev["actualNetWh"] = json!(vec![Value::Null; buckets.len()]);
                dev["actualChargeWh"] = json!(vec![Value::Null; buckets.len()]);
                dev["actualDischargeWh"] = json!(vec![Value::Null; buckets.len()]);
            } else {
                let ch = actual_buckets(&buckets, &bs, "energy", day_start, day_end, tz);
                let dis = actual_buckets(&buckets, &bs, "returnEnergy", day_start, day_end, tz);
                let actual_net: Vec<Value> = ch
                    .iter()
                    .zip(dis.iter())
                    .map(|(c, d)| {
                        if c.is_null() {
                            Value::Null
                        } else {
                            json!(as_f64(Some(c)).unwrap_or(0.0) - as_f64_or(Some(d), 0.0))
                        }
                    })
                    .collect();
                dev["actualChargeWh"] = json!(ch);
                dev["actualDischargeWh"] = json!(dis);
                dev["actualNetWh"] = json!(actual_net);
            }
        }
        devices.push(dev);
    }

    let mut recorded_until: Option<DateTime<Tz>> = None;
    for group in ["pv", "grid", "loadpoint"] {
        for slot in series_slots(&history, group, None) {
            let Some(end) = slot.get("end").and_then(Value::as_str) else { continue };
            let Some(parsed) = parse_in_tz(end, tz) else { continue };
            if recorded_until.map(|cur| parsed > cur).unwrap_or(true) {
                recorded_until = Some(parsed);
            }
        }
    }
    if missing > 0 {
        notes.push("Intervals with no minute plan saved before they started have no planned slice.".into());
    }
    let mut days: Vec<String> = plans.iter().map(|p| p.captured.date_naive().to_string()).collect();
    days.sort();
    days.dedup();

    let mut out_buckets = Vec::new();
    for (bucket, src) in buckets.iter().zip(sources.iter()) {
        out_buckets.push(json!({
            "start": isoformat_auto(bucket.start),
            "end": isoformat_auto(bucket.end),
            "planSeconds": QUARTER_SECS,
            "bucketSeconds": QUARTER_SECS,
            "partial": false,
            "sourceId": src.get("id").cloned().unwrap_or(Value::Null),
            "sourceCapturedAt": src.get("capturedAt").cloned().unwrap_or(Value::Null),
        }));
    }

    Ok(json!({
        "day": day.to_string(),
        "days": days,
        "window": {"start": isoformat_auto(day_start), "end": isoformat_auto(day_end)},
        "recordedUntil": recorded_until.map(isoformat_auto),
        "historySource": hsrc,
        "historyError": herr,
        "buckets": out_buckets,
        "planned": {
            "solar": planned_solar,
            "home": planned_home,
            "gridImport": planned_in,
            "gridExport": planned_out,
        },
        "actual": actual,
        "devices": devices,
        "sources": sources,
        "notes": notes,
        "missingPlanIntervals": missing,
    }))
}
