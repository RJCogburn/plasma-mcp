"""Installed applications (XDG .desktop entries) and launching them.

Only installed desktop entries can be launched, never arbitrary commands. KDE launches
through `kstart --application` (so the app gets its own systemd scope, like a launch from
the menu); GNOME and other desktops through `gio launch`, falling back to `gtk-launch`."""
from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
from pathlib import Path

from .. import policy
from ..desktop import DESKTOP, KDE

MAX_RESULTS = 100
WINDOW_WAIT = 5.0  # seconds to wait for a launched app's first window


def _data_dirs() -> list[Path]:
    home = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    dirs = os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share"
    return [Path(home)] + [Path(d) for d in dirs.split(":") if d]


def _parse(path: Path) -> dict[str, str]:
    """The [Desktop Entry] group's unlocalized keys."""
    entry: dict[str, str] = {}
    group = None
    try:
        text = path.read_text(errors="replace")
    except OSError:
        return entry
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("["):
            group = line
            continue
        if group == "[Desktop Entry]" and "=" in line:
            k, v = line.split("=", 1)
            k = k.strip()
            if "[" not in k:
                entry.setdefault(k, v.strip())
    return entry


def _desktops() -> set[str]:
    return {d.lower() for d in os.environ.get("XDG_CURRENT_DESKTOP", "").split(":") if d}


def _shown(e: dict[str, str]) -> bool:
    if e.get("Type") != "Application" or e.get("NoDisplay") == "true" or e.get("Hidden") == "true":
        return False
    current = _desktops()
    only = {d.lower() for d in e.get("OnlyShowIn", "").split(";") if d}
    if only and not only & current:
        return False
    if {d.lower() for d in e.get("NotShowIn", "").split(";") if d} & current:
        return False
    try_exec = e.get("TryExec")
    if try_exec and not (shutil.which(try_exec) or os.access(try_exec, os.X_OK)):
        return False
    return True


def _installed(e: dict[str, str]) -> bool:
    """Any launchable application, menu entry or not (URL/MIME handlers are often NoDisplay)."""
    if e.get("Type") != "Application" or e.get("Hidden") == "true":
        return False
    try_exec = e.get("TryExec")
    return not try_exec or bool(shutil.which(try_exec) or os.access(try_exec, os.X_OK))


def index(include_hidden: bool = False) -> dict[str, dict]:
    """desktop id -> {path, entry}. Earlier data dirs win (user entries override system).
    include_hidden also keeps NoDisplay entries and ones not shown on this desktop."""
    apps: dict[str, dict] = {}
    seen: set[str] = set()
    for base in _data_dirs():
        root = base / "applications"
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*.desktop")):
            app_id = str(path.relative_to(root)).replace("/", "-")
            if app_id in seen:
                continue
            seen.add(app_id)  # a hidden user entry still masks the system one
            e = _parse(path)
            if (_installed if include_hidden else _shown)(e):
                apps[app_id] = {"path": str(path), "entry": e}
    return apps


def _summary(app_id: str, e: dict[str, str]) -> dict:
    out = {"id": app_id, "name": e.get("Name", app_id)}
    for key, field in (("GenericName", "generic_name"), ("Comment", "comment")):
        if e.get(key):
            out[field] = e[key]
    if e.get("Categories"):
        out["categories"] = [c for c in e["Categories"].split(";") if c]
    return out


def list_apps(query: str | None = None) -> dict:
    policy.require("read")
    apps = index()
    q = (query or "").lower().strip()
    hits = []
    for app_id, a in sorted(apps.items(), key=lambda kv: kv[1]["entry"].get("Name", kv[0]).lower()):
        e = a["entry"]
        hay = " ".join([app_id, e.get("Name", ""), e.get("GenericName", ""), e.get("Comment", ""),
                        e.get("Keywords", ""), e.get("Categories", "")]).lower()
        if not q or all(word in hay for word in q.split()):
            hits.append(_summary(app_id, e))
    return {"apps": hits[:MAX_RESULTS], "total": len(hits),
            **({"truncated": True} if len(hits) > MAX_RESULTS else {})}


def resolve(app_id: str) -> tuple[str, dict]:
    apps = index()
    want = app_id if app_id.endswith(".desktop") else app_id + ".desktop"
    if want in apps:
        return want, apps[want]
    close = [i for i in apps if app_id.lower() in i.lower()
             or app_id.lower() in apps[i]["entry"].get("Name", "").lower()][:5]
    raise ValueError(f"no installed app {app_id!r}" + (f"; did you mean {close}?" if close else
                                                       "; see list_apps"))


def _command(app_id: str, path: str) -> list[str]:
    if DESKTOP == KDE and shutil.which("kstart"):
        return ["kstart", "--application", app_id.removesuffix(".desktop")]
    if shutil.which("gio"):
        return ["gio", "launch", path]
    if shutil.which("gtk-launch"):
        return ["gtk-launch", app_id]
    raise RuntimeError("no launcher found (need kstart, gio or gtk-launch)")


async def _window_ids(list_windows) -> set[str] | None:
    try:
        return {w["id"] for w in (await list_windows())["windows"]}
    except Exception:
        return None


async def launch_app(app_id: str, dry_run: bool = True, list_windows=None) -> dict:
    """Launch an installed app; with list_windows, wait briefly and report its new windows."""
    policy.require("write")
    app_id, app = resolve(app_id)
    cmd = _command(app_id, app["path"])
    info = _summary(app_id, app["entry"])
    if dry_run:
        return {"dry_run": True, "would_launch": info, "command": cmd}
    before = await _window_ids(list_windows) if list_windows else None
    proc = await asyncio.create_subprocess_exec(*cmd, stdin=subprocess.DEVNULL,
                                                stdout=subprocess.DEVNULL,
                                                stderr=subprocess.PIPE, start_new_session=True)
    try:
        _, err = await asyncio.wait_for(proc.communicate(), 10)
    except asyncio.TimeoutError:
        err = b""  # launcher still running (gtk-launch can wait); the app is starting anyway
    if proc.returncode not in (0, None):
        raise RuntimeError(f"{cmd[0]} failed: {err.decode(errors='replace').strip()[:300]}")
    out = {"launched": info}
    if before is not None:
        new = []
        deadline = asyncio.get_running_loop().time() + WINDOW_WAIT
        while asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(0.25)
            try:
                ws = (await list_windows())["windows"]
            except Exception:
                break
            new = [w for w in ws if w["id"] not in before]
            if new:
                break
        out["new_windows"] = new
        if not new:
            out["note"] = ("no new window within 5 s: the app may still be starting, run in the "
                           "background, or have focused an existing window")
    return out

