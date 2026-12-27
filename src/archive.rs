use std::fs::{self, File, OpenOptions};
use std::io::{Read, Write};
use std::os::unix::io::AsRawFd;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use chrono::{DateTime, Duration as ChronoDuration, NaiveDate};
use chrono_tz::Tz;
use flate2::read::GzDecoder;
use flate2::write::GzEncoder;
use flate2::Compression;
use regex::Regex;
use serde_json::{json, Value};

use crate::config::Config;
use crate::jsonutil::is_truthy;
use crate::timeutil::{
    date_from_folder, hms_compact, isoformat, now_tz, parse_in_tz, ymd,
};

pub const GITHUB_REPO: &str = "https://github.com/marcklingen/evcc-optimizer-plan-view";
pub const MINUTE_SUBDIR: &str = "minute";

#[derive(Clone, Debug, Default)]
pub struct ArchiveStatus {
    pub last_run: Option<String>,
    pub last_file: Option<String>,
    pub last_errors: Option<Vec<String>>,
    pub runs: u64,
    pub next_run: Option<String>,
    pub pruned_days: u64,
}

#[derive(Clone, Debug, Default)]
pub struct MinuteStatus {
    pub last_run: Option<String>,
    pub last_file: Option<String>,
    pub last_errors: Option<Vec<String>>,
    pub runs: u64,
    pub next_run: Option<String>,
    pub pruned: u64,
}

pub struct AppState {
    pub cfg: Config,
    pub version: String,
    pub resource_root: PathBuf,
    pub status: Mutex<ArchiveStatus>,
    pub minute_status: Mutex<MinuteStatus>,
}

impl AppState {
    pub fn minute_archive_dir(&self) -> PathBuf {
        Path::new(&self.cfg.archive_dir).join(MINUTE_SUBDIR)
    }
}

pub fn snap_re() -> Regex {
    Regex::new(r"^(\d{4}-\d{2}-\d{2})/(\d{6})\.json\.gz$").unwrap()
}

pub fn minute_id_re() -> Regex {
    Regex::new(r"^(?:minute/)?(\d{4}-\d{2}-\d{2})/(\d{6})\.json\.gz$").unwrap()
}

pub fn log(tz: Tz, msg: &str) {
    println!("{} {msg}", isoformat(now_tz(tz)));
}

pub fn read_version(root: &Path) -> String {
    let path = root.join("VERSION");
    fs::read_to_string(path)
        .ok()
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| "0.1.0".into())
}

pub fn resource_root() -> PathBuf {
    if let Ok(cwd) = std::env::current_dir() {
        if cwd.join("static").is_dir() || cwd.join("VERSION").is_file() {
            return cwd;
        }
    }
    if let Ok(exe) = std::env::current_exe() {
        if let Some(dir) = exe.parent() {
            if dir.join("static").is_dir() || dir.join("VERSION").is_file() {
                return dir.to_path_buf();
            }
        }
    }
    PathBuf::from("/srv")
}

fn gzip_write_json(path: &Path, value: &Value) -> std::io::Result<()> {
    let tmp = PathBuf::from(format!("{}.tmp", path.display()));
    {
        let file = File::create(&tmp)?;
        let mut encoder = GzEncoder::new(file, Compression::default());
        let body = serde_json::to_vec(value).map_err(|e| std::io::Error::new(std::io::ErrorKind::InvalidData, e))?;
        encoder.write_all(&body)?;
        encoder.finish()?;
    }
    fs::rename(&tmp, path)?;
    Ok(())
}

pub fn gzip_read_json(path: &Path) -> Result<Value, String> {
    let file = File::open(path).map_err(|e| {
        if e.kind() == std::io::ErrorKind::NotFound {
            "FileNotFoundError".to_string()
        } else {
            format!("{}: {e}", io_type(&e))
        }
    })?;
    let mut decoder = GzDecoder::new(file);
    let mut text = String::new();
    decoder
        .read_to_string(&mut text)
        .map_err(|e| format!("OSError: {e}"))?;
    serde_json::from_str(&text).map_err(|e| format!("JSONDecodeError: {e}"))
}

