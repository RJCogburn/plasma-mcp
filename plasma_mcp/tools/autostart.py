"""Login autostart entries (XDG autostart spec, all desktops): ~/.config/autostart masks
$XDG_CONFIG_DIRS/autostart (/etc/xdg/autostart) by file name. Entries can be switched off
and on, and an installed app can be added, but never an arbitrary command. Switching off a
system entry (often a session service: plasmashell, the polkit agent, the keyring) needs the
'dangerous' tier."""
from __future__ import annotations

import os
from pathlib import Path

from .. import inifile, policy, snapshots
from . import apps

GROUP = "Desktop Entry"


def _system_dirs() -> list[Path]:
    dirs = os.environ.get("XDG_CONFIG_DIRS") or "/etc/xdg"
    return [Path(d) / "autostart" for d in dirs.split(":") if d]


def _user_dir() -> Path:
    return snapshots.CONFIG_HOME / "autostart"


def _read(path: Path) -> str:
    try:
        return path.read_text(errors="replace")
    except OSError:
        return ""


def _enabled(e: dict[str, str]) -> bool:
    return e.get("Hidden", "").lower() != "true" and \
        e.get("X-GNOME-Autostart-enabled", "").lower() != "false"


def _applies(e: dict[str, str]) -> bool:
    current = apps._desktops()
    only = {d.lower() for d in e.get("OnlyShowIn", "").split(";") if d}
    if only and not only & current:
        return False
    return not {d.lower() for d in e.get("NotShowIn", "").split(";") if d} & current


def entries() -> dict[str, dict]:
    """id -> {user: path|None, system: path|None, entry: the effective [Desktop Entry]}."""
    out: dict[str, dict] = {}
    for d in reversed(_system_dirs()):  # earlier XDG_CONFIG_DIRS win
        for p in sorted(d.glob("*.desktop")):
            out[p.name] = {"user": None, "system": p}
    ud = _user_dir()
    for p in sorted(ud.glob("*.desktop")) if ud.is_dir() else []:
        out.setdefault(p.name, {"user": None, "system": None})["user"] = p
    for v in out.values():
        v["entry"] = inifile.read_group(_read(v["user"] or v["system"]), GROUP)
    return out


def _describe(entry_id: str, v: dict) -> dict:
    e = v["entry"]
    out = {"id": entry_id, "name": e.get("Name", entry_id), "enabled": _enabled(e),
           "source": "user override" if v["user"] and v["system"] else ("user" if v["user"] else "system")}
    if e.get("Comment"):
        out["comment"] = e["Comment"]
    if e.get("Exec"):
        out["command"] = e["Exec"]
    if not _applies(e):
        out["not_on_this_desktop"] = True
    return out


def list_autostart(include_system: bool = True) -> dict:
    policy.require("read")
    rows = [_describe(i, v) for i, v in sorted(entries().items())
            if include_system or v["user"]]
    return {"entries": rows}


def _with_state(text: str, enabled: bool) -> str:
    text = inifile.set_key(text, GROUP, "Hidden", None if enabled else "true")
    if "X-GNOME-Autostart-enabled" in inifile.read_group(text, GROUP):
        text = inifile.set_key(text, GROUP, "X-GNOME-Autostart-enabled", "true" if enabled else "false")
    return text


def set_autostart(entry_id: str, enabled: bool, dry_run: bool = True) -> dict:
    """Plan, then (without dry_run) write ~/.config/autostart/<id>; snapshot first."""
    policy.require("write")
    if "/" in entry_id or entry_id.startswith("."):
        raise ValueError(f"bad autostart id {entry_id!r}")
    entry_id = entry_id if entry_id.endswith(".desktop") else entry_id + ".desktop"
    found = entries()
    user_path = _user_dir() / entry_id
    v = found.get(entry_id)
    if v is None:
        if not enabled:
            raise ValueError(f"no autostart entry {entry_id!r}; see list_autostart")
        try:
            app_id, app = apps.resolve(entry_id)
        except ValueError as e:
            raise ValueError(f"no autostart entry or installed app {entry_id!r}"
                             + (";" + str(e).split(";", 1)[1] if ";" in str(e) else "")) from None
        entry_id, user_path = app_id, _user_dir() / app_id
        action, new = "add installed app", _with_state(_read(Path(app["path"])), True)
        name = app["entry"].get("Name", app_id)
    else:
        name = v["entry"].get("Name", entry_id)
        if _enabled(v["entry"]) == enabled:
            return {"unchanged": True, "entry": _describe(entry_id, v)}
        system_entry = inifile.read_group(_read(v["system"]), GROUP) if v["system"] else {}
        if v["user"] and enabled and v["system"] and _enabled(system_entry) and "Exec" not in v["entry"]:
            action, new = "remove the user override", None  # a bare Hidden=true mask
        elif v["user"]:
            action, new = ("enable" if enabled else "disable"), _with_state(_read(v["user"]), enabled)
        else:
            if not enabled:
                policy.require("dangerous")  # system entries are mostly session services
            action = ("enable" if enabled else "disable") + " (user override of the system entry)"
            new = _with_state(_read(v["system"]), enabled)
    plan = {"id": entry_id, "name": name, "action": action, "enabled": enabled, "file": str(user_path)}
    if dry_run:
        return {"dry_run": True, **plan}
    snap = snapshots.take([f"autostart/{entry_id}"], f"autostart {entry_id} -> {'on' if enabled else 'off'}")
    if new is None:
        user_path.unlink()
    else:
        user_path.parent.mkdir(parents=True, exist_ok=True)
        user_path.write_text(new)
    return {**plan, "snapshot": snap.name, "note": "takes effect at next login; undo_last reverts"}
