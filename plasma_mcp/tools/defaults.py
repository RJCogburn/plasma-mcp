"""Default applications: which installed app opens a file type or URL scheme (XDG
mimeapps.list, all desktops). On KDE the browser and terminal also live in kdeglobals
[General], which Plasma's own settings page writes, so those are kept in step."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

from .. import inifile, policy, snapshots
from ..desktop import DESKTOP, KDE
from . import apps, settings

DEFAULTS = "Default Applications"
ADDED = "Added Associations"
REMOVED = "Removed Associations"

CATEGORIES: dict[str, list[str]] = {
    "browser": ["x-scheme-handler/http", "x-scheme-handler/https", "text/html", "application/xhtml+xml"],
    "email": ["x-scheme-handler/mailto"],
    "file_manager": ["inode/directory"],
    "text_editor": ["text/plain"],
    "image_viewer": ["image/png", "image/jpeg", "image/gif", "image/webp"],
    "pdf_viewer": ["application/pdf"],
    "video_player": ["video/mp4", "video/x-matroska", "video/webm"],
    "music_player": ["audio/mpeg", "audio/flac", "audio/ogg"],
}
TERMINAL = "terminal"  # KDE only: kdeglobals [General] TerminalService / TerminalApplication
_MIME = re.compile(r"^[a-z0-9][a-z0-9.+-]*/[A-Za-z0-9][A-Za-z0-9.+_-]*$")
MAX_CANDIDATES = 30


def _desktop_names() -> list[str]:
    return [d.lower() for d in os.environ.get("XDG_CURRENT_DESKTOP", "").split(":") if d]


def _config_dirs() -> list[Path]:
    dirs = os.environ.get("XDG_CONFIG_DIRS") or "/etc/xdg"
    return [snapshots.CONFIG_HOME] + [Path(d) for d in dirs.split(":") if d]


def mimeapps_files() -> list[Path]:
    """Lookup order of the XDG MIME applications spec: per directory, desktop-specific first."""
    out = []
    for base in _config_dirs() + [d / "applications" for d in apps._data_dirs()]:
        out += [base / f"{d}-mimeapps.list" for d in _desktop_names()] + [base / "mimeapps.list"]
    return out


def _read(path: Path) -> str:
    try:
        return path.read_text(errors="replace")
    except OSError:
        return ""


def _ids(value: str) -> list[str]:
    return [v.strip() for v in value.split(";") if v.strip()]


def _xdg_query(mime: str) -> str | None:
    if not shutil.which("xdg-mime"):
        return None
    try:
        r = subprocess.run(["xdg-mime", "query", "default", mime], capture_output=True, text=True,
                           timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout.strip() or None


def default_for(mime: str, installed: dict[str, dict]) -> str | None:
    """The effective default: the first installed [Default Applications] entry in lookup
    order, else whatever xdg-mime resolves (desktop preference / mimeinfo.cache)."""
    for path in mimeapps_files():
        for app_id in _ids(inifile.read_group(_read(path), DEFAULTS).get(mime, "")):
            if app_id in installed:
                return app_id
    found = _xdg_query(mime)
    return found if found in installed else None


def _handles(entry: dict[str, str], mime: str) -> bool:
    return mime in _ids(entry.get("MimeType", ""))


def candidates(mime: str, installed: dict[str, dict]) -> list[str]:
    found = {i for i, a in installed.items() if _handles(a["entry"], mime)}
    for path in mimeapps_files():
        found |= {i for i in _ids(inifile.read_group(_read(path), ADDED).get(mime, "")) if i in installed}
    return sorted(found, key=lambda i: installed[i]["entry"].get("Name", i).lower())


def _app(app_id: str | None, installed: dict[str, dict]) -> dict | None:
    if not app_id:
        return None
    e = installed.get(app_id, {}).get("entry", {})
    return {"id": app_id, "name": e.get("Name", app_id)}


def _mimes(target: str) -> list[str]:
    if target in CATEGORIES:
        return CATEGORIES[target]
    if not _MIME.match(target):
        raise ValueError(f"{target!r} is neither a category ({', '.join(_categories())}) nor a "
                         "MIME type like 'text/plain' or 'x-scheme-handler/https'")
    return [target]


def _categories() -> list[str]:
    return list(CATEGORIES) + ([TERMINAL] if DESKTOP == KDE else [])


def _terminal() -> str:
    return settings.read_raw("kdeglobals", "General", "TerminalService") or "org.kde.konsole.desktop"


def list_default_apps(target: str | None = None) -> dict:
    policy.require("read")
    installed = apps.index(include_hidden=True)
    if target is None:
        rows = []
        for cat, mimes in CATEGORIES.items():
            found = {m: default_for(m, installed) for m in mimes}
            row = {"category": cat, "app": _app(found[mimes[0]], installed), "mime_types": mimes}
            differ = {m: a for m, a in found.items() if a != found[mimes[0]]}
            if differ:
                row["differs"] = differ
            rows.append(row)
        if DESKTOP == KDE:
            rows.append({"category": TERMINAL, "app": _app(_terminal(), installed)})
        return {"defaults": rows}
    if target == TERMINAL and DESKTOP == KDE:
        terms = sorted(i for i, a in installed.items()
                       if "TerminalEmulator" in a["entry"].get("Categories", ""))
        return {"category": TERMINAL, "app": _app(_terminal(), installed),
                "candidates": [_app(i, installed) for i in terms]}
    out = []
    for mime in _mimes(target):
        cands = candidates(mime, installed)
        row = {"mime_type": mime, "app": _app(default_for(mime, installed), installed),
               "candidates": [_app(i, installed) for i in cands[:MAX_CANDIDATES]]}
        if len(cands) > MAX_CANDIDATES:
            row["truncated"] = True
        out.append(row)
    return {"category": target, "mime_types": out} if target in CATEGORIES else out[0]


def _exec_command(entry: dict[str, str]) -> str:
    return " ".join(w for w in entry.get("Exec", "").split() if not w.startswith("%"))


def _resolve(app_id: str, installed: dict[str, dict]) -> str:
    want = app_id if app_id.endswith(".desktop") else app_id + ".desktop"
    if want in installed:
        return want
    return apps.resolve(app_id)[0]  # menu-app lookup for the helpful "did you mean"


def edit_mimeapps(text: str, mimes: list[str], app_id: str, associations: bool = True) -> str:
    """Make app_id the default for mimes; also list it first under [Added Associations] and
    drop it from [Removed Associations], as Plasma and GLib do."""
    for mime in mimes:
        text = inifile.set_key(text, DEFAULTS, mime, app_id)
        if not associations:
            continue
        added = [i for i in _ids(inifile.read_group(text, ADDED).get(mime, "")) if i != app_id]
        text = inifile.set_key(text, ADDED, mime, ";".join([app_id] + added) + ";")
        removed = _ids(inifile.read_group(text, REMOVED).get(mime, ""))
        if app_id in removed:
            rest = [i for i in removed if i != app_id]
            text = inifile.set_key(text, REMOVED, mime, ";".join(rest) + ";" if rest else None)
    return text


def set_default_app(target: str, app_id: str, dry_run: bool = True) -> dict:
    policy.require("write")
    installed = apps.index(include_hidden=True)
    app_id = _resolve(app_id, installed)
    app = _app(app_id, installed)
    entry = installed[app_id]["entry"]
    kde = DESKTOP == KDE
    if target == TERMINAL:
        if not kde:
            raise ValueError("the default terminal can only be set on KDE")
        old = _terminal()
        if old == app_id:
            return {"unchanged": True, "category": TERMINAL, "app": app}
        kv = {"TerminalService": app_id, "TerminalApplication": _exec_command(entry)}
        if dry_run:
            return {"dry_run": True, "category": TERMINAL, "from": _app(old, installed), "to": app}
        reapply = [settings.kwrite_command("kdeglobals", "General", k,
                                           settings.read_raw("kdeglobals", "General", k)) for k in kv]
        snap = snapshots.take(["kdeglobals"], f"default terminal -> {app_id}", reapply=reapply)
        for k, v in kv.items():
            subprocess.run(settings.kwrite_command("kdeglobals", "General", k, v), check=True, timeout=10)
        return {"category": TERMINAL, "from": _app(old, installed), "to": app,
                "snapshot": snap.name, "note": "undo_last reverts"}

    mimes = _mimes(target)
    changes = {m: default_for(m, installed) for m in mimes}
    changes = {m: old for m, old in changes.items() if old != app_id}
    out: dict = {"target": target, "app": app}
    unhandled = [m for m in mimes if not _handles(entry, m)]
    if unhandled:
        out["warning"] = f"{app_id} does not declare support for {', '.join(unhandled)}"
    browser_key = kde and target == "browser" and \
        settings.read_raw("kdeglobals", "General", "BrowserApplication") != app_id
    if not changes and not browser_key:
        return {**out, "unchanged": True}
    out["changes"] = {m: {"from": _app(old, installed)} for m, old in changes.items()}
    # A desktop-specific list in ~/.config wins over mimeapps.list: update it where it has a say.
    files = ["mimeapps.list"] + [
        f"{d}-mimeapps.list" for d in _desktop_names()
        if set(inifile.read_group(_read(snapshots.CONFIG_HOME / f"{d}-mimeapps.list"), DEFAULTS)) & set(mimes)]
    if dry_run:
        return {"dry_run": True, **out, "files": files + (["kdeglobals"] if browser_key else [])}
    reapply, after = [], []
    if browser_key:
        reapply.append(settings.kwrite_command("kdeglobals", "General", "BrowserApplication",
                                               settings.read_raw("kdeglobals", "General", "BrowserApplication")))
    if kde and shutil.which("kbuildsycoca6"):
        after.append(["kbuildsycoca6"])
    snap = snapshots.take(files + (["kdeglobals"] if browser_key else []),
                          f"default {target} -> {app_id}", reapply=reapply, after=after)
    for name in files:
        path = snapshots.CONFIG_HOME / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(edit_mimeapps(_read(path), mimes, app_id, associations=name == "mimeapps.list"))
    if browser_key:
        subprocess.run(settings.kwrite_command("kdeglobals", "General", "BrowserApplication", app_id),
                       check=True, timeout=10)
    if after:
        subprocess.run(after[0], capture_output=True, timeout=60)  # KDE apps read defaults from ksycoca
    return {**out, "snapshot": snap.name, "note": "undo_last reverts"}