fn io_type(err: &std::io::Error) -> &'static str {
    match err.kind() {
        std::io::ErrorKind::NotFound => "FileNotFoundError",
        std::io::ErrorKind::PermissionDenied => "PermissionError",
        _ => "OSError",
    }
}

struct FileLock {
    file: File,
}

impl FileLock {
    fn try_exclusive(path: &Path) -> std::io::Result<Option<Self>> {
        let file = OpenOptions::new().create(true).append(true).open(path)?;
        let rc = unsafe { libc::flock(file.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) };
        if rc == 0 {
            Ok(Some(Self { file }))
        } else {
            let err = std::io::Error::last_os_error();
            if err.kind() == std::io::ErrorKind::WouldBlock || err.raw_os_error() == Some(libc::EWOULDBLOCK) || err.raw_os_error() == Some(libc::EAGAIN) {
                Ok(None)
            } else {
                Err(err)
            }
        }
    }
}

impl Drop for FileLock {
    fn drop(&mut self) {
        unsafe {
            libc::flock(self.file.as_raw_fd(), libc::LOCK_UN);
        }
    }
}

pub fn fetch_optimizer_plan(cfg: &Config, now: DateTime<Tz>) -> (Value, Vec<String>) {
    let mut snap = json!({
        "capturedAt": isoformat(now),
        "source": format!("{}/api/state", cfg.evcc_url),
    });
    let mut errors = Vec::new();
    match ureq_get_json(&format!("{}/api/state", cfg.evcc_url), 20) {
        Ok(data) => {
            let result = if let Some(obj) = data.as_object() {
                obj.get("result").cloned().unwrap_or(data.clone())
            } else {
                json!({})
            };
            let evopt = result.get("evopt").cloned().unwrap_or(Value::Null);
            snap["optimizerPlan"] = evopt.clone();
            if !is_truthy(Some(&evopt)) {
                errors.push("evopt (optimizer plan) missing from /api/state".into());
            }
        }
        Err(exc) => errors.push(exc),
    }
    if !errors.is_empty() {
        snap["errors"] = json!(errors);
    }
    (snap, errors)
}

pub fn ureq_get_json(url: &str, timeout_secs: u64) -> Result<Value, String> {
    let agent = ureq::AgentBuilder::new()
        .timeout(Duration::from_secs(timeout_secs))
        .build();
    match agent.get(url).call() {
        Ok(resp) => resp
            .into_json::<Value>()
            .map_err(|e| format!("JSONDecodeError: {e}")),
        Err(ureq::Error::Status(code, resp)) => {
            Err(format!("HTTPError: HTTP Error {code}: {}", resp.status_text()))
        }
        Err(ureq::Error::Transport(err)) => Err(format!("URLError: {err}")),
    }
}

pub fn prune(cfg: &Config, now: DateTime<Tz>) -> u64 {
    let cutoff = now.date_naive() - ChronoDuration::days(cfg.retention_days);
    let archive = Path::new(&cfg.archive_dir);
    if !archive.is_dir() {
        return 0;
    }
    let mut removed = 0;
    let Ok(entries) = fs::read_dir(archive) else {
        return 0;
    };
    for entry in entries.flatten() {
        let path = entry.path();
        if !path.is_dir() {
            continue;
        }
        let name = entry.file_name().to_string_lossy().to_string();
        let Some(day) = date_from_folder(&name) else {
            continue;
        };
        if day < cutoff {
            if let Ok(files) = fs::read_dir(&path) {
                for file in files.flatten() {
                    let _ = fs::remove_file(file.path());
                }
            }
            let _ = fs::remove_dir(&path);
            removed += 1;
        }
    }
    removed
}

