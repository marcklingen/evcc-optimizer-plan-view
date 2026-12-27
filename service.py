#!/usr/bin/env python3
"""evcc optimizer plan archive + comparison view, one service.

Two jobs in one process:

1. Archiver (replaces a cron job). Every `archive_interval_minutes` it reads
   evcc's public GET /api/state and writes one gzip JSON snapshot with only the
   optimizer plan (the "evopt" object) to
     <archive_dir>/YYYY-MM-DD/HHMMSS.json.gz   (day and time in the configured timezone)
   Every run writes a snapshot, even if the plan did not change. Day folders
   older than `retention_days` are deleted.

2. Comparison view. A small web page to pick a saved snapshot and compare the
   plan with what evcc recorded over the plan's time window. Actuals are read
   live from evcc's public GET /api/history/energy?aggregate=15m each time a
   plan is viewed. The view never writes to the archive or to evcc.

Only evcc's public HTTP API and the snapshot files are used. Standard library only.

Configuration: a YAML file (default /config/config.yaml, override with
CONFIG_FILE). See config.yaml. Environment variables override the file:
EVCC_URL, ARCHIVE_DIR, ARCHIVE_INTERVAL_MINUTES, RETENTION_DAYS, PORT, BIND, TZ.
"""
import datetime as dt
import fcntl
import gzip
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))

DEFAULTS = {
    "evcc_url": "http://127.0.0.1:7070",
    "archive_dir": "/data/optimizer-archive",
    "archive_interval_minutes": 15,
    "retention_days": 365,
    "listen_address": "0.0.0.0",
    "listen_port": 7085,
    "timezone": "Europe/Berlin",
    "archive_on_start": False,
    "align_to_clock": True,
    # Separate minute archive. On by default; set minute_archive_enabled: false to opt out.
    "minute_archive_enabled": True,
    "minute_archive_interval_minutes": 1,
    "minute_archive_retention_hours": 24,
}


def load_yaml_simple(path):
    """Minimal YAML reader for a flat 'key: value' mapping (comments allowed)."""
    out = {}
    with open(path, encoding="utf-8") as fh:
        for lineno, raw in enumerate(fh, 1):
            line = raw.split("#", 1)[0].strip() if not raw.strip().startswith("#") else ""
            if not line or line == "---":
                continue
            if ":" not in line:
                raise ValueError(f"{path}:{lineno}: expected 'key: value'")
            key, val = line.split(":", 1)
            key, val = key.strip(), val.strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
                val = val[1:-1]
            elif val.lower() in ("true", "yes", "on"):
                val = True
            elif val.lower() in ("false", "no", "off"):
                val = False
            else:
                try:
                    val = int(val)
                except ValueError:
                    try:
                        val = float(val)
                    except ValueError:
                        pass
            out[key] = val
    return out


def load_config():
    cfg = dict(DEFAULTS)
    path = os.environ.get("CONFIG_FILE", "/config/config.yaml")
    if os.path.isfile(path):
        loaded = load_yaml_simple(path)
        unknown = sorted(set(loaded) - set(DEFAULTS))
        if unknown:
            print(f"warning: unknown config keys ignored: {unknown}", flush=True)
        cfg.update({k: v for k, v in loaded.items() if k in DEFAULTS})
    else:
        print(f"config file {path} not found, using defaults/environment", flush=True)
    env_map = {
        "EVCC_URL": "evcc_url", "ARCHIVE_DIR": "archive_dir",
        "ARCHIVE_INTERVAL_MINUTES": "archive_interval_minutes",
        "RETENTION_DAYS": "retention_days", "PORT": "listen_port",
        "BIND": "listen_address", "TZ": "timezone",
    }
    for env, key in env_map.items():
        if os.environ.get(env):
            cfg[key] = os.environ[env]
    cfg["evcc_url"] = str(cfg["evcc_url"]).rstrip("/")
    cfg["archive_interval_minutes"] = float(cfg["archive_interval_minutes"])
    cfg["retention_days"] = int(cfg["retention_days"])
    cfg["listen_port"] = int(cfg["listen_port"])
    if cfg["archive_interval_minutes"] <= 0:
        raise ValueError("archive_interval_minutes must be > 0")
    if cfg["retention_days"] <= 0:
        raise ValueError("retention_days must be > 0")
    cfg["minute_archive_enabled"] = as_bool(cfg["minute_archive_enabled"], "minute_archive_enabled")
    cfg["minute_archive_interval_minutes"] = float(cfg["minute_archive_interval_minutes"])
    cfg["minute_archive_retention_hours"] = float(cfg["minute_archive_retention_hours"])
    if cfg["minute_archive_interval_minutes"] <= 0:
        raise ValueError("minute_archive_interval_minutes must be > 0")
    if cfg["minute_archive_retention_hours"] <= 0:
        raise ValueError("minute_archive_retention_hours must be > 0")
    return cfg


def as_bool(value, name):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("true", "yes", "on", "1"):
            return True
        if lowered in ("false", "no", "off", "0"):
            return False
    raise ValueError(f"{name} must be true or false")


GITHUB_REPO = "https://github.com/marcklingen/evcc-optimizer-plan-view"
CFG = load_config()
EVCC_URL = CFG["evcc_url"]
ARCHIVE_DIR = CFG["archive_dir"]
PORT = CFG["listen_port"]
BIND = str(CFG["listen_address"])
TZ = ZoneInfo(str(CFG["timezone"]))
INTERVAL = dt.timedelta(minutes=CFG["archive_interval_minutes"])
RETENTION_DAYS = CFG["retention_days"]
QUARTER = dt.timedelta(minutes=15)
SNAP_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})/(\d{6})\.json\.gz$")

def read_version():
    path = os.path.join(HERE, "VERSION")
    try:
        value = open(path, encoding="utf-8").read().strip()
    except OSError:
        value = ""
    return value or "0.1.0"


VERSION = read_version()

STATUS = {"lastRun": None, "lastFile": None, "lastErrors": None, "runs": 0, "nextRun": None, "prunedDays": 0}
MINUTE_STATUS = {
    "enabled": None,
    "lastRun": None,
    "lastFile": None,
    "lastErrors": None,
    "runs": 0,
    "nextRun": None,
    "pruned": 0,
    "dir": None,
    "intervalMinutes": None,
    "retentionHours": None,
}
STATUS_LOCK = threading.Lock()


def log(msg):
    print(f"{dt.datetime.now(TZ).isoformat(timespec='seconds')} {msg}", flush=True)


# ---------------------------------------------------------------- archiver

