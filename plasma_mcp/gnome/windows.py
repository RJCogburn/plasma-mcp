"""GNOME windows through the Shell extension, in the same shape as the KDE tools.
Workspaces are named from org.gnome.desktop.wm.preferences workspace-names, else
'Workspace N'; move_to_desktop takes a name or a 1-based number."""
from __future__ import annotations

import re

from .. import policy
from ..tools.windows import check_geometry
from . import gsettings as gs
from . import shellext

TILE_MODES = {"left", "right", "top", "bottom", "maximize", "unmaximize"}


def workspace_names(n: int) -> list[str]:
    try:
        custom = re.findall(r"'((?:[^'\\]|\\.)*)'", gs.get("org.gnome.desktop.wm.preferences",
                                                         "workspace-names"))
    except gs.GSettingsError:
        custom = []
    return [custom[i] if i < len(custom) and custom[i] else f"Workspace {i + 1}" for i in range(n)]


def shape(w: dict, names: list[str]) -> dict:
    """Extension window -> the KDE tools' window shape (plus maximized/type)."""
    ws = w.get("workspace")
    return {"id": w["id"], "caption": w["caption"], "app": w["app"], "pid": w["pid"],
            "desktops": [] if ws is None else [names[ws] if ws < len(names) else f"Workspace {ws + 1}"],
            "on_all_desktops": w["on_all_workspaces"], "minimized": w["minimized"],
            "maximized": w["maximized"], "active": w["active"], "type": w["type"],
            "geometry": w["geometry"]}


async def list_windows() -> dict:
    policy.require("read")
    r = await shellext.call("ListWindows")
    names = workspace_names(r["workspaces"])
    return {"windows": [shape(w, names) for w in r["windows"]], "desktops": names,
            "current_desktop": names[r["current_workspace"]]}


async def _names() -> list[str]:
    return workspace_names((await shellext.call("ListWindows"))["workspaces"])


async def focus(window_id: str) -> dict:
    policy.require("write")
    return shape(await shellext.call("FocusWindow", "s", [str(window_id)]), await _names())


async def move_to_desktop(window_id: str, desktop: str) -> dict:
    policy.require("write")
    names = await _names()
    want = str(desktop).strip()
    if want in names:
        index = names.index(want)
    elif want.isdigit() and 1 <= int(want) <= len(names):
        index = int(want) - 1
    else:
        raise ValueError(f"no workspace {want!r}; workspaces: {names}")
    return shape(await shellext.call("MoveToWorkspace", "si", [str(window_id), index]), names)


async def tile(window_id: str, mode: str) -> dict:
    policy.require("write")
    if mode not in TILE_MODES:
        raise ValueError(f"mode must be one of {sorted(TILE_MODES)}")
    return shape(await shellext.call("TileWindow", "ss", [str(window_id), mode]), await _names())


async def set_minimized(window_id: str, minimized: bool) -> dict:
    policy.require("write")
    return shape(await shellext.call("MinimizeWindow", "sb", [str(window_id), bool(minimized)]),
                 await _names())


async def move_resize(window_id: str, x: int, y: int, width: int, height: int) -> dict:
    policy.require("write")
    check_geometry(x, y, width, height)
    return shape(await shellext.call("MoveResizeWindow", "siiii",
                                     [str(window_id), int(x), int(y), int(width), int(height)]),
                 await _names())


async def describe(window_id: str) -> dict:
    ws = (await list_windows())["windows"]
    for w in ws:
        if w["id"] == str(window_id):
            return w
    raise ValueError(f"no window with id {window_id}")


async def close(window_id: str) -> dict:
    """Like the window's close button: apps with unsaved work can still ask to save."""
    policy.require("dangerous")
    return shape(await shellext.call("CloseWindow", "s", [str(window_id)]), await _names())