pub fn archive_once(state: &AppState) -> Option<PathBuf> {
    let now = now_tz(state.cfg.tz);
    let _ = fs::create_dir_all(&state.cfg.archive_dir);
    let lock_path = Path::new(&state.cfg.archive_dir).join(".lock");
    let lock = match FileLock::try_exclusive(&lock_path) {
        Ok(Some(lock)) => lock,
        Ok(None) => {
            log(state.cfg.tz, "archive: another writer holds the lock, skipping this run");
            return None;
        }
        Err(exc) => {
            log(state.cfg.tz, &format!("archive: failed: {exc}"));
            return None;
        }
    };
    let (snap, errors) = fetch_optimizer_plan(&state.cfg, now);
    let day_dir = Path::new(&state.cfg.archive_dir).join(ymd(now));
    let _ = fs::create_dir_all(&day_dir);
    let path = day_dir.join(format!("{}.json.gz", hms_compact(now)));
    if let Err(exc) = gzip_write_json(&path, &snap) {
        log(state.cfg.tz, &format!("archive: failed: {exc}"));
        drop(lock);
        return None;
    }
    let pruned = prune(&state.cfg, now);
    let rel = path
        .strip_prefix(&state.cfg.archive_dir)
        .unwrap_or(&path)
        .to_string_lossy()
        .replace('\\', "/");
    let size = fs::metadata(&path).map(|m| m.len()).unwrap_or(0);
    let mut extra = String::new();
    if !errors.is_empty() {
        extra.push_str(&format!(" errors={errors:?}"));
    }
    if pruned > 0 {
        extra.push_str(&format!(" pruned_days={pruned}"));
    }
    log(state.cfg.tz, &format!("archive: wrote {rel} ({size} bytes){extra}"));
    {
        let mut status = state.status.lock().unwrap();
        status.last_run = snap.get("capturedAt").and_then(Value::as_str).map(str::to_string);
        status.last_file = Some(rel);
        status.last_errors = if errors.is_empty() { None } else { Some(errors) };
        status.runs += 1;
        status.pruned_days += pruned;
    }
    drop(lock);
    Some(path)
}

pub fn next_slot(cfg: &Config, now: DateTime<Tz>, interval_minutes: f64) -> DateTime<Tz> {
    let secs = interval_minutes * 60.0;
    if cfg.align_to_clock && secs >= 60.0 && (86400.0 % secs).abs() < 1e-6 {
        let local = now;
        let midnight = crate::timeutil::midnight(cfg.tz, local.date_naive());
        let elapsed = (local - midnight).num_milliseconds() as f64 / 1000.0;
        let k = (elapsed / secs).floor() as i64 + 1;
        return midnight + ChronoDuration::milliseconds((k as f64 * secs * 1000.0).round() as i64);
    }
    now + ChronoDuration::milliseconds((secs * 1000.0).round() as i64)
}

pub fn current_interval_start(cfg: &Config, now: DateTime<Tz>) -> DateTime<Tz> {
    let secs = cfg.archive_interval_minutes * 60.0;
    let local = now;
    if cfg.align_to_clock && secs >= 60.0 && (86400.0 % secs).abs() < 1e-6 {
        let midnight = crate::timeutil::midnight(cfg.tz, local.date_naive());
        let elapsed = (local - midnight).num_milliseconds() as f64 / 1000.0;
        let k = (elapsed / secs).floor() as i64;
        return midnight + ChronoDuration::milliseconds((k as f64 * secs * 1000.0).round() as i64);
    }
    local - ChronoDuration::milliseconds((secs * 1000.0).round() as i64)
}

pub fn interval_has_snapshot(state: &AppState, start: DateTime<Tz>, end: DateTime<Tz>) -> bool {
    let archive = Path::new(&state.cfg.archive_dir);
    if !archive.is_dir() {
        return false;
    }
    let re = snap_re();
    let Ok(days) = fs::read_dir(archive) else {
        return false;
    };
    for day in days.flatten() {
        let ddir = day.path();
        if !ddir.is_dir() {
            continue;
        }
        let day_name = day.file_name().to_string_lossy().to_string();
        let Ok(files) = fs::read_dir(&ddir) else {
            continue;
        };
        for file in files.flatten() {
            let name = file.file_name().to_string_lossy().to_string();
            let sid = format!("{day_name}/{name}");
            if !re.is_match(&sid) {
                continue;
            }
            let Ok(snap) = read_snapshot(state, &sid) else {
                continue;
            };
            let Some(captured_raw) = snap.get("capturedAt").and_then(Value::as_str) else {
                continue;
            };
            let Some(captured) = parse_in_tz(captured_raw, state.cfg.tz) else {
                continue;
            };
            if start <= captured && captured < end {
                return true;
            }
        }
    }
    false
}

