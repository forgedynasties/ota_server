import json
import os
import threading
from datetime import datetime

DATA_DIR = "data"
DEVICES_FILE = os.path.join(DATA_DIR, "devices.json")
CONFIG_FILE = os.path.join(DATA_DIR, "update_config.json")
GROUPS_FILE = os.path.join(DATA_DIR, "groups.json")
EVENTS_FILE = os.path.join(DATA_DIR, "events.json")
MAX_EVENTS = 1000

_lock = threading.Lock()


def _atomic_write_json(path: str, data) -> None:
    """Write JSON via a same-directory temp file + rename so a crash mid-write
    can never leave a truncated file behind."""
    tmp_path = f"{path}.tmp"
    with open(tmp_path, "w") as f:
        json.dump(data, f, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp_path, path)


def _ensure_files():
    os.makedirs(DATA_DIR, exist_ok=True)
    if not os.path.exists(DEVICES_FILE):
        _atomic_write_json(DEVICES_FILE, {})
    if not os.path.exists(GROUPS_FILE):
        _atomic_write_json(GROUPS_FILE, [])


def log_event(kind: str, message: str):
    """Append to the activity log. kind: admin | offer | ota"""
    _ensure_files()
    with _lock:
        try:
            with open(EVENTS_FILE, "r") as f:
                events = json.load(f)
        except Exception:
            events = []
        events.append({
            "ts": datetime.utcnow().isoformat(),
            "kind": kind,
            "message": message,
        })
        _atomic_write_json(EVENTS_FILE, events[-MAX_EVENTS:])


def load_events(limit: int = 100) -> list:
    """Newest first."""
    try:
        with _lock:
            with open(EVENTS_FILE, "r") as f:
                events = json.load(f)
    except Exception:
        return []
    return list(reversed(events[-limit:]))


def load_devices() -> dict:
    _ensure_files()
    with _lock:
        with open(DEVICES_FILE, "r") as f:
            return json.load(f)


def save_devices(devices: dict):
    with _lock:
        _atomic_write_json(DEVICES_FILE, devices)


def update_device(serial: str, build_id: str):
    devices = load_devices()
    existing = devices.get(serial, {})

    record = {
        "build_id": build_id,
        "last_seen": datetime.utcnow().isoformat(),
        "update_offered_build": existing.get("update_offered_build"),
        "update_offered_at": existing.get("update_offered_at"),
        "update_adopted_at": existing.get("update_adopted_at"),
        "update_phase": existing.get("update_phase"),
        "update_progress": existing.get("update_progress"),
        "update_status_at": existing.get("update_status_at"),
    }

    # Detect adoption: device came back on the build we offered it
    if (existing.get("build_id") != build_id
            and existing.get("update_offered_build") == build_id
            and not existing.get("update_adopted_at")):
        record["update_adopted_at"] = datetime.utcnow().isoformat()
        log_event("ota", f"{serial} is now on {build_id} — OTA complete "
                         f"(was {existing.get('build_id', 'unknown')})")

    devices[serial] = record
    save_devices(devices)


def record_update_offered(serial: str, build_id: str):
    """Mark that a device was served an update URL for build_id."""
    devices = load_devices()
    if serial not in devices:
        return
    dev = devices[serial]
    # Reset adoption state when a new update build is being offered
    if dev.get("update_offered_build") != build_id:
        dev["update_adopted_at"] = None
        log_event("offer", f"Offered {build_id} to {serial} "
                           f"(currently on {dev.get('build_id', 'unknown')})")
    dev["update_offered_build"] = build_id
    dev["update_offered_at"] = datetime.utcnow().isoformat()
    save_devices(devices)


def record_update_status(serial: str, phase: str, progress: int = None):
    devices = load_devices()
    if serial not in devices:
        return
    dev = devices[serial]
    dev["update_phase"] = phase
    dev["update_progress"] = progress
    dev["update_status_at"] = datetime.utcnow().isoformat()
    save_devices(devices)


def get_all_devices() -> dict:
    devices = load_devices()
    return dict(sorted(devices.items()))


def save_update_config(config_data: dict):
    _ensure_files()
    with _lock:
        _atomic_write_json(CONFIG_FILE, config_data)


def load_groups() -> list:
    _ensure_files()
    with _lock:
        with open(GROUPS_FILE, "r") as f:
            groups = json.load(f)
    # The global "all_devices" option was removed; strip the legacy key so it
    # disappears from disk on the next save.
    for g in groups:
        g.pop("all_devices", None)
    return groups


def save_groups(groups: list):
    with _lock:
        _atomic_write_json(GROUPS_FILE, groups)


def find_group_for_device(serial: str, groups: list = None):
    """Highest-priority group whose allowlist contains serial, else None."""
    if groups is None:
        groups = load_groups()
    for group in sorted(groups, key=lambda g: g.get("priority", 0), reverse=True):
        if serial in group.get("allowlist", []):
            return group
    return None


def get_group_adoption_stats(group: dict, all_devices: dict) -> dict:
    """Returns adoption counts for a group against the current latest_build_id."""
    latest_build = group.get("config", {}).get("latest_build_id")
    allowlist = group.get("allowlist", [])
    scope = [s for s in allowlist if s in all_devices]

    total = len(scope)
    adopted = sum(1 for s in scope if all_devices.get(s, {}).get("build_id") == latest_build)
    offered = sum(
        1 for s in scope
        if all_devices.get(s, {}).get("update_offered_build") == latest_build
        and all_devices.get(s, {}).get("build_id") != latest_build
    )

    return {
        "total": total,
        "adopted": adopted,
        "offered": offered,
        "pending": total - adopted - offered,
    }
