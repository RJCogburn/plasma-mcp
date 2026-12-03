"""GNOME appearance through org.gnome.desktop.interface: dark mode, accent color, GTK /
icon / cursor themes. Changes are dry runs by default and undoable (gsettings snapshots)."""
from __future__ import annotations

import os
from pathlib import Path

from .. import policy
from . import gsettings as gs

IFACE = "org.gnome.desktop.interface"
# tool arg -> gsettings key
KEYS = {"color_scheme": "color-scheme", "accent_color": "accent-color", "gtk_theme": "gtk-theme",
        "icon_theme": "icon-theme", "cursor_theme": "cursor-theme"}
DATA_DIRS = [Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share"))] + \
    [Path(d) for d in os.environ.get("XDG_DATA_DIRS", "/usr/local/share:/usr/share").split(":") if d]


def _unquote(v: str) -> str:
    return v[1:-1] if len(v) >= 2 and v[0] == v[-1] == "'" else v


def _available(key: str) -> list[str] | None:
    """Allowed values: enum choices from gsettings, installed themes from disk."""
    if key in ("color-scheme", "accent-color"):
        lines = gs.value_range(IFACE, key).splitlines()
        return [_unquote(x) for x in lines[1:]] if lines and lines[0] == "enum" else None
    sub, need = {"gtk-theme": ("themes", "gtk-"), "icon-theme": ("icons", "index.theme"),
                 "cursor-theme": ("icons", "cursors")}[key]
    roots = DATA_DIRS + ([Path.home() / ".themes"] if sub == "themes" else [Path.home() / ".icons"])
    found = set()
    for r in roots:
        base = r / sub if r.name not in (".themes", ".icons") else r
        if base.is_dir():
            for t in base.iterdir():
                if (sub == "themes" and any(c.name.startswith(need) for c in t.glob("gtk-*"))) or \
                        (sub == "icons" and (t / need).exists()):
                    found.add(t.name)
    return sorted(found)


def current_theme() -> dict:
    policy.require("read")
    have = gs.list_keys(IFACE)
    return {arg: _unquote(have[key]) for arg, key in KEYS.items() if key in have}


def theme_options() -> dict:
    policy.require("read")
    have = gs.list_keys(IFACE)
    return {arg: _available(key) for arg, key in KEYS.items() if key in have}


def set_theme(color_scheme: str | None = None, accent_color: str | None = None,
              gtk_theme: str | None = None, icon_theme: str | None = None,
              cursor_theme: str | None = None, dry_run: bool = True) -> str:
    policy.require("write")
    wanted = {KEYS[a]: v for a, v in dict(color_scheme=color_scheme, accent_color=accent_color,
                                          gtk_theme=gtk_theme, icon_theme=icon_theme,
                                          cursor_theme=cursor_theme).items() if v is not None}
    if not wanted:
        raise ValueError("nothing to change")
    have = gs.list_keys(IFACE)
    for key, val in wanted.items():
        if key not in have:
            raise ValueError(f"this GNOME version has no '{key}' setting")
        allowed = _available(key)
        if allowed is not None and val not in allowed:
            raise ValueError(f"{key} must be one of {allowed}")
    plan = {k: f"{_unquote(have[k])} -> {v}" for k, v in wanted.items()}
    if dry_run:
        return f"[dry run] {plan}. Call again with dry_run=false."
    snap = gs.snapshot([(IFACE, k) for k in wanted], f"set_theme {sorted(wanted)}")
    for key, val in wanted.items():
        gs.set_raw(IFACE, key, val)
    return f"theme changed {plan} (snapshot {snap.name}; undo_last reverts)"