pub fn archive_missing_interval_on_start(state: &AppState) {
    let now = now_tz(state.cfg.tz);
    let start = current_interval_start(&state.cfg, now);
    let end = start + ChronoDuration::milliseconds((state.cfg.archive_interval_minutes * 60.0 * 1000.0).round() as i64);
    if interval_has_snapshot(state, start, end) {
        log(
            state.cfg.tz,
            &format!(
                "archive: startup skipped, snapshot already present for interval starting {}",
                isoformat(start)
            ),
        );
        return;
    }
    log(
        state.cfg.tz,
        &format!(
            "archive: startup save, no snapshot for interval starting {}",
            isoformat(start)
        ),
    );
    archive_once(state);
}

pub fn scheduler(state: Arc<AppState>) {
    if let Err(exc) = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
        archive_missing_interval_on_start(&state);
    })) {
        log(state.cfg.tz, &format!("archive: startup check failed: {exc:?}"));
    }
    loop {
        let nxt = next_slot(&state.cfg, now_tz(state.cfg.tz), state.cfg.archive_interval_minutes);
        {
            let mut status = state.status.lock().unwrap();
            status.next_run = Some(isoformat(nxt));
        }
        loop {
            let wait = (nxt - now_tz(state.cfg.tz)).num_milliseconds() as f64 / 1000.0;
            if wait <= 0.0 {
                break;
            }
            std::thread::sleep(Duration::from_secs_f64(wait.min(30.0)));
        }
        if let Err(exc) = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            archive_once(&state);
        })) {
            log(state.cfg.tz, &format!("archive: failed: {exc:?}"));
        }
        std::thread::sleep(Duration::from_secs(1));
    }
}

fn minute_snapshot_time(path: &Path, day_name: &str, file_name: &str, tz: Tz) -> Option<DateTime<Tz>> {
    if let Ok(snap) = gzip_read_json(path) {
        if let Some(raw) = snap.get("capturedAt").and_then(Value::as_str) {
            if let Some(captured) = parse_in_tz(raw, tz) {
                return Some(captured);
            }
        }
    }
    let day = NaiveDate::parse_from_str(day_name, "%Y-%m-%d").ok()?;
    if file_name.len() < 6 {
        return None;
    }
    let hh: u32 = file_name[0..2].parse().ok()?;
    let mm: u32 = file_name[2..4].parse().ok()?;
    let ss: u32 = file_name[4..6].parse().ok()?;
    crate::timeutil::localize(tz, day.and_hms_opt(hh, mm, ss)?)
}

pub fn prune_minute(state: &AppState, now: DateTime<Tz>) -> u64 {
    let root = state.minute_archive_dir();
    if !root.is_dir() {
        return 0;
    }
    let cutoff = now - ChronoDuration::milliseconds((state.cfg.minute_archive_retention_hours * 3600.0 * 1000.0).round() as i64);
    let mut removed = 0;
    let Ok(days) = fs::read_dir(&root) else {
        return 0;
    };
    let file_re = Regex::new(r"^\d{6}\.json\.gz$").unwrap();
    for day in days.flatten() {
        let day_path = day.path();
        if !day_path.is_dir() {
            continue;
        }
        let day_name = day.file_name().to_string_lossy().to_string();
        if date_from_folder(&day_name).is_none() {
            continue;
        }
        if let Ok(files) = fs::read_dir(&day_path) {
            for file in files.flatten() {
                let name = file.file_name().to_string_lossy().to_string();
                if !file_re.is_match(&name) {
                    continue;
                }
                let path = file.path();
                let Some(captured) = minute_snapshot_time(&path, &day_name, &name, state.cfg.tz) else {
                    continue;
                };
                if captured >= cutoff {
                    continue;
                }
                if fs::remove_file(&path).is_ok() {
                    removed += 1;
                }
            }
        }
        if fs::read_dir(&day_path).map(|mut d| d.next().is_none()).unwrap_or(false) {
            let _ = fs::remove_dir(&day_path);
        }
    }
    removed
}