def prune(now):
    cutoff = (now - dt.timedelta(days=RETENTION_DAYS)).date()
    removed = 0
    if not os.path.isdir(ARCHIVE_DIR):
        return 0
    for name in os.listdir(ARCHIVE_DIR):
        path = os.path.join(ARCHIVE_DIR, name)
        if not os.path.isdir(path):
            continue
        try:
            day = dt.date.fromisoformat(name)
        except ValueError:
            continue
        if day < cutoff:
            for f in os.listdir(path):
                os.remove(os.path.join(path, f))
            os.rmdir(path)
            removed += 1
    return removed


def archive_once():
    """Write one snapshot. Always writes, even when the plan is unchanged."""
    now = dt.datetime.now(TZ)
    os.makedirs(ARCHIVE_DIR, exist_ok=True)
    lock = open(os.path.join(ARCHIVE_DIR, ".lock"), "a")
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log("archive: another writer holds the lock, skipping this run")
            return None
        snap = {"capturedAt": now.isoformat(timespec="seconds"), "source": EVCC_URL + "/api/state"}
        errors = []
        try:
            with urllib.request.urlopen(EVCC_URL + "/api/state", timeout=20) as resp:
                data = json.load(resp)
            r = data.get("result", data) if isinstance(data, dict) else {}
            snap["optimizerPlan"] = r.get("evopt")
            if not r.get("evopt"):
                errors.append("evopt (optimizer plan) missing from /api/state")
        except Exception as exc:  # still write a snapshot so gaps are visible
            errors.append(f"{type(exc).__name__}: {exc}")
        if errors:
            snap["errors"] = errors

        day_dir = os.path.join(ARCHIVE_DIR, now.strftime("%Y-%m-%d"))
        os.makedirs(day_dir, exist_ok=True)
        path = os.path.join(day_dir, now.strftime("%H%M%S") + ".json.gz")
        tmp = path + ".tmp"
        with gzip.open(tmp, "wt", encoding="utf-8") as fh:
            json.dump(snap, fh, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp, path)
        pruned = prune(now)
        rel = os.path.relpath(path, ARCHIVE_DIR)
        log(f"archive: wrote {rel} ({os.path.getsize(path)} bytes)" + (f" errors={errors}" if errors else "") + (f" pruned_days={pruned}" if pruned else ""))
        with STATUS_LOCK:
            STATUS["lastRun"] = snap["capturedAt"]
            STATUS["lastFile"] = rel
            STATUS["lastErrors"] = errors or None
            STATUS["runs"] += 1
            STATUS["prunedDays"] += pruned
        return path
    finally:
        lock.close()


