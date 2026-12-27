use std::collections::BTreeMap;
use std::env;
use std::fs;
use std::path::Path;

use chrono_tz::Tz;

#[derive(Clone, Debug)]
pub struct Config {
    pub evcc_url: String,
    pub archive_dir: String,
    pub archive_interval_minutes: f64,
    pub retention_days: i64,
    pub listen_address: String,
    pub listen_port: u16,
    pub timezone: String,
    pub tz: Tz,
    #[allow(dead_code)]
    pub archive_on_start: bool,
    pub align_to_clock: bool,
    pub minute_archive_enabled: bool,
    pub minute_archive_interval_minutes: f64,
    pub minute_archive_retention_hours: f64,
}

#[derive(Clone, Debug)]
enum YamlValue {
    Bool(bool),
    Int(i64),
    Float(f64),
    Str(String),
}

impl YamlValue {
    fn as_string(&self) -> String {
        match self {
            YamlValue::Bool(true) => "true".into(),
            YamlValue::Bool(false) => "false".into(),
            YamlValue::Int(v) => v.to_string(),
            YamlValue::Float(v) => v.to_string(),
            YamlValue::Str(v) => v.clone(),
        }
    }
}

fn parse_scalar(raw: &str) -> YamlValue {
    let val = raw.trim();
    if val.len() >= 2 {
        let bytes = val.as_bytes();
        if bytes[0] == bytes[val.len() - 1] && (bytes[0] == b'"' || bytes[0] == b'\'') {
            return YamlValue::Str(val[1..val.len() - 1].to_string());
        }
    }
    match val.to_ascii_lowercase().as_str() {
        "true" | "yes" | "on" => return YamlValue::Bool(true),
        "false" | "no" | "off" => return YamlValue::Bool(false),
        _ => {}
    }
    if let Ok(v) = val.parse::<i64>() {
        return YamlValue::Int(v);
    }
    if let Ok(v) = val.parse::<f64>() {
        return YamlValue::Float(v);
    }
    YamlValue::Str(val.to_string())
}

fn load_yaml_simple(path: &Path) -> Result<BTreeMap<String, YamlValue>, String> {
    let text = fs::read_to_string(path).map_err(|e| e.to_string())?;
    let mut out = BTreeMap::new();
    for (idx, raw) in text.lines().enumerate() {
        let lineno = idx + 1;
        let line = if raw.trim().starts_with('#') {
            String::new()
        } else {
            raw.split('#').next().unwrap_or("").trim().to_string()
        };
        if line.is_empty() || line == "---" {
            continue;
        }
        let Some((key, val)) = line.split_once(':') else {
            return Err(format!("{}:{lineno}: expected 'key: value'", path.display()));
        };
        out.insert(key.trim().to_string(), parse_scalar(val));
    }
    Ok(out)
}

fn as_bool(value: &YamlValue, name: &str) -> Result<bool, String> {
    match value {
        YamlValue::Bool(v) => Ok(*v),
        YamlValue::Int(0) | YamlValue::Float(0.0) => Ok(false),
        YamlValue::Int(1) => Ok(true),
        YamlValue::Float(v) if (*v - 1.0).abs() < f64::EPSILON => Ok(true),
        YamlValue::Str(s) => match s.trim().to_ascii_lowercase().as_str() {
            "true" | "yes" | "on" | "1" => Ok(true),
            "false" | "no" | "off" | "0" => Ok(false),
            _ => Err(format!("{name} must be true or false")),
        },
        _ => Err(format!("{name} must be true or false")),
    }
}

fn as_bool_default(value: bool) -> YamlValue {
    YamlValue::Bool(value)
}