pub fn minute_archive_once(state: &AppState) -> Option<PathBuf> {
    if !state.cfg.minute_archive_enabled {
        return None;
    }
    let now = now_tz(state.cfg.tz);
    let root = state.minute_archive_dir();
    let _ = fs::create_dir_all(&root);
    let lock_path = root.join(".lock");
    let lock = match FileLock::try_exclusive(&lock_path) {
        Ok(Some(lock)) => lock,
        Ok(None) => {
            log(state.cfg.tz, "minute archive: another writer holds the lock, skipping this run");
            return None;
        }
        Err(exc) => {
            log(state.cfg.tz, &format!("minute archive: failed: {exc}"));
            return None;
        }
    };
    let (snap, errors) = fetch_optimizer_plan(&state.cfg, now);
    let day_dir = root.join(ymd(now));
    let _ = fs::create_dir_all(&day_dir);
    let path = day_dir.join(format!("{}.json.gz", hms_compact(now)));
    if let Err(exc) = gzip_write_json(&path, &snap) {
        log(state.cfg.tz, &format!("minute archive: failed: {exc}"));
        drop(lock);
        return None;
    }
    let pruned = prune_minute(state, now);
    let rel = path
        .strip_prefix(&state.cfg.archive_dir)
        .unwrap_or(&path)
        .to_string_lossy()
        .replace('\\', "/");
    let size = fs::metadata(&path).map(|m| m.len()).unwrap_or(0);
    let mut extra = String::new();
    if !errors.is_empty() {
        extra.push_str(&format!(" errors={errors:?}"));
    }
    if pruned > 0 {
        extra.push_str(&format!(" pruned={pruned}"));
    }
    log(state.cfg.tz, &format!("minute archive: wrote {rel} ({size} bytes){extra}"));
    {
        let mut status = state.minute_status.lock().unwrap();
        status.last_run = snap.get("capturedAt").and_then(Value::as_str).map(str::to_string);
        status.last_file = Some(rel);
        status.last_errors = if errors.is_empty() { None } else { Some(errors) };
        status.runs += 1;
        status.pruned += pruned;
    }
    drop(lock);
    Some(path)
}

pub fn minute_scheduler(state: Arc<AppState>) {
    if !state.cfg.minute_archive_enabled {
        log(state.cfg.tz, "minute archive: disabled");
        return;
    }
    if let Err(exc) = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
        minute_archive_once(&state);
    })) {
        log(state.cfg.tz, &format!("minute archive: startup save failed: {exc:?}"));
    }
    loop {
        let nxt = next_slot(
            &state.cfg,
            now_tz(state.cfg.tz),
            state.cfg.minute_archive_interval_minutes,
        );
        {
            let mut status = state.minute_status.lock().unwrap();
            status.next_run = Some(isoformat(nxt));
        }
        loop {
            let wait = (nxt - now_tz(state.cfg.tz)).num_milliseconds() as f64 / 1000.0;
            if wait <= 0.0 {
                break;
            }
            std::thread::sleep(Duration::from_secs_f64(wait.min(30.0)));
        }
        if let Err(exc) = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            minute_archive_once(&state);
        })) {
            log(state.cfg.tz, &format!("minute archive: failed: {exc:?}"));
        }
        std::thread::sleep(Duration::from_secs(1));
    }
}

