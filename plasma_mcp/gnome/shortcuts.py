"""GNOME keyboard shortcuts: the keybinding keys in gsettings (window manager, Shell,
mutter, media keys). Accelerators like '<Super><Shift>Left' are shown as
'Super+Shift+Left'; Meta/Win/Super, Ctrl/Control/Primary, Alt, Shift are accepted.
Custom command shortcuts and invoking actions need a Shell extension (not in phase 1)."""
from __future__ import annotations

import json
import re

from .. import policy
from . import gsettings as gs

SCHEMAS = ["org.gnome.desktop.wm.keybindings", "org.gnome.shell.keybindings",
           "org.gnome.mutter.keybindings", "org.gnome.mutter.wayland.keybindings",
           "org.gnome.settings-daemon.plugins.media-keys"]
SKIP_KEYS = {"custom-keybindings"}
_MODS = {"super": "Super", "meta": "Super", "win": "Super", "windows": "Super", "logo": "Super",
         "ctrl": "Control", "control": "Control", "primary": "Control", "alt": "Alt",
         "shift": "Shift", "hyper": "Hyper"}
_ORDER = ["Super", "Control", "Alt", "Shift", "Hyper"]
_SHOW = {"Control": "Ctrl"}


def parse_accels(value: str) -> list[str] | None:
    """GVariant text of an 'as' or 's' key -> accelerator strings; None if not a keybinding."""
    v = value.strip()
    if v.startswith("@as "):
        v = v[4:]
    if v.startswith("["):
        items = re.findall(r"'((?:[^'\\]|\\.)*)'", v)
    elif v.startswith("'"):
        items = [v[1:-1]]
    else:
        return None
    return [i for i in items if i and i != "disabled"]


def _split(accel: str) -> tuple[list[str], str]:
    mods = [_MODS.get(m.lower(), m) for m in re.findall(r"<([^>]+)>", accel)]
    return mods, re.sub(r"<[^>]+>", "", accel)


def display(accel: str) -> str:
    mods, key = _split(accel)
    mods = sorted(set(mods), key=lambda m: _ORDER.index(m) if m in _ORDER else 99)
    return "+".join([_SHOW.get(m, m) for m in mods] + [key.upper() if len(key) == 1 else key])


def to_accel(text: str) -> str:
    """'Super+Shift+Left' -> '<Super><Shift>Left'; raw '<Super>e' passes through."""
    s = text.strip()
    if not s:
        raise ValueError("empty key")
    if "<" in s:
        return s
    if s.endswith("++"):
        key, mods = "plus", [m for m in s[:-2].split("+") if m]
    else:
        *mods, key = s.split("+")
    out = ""
    for m in mods:
        canon = _MODS.get(m.strip().lower())
        if not canon:
            raise ValueError(f"unknown modifier '{m}' in '{text}' (use Super, Ctrl, Alt, Shift)")
        out += f"<{canon}>"
    key = key.strip()
    if not key:
        raise ValueError(f"no key in '{text}'")
    return out + (key.lower() if len(key) == 1 else key)


def norm(accel: str) -> tuple[frozenset, str]:
    mods, key = _split(accel)
    return frozenset(mods), key.lower()


def _all() -> list[dict]:
    xml = gs.schema_xml()
    rows = []
    for schema in SCHEMAS:
        try:
            keys = gs.list_keys(schema)
        except gs.GSettingsError:
            continue  # schema not installed in this GNOME version
        info = (xml.get(schema) or {}).get("keys", {})
        for key, value in keys.items():
            accels = parse_accels(value)
            if key in SKIP_KEYS or accels is None:
                continue
            meta = info.get(key, {})
            defaults = parse_accels(meta.get("default", "")) or []
            rows.append({"component": schema, "component_name": schema.rsplit(".", 2)[-2]
                         if schema.endswith(".keybindings") else schema.rsplit(".", 1)[-1],
                         "action": key, "name": meta.get("summary") or key,
                         "keys": [display(a) for a in accels],
                         "default_keys": [display(a) for a in defaults],
                         "_accels": accels, "_type": meta.get("type") or ("as" if value.removeprefix("@as ").startswith("[") else "s")})
    return rows


def _public(r: dict) -> dict:
    return {k: v for k, v in r.items() if not k.startswith("_")}


def list_shortcuts(search: str | None = None, key: str | None = None,
                   component: str | None = None, assigned_only: bool = False,
                   max_results: int = 200) -> dict:
    policy.require("read")
    want = norm(to_accel(key)) if key else None
    q = (search or "").lower()
    hits = [r for r in _all()
            if (not component or component.lower() in (r["component"].lower(), r["component_name"].lower()))
            and (not assigned_only or r["keys"])
            and (want is None or want in {norm(a) for a in r["_accels"]})
            and (not q or q in json.dumps(_public(r)).lower())]
    n = max(1, int(max_results))
    return {"shortcuts": [_public(r) for r in hits[:n]], "total": len(hits), "truncated": len(hits) > n}


def _gvariant(accels: list[str], typ: str) -> str:
    if typ == "s":
        return repr(accels[0]) if accels else "''"
    return "[" + ", ".join(repr(a) for a in accels) + "]" if accels else "@as []"


def set_shortcut(component: str, action: str, keys: list[str], dry_run: bool = True) -> dict:
    policy.require("write")
    accels = [to_accel(k) for k in keys]
    if len({norm(a) for a in accels}) != len(accels):
        raise ValueError("the same key is listed twice")
    rows = _all()
    target = next((r for r in rows if r["component"] == component and r["action"] == action), None)
    if target is None:
        raise ValueError(f"no shortcut '{action}' in '{component}' (use ids from list_shortcuts)")
    if target["_type"] == "s" and len(accels) > 1:
        raise ValueError(f"{action} takes a single key")
    mine = {norm(a) for a in accels}
    conflicts = [dict(_public(r), clashing_keys=[display(a) for a in r["_accels"] if norm(a) in mine])
                 for r in rows if r is not target and mine & {norm(a) for a in r["_accels"]}]
    if conflicts:
        raise ValueError("key already in use; free it first with set_shortcut(..., keys=[]): "
                         + json.dumps(conflicts))
    new = [display(a) for a in accels]
    what = f"{target['component_name']} / {target['name']}: {target['keys'] or 'none'} -> {new or 'none'}"
    if dry_run:
        return {"dry_run": what, "default_keys": target["default_keys"],
                "next": "call again with dry_run=false"}
    snap = gs.snapshot([(component, action)], f"set_shortcut {component} {action}")
    gs.set_raw(component, action, _gvariant(accels, target["_type"]))
    now = parse_accels(gs.get(component, action)) or []
    return {"done": what, "keys_now": [display(a) for a in now], "snapshot": snap.name,
            "undo": "undo_last restores the previous keys"}
