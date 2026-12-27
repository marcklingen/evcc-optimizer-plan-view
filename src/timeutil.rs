use chrono::{DateTime, Datelike, Duration, LocalResult, NaiveDate, NaiveDateTime, NaiveTime, TimeZone, Timelike};
use chrono_tz::Tz;

pub fn parse_time(raw: &str) -> Option<DateTime<chrono::FixedOffset>> {
    let text = raw.replace('Z', "+00:00");
    DateTime::parse_from_rfc3339(&text)
        .or_else(|_| DateTime::parse_from_str(&text, "%Y-%m-%dT%H:%M:%S%.f%z"))
        .or_else(|_| DateTime::parse_from_str(&text, "%Y-%m-%dT%H:%M:%S%z"))
        .or_else(|_| DateTime::parse_from_str(&text, "%Y-%m-%d %H:%M:%S%.f%z"))
        .ok()
}

pub fn parse_in_tz(raw: &str, tz: Tz) -> Option<DateTime<Tz>> {
    if let Some(parsed) = parse_time(raw) {
        return Some(parsed.with_timezone(&tz));
    }
    let naive = NaiveDateTime::parse_from_str(raw, "%Y-%m-%dT%H:%M:%S%.f")
        .or_else(|_| NaiveDateTime::parse_from_str(raw, "%Y-%m-%dT%H:%M:%S"))
        .or_else(|_| NaiveDateTime::parse_from_str(raw, "%Y-%m-%d %H:%M:%S%.f"))
        .or_else(|_| NaiveDateTime::parse_from_str(raw, "%Y-%m-%d %H:%M:%S"))
        .ok()?;
    localize(tz, naive)
}

pub fn localize(tz: Tz, naive: NaiveDateTime) -> Option<DateTime<Tz>> {
    match tz.from_local_datetime(&naive) {
        LocalResult::Single(dt) => Some(dt),
        LocalResult::Ambiguous(earliest, _) => Some(earliest),
        LocalResult::None => tz.from_local_datetime(&(naive + Duration::hours(1))).earliest(),
    }
}

pub fn now_tz(tz: Tz) -> DateTime<Tz> {
    tz.from_utc_datetime(&chrono::Utc::now().naive_utc())
}

pub fn isoformat(dt: DateTime<Tz>) -> String {
    dt.format("%Y-%m-%dT%H:%M:%S%:z").to_string()
}

pub fn isoformat_auto(dt: DateTime<Tz>) -> String {
    if dt.timestamp_subsec_micros() == 0 {
        isoformat(dt)
    } else {
        dt.format("%Y-%m-%dT%H:%M:%S%.6f%:z").to_string()
    }
}

pub fn isoformat_fixed(dt: DateTime<chrono::FixedOffset>) -> String {
    if dt.timestamp_subsec_micros() == 0 {
        dt.format("%Y-%m-%dT%H:%M:%S%:z").to_string()
    } else {
        dt.format("%Y-%m-%dT%H:%M:%S%.6f%:z").to_string()
    }
}

pub fn midnight(tz: Tz, date: NaiveDate) -> DateTime<Tz> {
    localize(tz, date.and_time(NaiveTime::from_hms_opt(0, 0, 0).unwrap()))
        .unwrap_or_else(|| tz.from_utc_datetime(&date.and_hms_opt(0, 0, 0).unwrap()))
}

pub fn floor_quarter(t: DateTime<Tz>) -> DateTime<Tz> {
    let local = t;
    let minute = local.minute() - local.minute() % 15;
    let naive = local
        .date_naive()
        .and_hms_opt(local.hour(), minute, 0)
        .unwrap();
    localize(local.timezone(), naive).unwrap_or(local)
}

pub fn overlap_seconds(a0: DateTime<Tz>, a1: DateTime<Tz>, b0: DateTime<Tz>, b1: DateTime<Tz>) -> f64 {
    let start = a0.max(b0);
    let end = a1.min(b1);
    ((end - start).num_milliseconds() as f64 / 1000.0).max(0.0)
}

pub fn date_from_folder(name: &str) -> Option<NaiveDate> {
    NaiveDate::parse_from_str(name, "%Y-%m-%d").ok()
}

pub fn ymd(dt: DateTime<Tz>) -> String {
    format!("{:04}-{:02}-{:02}", dt.year(), dt.month(), dt.day())
}

pub fn hms_compact(dt: DateTime<Tz>) -> String {
    format!("{:02}{:02}{:02}", dt.hour(), dt.minute(), dt.second())
}