pub fn normalize_minute_id(sid: &str) -> Result<String, String> {
    if sid.is_empty() || sid.contains('\0') || sid.contains('\\') || sid.contains("..") || sid.starts_with('/') {
        return Err("invalid snapshot id".into());
    }
    let re = minute_id_re();
    let Some(caps) = re.captures(sid) else {
        return Err("invalid snapshot id".into());
    };
    let day = caps.get(1).unwrap().as_str();
    let hms = caps.get(2).unwrap().as_str();
    if NaiveDate::parse_from_str(day, "%Y-%m-%d").is_err() {
        return Err("invalid snapshot id".into());
    }
    Ok(format!("{day}/{hms}.json.gz"))
}

pub fn minute_snapshot_path(state: &AppState, rel: &str) -> Result<PathBuf, String> {
    let root = fs::canonicalize(state.minute_archive_dir()).unwrap_or_else(|_| state.minute_archive_dir());
    let joined = state.minute_archive_dir().join(rel);
    let path = fs::canonicalize(&joined).unwrap_or(joined);
    if path != root && !path.starts_with(&root) {
        return Err("invalid snapshot id".into());
    }
    Ok(path)
}

fn snapshot_summary(id: String, day: String, file: String, snap: Result<Value, String>) -> Value {
    let mut item = json!({"id": id, "day": day, "file": file});
    match snap {
        Ok(snap) => {
            let plan = snap.get("optimizerPlan").cloned().unwrap_or(Value::Null);
            let plan_obj = if is_truthy(Some(&plan)) { plan } else { json!({}) };
            item["capturedAt"] = snap.get("capturedAt").cloned().unwrap_or(Value::Null);
            item["planUpdated"] = plan_obj.get("updated").cloned().unwrap_or(Value::Null);
            let status = plan_obj
                .get("res")
                .and_then(|r| r.get("status"))
                .cloned()
                .unwrap_or(Value::Null);
            item["status"] = status;
            item["errors"] = snap.get("errors").cloned().unwrap_or(Value::Null);
            let has_plan = is_truthy(plan_obj.get("req")) && is_truthy(plan_obj.get("res"));
            item["hasPlan"] = json!(has_plan);
        }
        Err(exc) => {
            item["errors"] = json!([exc]);
            item["hasPlan"] = json!(false);
        }
    }
    item
}

pub fn list_snapshots(state: &AppState) -> Vec<Value> {
    let mut out = Vec::new();
    let archive = Path::new(&state.cfg.archive_dir);
    if !archive.is_dir() {
        return out;
    }
    let re = snap_re();
    let mut days: Vec<_> = fs::read_dir(archive)
        .map(|d| d.flatten().collect())
        .unwrap_or_default();
    days.sort_by_key(|e| e.file_name());
    for day in days {
        let ddir = day.path();
        if !ddir.is_dir() {
            continue;
        }
        let day_name = day.file_name().to_string_lossy().to_string();
        let mut files: Vec<_> = fs::read_dir(&ddir)
            .map(|d| d.flatten().collect())
            .unwrap_or_default();
        files.sort_by_key(|e| e.file_name());
        for file in files {
            let name = file.file_name().to_string_lossy().to_string();
            let sid = format!("{day_name}/{name}");
            if !re.is_match(&sid) {
                continue;
            }
            out.push(snapshot_summary(
                sid.clone(),
                day_name.clone(),
                name,
                read_snapshot(state, &sid),
            ));
        }
    }
    out
}

pub fn list_minute_snapshots(state: &AppState) -> Vec<Value> {
    let mut out = Vec::new();
    let root = state.minute_archive_dir();
    if !state.cfg.minute_archive_enabled || !root.is_dir() {
        return out;
    }
    let re = snap_re();
    let mut days: Vec<_> = fs::read_dir(&root)
        .map(|d| d.flatten().collect())
        .unwrap_or_default();
    days.sort_by_key(|e| e.file_name());
    for day in days {
        let ddir = day.path();
        if !ddir.is_dir() {
            continue;
        }
        let day_name = day.file_name().to_string_lossy().to_string();
        if date_from_folder(&day_name).is_none() {
            continue;
        }
        let mut files: Vec<_> = fs::read_dir(&ddir)
            .map(|d| d.flatten().collect())
            .unwrap_or_default();
        files.sort_by_key(|e| e.file_name());
        for file in files {
            let name = file.file_name().to_string_lossy().to_string();
            let rel = format!("{day_name}/{name}");
            if !re.is_match(&rel) {
                continue;
            }
            out.push(snapshot_summary(
                format!("minute/{rel}"),
                day_name.clone(),
                name,
                read_minute_snapshot(state, &rel),
            ));
        }
    }
    out
}