def next_slot(now):
    """Next run time. Aligned to the clock when the interval divides a day."""
    secs = INTERVAL.total_seconds()
    if CFG["align_to_clock"] and secs >= 60 and abs(86400 % secs) < 1e-6:
        local = now.astimezone(TZ)
        midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
        elapsed = (local - midnight).total_seconds()
        k = int(elapsed // secs) + 1
        return midnight + dt.timedelta(seconds=k * secs)
    return now + INTERVAL



def current_interval_start(now):
    """Start of the archive interval that contains now."""
    secs = INTERVAL.total_seconds()
    local = now.astimezone(TZ)
    if CFG["align_to_clock"] and secs >= 60 and abs(86400 % secs) < 1e-6:
        midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
        elapsed = (local - midnight).total_seconds()
        k = int(elapsed // secs)
        return midnight + dt.timedelta(seconds=k * secs)
    return local - dt.timedelta(seconds=secs)


def interval_has_snapshot(start, end):
    """True if any snapshot was captured in [start, end)."""
    if not os.path.isdir(ARCHIVE_DIR):
        return False
    for day in os.listdir(ARCHIVE_DIR):
        ddir = os.path.join(ARCHIVE_DIR, day)
        if not os.path.isdir(ddir):
            continue
        for name in os.listdir(ddir):
            sid = f"{day}/{name}"
            if not SNAP_RE.match(sid):
                continue
            try:
                captured = parse_time(read_snapshot(sid).get("capturedAt"))
            except Exception:
                continue
            if captured is None:
                continue
            captured = captured.astimezone(TZ)
            if start <= captured < end:
                return True
    return False


def archive_missing_interval_on_start():
    """Save once if the current interval has no snapshot yet, including an earlier startup save."""
    now = dt.datetime.now(TZ)
    start = current_interval_start(now)
    end = start + INTERVAL
    if interval_has_snapshot(start, end):
        log(f"archive: startup skipped, snapshot already present for interval starting {start.isoformat(timespec='seconds')}")
        return
    log(f"archive: startup save, no snapshot for interval starting {start.isoformat(timespec='seconds')}")
    archive_once()


def scheduler():
    try:
        archive_missing_interval_on_start()
    except Exception as exc:
        log(f"archive: startup check failed: {type(exc).__name__}: {exc}")
    while True:
        nxt = next_slot(dt.datetime.now(TZ))
        with STATUS_LOCK:
            STATUS["nextRun"] = nxt.isoformat(timespec="seconds")
        while True:
            wait = (nxt - dt.datetime.now(TZ)).total_seconds()
            if wait <= 0:
                break
            time.sleep(min(wait, 30))
        try:
            archive_once()
        except Exception as exc:
            log(f"archive: failed: {type(exc).__name__}: {exc}")
        # avoid double runs if the clock barely moved
        time.sleep(1)



MINUTE_SUBDIR = "minute"


def minute_archive_dir():
    return os.path.join(ARCHIVE_DIR, MINUTE_SUBDIR)


def fetch_optimizer_plan(now):
    """Read the current optimizer plan. Same source and snapshot shape as the 15-minute archive."""
    snap = {"capturedAt": now.isoformat(timespec="seconds"), "source": EVCC_URL + "/api/state"}
    errors = []
    try:
        with urllib.request.urlopen(EVCC_URL + "/api/state", timeout=20) as resp:
            data = json.load(resp)
        r = data.get("result", data) if isinstance(data, dict) else {}
        snap["optimizerPlan"] = r.get("evopt")
        if not r.get("evopt"):
            errors.append("evopt (optimizer plan) missing from /api/state")
    except Exception as exc:  # still write a snapshot so gaps are visible
        errors.append(f"{type(exc).__name__}: {exc}")
    if errors:
        snap["errors"] = errors
    return snap, errors


def minute_snapshot_time(path, day_name, file_name):
    """Capture time of a minute snapshot, from capturedAt or from the path."""
    try:
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            snap = json.load(fh)
        captured = parse_time(snap.get("capturedAt"))
        if captured is not None:
            if captured.tzinfo is None:
                captured = captured.replace(tzinfo=TZ)
            return captured.astimezone(TZ)
    except Exception:
        pass
    try:
        day = dt.date.fromisoformat(day_name)
        hh, mm, ss = int(file_name[0:2]), int(file_name[2:4]), int(file_name[4:6])
        return dt.datetime(day.year, day.month, day.day, hh, mm, ss, tzinfo=TZ)
    except Exception:
        return None


def prune_minute(now):
    """Delete minute snapshots older than the rolling retention window. Does not touch the core archive."""
    root = minute_archive_dir()
    if not os.path.isdir(root):
        return 0
    cutoff = now - dt.timedelta(hours=CFG["minute_archive_retention_hours"])
    removed = 0
    for day_name in os.listdir(root):
        day_path = os.path.join(root, day_name)
        if not os.path.isdir(day_path):
            continue
        try:
            dt.date.fromisoformat(day_name)
        except ValueError:
            continue
        for name in os.listdir(day_path):
            if not re.fullmatch(r"\d{6}\.json\.gz", name):
                continue
            path = os.path.join(day_path, name)
            captured = minute_snapshot_time(path, day_name, name)
            if captured is None or captured >= cutoff:
                continue
            os.remove(path)
            removed += 1
        try:
            if not os.listdir(day_path):
                os.rmdir(day_path)
        except OSError:
            pass
    return removed


def minute_archive_once():
    """Write one minute snapshot, even when the plan is unchanged."""
    if not CFG["minute_archive_enabled"]:
        return None
    now = dt.datetime.now(TZ)
    root = minute_archive_dir()
    os.makedirs(root, exist_ok=True)
    lock = open(os.path.join(root, ".lock"), "a")
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log("minute archive: another writer holds the lock, skipping this run")
            return None
        snap, errors = fetch_optimizer_plan(now)
        day_dir = os.path.join(root, now.strftime("%Y-%m-%d"))
        os.makedirs(day_dir, exist_ok=True)
        path = os.path.join(day_dir, now.strftime("%H%M%S") + ".json.gz")
        tmp = path + ".tmp"
        with gzip.open(tmp, "wt", encoding="utf-8") as fh:
            json.dump(snap, fh, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp, path)
        pruned = prune_minute(now)
        rel = os.path.relpath(path, ARCHIVE_DIR)
        log(f"minute archive: wrote {rel} ({os.path.getsize(path)} bytes)" + (f" errors={errors}" if errors else "") + (f" pruned={pruned}" if pruned else ""))
        with STATUS_LOCK:
            MINUTE_STATUS["lastRun"] = snap["capturedAt"]
            MINUTE_STATUS["lastFile"] = rel
            MINUTE_STATUS["lastErrors"] = errors or None
            MINUTE_STATUS["runs"] += 1
            MINUTE_STATUS["pruned"] += pruned
        return path
    finally:
        lock.close()


def minute_next_slot(now):
    """Next minute-archive run. Aligned to the clock when the interval divides a day."""
    secs = CFG["minute_archive_interval_minutes"] * 60
    if CFG["align_to_clock"] and secs >= 60 and abs(86400 % secs) < 1e-6:
        local = now.astimezone(TZ)
        midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
        elapsed = (local - midnight).total_seconds()
        k = int(elapsed // secs) + 1
        return midnight + dt.timedelta(seconds=k * secs)
    return now + dt.timedelta(seconds=secs)


def minute_scheduler():
    if not CFG["minute_archive_enabled"]:
        log("minute archive: disabled")
        return
    try:
        minute_archive_once()
    except Exception as exc:
        log(f"minute archive: startup save failed: {type(exc).__name__}: {exc}")
    while True:
        nxt = minute_next_slot(dt.datetime.now(TZ))
        with STATUS_LOCK:
            MINUTE_STATUS["nextRun"] = nxt.isoformat(timespec="seconds")
        while True:
            wait = (nxt - dt.datetime.now(TZ)).total_seconds()
            if wait <= 0:
                break
            time.sleep(min(wait, 30))
        try:
            minute_archive_once()
        except Exception as exc:
            log(f"minute archive: failed: {type(exc).__name__}: {exc}")
        time.sleep(1)


MINUTE_ID_RE = re.compile(r"^(?:minute/)?(\d{4}-\d{2}-\d{2})/(\d{6})\.json\.gz$")


def normalize_minute_id(sid):
    """Return YYYY-MM-DD/HHMMSS.json.gz for a minute snapshot id, or raise ValueError."""
    if not isinstance(sid, str) or not sid or "\x00" in sid or "\\" in sid or ".." in sid or sid.startswith("/"):
        raise ValueError("invalid snapshot id")
    match = MINUTE_ID_RE.fullmatch(sid)
    if not match:
        raise ValueError("invalid snapshot id")
    day, name = match.group(1), match.group(2) + ".json.gz"
    try:
        dt.date.fromisoformat(day)
    except ValueError:
        raise ValueError("invalid snapshot id")
    return f"{day}/{name}"


def minute_snapshot_path(rel):
    root = os.path.realpath(minute_archive_dir())
    path = os.path.realpath(os.path.join(root, rel))
    if path != root and not path.startswith(root + os.sep):
        raise ValueError("invalid snapshot id")
    return path


def list_minute_snapshots():
    """List minute snapshots. Empty when the minute archive is disabled."""
    out = []
    root = minute_archive_dir()
    if not CFG["minute_archive_enabled"] or not os.path.isdir(root):
        return out
    for day in sorted(os.listdir(root)):
        ddir = os.path.join(root, day)
        if not os.path.isdir(ddir):
            continue
        try:
            dt.date.fromisoformat(day)
        except ValueError:
            continue
        for name in sorted(os.listdir(ddir)):
            rel = f"{day}/{name}"
            if not SNAP_RE.match(rel):
                continue
            item = {"id": f"minute/{rel}", "day": day, "file": name}
            try:
                snap = read_minute_snapshot(rel)
                plan = snap.get("optimizerPlan") or {}
                item["capturedAt"] = snap.get("capturedAt")
                item["planUpdated"] = plan.get("updated")
                item["status"] = (plan.get("res") or {}).get("status")
                item["errors"] = snap.get("errors")
                item["hasPlan"] = bool(plan.get("req") and plan.get("res"))
            except Exception as exc:
                item["errors"] = [f"{type(exc).__name__}: {exc}"]
                item["hasPlan"] = False
            out.append(item)
    return out


def read_minute_snapshot(sid):
    rel = normalize_minute_id(sid)
    path = minute_snapshot_path(rel)
    if not os.path.isfile(path):
        raise FileNotFoundError(sid)
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        return json.load(fh)


def parse_time(s):
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


def list_snapshots():
    out = []
    if not os.path.isdir(ARCHIVE_DIR):
        return out
    for day in sorted(os.listdir(ARCHIVE_DIR)):
        ddir = os.path.join(ARCHIVE_DIR, day)
        if not os.path.isdir(ddir):
            continue
        for name in sorted(os.listdir(ddir)):
            sid = f"{day}/{name}"
            if not SNAP_RE.match(sid):
                continue
            item = {"id": sid, "day": day, "file": name}
            try:
                snap = read_snapshot(sid)
                plan = snap.get("optimizerPlan") or {}
                item["capturedAt"] = snap.get("capturedAt")
                item["planUpdated"] = plan.get("updated")
                item["status"] = (plan.get("res") or {}).get("status")
                item["errors"] = snap.get("errors")
                item["hasPlan"] = bool(plan.get("req") and plan.get("res"))
            except Exception as exc:
                item["errors"] = [f"{type(exc).__name__}: {exc}"]
                item["hasPlan"] = False
            out.append(item)
    return out


def read_snapshot(sid):
    if not SNAP_RE.match(sid):
        raise ValueError("invalid snapshot id")
    path = os.path.join(ARCHIVE_DIR, sid)
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        return json.load(fh)


def fetch_history(start, end):
    """Return (series list, source description, error or None)."""
    q = urllib.parse.urlencode({
        "aggregate": "15m",
        "from": start.isoformat(timespec="seconds"),
        "to": end.isoformat(timespec="seconds"),
    })
    url = f"{EVCC_URL}/api/history/energy?{q}"
    try:
        with urllib.request.urlopen(url, timeout=20) as resp:
            data = json.load(resp)
        if isinstance(data, dict) and "result" in data:
            data = data["result"]
        # evcc returns JSON null when the requested window has no recorded slots yet.
        if data is None:
            return [], url, None
        if not isinstance(data, list):
            return [], url, "unexpected history response"
        return data, url, None
    except Exception as exc:
        return [], url, f"{type(exc).__name__}: {exc}"


def floor_quarter(t):
    t = t.astimezone(TZ)
    return t.replace(minute=t.minute - t.minute % 15, second=0, microsecond=0)


def overlap_seconds(a0, a1, b0, b1):
    return max(0.0, (min(a1, b1) - max(a0, b0)).total_seconds())


def build_plan(snap):
    plan = snap.get("optimizerPlan") or {}
    req = plan.get("req") or {}
    res = plan.get("res") or {}
    det = plan.get("details") or {}
    stamps = det.get("timestamp") or []
    tsr = req.get("time_series") or {}
    dts = tsr.get("dt") or []
    n = min(len(stamps), len(dts))
    slots = []
    for i in range(n):
        s = parse_time(stamps[i])
        slots.append({"start": s, "end": s + dt.timedelta(seconds=dts[i]), "dt": dts[i]})
    batteries = []
    details = det.get("batteryDetails") or snap.get("optimizerBatteries") or []
    resb = res.get("batteries") or []
    reqb = req.get("batteries") or []
    for i, b in enumerate(resb):
        d = details[i] if i < len(details) else {}
        r = reqb[i] if i < len(reqb) else {}
        cap_wh = None
        if d.get("capacity"):
            cap_wh = float(d["capacity"]) * 1000.0
        elif r.get("s_max"):
            cap_wh = float(r["s_max"])
        batteries.append({
            "index": i,
            "type": d.get("type") or ("battery" if (r.get("d_max") or 0) > 0 else "unknown"),
            "title": d.get("title") or d.get("name") or f"battery {i}",
            "name": d.get("name"),
            "capacityKWh": (cap_wh / 1000.0) if cap_wh else None,
            "capacityWh": cap_wh,
            "initialWh": r.get("s_initial"),
            "planGoals": d.get("planGoals") or [],
            "charge": b.get("charging_power") or [],
            "discharge": b.get("discharging_power") or [],
            "soc": b.get("state_of_charge") or [],
        })
    return {
        "updated": plan.get("updated"),
        "status": res.get("status"),
        "hosted": plan.get("hosted"),
        "slots": slots,
        "ft": tsr.get("ft") or [],
        "gt": tsr.get("gt") or [],
        "price": tsr.get("p_N") or tsr.get("pN") or [],
        "feedInPrice": tsr.get("p_E") or tsr.get("pE") or [],
        "demandDetails": det.get("demandDetails") or [],
        "gridImport": res.get("grid_import") or [],
        "gridExport": res.get("grid_export") or [],
        "batteries": batteries,
        "strategy": req.get("strategy"),
    }


def series_slots(history, group, title=None):
    out = []
    for s in history:
        if s.get("group") != group:
            continue
        if title is not None and (s.get("title") or "") != title:
            continue
        for x in s.get("data") or []:
            out.append(x)
    return out


def sum_energy_slots(slots):
    """Add energy of several series that share a start time.

    History returns one series per meter. Keeping the last slot for a start
    drops every other PV meter or home battery.
    """
    by_start = {}
    order = []
    for x in slots:
        key = x.get("start")
        if key not in by_start:
            by_start[key] = dict(x)
            order.append(key)
            continue
        cur = by_start[key]
        for field in ("energy", "returnEnergy"):
            if x.get(field) is None:
                continue
            cur[field] = float(cur.get(field) or 0) + float(x[field])
    return [by_start[k] for k in order]


def add_buckets(a, b):
    if a is None:
        return None if b is None else list(b)
    if b is None:
        return list(a)
    out = []
    for x, y in zip(a, b):
        if x is None and y is None:
            out.append(None)
        else:
            out.append((x or 0) + (y or 0))
    return out


def weighted_soc(devices, key):
    """Capacity-weighted state of charge. A single device keeps its own points."""
    present = [d for d in devices if d.get(key)]
    if len(present) <= 1:
        return list(present[0].get(key) or []) if present else []
    weights = []
    for d in present:
        cap = d.get("capacityWh") or 0
        weights.append(float(cap) if cap else 1.0)
    by_time = {}
    for d, w in zip(present, weights):
        for stamp, value in d.get(key) or []:
            slot = by_time.setdefault(stamp, [0.0, 0.0])
            slot[0] += float(value) * w
            slot[1] += w
    return [[stamp, by_time[stamp][0] / by_time[stamp][1]] for stamp in sorted(by_time)]



def battery_actual_soc(history, batteries):
    """Capacity-weighted recorded SoC across home battery series."""
    series = [s for s in history if s.get("group") == "battery"]
    if len(series) <= 1:
        return soc_points_actual(series[0].get("data") or []) if series else []
    caps = {}
    for b in batteries:
        for key in (b.get("title"), b.get("name")):
            if key and b.get("capacityWh"):
                caps[str(key)] = float(b["capacityWh"])
    by_time = {}
    for s in series:
        w = caps.get(s.get("title") or "", 1.0)
        for stamp, value in soc_points_actual(s.get("data") or []):
            slot = by_time.setdefault(stamp, [0.0, 0.0])
            slot[0] += float(value) * w
            slot[1] += w
    return [[stamp, by_time[stamp][0] / by_time[stamp][1]] for stamp in sorted(by_time)]

def aggregate_devices(devices, kind):
    group = [d for d in devices if d.get("type") == kind]
    if len(group) <= 1:
        return group[0] if group else None
    merged = dict(group[0])
    merged["title"] = ", ".join(d.get("title") or "" for d in group)
    merged["capacityWh"] = sum(float(d.get("capacityWh") or 0) for d in group) or None
    merged["capacityKWh"] = (merged["capacityWh"] / 1000.0) if merged["capacityWh"] else None
    planned_fields = ("plannedNetWh", "plannedChargeWh", "plannedDischargeWh")
    actual_fields = ("actualNetWh", "actualChargeWh", "actualDischargeWh")
    for field in planned_fields:
        acc = None
        seen = False
        for d in group:
            if field not in d:
                continue
            seen = True
            acc = add_buckets(acc, d.get(field))
        if seen:
            merged[field] = acc
    # Each home battery already carries the sum of all recorded battery series.
    # Adding those again would count the same actuals once per planned battery.
    if kind != "battery":
        for field in actual_fields:
            acc = None
            seen = False
            for d in group:
                if field not in d:
                    continue
                seen = True
                acc = add_buckets(acc, d.get(field))
            if seen:
                merged[field] = acc
    merged["plannedSoc"] = weighted_soc(group, "plannedSoc")
    if kind != "battery":
        merged["actualSoc"] = weighted_soc(group, "actualSoc")
    return merged


def match_loadpoint(history, battery):
    """Find the loadpoint series for a vehicle battery detail."""
    lps = [s for s in history if s.get("group") == "loadpoint"]
    title = battery.get("title") or ""
    prefix = re.sub(r"\s*\([^)]*\)\s*$", "", title).strip()
    for s in lps:
        if prefix and (s.get("title") or "").strip() == prefix:
            return s, "title"
    usable = [s for s in lps if not s.get("isTemp")]
    if len(usable) == 1 and len(lps) == 1:
        return usable[0], "only loadpoint"
    return None, None



def bucketize_rate(plan, buckets, values):
    """Time-weighted average of a per-slot rate, such as price, onto quarter buckets."""
    weighted = [0.0] * len(buckets)
    weight = [0.0] * len(buckets)
    if not buckets:
        return []
    origin = buckets[0]["start"]
    step = QUARTER.total_seconds()
    for i, slot in enumerate(plan["slots"]):
        if i >= len(values) or values[i] is None:
            continue
        j = int((slot["start"] - origin).total_seconds() // step)
        if j < 0:
            j = 0
        while j < len(buckets) and buckets[j]["end"] <= slot["start"]:
            j += 1
        while j < len(buckets) and buckets[j]["start"] < slot["end"]:
            b = buckets[j]
            ov = overlap_seconds(slot["start"], slot["end"], b["start"], b["end"])
            if ov > 0:
                weighted[j] += float(values[i]) * ov
                weight[j] += ov
            j += 1
    return [None if weight[j] <= 0 else weighted[j] / weight[j] for j in range(len(buckets))]

def bucketize_plan(plan, buckets, values):
    """Distribute per-plan-slot energy (Wh) onto quarter buckets by time overlap."""
    res = [0.0] * len(buckets)
    if not buckets:
        return res
    origin = buckets[0]["start"]
    step = QUARTER.total_seconds()
    for i, slot in enumerate(plan["slots"]):
        if i >= len(values) or values[i] is None:
            continue
        dur = (slot["end"] - slot["start"]).total_seconds()
        if dur <= 0:
            continue
        # Only the buckets that can overlap this slot. Scanning every bucket
        # for every slot made switching plans take a couple of seconds.
        j = int((slot["start"] - origin).total_seconds() // step)
        if j < 0:
            j = 0
        while j < len(buckets) and buckets[j]["end"] <= slot["start"]:
            j += 1
        while j < len(buckets) and buckets[j]["start"] < slot["end"]:
            b = buckets[j]
            ov = overlap_seconds(slot["start"], slot["end"], b["start"], b["end"])
            if ov > 0:
                res[j] += float(values[i]) * ov / dur
            j += 1
    return res


def actual_buckets(buckets, slots, key, plan_start, plan_end, scale=1000.0):
    """Actual energy per bucket (Wh). None when the slot was not recorded."""
    by_start = {}
    for x in slots:
        by_start[parse_time(x["start"]).astimezone(TZ)] = x
    out = []
    for b in buckets:
        x = by_start.get(b["start"])
        if x is None or x.get(key) is None:
            out.append(None)
        else:
            out.append(float(x[key]) * scale)
    # A bucket only partly covered by the plan window: scale the recorded energy
    # by the covered share, assuming even power inside the quarter hour.
    for j, b in enumerate(buckets):
        if out[j] is None:
            continue
        full = (b["end"] - b["start"]).total_seconds()
        cover = overlap_seconds(plan_start, plan_end, b["start"], b["end"])
        if cover < full - 1:
            out[j] = out[j] * cover / full
    return out


def soc_points_actual(slots):
    pts = []
    for x in slots:
        if x.get("socTemp") is not None:
            pts.append([parse_time(x["start"]).isoformat(), float(x["socTemp"])])
    return pts


def compare(sid, snapshot_reader=None):
    snap = (snapshot_reader or read_snapshot)(sid)
    plan = build_plan(snap)
    notes = []
    if not plan["slots"]:
        return {"id": sid, "error": "snapshot has no optimizer plan slots", "snapshot": {"capturedAt": snap.get("capturedAt"), "errors": snap.get("errors")}}
    pstart = plan["slots"][0]["start"]
    pend = plan["slots"][-1]["end"]

    # quarter-hour buckets overlapping the plan window
    buckets = []
    t = floor_quarter(pstart)
    while t < pend:
        buckets.append({"start": t, "end": t + QUARTER})
        t = t + QUARTER

    hist_from = buckets[0]["start"]
    hist_to = buckets[-1]["end"]
    history, hsrc, herr = fetch_history(hist_from, hist_to)
    if herr:
        notes.append(f"Actuals unavailable: evcc history could not be read ({herr}).")

    # planned energy per bucket, Wh
    planned = {
        "solar": bucketize_plan(plan, buckets, plan["ft"]),
        "home": bucketize_plan(plan, buckets, plan["gt"]),
        "gridImport": bucketize_plan(plan, buckets, plan["gridImport"]),
        "gridExport": bucketize_plan(plan, buckets, plan["gridExport"]),
        "priceCt": [None if v is None else v * 100000.0 for v in bucketize_rate(plan, buckets, plan.get("price") or [])],
        "feedInPriceCt": [None if v is None else v * 100000.0 for v in bucketize_rate(plan, buckets, plan.get("feedInPrice") or [])],
    }

    actual = {
        "solar": actual_buckets(buckets, sum_energy_slots(series_slots(history, "pv")), "energy", pstart, pend),
        "home": actual_buckets(buckets, series_slots(history, "home"), "energy", pstart, pend),
        "gridImport": actual_buckets(buckets, series_slots(history, "grid"), "energy", pstart, pend),
        "gridExport": actual_buckets(buckets, series_slots(history, "grid"), "returnEnergy", pstart, pend),
    }
    # home can be missing for a slot that other meters recorded; leave as gap.

    devices = []
    for b in plan["batteries"]:
        net_plan = []
        for i in range(len(plan["slots"])):
            c = b["charge"][i] if i < len(b["charge"]) else 0
            d = b["discharge"][i] if i < len(b["discharge"]) else 0
            net_plan.append((c or 0) - (d or 0))
        dev = {
            "index": b["index"],
            "type": b["type"],
            "title": b["title"],
            "capacityKWh": b["capacityKWh"],
            "planGoals": b["planGoals"],
            "plannedNetWh": bucketize_plan(plan, buckets, net_plan),
            "plannedChargeWh": bucketize_plan(plan, buckets, b["charge"]),
            "plannedDischargeWh": bucketize_plan(plan, buckets, b["discharge"]),
        }
        # planned SoC: end-of-slot value, placed at slot end; plus initial at plan start
        soc = []
        if b["initialWh"] is not None and b["capacityWh"]:
            soc.append([pstart.isoformat(), 100.0 * float(b["initialWh"]) / b["capacityWh"]])
        for i, slot in enumerate(plan["slots"]):
            if i < len(b["soc"]) and b["capacityWh"]:
                soc.append([slot["end"].isoformat(), 100.0 * float(b["soc"][i]) / b["capacityWh"]])
        dev["plannedSoc"] = soc

        if b["type"] == "vehicle":
            lp, how = match_loadpoint(history, b)
            if lp is None:
                dev["actualNetWh"] = [None] * len(buckets)
                dev["actualSoc"] = []
                dev["actualSource"] = None
                notes.append(f"No loadpoint history series could be matched to {b['title']}.")
            else:
                charged = actual_buckets(buckets, lp.get("data") or [], "energy", pstart, pend)
                returned = actual_buckets(buckets, lp.get("data") or [], "returnEnergy", pstart, pend)
                dev["actualNetWh"] = [None if c is None else c - (r or 0) for c, r in zip(charged, returned)]
                dev["actualChargeWh"] = charged
                dev["actualSoc"] = soc_points_actual(lp.get("data") or [])
                dev["actualSource"] = f"loadpoint \"{lp.get('title')}\" ({how})"
            if any((x or 0) > 1 for x in b["discharge"]):
                notes.append(f"{b['title']}: the plan contains vehicle discharging, which is shown as negative power.")
        else:
            bs = sum_energy_slots(series_slots(history, "battery"))
            if not bs:
                dev["actualNetWh"] = [None] * len(buckets)
                dev["actualSoc"] = []
                dev["actualSource"] = None
                if not herr:
                    notes.append("No battery series in evcc history.")
            else:
                ch = actual_buckets(buckets, bs, "energy", pstart, pend)
                dis = actual_buckets(buckets, bs, "returnEnergy", pstart, pend)
                dev["actualChargeWh"] = ch
                dev["actualDischargeWh"] = dis
                dev["actualNetWh"] = [None if c is None else c - (d or 0) for c, d in zip(ch, dis)]
                dev["actualSoc"] = soc_points_actual(bs)
                titles = sorted({s.get("title") or "" for s in history if s.get("group") == "battery"})
                dev["actualSource"] = "battery " + ", ".join(f"\"{x}\"" for x in titles)
        devices.append(dev)

    # recorded horizon: end of the latest recorded slot of the pv or grid series
    recorded_until = None
    for g in ("pv", "grid", "loadpoint"):
        for x in series_slots(history, g):
            e = parse_time(x["end"])
            if recorded_until is None or e > recorded_until:
                recorded_until = e

    # partial buckets: bucket not fully inside the plan window
    out_buckets = []
    for j, b in enumerate(buckets):
        cover = overlap_seconds(pstart, pend, b["start"], b["end"])
        out_buckets.append({
            "start": b["start"].isoformat(),
            "end": b["end"].isoformat(),
            "planSeconds": cover,
            "bucketSeconds": (b["end"] - b["start"]).total_seconds(),
            "partial": cover < (b["end"] - b["start"]).total_seconds() - 1,
        })

    if out_buckets and out_buckets[0]["partial"]:
        notes.append(
            "The plan starts inside a quarter hour (" + pstart.astimezone(TZ).strftime("%H:%M:%S") +
            "). For that first bucket the planned energy covers only the part after the plan start, "
            "while the recorded energy for that quarter hour is scaled to the same part, assuming even power within it."
        )

    batteries = [d for d in devices if d.get("type") == "battery"]
    vehicles = [d for d in devices if d.get("type") == "vehicle"]
    aggregated = []
    battery = aggregate_devices(devices, "battery")
    vehicle = aggregate_devices(devices, "vehicle")
    if battery:
        if len([s for s in history if s.get("group") == "battery"]) > 1:
            battery["actualSoc"] = battery_actual_soc(history, batteries)
        aggregated.append(battery)
    if vehicle:
        aggregated.append(vehicle)
    for d in devices:
        if d.get("type") not in ("battery", "vehicle"):
            aggregated.append(d)

    demands = []
    details = plan.get("demandDetails") or []
    for detail in details:
        kind = detail.get("type")
        if kind not in ("heating", "unmodelled"):
            continue
        title = (detail.get("title") or "").strip()
        planned_values = bucketize_plan(plan, buckets, detail.get("values") or [])
        matched = None
        for s in history:
            if s.get("group") == "loadpoint" and (s.get("title") or "").strip() == title:
                matched = s
                break
        actual_values = actual_buckets(buckets, matched.get("data") or [], "energy", pstart, pend) if matched else [None] * len(buckets)
        demands.append({
            "type": kind,
            "title": title,
            "plannedWh": planned_values,
            "actualWh": actual_values,
        })

    return {
        "id": sid,
        "demands": demands,
        "capturedAt": snap.get("capturedAt"),
        "planUpdated": plan["updated"],
        "status": plan["status"],
        "strategy": plan["strategy"],
        "window": {"start": pstart.isoformat(), "end": pend.isoformat()},
        "recordedUntil": recorded_until.isoformat() if recorded_until else None,
        "historySource": hsrc,
        "historyError": herr,
        "buckets": out_buckets,
        "planned": planned,
        "actual": actual,
        "devices": aggregated,
        "notes": notes,
        "snapshotKeys": sorted(snap.keys()),
    }



def minute_plans_for_roll():
    """Minute snapshots that contain an optimizer plan, oldest first."""
    out = []
    root = minute_archive_dir()
    if not CFG["minute_archive_enabled"] or not os.path.isdir(root):
        return out
    for day in sorted(os.listdir(root)):
        ddir = os.path.join(root, day)
        if not os.path.isdir(ddir):
            continue
        try:
            dt.date.fromisoformat(day)
        except ValueError:
            continue
        for name in sorted(os.listdir(ddir)):
            rel = f"{day}/{name}"
            if not SNAP_RE.match(rel):
                continue
            path = os.path.join(ddir, name)
            captured = minute_snapshot_time(path, day, name)
            if captured is None:
                continue
            try:
                snap = read_minute_snapshot(rel)
            except Exception:
                continue
            plan = build_plan(snap)
            if not plan["slots"]:
                continue
            out.append({
                "id": f"minute/{rel}",
                "captured": captured,
                "plan": plan,
                "snap": snap,
            })
    out.sort(key=lambda item: item["captured"])
    return out


def plan_covers_bucket(plan, bucket):
    for slot in plan["slots"]:
        if overlap_seconds(slot["start"], slot["end"], bucket["start"], bucket["end"]) > 0:
            return True
    return False


def slice_value(plan, bucket, values):
    if not plan_covers_bucket(plan, bucket):
        return None
    got = bucketize_plan(plan, [bucket], values)
    return got[0] if got else None


def rolled_minute_compare(day_text=None):
    """Stitch one forecast from minute plans and compare it with recorded execution.

    For each 15-minute interval, the planned slice comes from the last minute
    plan saved strictly before that interval started. Only that interval is
    taken from that plan. Intervals with no earlier minute plan stay empty.
    """
    plans = minute_plans_for_roll()
    if day_text:
        try:
            day = dt.date.fromisoformat(day_text)
        except ValueError:
            raise ValueError("invalid day")
    elif plans:
        day = plans[-1]["captured"].astimezone(TZ).date()
    else:
        day = dt.datetime.now(TZ).date()

    day_start = dt.datetime(day.year, day.month, day.day, tzinfo=TZ)
    day_end = day_start + dt.timedelta(days=1)
    buckets = []
    t = day_start
    while t < day_end:
        buckets.append({"start": t, "end": t + QUARTER})
        t = t + QUARTER

    chosen = []
    for bucket in buckets:
        pick = None
        for item in plans:
            if item["captured"] < bucket["start"]:
                pick = item
            else:
                break
        chosen.append(pick)

    history, hsrc, herr = fetch_history(day_start, day_end)
    notes = []
    if herr:
        notes.append(f"Actuals unavailable: evcc history could not be read ({herr}).")

    planned = {
        "solar": [],
        "home": [],
        "gridImport": [],
        "gridExport": [],
    }
    sources = []
    missing = 0
    for bucket, pick in zip(buckets, chosen):
        if pick is None:
            for key in planned:
                planned[key].append(None)
            missing += 1
            sources.append({
                "start": bucket["start"].isoformat(),
                "id": None,
                "capturedAt": None,
            })
            continue
        plan = pick["plan"]
        planned["solar"].append(slice_value(plan, bucket, plan["ft"]))
        planned["home"].append(slice_value(plan, bucket, plan["gt"]))
        planned["gridImport"].append(slice_value(plan, bucket, plan["gridImport"]))
        planned["gridExport"].append(slice_value(plan, bucket, plan["gridExport"]))
        sources.append({
            "start": bucket["start"].isoformat(),
            "id": pick["id"],
            "capturedAt": pick["captured"].isoformat(timespec="seconds"),
            "planUpdated": plan["updated"],
        })

    actual = {
        "solar": actual_buckets(buckets, sum_energy_slots(series_slots(history, "pv")), "energy", day_start, day_end),
        "home": actual_buckets(buckets, series_slots(history, "home"), "energy", day_start, day_end),
        "gridImport": actual_buckets(buckets, series_slots(history, "grid"), "energy", day_start, day_end),
        "gridExport": actual_buckets(buckets, series_slots(history, "grid"), "returnEnergy", day_start, day_end),
    }

    kinds = []
    for pick in chosen:
        if not pick:
            continue
        for b in pick["plan"]["batteries"]:
            if b["type"] not in kinds and b["type"] in ("battery", "vehicle"):
                kinds.append(b["type"])
    # Recorded car charging comes from loadpoint history even when the minute
    # plans no longer list the vehicle. Do not invent a planned car series.
    if "vehicle" not in kinds and series_slots(history, "loadpoint"):
        kinds.append("vehicle")
    if "battery" not in kinds and series_slots(history, "battery"):
        kinds.append("battery")

    devices = []
    for kind in kinds:
        planned_net = []
        planned_charge = []
        planned_discharge = []
        for bucket, pick in zip(buckets, chosen):
            if pick is None or not plan_covers_bucket(pick["plan"], bucket):
                planned_net.append(None)
                planned_charge.append(None)
                planned_discharge.append(None)
                continue
            group = [b for b in pick["plan"]["batteries"] if b["type"] == kind]
            if not group:
                planned_net.append(None)
                planned_charge.append(None)
                planned_discharge.append(None)
                continue
            charge = 0.0
            discharge = 0.0
            for b in group:
                c = slice_value(pick["plan"], bucket, b["charge"])
                d = slice_value(pick["plan"], bucket, b["discharge"])
                charge += c or 0
                discharge += d or 0
            planned_charge.append(charge)
            planned_discharge.append(discharge)
            planned_net.append(charge - discharge)
        dev = {
            "type": kind,
            "title": "battery" if kind == "battery" else "car",
            "plannedNetWh": planned_net,
            "plannedChargeWh": planned_charge,
            "plannedDischargeWh": planned_discharge,
        }
        if kind == "vehicle":
            # Sum loadpoints by start so several cars stay one car series.
            summed = sum_energy_slots(series_slots(history, "loadpoint"))
            charged = actual_buckets(buckets, summed, "energy", day_start, day_end) if summed else [None] * len(buckets)
            returned = actual_buckets(buckets, summed, "returnEnergy", day_start, day_end) if summed else [None] * len(buckets)
            dev["actualChargeWh"] = charged
            dev["actualNetWh"] = [None if c is None else c - (r or 0) for c, r in zip(charged, returned)]
        else:
            bs = sum_energy_slots(series_slots(history, "battery"))
            if not bs:
                dev["actualNetWh"] = [None] * len(buckets)
                dev["actualChargeWh"] = [None] * len(buckets)
                dev["actualDischargeWh"] = [None] * len(buckets)
            else:
                ch = actual_buckets(buckets, bs, "energy", day_start, day_end)
                dis = actual_buckets(buckets, bs, "returnEnergy", day_start, day_end)
                dev["actualChargeWh"] = ch
                dev["actualDischargeWh"] = dis
                dev["actualNetWh"] = [None if c is None else c - (d or 0) for c, d in zip(ch, dis)]
        devices.append(dev)

    recorded_until = None
    for g in ("pv", "grid", "loadpoint"):
        for x in series_slots(history, g):
            e = parse_time(x["end"])
            if recorded_until is None or e > recorded_until:
                recorded_until = e

    if missing:
        notes.append("Intervals with no minute plan saved before they started have no planned slice.")

    days = sorted({item["captured"].astimezone(TZ).date().isoformat() for item in plans})
    out_buckets = []
    for bucket, src in zip(buckets, sources):
        out_buckets.append({
            "start": bucket["start"].isoformat(),
            "end": bucket["end"].isoformat(),
            "planSeconds": QUARTER.total_seconds(),
            "bucketSeconds": QUARTER.total_seconds(),
            "partial": False,
            "sourceId": src["id"],
            "sourceCapturedAt": src["capturedAt"],
        })

    return {
        "day": day.isoformat(),
        "days": days,
        "window": {"start": day_start.isoformat(), "end": day_end.isoformat()},
        "recordedUntil": recorded_until.isoformat() if recorded_until else None,
        "historySource": hsrc,
        "historyError": herr,
        "buckets": out_buckets,
        "planned": planned,
        "actual": actual,
        "devices": devices,
        "sources": sources,
        "notes": notes,
        "missingPlanIntervals": missing,
    }


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=os.path.join(HERE, "static"), **kw)

    def end_headers(self):
        # App files must be revalidated, so a normal refresh loads the latest version.
        # API responses already send Cache-Control: no-store.
        if not getattr(self, "_api_response", False):
            self.send_header("Cache-Control", "no-cache")
        self._api_response = False
        super().end_headers()

    def log_message(self, fmt, *args):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def send_readme(self):
        path = os.path.join(HERE, "README.md")
        try:
            body = open(path, "rb").read()
        except OSError:
            self.send_error(404, "README not found")
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self._api_response = True
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        if u.path == "/api/status":
            with STATUS_LOCK:
                st = dict(STATUS)
            st.update({"archiveDir": ARCHIVE_DIR, "evccUrl": EVCC_URL, "intervalMinutes": CFG["archive_interval_minutes"], "retentionDays": RETENTION_DAYS, "version": VERSION, "githubRepo": GITHUB_REPO.rstrip("/"), "timezone": str(CFG["timezone"])})
            with STATUS_LOCK:
                minute = dict(MINUTE_STATUS)
            minute.update({
                "enabled": CFG["minute_archive_enabled"],
                "dir": minute_archive_dir(),
                "intervalMinutes": CFG["minute_archive_interval_minutes"],
                "retentionHours": CFG["minute_archive_retention_hours"],
            })
            st["minuteArchive"] = minute
            return self.send_json(st)
        if u.path == "/api/snapshots":
            return self.send_json({"archiveDir": ARCHIVE_DIR, "snapshots": list_snapshots()})
        if u.path == "/api/minute/snapshots":
            return self.send_json({"archiveDir": minute_archive_dir(), "snapshots": list_minute_snapshots()})
        if u.path == "/api/minute/rolled":
            day = urllib.parse.parse_qs(u.query).get("day", [""])[0] or None
            try:
                return self.send_json(rolled_minute_compare(day))
            except ValueError:
                return self.send_json({"error": "invalid day"}, 400)
            except Exception as exc:
                return self.send_json({"error": f"{type(exc).__name__}: {exc}"}, 500)
        if u.path == "/api/minute/compare":
            sid = urllib.parse.parse_qs(u.query).get("id", [""])[0]
            try:
                rel = normalize_minute_id(sid)
                return self.send_json(compare(rel, read_minute_snapshot))
            except ValueError:
                return self.send_json({"error": "invalid snapshot id"}, 400)
            except FileNotFoundError:
                return self.send_json({"error": "snapshot not found"}, 404)
            except Exception as exc:
                return self.send_json({"error": f"{type(exc).__name__}: {exc}"}, 500)
        if u.path == "/api/minute/snapshot":
            sid = urllib.parse.parse_qs(u.query).get("id", [""])[0]
            try:
                return self.send_json(read_minute_snapshot(sid))
            except ValueError:
                return self.send_json({"error": "invalid snapshot id"}, 400)
            except FileNotFoundError:
                return self.send_json({"error": "snapshot not found"}, 404)
            except Exception as exc:
                return self.send_json({"error": f"{type(exc).__name__}: {exc}"}, 500)
        if u.path == "/api/compare":
            sid = urllib.parse.parse_qs(u.query).get("id", [""])[0]
            try:
                return self.send_json(compare(sid))
            except FileNotFoundError:
                return self.send_json({"error": "snapshot not found"}, 404)
            except Exception as exc:
                return self.send_json({"error": f"{type(exc).__name__}: {exc}"}, 500)
        if u.path in ("/README.md", "/docs", "/docs/"):
            return self.send_readme()
        if u.path == "/":
            self.path = "/index.html"
        if u.path in ("/debugger", "/debugger/"):
            self.path = "/debugger.html"
        return super().do_GET()


def main():
    os.makedirs(ARCHIVE_DIR, exist_ok=True)
    threading.Thread(target=scheduler, name="archiver", daemon=True).start()
    if CFG["minute_archive_enabled"]:
        threading.Thread(target=minute_scheduler, name="minute-archiver", daemon=True).start()
    else:
        log("minute archive: disabled")
    srv = ThreadingHTTPServer((BIND, PORT), Handler)
    log(f"optimizer plan view on http://{BIND}:{PORT}  archive={ARCHIVE_DIR}  evcc={EVCC_URL}  interval={CFG['archive_interval_minutes']}min  retention={RETENTION_DAYS}d")
    srv.serve_forever()


if __name__ == "__main__":
    main()