pub fn load_config() -> Result<Config, String> {
    let mut values: BTreeMap<String, YamlValue> = BTreeMap::from([
        ("evcc_url".into(), YamlValue::Str("http://127.0.0.1:7070".into())),
        ("archive_dir".into(), YamlValue::Str("/data/optimizer-archive".into())),
        ("archive_interval_minutes".into(), YamlValue::Int(15)),
        ("retention_days".into(), YamlValue::Int(365)),
        ("listen_address".into(), YamlValue::Str("0.0.0.0".into())),
        ("listen_port".into(), YamlValue::Int(7085)),
        ("timezone".into(), YamlValue::Str("Europe/Berlin".into())),
        ("archive_on_start".into(), as_bool_default(false)),
        ("align_to_clock".into(), as_bool_default(true)),
        ("minute_archive_enabled".into(), as_bool_default(true)),
        ("minute_archive_interval_minutes".into(), YamlValue::Int(1)),
        ("minute_archive_retention_hours".into(), YamlValue::Int(24)),
    ]);
    let known: Vec<String> = values.keys().cloned().collect();

    let path = env::var("CONFIG_FILE").unwrap_or_else(|_| "/config/config.yaml".into());
    if Path::new(&path).is_file() {
        let loaded = load_yaml_simple(Path::new(&path))?;
        let unknown: Vec<String> = loaded
            .keys()
            .filter(|k| !known.iter().any(|known_key| known_key == *k))
            .cloned()
            .collect();
        if !unknown.is_empty() {
            println!("warning: unknown config keys ignored: {unknown:?}");
        }
        for (key, value) in loaded {
            if values.contains_key(&key) {
                values.insert(key, value);
            }
        }
    } else {
        println!("config file {path} not found, using defaults/environment");
    }

    let env_map = [
        ("EVCC_URL", "evcc_url"),
        ("ARCHIVE_DIR", "archive_dir"),
        ("ARCHIVE_INTERVAL_MINUTES", "archive_interval_minutes"),
        ("RETENTION_DAYS", "retention_days"),
        ("PORT", "listen_port"),
        ("BIND", "listen_address"),
        ("TZ", "timezone"),
    ];
    for (env_key, cfg_key) in env_map {
        if let Ok(val) = env::var(env_key) {
            if !val.is_empty() {
                values.insert(cfg_key.into(), parse_scalar(&val));
            }
        }
    }

    let evcc_url = values["evcc_url"].as_string().trim_end_matches('/').to_string();
    let archive_dir = values["archive_dir"].as_string();
    let archive_interval_minutes = values["archive_interval_minutes"]
        .as_string()
        .parse::<f64>()
        .map_err(|_| "archive_interval_minutes must be a number".to_string())?;
    let retention_days = values["retention_days"]
        .as_string()
        .parse::<f64>()
        .map_err(|_| "retention_days must be a number".to_string())? as i64;
    let listen_port = values["listen_port"]
        .as_string()
        .parse::<f64>()
        .map_err(|_| "listen_port must be a number".to_string())? as u16;
    let listen_address = values["listen_address"].as_string();
    let timezone = values["timezone"].as_string();
    let tz: Tz = timezone
        .parse()
        .map_err(|_| format!("unknown timezone {timezone}"))?;
    let archive_on_start = as_bool(&values["archive_on_start"], "archive_on_start")?;
    let align_to_clock = as_bool(&values["align_to_clock"], "align_to_clock")?;
    let minute_archive_enabled = as_bool(&values["minute_archive_enabled"], "minute_archive_enabled")?;
    let minute_archive_interval_minutes = values["minute_archive_interval_minutes"]
        .as_string()
        .parse::<f64>()
        .map_err(|_| "minute_archive_interval_minutes must be a number".to_string())?;
    let minute_archive_retention_hours = values["minute_archive_retention_hours"]
        .as_string()
        .parse::<f64>()
        .map_err(|_| "minute_archive_retention_hours must be a number".to_string())?;

    if archive_interval_minutes <= 0.0 {
        return Err("archive_interval_minutes must be > 0".into());
    }
    if retention_days <= 0 {
        return Err("retention_days must be > 0".into());
    }
    if minute_archive_interval_minutes <= 0.0 {
        return Err("minute_archive_interval_minutes must be > 0".into());
    }
    if minute_archive_retention_hours <= 0.0 {
        return Err("minute_archive_retention_hours must be > 0".into());
    }

    Ok(Config {
        evcc_url,
        archive_dir,
        archive_interval_minutes,
        retention_days,
        listen_address,
        listen_port,
        timezone,
        tz,
        archive_on_start,
        align_to_clock,
        minute_archive_enabled,
        minute_archive_interval_minutes,
        minute_archive_retention_hours,
    })
}