pub fn read_snapshot(state: &AppState, sid: &str) -> Result<Value, String> {
    if !snap_re().is_match(sid) {
        return Err("ValueError: invalid snapshot id".into());
    }
    let path = Path::new(&state.cfg.archive_dir).join(sid);
    gzip_read_json(&path)
}

pub fn read_minute_snapshot(state: &AppState, sid: &str) -> Result<Value, String> {
    let rel = normalize_minute_id(sid)?;
    let path = minute_snapshot_path(state, &rel)?;
    if !path.is_file() {
        return Err("FileNotFoundError".into());
    }
    gzip_read_json(&path)
}

pub fn fetch_history(cfg: &Config, start: DateTime<Tz>, end: DateTime<Tz>) -> (Vec<Value>, String, Option<String>) {
    // Match Python urlencode, which encodes ':' as %3A and '+' as %2B.
    let query = format!(
        "aggregate=15m&from={}&to={}",
        urlencoding(&isoformat(start)),
        urlencoding(&isoformat(end)),
    );
    let url = format!("{}/api/history/energy?{query}", cfg.evcc_url);
    match ureq_get_json(&url, 20) {
        Ok(mut data) => {
            if let Some(obj) = data.as_object() {
                if let Some(result) = obj.get("result") {
                    data = result.clone();
                }
            }
            if data.is_null() {
                return (Vec::new(), url, None);
            }
            if let Some(list) = data.as_array() {
                (list.clone(), url, None)
            } else {
                (Vec::new(), url, Some("unexpected history response".into()))
            }
        }
        Err(exc) => (Vec::new(), url, Some(exc)),
    }
}

fn urlencoding(value: &str) -> String {
    let mut out = String::new();
    for b in value.bytes() {
        match b {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'~' => out.push(b as char),
            _ => out.push_str(&format!("%{b:02X}")),
        }
    }
    out
}

pub fn minute_snapshot_time_for(path: &Path, day_name: &str, file_name: &str, tz: Tz) -> Option<DateTime<Tz>> {
    minute_snapshot_time(path, day_name, file_name, tz)
}

pub fn status_json(state: &AppState) -> Value {
    let status = state.status.lock().unwrap().clone();
    let minute = state.minute_status.lock().unwrap().clone();
    json!({
        "lastRun": status.last_run,
        "lastFile": status.last_file,
        "lastErrors": status.last_errors,
        "runs": status.runs,
        "nextRun": status.next_run,
        "prunedDays": status.pruned_days,
        "archiveDir": state.cfg.archive_dir,
        "evccUrl": state.cfg.evcc_url,
        "intervalMinutes": state.cfg.archive_interval_minutes,
        "retentionDays": state.cfg.retention_days,
        "version": state.version,
        "githubRepo": GITHUB_REPO.trim_end_matches('/'),
        "timezone": state.cfg.timezone,
        "minuteArchive": {
            "enabled": state.cfg.minute_archive_enabled,
            "lastRun": minute.last_run,
            "lastFile": minute.last_file,
            "lastErrors": minute.last_errors,
            "runs": minute.runs,
            "nextRun": minute.next_run,
            "pruned": minute.pruned,
            "dir": state.minute_archive_dir().to_string_lossy(),
            "intervalMinutes": state.cfg.minute_archive_interval_minutes,
            "retentionHours": state.cfg.minute_archive_retention_hours,
        }
    })
}
