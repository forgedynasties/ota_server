import re
from datetime import datetime
from fastapi import APIRouter, HTTPException, Request, Form
from typing import List
from app.models import GroupModel
from app.storage import (
    get_all_devices,
    load_groups,
    save_groups,
    get_group_adoption_stats,
    find_group_for_device,
    load_events,
    log_event,
)
from app.ota_inspect import inspect_ota_package
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

router = APIRouter()
templates = Jinja2Templates(directory="templates")

ACTIVE_WINDOW_SECONDS = 600
STALE_AFTER_DAYS = 30


def _parse_serials(raw: str) -> list:
    """Split a pasted blob of serials on newlines/commas/whitespace, deduped in order."""
    seen = {}
    for s in re.split(r"[\s,]+", raw.strip()):
        if s:
            seen[s] = True
    return list(seen)


def _parse_last_seen(value):
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(tzinfo=None)
    except Exception:
        return None


def _get_group(groups: list, name: str) -> dict:
    group = next((g for g in groups if g["name"] == name), None)
    if group is None:
        raise HTTPException(status_code=404, detail="Group not found")
    return group


def _fmt_ts(value):
    seen = _parse_last_seen(value or "")
    return seen.strftime("%Y-%m-%d %H:%M") if seen else (value or "—")


def _time_ago(seen, now):
    if seen is None:
        return "—"
    s = max(0, (now - seen).total_seconds())
    if s < 60:
        return "just now"
    m = int(s // 60)
    if m < 60:
        return f"{m} min ago"
    h = int(m // 60)
    if h < 24:
        return f"{h} hour{'s' if h != 1 else ''} ago"
    d = int(h // 24)
    if d < 60:
        return f"{d} day{'s' if d != 1 else ''} ago"
    mo = int(d // 30)
    if mo < 12:
        return f"{mo} month{'s' if mo != 1 else ''} ago"
    y = int(d // 365)
    return f"{y} year{'s' if y != 1 else ''} ago"


def _content_context(show_all: bool = False, sort_by: str = "last_seen", sort_dir: str = "desc") -> dict:
    devices = get_all_devices()
    groups = sorted(load_groups(), key=lambda g: g.get("priority", 0), reverse=True)
    now = datetime.utcnow()

    # --- devices ---
    device_rows = []
    hidden_count = 0
    active_devices = 0
    for sn, data in devices.items():
        seen = _parse_last_seen(data.get("last_seen", ""))
        is_active = seen is not None and (now - seen).total_seconds() < ACTIVE_WINDOW_SECONDS
        if is_active:
            active_devices += 1

        if not show_all and seen is not None and (now - seen).days >= STALE_AFTER_DAYS:
            hidden_count += 1
            continue

        group = find_group_for_device(sn, groups)

        update_phase = data.get("update_phase")
        update_progress = data.get("update_progress") or 0
        status_age = None
        if data.get("update_status_at"):
            try:
                status_age = (now - datetime.fromisoformat(data["update_status_at"])).total_seconds()
            except Exception:
                pass

        active_phase = (update_phase in ("downloading", "installing")
                        and status_age is not None and status_age < 300)

        if active_phase:
            status = update_phase  # "downloading" | "installing"
        elif update_phase == "failed" and status_age is not None and status_age < 3600:
            status = "failed"
        elif group is None:
            status = "unassigned"
        else:
            latest = group.get("config", {}).get("latest_build_id")
            if data.get("build_id") == latest:
                status = "up_to_date"
            elif data.get("update_offered_build") == latest:
                status = "offered"
            else:
                status = "pending"

        device_rows.append({
            "serial": sn,
            "build_id": data.get("build_id", "—"),
            "group_name": group["name"] if group else None,
            "status": status,
            "progress": update_progress,
            "is_active": is_active,
            "last_seen_fmt": seen.strftime("%Y-%m-%d %H:%M") if seen else data.get("last_seen", "—"),
            "last_seen_ago": _time_ago(seen, now),
            "_seen": seen,
        })

    if sort_by == "serial":
        device_rows.sort(key=lambda r: r["serial"], reverse=(sort_dir == "desc"))
    else:  # last_seen; devices that never parsed a timestamp sort last
        device_rows.sort(key=lambda r: (r["_seen"] is not None, r["_seen"] or datetime.min),
                         reverse=(sort_dir == "desc"))

    # --- groups ---
    group_rows = []
    fleet_adopted = 0
    fleet_in_scope = 0
    for g in groups:
        config = g.get("config", {})
        stats = get_group_adoption_stats(g, devices)
        pct = round(stats["adopted"] / stats["total"] * 100) if stats["total"] else 0
        if config.get("enabled", False):
            fleet_adopted += stats["adopted"]
            fleet_in_scope += stats["total"]
        group_rows.append({
            "name": g["name"],
            "priority": g.get("priority", 0),
            "latest_build_id": config.get("latest_build_id"),
            "enabled": config.get("enabled", False),
            "device_count": len(g.get("allowlist", [])),
            "stats": stats,
            "pct": pct,
        })

    adoption_pct = round(fleet_adopted / fleet_in_scope * 100) if fleet_in_scope else 0

    events = [
        {"kind": e.get("kind", "admin"), "message": e.get("message", ""), "ts_fmt": _fmt_ts(e.get("ts"))}
        for e in load_events(50)
    ]

    return {
        "total_devices": len(devices),
        "active_devices": active_devices,
        "total_groups": len(groups),
        "enabled_groups": sum(1 for r in group_rows if r["enabled"]),
        "fleet_adopted": fleet_adopted,
        "fleet_in_scope": fleet_in_scope,
        "adoption_pct": adoption_pct,
        "groups": group_rows,
        "devices": device_rows,
        "hidden_count": hidden_count,
        "show_all": show_all,
        "stale_days": STALE_AFTER_DAYS,
        "sort": sort_by,
        "dir": sort_dir,
        "events": events,
    }


@router.get("/dashboard", response_class=HTMLResponse)
def get_dashboard(request: Request):
    return templates.TemplateResponse(request, "base.html", _content_context())


@router.get("/ui/content", response_class=HTMLResponse)
def ui_content(request: Request, show_all: bool = False):
    return templates.TemplateResponse(request, "partials/content.html", _content_context(show_all))


@router.get("/ui/devices", response_class=HTMLResponse)
def ui_devices_section(request: Request, show_all: bool = False,
                       sort: str = "last_seen", dir: str = "desc"):
    """Just the devices section — used by the offline filter and sort headers."""
    if sort not in ("serial", "last_seen"):
        sort = "last_seen"
    if dir not in ("asc", "desc"):
        dir = "desc"
    return templates.TemplateResponse(request, "partials/devices_section.html",
                                      _content_context(show_all, sort, dir))


@router.get("/ui/groups/create-form", response_class=HTMLResponse)
def ui_create_group_form(request: Request):
    return templates.TemplateResponse(request, "partials/group_create_form.html", {
        "payload_offset": 0, "payload_size": "", "headers_text": "",
    })


@router.post("/ui/ota-inspect", response_class=HTMLResponse)
def ui_ota_inspect(
    request: Request,
    update_url: str = Form(default=""),
    payload_offset: str = Form(default="0"),
    payload_size: str = Form(default=""),
    payload_headers: str = Form(default=""),
):
    """Fill the payload fields by reading the remote update.zip via Range requests."""
    ctx = {  # echo current values back so a failed fetch loses nothing
        "payload_offset": payload_offset,
        "payload_size": payload_size,
        "headers_text": payload_headers,
    }
    url = update_url.strip()
    if not url.startswith(("http://", "https://")):
        ctx["inspect_error"] = "Enter the update package URL first."
    else:
        try:
            meta = inspect_ota_package(url)
            ctx = {
                "payload_offset": meta["payload_offset"],
                "payload_size": meta["payload_size"],
                "headers_text": "\n".join(meta["payload_headers"]),
                "inspect_ok": True,
            }
        except Exception as e:
            ctx["inspect_error"] = f"Could not read package metadata: {e}"
    return templates.TemplateResponse(request, "partials/payload_fields.html", ctx)


@router.post("/ui/groups/create", response_class=HTMLResponse)
def ui_create_group(
    request: Request,
    name: str = Form(...),
    latest_build_id: str = Form(...),
    update_url: str = Form(...),
    payload_offset: int = Form(default=0),
    payload_size: int = Form(...),
    payload_headers: str = Form(default=""),
    allowlist: str = Form(default=""),
    enabled: str = Form(default="false"),
    priority: int = Form(default=0),
):
    name = name.strip()
    if not name or "/" in name:
        return HTMLResponse(content="Invalid group name.", status_code=400)

    groups = load_groups()
    if any(g["name"] == name for g in groups):
        return HTMLResponse(content=f"Group '{name}' already exists.", status_code=400)

    headers_list = [h.strip() for h in payload_headers.split("\n") if h.strip()]
    serials = _parse_serials(allowlist)

    groups.append({
        "name": name,
        "allowlist": serials,
        "priority": priority,
        "config": {
            "enabled": enabled == "true",
            "latest_build_id": latest_build_id,
            "update_url": update_url,
            "payload_offset": payload_offset,
            "payload_size": payload_size,
            "payload_headers": headers_list,
        },
    })
    save_groups(groups)
    log_event("admin", f"Group '{name}' created — build {latest_build_id}, "
                       f"{len(serials)} devices, {'enabled' if enabled == 'true' else 'disabled'}")
    return ui_content(request)


@router.get("/ui/groups/{name}/edit-form", response_class=HTMLResponse)
def ui_get_edit_form(request: Request, name: str):
    groups = load_groups()
    group = _get_group(groups, name)
    config = group.get("config", {})
    return templates.TemplateResponse(request, "partials/group_edit_form.html", {
        "group": group,
        "config": config,
        "payload_offset": config.get("payload_offset", 0),
        "payload_size": config.get("payload_size", ""),
        "headers_text": "\n".join(config.get("payload_headers", [])),
    })


@router.post("/ui/groups/{name}/edit", response_class=HTMLResponse)
def ui_edit_group(
    request: Request,
    name: str,
    latest_build_id: str = Form(...),
    update_url: str = Form(...),
    payload_offset: int = Form(...),
    payload_size: int = Form(...),
    payload_headers: str = Form(...),
    priority: int = Form(default=0),
):
    headers_list = [h.strip() for h in payload_headers.split("\n") if h.strip()]

    groups = load_groups()
    for g in groups:
        if g["name"] == name:
            g["config"].update({
                "latest_build_id": latest_build_id,
                "update_url": update_url,
                "payload_offset": payload_offset,
                "payload_size": payload_size,
                "payload_headers": headers_list,
            })
            g["priority"] = priority
    save_groups(groups)
    log_event("admin", f"Group '{name}' updated — build {latest_build_id}")
    return ui_content(request)


@router.get("/ui/groups/{name}/devices-form", response_class=HTMLResponse)
def ui_devices_form(request: Request, name: str):
    groups = load_groups()
    group = _get_group(groups, name)
    allowlist = group.get("allowlist", [])
    devices = get_all_devices()

    now = datetime.utcnow()
    rows = []
    for serial in sorted(set(devices) | set(allowlist)):
        data = devices.get(serial)
        seen = _parse_last_seen(data.get("last_seen", "")) if data else None
        rows.append({
            "serial": serial,
            "in_group": serial in allowlist,
            "build_id": data.get("build_id") if data else None,
            "last_seen_fmt": seen.strftime("%Y-%m-%d %H:%M") if seen else None,
            "last_seen_ago": _time_ago(seen, now) if seen else None,
            "is_active": seen is not None and (now - seen).total_seconds() < ACTIVE_WINDOW_SECONDS,
            "never_seen": data is None,
        })
    rows.sort(key=lambda r: (not r["in_group"], r["serial"]))

    return templates.TemplateResponse(request, "partials/group_devices_form.html", {
        "group": group,
        "device_rows": rows,
        "member_count": len(allowlist),
    })


@router.post("/ui/groups/{name}/devices", response_class=HTMLResponse)
def ui_set_group_devices(
    request: Request,
    name: str,
    serials: List[str] = Form(default=[]),
    bulk_serials: str = Form(default=""),
):
    """Replace a group's allowlist with the checked serials plus any bulk-pasted ones."""
    groups = load_groups()
    group = _get_group(groups, name)

    new_allowlist = {}
    for s in serials + _parse_serials(bulk_serials):
        s = s.strip()
        if s:
            new_allowlist[s] = True

    before = set(group.get("allowlist", []))
    group["allowlist"] = list(new_allowlist)
    after = set(group["allowlist"])

    save_groups(groups)
    added, removed = len(after - before), len(before - after)
    log_event("admin", f"Group '{name}' membership updated — "
                       f"{len(after)} devices (+{added}/-{removed})")
    return ui_content(request)


@router.post("/ui/devices/{serial}/assign-group", response_class=HTMLResponse)
def ui_assign_device_group(request: Request, serial: str, group: str = Form(default="")):
    """Assign a device to exactly one group (empty = unassigned). Removes the
    serial from every other group's allowlist, so multi-group membership set up
    via the JSON API is flattened when edited from the table."""
    groups = load_groups()
    for g in groups:
        if serial in g.get("allowlist", []):
            g["allowlist"].remove(serial)
    if group:
        target = _get_group(groups, group)
        target["allowlist"].append(serial)
    save_groups(groups)
    log_event("admin", f"{serial} assigned to group '{group}'" if group
              else f"{serial} removed from all groups")
    return ui_content(request)


@router.post("/ui/groups/{name}/toggle", response_class=HTMLResponse)
def ui_toggle_group(request: Request, name: str):
    groups = load_groups()
    new_state = None
    for g in groups:
        if g["name"] == name:
            g["config"]["enabled"] = not g["config"]["enabled"]
            new_state = g["config"]["enabled"]
    save_groups(groups)
    log_event("admin", f"Group '{name}' {'enabled' if new_state else 'disabled'}")
    return ui_content(request)


@router.post("/ui/groups/{name}/delete", response_class=HTMLResponse)
def ui_delete_group(request: Request, name: str):
    groups = load_groups()
    groups = [g for g in groups if g["name"] != name]
    save_groups(groups)
    log_event("admin", f"Group '{name}' deleted")
    return ui_content(request)


# --- JSON API ---

@router.get("/groups", response_model=List[GroupModel])
def list_groups():
    """List all configured update groups and their allowlists."""
    return load_groups()


@router.post("/groups")
def create_or_update_group(group: GroupModel):
    """Create a new group or update an existing one (by name)."""
    groups = load_groups()

    # Remove existing group if name matches to perform an 'upsert'
    updated_groups = [g for g in groups if g['name'] != group.name]
    updated_groups.append(group.dict())

    save_groups(updated_groups)
    log_event("admin", f"Group '{group.name}' created/updated via API — "
                       f"build {group.config.latest_build_id}")
    return {"status": "success", "message": f"Group '{group.name}' updated."}


@router.delete("/groups/{name}")
def delete_group(name: str):
    """Delete an update group."""
    groups = load_groups()
    new_groups = [g for g in groups if g['name'] != name]

    if len(new_groups) == len(groups):
        raise HTTPException(status_code=404, detail="Group not found")

    save_groups(new_groups)
    log_event("admin", f"Group '{name}' deleted via API")
    return {"status": "success", "message": f"Group '{name}' deleted."}


# --- Device Management ---

@router.get("/devices")
def read_devices():
    """List all devices that have checked in."""
    return get_all_devices()
