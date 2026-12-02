"""Workspaces on GNOME: list and switch through the Shell extension (API 3), add / remove /
rename through gsettings (num-workspaces, workspace-names).

With dynamic workspaces (GNOME's default) the Shell adds and removes workspaces by
itself, so add/remove need them turned off (org.gnome.mutter dynamic-workspaces = false);
GNOME only removes workspaces from the end."""
from __future__ import annotations

import json
import re

from .. import policy
from ..tools.desktops import ACTIONS
from . import gsettings as gs
from . import shellext
from .windows import workspace_names

WM = "org.gnome.desktop.wm.preferences"
MUTTER = "org.gnome.mutter"
DYNAMIC_HINT = ("GNOME is using dynamic workspaces (it adds and removes them by itself); to "
                "manage them by hand, first set org.gnome.mutter dynamic-workspaces to false "
                "with set_setting")


def find(names: list[str], ref) -> int:
    """0-based index of a workspace given by name or 1-based number."""
    want = str(ref).strip()
    if want in names:
        return names.index(want)
    if want.isdigit() and 1 <= int(want) <= len(names):
        return int(want) - 1
    raise ValueError(f"no workspace {ref!r}; workspaces: {names}")


def _dynamic() -> bool:
    try:
        return gs.get(MUTTER, "dynamic-workspaces").strip() == "true"
    except gs.GSettingsError:
        return True


def _custom_names() -> list[str]:
    try:
        return re.findall(r"'((?:[^'\\]|\\.)*)'", gs.get(WM, "workspace-names"))
    except gs.GSettingsError:
        return []


def _set_names(names: list[str]) -> None:
    while names and not names[-1]:
        names.pop()
    gs.set_raw(WM, "workspace-names", json.dumps(names))  # GVariant accepts JSON string arrays


async def list_desktops() -> dict:
    policy.require("read")
    r = await shellext.call("ListWindows")
    names = workspace_names(r["workspaces"])
    counts = [0] * len(names)
    for w in r["windows"]:
        ws = w.get("workspace")
        if ws is not None and not w.get("on_all_workspaces") and ws < len(counts):
            counts[ws] += 1
    return {"desktops": [{"number": i + 1, "name": n, "current": i == r["current_workspace"],
                          "windows": counts[i]} for i, n in enumerate(names)],
            "current": names[r["current_workspace"]], "dynamic": _dynamic()}


async def switch_desktop(desktop: str) -> dict:
    policy.require("write")
    r = await shellext.call("ListWindows")
    names = workspace_names(r["workspaces"])
    i = find(names, desktop)
    prev = names[r["current_workspace"]]
    await shellext.call("SwitchWorkspace", "i", [i])
    return {"current": names[i], "number": i + 1, "previous": prev}


async def manage_desktops(action: str, desktop: str | None = None, name: str | None = None,
                          dry_run: bool = True) -> dict:
    policy.require("write")
    if action not in ACTIONS:
        raise ValueError(f"action must be one of {list(ACTIONS)}")
    r = await shellext.call("ListWindows")
    n = r["workspaces"]
    names = workspace_names(n)
    if action == "add":
        if _dynamic():
            raise ValueError(DYNAMIC_HINT)
        new_name = (name or "").strip()
        plan = {"add": new_name or f"Workspace {n + 1}", "number": n + 1}
        if dry_run:
            return {"dry_run": True, **plan}
        keys = [(WM, "num-workspaces")] + ([(WM, "workspace-names")] if new_name else [])
        gs.snapshot(keys, f"add workspace {plan['add']}")
        if new_name:
            custom = _custom_names()
            custom += [""] * (n - len(custom))
            _set_names(custom[:n] + [new_name])
        gs.set_raw(WM, "num-workspaces", str(n + 1))
        return {**plan, "done": True}
    if desktop is None:
        raise ValueError(f"{action} needs `desktop` (a name or 1-based number)")
    i = find(names, desktop)
    if action == "rename":
        new_name = (name or "").strip()
        if not new_name:
            raise ValueError("rename needs a non-empty `name`")
        plan = {"rename": names[i], "to": new_name, "number": i + 1}
        if dry_run:
            return {"dry_run": True, **plan}
        gs.snapshot([(WM, "workspace-names")], f"rename workspace {names[i]}")
        custom = _custom_names()
        custom += [""] * (i + 1 - len(custom))
        custom[i] = new_name
        _set_names(custom)
        return {**plan, "done": True}
    # remove
    if _dynamic():
        raise ValueError(DYNAMIC_HINT)
    if n == 1:
        raise ValueError("refusing to remove the only workspace")
    if i != n - 1:
        raise ValueError(f"GNOME only removes workspaces from the end; the last one is "
                         f"{names[-1]!r} (number {n})")
    moving = sum(1 for w in r["windows"] if w.get("workspace") == i and not w.get("on_all_workspaces"))
    plan = {"remove": names[i], "number": n, "windows_moved_off": moving}
    if moving:
        plan["note"] = ("its windows move to the previous workspace; undo brings the workspace "
                        "back but not the windows")
    if dry_run:
        return {"dry_run": True, **plan}
    gs.snapshot([(WM, "num-workspaces")], f"remove workspace {names[i]}")
    gs.set_raw(WM, "num-workspaces", str(n - 1))
    return {**plan, "done": True}
