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
)
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

router = APIRouter()
templates = Jinja2Templates(directory="templates")

ACTIVE_WINDOW_SECONDS = 600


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


@router.get("/dashboard", response_class=HTMLResponse)
def get_dashboard(request: Request):
    return templates.TemplateResponse(request, "base.html")


@router.get("/ui/overview", response_class=HTMLResponse)
def ui_overview(request: Request):
    devices = get_all_devices()
    groups = load_groups()

    now = datetime.utcnow()

    def _is_active(d):
        seen = _parse_last_seen(d.get("last_seen", ""))
        return seen is not None and (now - seen).total_seconds() < ACTIVE_WINDOW_SECONDS

    total_devices = len(devices)
    active_devices = sum(1 for d in devices.values() if _is_active(d))
    enabled_groups = sum(1 for g in groups if g.get("config", {}).get("enabled", False))
    total_groups = len(groups)

    # Fleet-wide adoption: devices currently on the latest build of their group
    fleet_adopted = 0
    fleet_in_scope = 0
    for g in groups:
        if not g.get("config", {}).get("enabled", False):
            continue
        stats = get_group_adoption_stats(g, devices)
        fleet_adopted += stats["adopted"]
        fleet_in_scope += stats["total"]

    adoption_pct = round(fleet_adopted / fleet_in_scope * 100) if fleet_in_scope else 0

    return templates.TemplateResponse(request, "partials/overview.html", {
        "total_devices": total_devices,
        "active_devices": active_devices,
        "total_groups": total_groups,
        "enabled_groups": enabled_groups,
        "fleet_adopted": fleet_adopted,
        "fleet_in_scope": fleet_in_scope,
        "adoption_pct": adoption_pct,
    })


@router.get("/ui/devices", response_class=HTMLResponse)
def ui_devices(request: Request):
    devices = get_all_devices()
    groups = sorted(load_groups(), key=lambda g: g.get("priority", 0), reverse=True)

    now = datetime.utcnow()
    rows = []
    for sn, data in devices.items():
        seen = _parse_last_seen(data.get("last_seen", ""))
        is_active = seen is not None and (now - seen).total_seconds() < ACTIVE_WINDOW_SECONDS
        last_seen_fmt = seen.strftime("%Y-%m-%d %H:%M") if seen else data.get("last_seen", "—")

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

        rows.append({
            "serial": sn,
            "build_id": data.get("build_id", "—"),
            "group_name": group["name"] if group else None,
            "status": status,
            "progress": update_progress,
            "is_active": is_active,
            "last_seen_fmt": last_seen_fmt,
        })

    return templates.TemplateResponse(request, "partials/devices.html", {
        "devices": rows,
        "groups": groups,
    })


@router.get("/ui/groups", response_class=HTMLResponse)
def ui_groups(request: Request):
    groups = sorted(load_groups(), key=lambda g: g.get("priority", 0), reverse=True)
    devices = get_all_devices()

    rows = []
    for g in groups:
        config = g.get("config", {})
        stats = get_group_adoption_stats(g, devices)
        pct = round(stats["adopted"] / stats["total"] * 100) if stats["total"] else None
        rows.append({
            "name": g["name"],
            "priority": g.get("priority", 0),
            "latest_build_id": config.get("latest_build_id"),
            "enabled": config.get("enabled", False),
            "device_count": len(g.get("allowlist", [])),
            "stats": stats,
            "pct": pct,
        })

    return templates.TemplateResponse(request, "partials/groups.html", {"groups": rows})


@router.get("/ui/groups/create-form", response_class=HTMLResponse)
def ui_create_group_form(request: Request):
    return templates.TemplateResponse(request, "partials/group_create_form.html")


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

    groups.append({
        "name": name,
        "allowlist": _parse_serials(allowlist),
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
    return ui_groups(request)


@router.get("/ui/groups/{name}/edit-form", response_class=HTMLResponse)
def ui_get_edit_form(request: Request, name: str):
    groups = load_groups()
    group = _get_group(groups, name)
    return templates.TemplateResponse(request, "partials/group_edit_form.html", {
        "group": group,
        "config": group.get("config", {}),
        "headers_text": "\n".join(group.get("config", {}).get("payload_headers", [])),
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
    return ui_groups(request)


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
    group["allowlist"] = list(new_allowlist)

    save_groups(groups)
    return ui_groups(request)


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
    return ui_devices(request)


@router.post("/ui/groups/{name}/toggle", response_class=HTMLResponse)
def ui_toggle_group(request: Request, name: str):
    groups = load_groups()
    for g in groups:
        if g["name"] == name:
            g["config"]["enabled"] = not g["config"]["enabled"]
    save_groups(groups)
    return ui_groups(request)


@router.post("/ui/groups/{name}/delete", response_class=HTMLResponse)
def ui_delete_group(request: Request, name: str):
    groups = load_groups()
    groups = [g for g in groups if g["name"] != name]
    save_groups(groups)
    return ui_groups(request)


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
    return {"status": "success", "message": f"Group '{group.name}' updated."}


@router.delete("/groups/{name}")
def delete_group(name: str):
    """Delete an update group."""
    groups = load_groups()
    new_groups = [g for g in groups if g['name'] != name]

    if len(new_groups) == len(groups):
        raise HTTPException(status_code=404, detail="Group not found")

    save_groups(new_groups)
    return {"status": "success", "message": f"Group '{name}' deleted."}


# --- Device Management ---

@router.get("/devices")
def read_devices():
    """List all devices that have checked in."""
    return get_all_devices()
