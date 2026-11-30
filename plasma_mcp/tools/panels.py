"""Panels and widgets through plasmashell's scripting API (see shell.py).

Reads need the 'read' tier. Every change needs the 'dangerous' tier, defaults to
dry_run=True, and snapshots the layout files first. plasmashell keeps the layout in
memory and writes it back itself, so undo stops plasmashell, restores the files, then
starts it again (the panels briefly disappear).
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

from .. import panel_restore, policy, shell, snapshots

LAYOUT_FILES = ["plasma-org.kde.plasma.desktop-appletsrc", "plasmashellrc"]
PLASMASHELL = "plasma-plasmashell.service"
UNDO_STOP = [["systemctl", "--user", "stop", PLASMASHELL]]
UNDO_START = [["systemctl", "--user", "start", PLASMASHELL]]

PANEL_PROPS = {  # tool arg -> (scripting property, allowed values or None)
    "location": ("location", {"top", "bottom", "left", "right"}),
    "alignment": ("alignment", {"left", "center", "right"}),
    "hiding": ("hiding", {"none", "autohide", "dodgewindows", "windowsgobelow"}),
    "length_mode": ("lengthMode", {"fill", "fit", "custom"}),
    "height": ("height", None),
    "floating": ("floating", None),
}

DATA_DIRS = [Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share"))] + \
    [Path(d) for d in os.environ.get("XDG_DATA_DIRS", "/usr/local/share:/usr/share").split(":") if d]


def undo_commands() -> tuple[list[list[str]], list[list[str]]]:
    """(reapply, after) for a layout snapshot: stop plasmashell before the files are copied
    back, start it after, then re-apply the live panel settings captured right now."""
    live = panel_restore.capture()
    return UNDO_STOP, UNDO_START + ([panel_restore.command(live)] if live else [])


def snapshot(reason: str) -> Path:
    reapply, after = undo_commands()
    return snapshots.take(LAYOUT_FILES, reason, reapply=reapply, after=after)


def _done(what: str, snap: Path, result) -> dict:
    return {"done": what, "result": result, "snapshot": snap.name,
            "undo": "undo_last restores this (restarts plasmashell)"}


# -- reads -------------------------------------------------------------------------------
async def list_panels() -> dict:
    policy.require("read")
    return await shell.run("""
out({panels: panels().map(panelInfo), desktops: desktops().map(desktopInfo), locked: locked});
""")


async def list_widget_types(search: str | None = None) -> list[dict]:
    policy.require("read")
    ids = await shell.run("out(knownWidgetTypes);")
    meta = _widget_metadata()
    out = []
    for i in sorted(set(ids)):
        m = meta.get(i, {})
        row = {"plugin": i, **{k: v for k, v in m.items() if v}}
        if not search or search.lower() in json.dumps(row).lower():
            out.append(row)
    return out


def _widget_metadata() -> dict[str, dict]:
    """Name/description for widgets that ship a metadata.json (built-in ones are compiled
    plugins without one; their ids are descriptive enough)."""
    meta = {}
    for d in DATA_DIRS:
        for f in (d / "plasma/plasmoids").glob("*/metadata.json"):
            try:
                kp = json.loads(f.read_text()).get("KPlugin", {})
            except (OSError, ValueError):
                continue
            meta.setdefault(kp.get("Id") or f.parent.name,
                            {"name": kp.get("Name"), "description": kp.get("Description")})
    return meta


async def get_widget_config(widget_id: int, group: str = "General") -> dict:
    policy.require("read")
    return await shell.run("""
var f = findWidget(ARGS.id), w = f.w;
w.currentConfigGroup = ARGS.group ? ARGS.group.split("/") : [];
var values = {};
w.configKeys.forEach(function (k) { values[k] = w.readConfig(k); });
out({widget: w.id, plugin: w.type, container: f.c.id, group: ARGS.group,
     values: values, subgroups: w.configGroups});
""", id=int(widget_id), group=group)


# -- writes (dangerous tier) -----------------------------------------------------------
def _check_locked(state: dict):
    if state.get("locked"):
        raise shell.ShellError("widgets are locked (right-click the desktop > Unlock Widgets)")


async def add_widget(plugin: str, container_id: int, before_widget_id: int | None = None,
                     dry_run: bool = True) -> dict:
    policy.require("dangerous")
    args = dict(plugin=plugin, cid=int(container_id),
                before=None if before_widget_id is None else int(before_widget_id))
    state = await shell.run("""
if (knownWidgetTypes.indexOf(ARGS.plugin) < 0)
  fail("unknown widget plugin '" + ARGS.plugin + "' (see list_widget_types)");
var c = container(ARGS.cid);
if (ARGS.before !== null) {
  if (c.type !== "org.kde.panel") fail("before_widget_id only works in panels");
  var ok = c.widgets().some(function (w) { return w.id == ARGS.before; });
  if (!ok) fail("widget " + ARGS.before + " is not in container " + ARGS.cid);
}
out({locked: locked, container: c.type === "org.kde.panel" ? panelInfo(c) : desktopInfo(c)});
""", **args)
    _check_locked(state)
    where = f"before widget {before_widget_id}" if before_widget_id is not None else "at the end"
    what = f"add {plugin} to container {container_id} {where}"
    if dry_run:
        return {"dry_run": what, "container_now": state["container"],
                "next": "call again with dry_run=false"}
    snap = snapshot(what)
    for _ in range(12):  # a just-created panel isn't laid out yet (all widgets at 0)
        result = await shell.run(_ADD_WIDGET_JS, **args)
        if result != "LAYOUT_PENDING":
            await asyncio.sleep(0.5)  # let the new widget get laid out before reporting order
            result["container"] = await shell.run(
                "var c = container(ARGS.cid);"
                "out(c.type === 'org.kde.panel' ? panelInfo(c) : desktopInfo(c));", cid=args["cid"])
            return _done(what, snap, result)
        await asyncio.sleep(0.25)
    raise shell.ShellError(f"panel {container_id} isn't laid out yet, or widget {before_widget_id} "
                           "is hidden; nothing was added (the snapshot is harmless)")


# Panels insert at the item under (x, y) in layout coordinates. Widget geometry includes the
# panel's start margin, so positions are measured from the first widget.
_ADD_WIDGET_JS = """
var c = container(ARGS.cid), w;
if (ARGS.before === null) {
  w = c.addWidget(ARGS.plugin);
} else {
  var ws = c.widgets(), v = c.formFactor === "vertical", t = null;
  var pos0 = ws.map(function (x) { return v ? x.geometry.y : x.geometry.x; });
  var size = function (x) { return v ? x.geometry.height : x.geometry.width; };
  ws.forEach(function (x) { if (x.id == ARGS.before) t = x; });
  var distinct = pos0.filter(function (p, i) { return pos0.indexOf(p) === i; }).length;
  if (size(t) <= 0 || (ws.length > 1 && distinct === 1)) { out("LAYOUT_PENDING"); }
  else {
    var pos = (v ? t.geometry.y : t.geometry.x) - Math.min.apply(null, pos0) + 1;
    w = v ? c.addWidget(ARGS.plugin, 1, pos, -1, -1) : c.addWidget(ARGS.plugin, pos, 1, -1, -1);
  }
}
if (w !== undefined) {
  if (!w) fail("plasmashell refused to add " + ARGS.plugin);
  out({added: widgetInfo(w), container: c.type === "org.kde.panel" ? panelInfo(c) : desktopInfo(c)});
}
"""


async def remove_widget(widget_id: int, dry_run: bool = True) -> dict:
    policy.require("dangerous")
    state = await shell.run("""
var f = findWidget(ARGS.id);
out({locked: locked, widget: widgetInfo(f.w), container: f.c.id});
""", id=int(widget_id))
    _check_locked(state)
    what = f"remove widget {widget_id} ({state['widget']['plugin']}) from container {state['container']}"
    if dry_run:
        return {"dry_run": what, "next": "call again with dry_run=false"}
    snap = snapshot(what)
    result = await shell.run("findWidget(ARGS.id).w.remove(); out({removed: ARGS.id});",
                             id=int(widget_id))
    return _done(what, snap, result)


def _panel_changes(**kw) -> dict:
    changes = {}
    for arg, val in kw.items():
        if val is None:
            continue
        prop, allowed = PANEL_PROPS[arg]
        if allowed is not None and val not in allowed:
            raise ValueError(f"{arg} must be one of {sorted(allowed)}")
        if arg == "height" and not 16 <= int(val) <= 300:
            raise ValueError("height must be between 16 and 300 pixels")
        changes[prop] = int(val) if arg == "height" else bool(val) if arg == "floating" else val
    return changes


async def set_panel(panel_id: int, location: str | None = None, height: int | None = None,
                    alignment: str | None = None, hiding: str | None = None,
                    length_mode: str | None = None, floating: bool | None = None,
                    dry_run: bool = True) -> dict:
    policy.require("dangerous")
    changes = _panel_changes(location=location, height=height, alignment=alignment,
                             hiding=hiding, length_mode=length_mode, floating=floating)
    if not changes:
        raise ValueError("nothing to change")
    state = await shell.run("""
var p = panelById(ARGS.id); if (!p) fail("no panel with id " + ARGS.id + " (see list_panels)");
out({locked: locked, panel: panelInfo(p)});
""", id=int(panel_id))
    _check_locked(state)
    before = {k: state["panel"].get({"lengthMode": "length_mode"}.get(k, k)) for k in changes}
    what = f"panel {panel_id}: {before} -> {changes}"
    if dry_run:
        return {"dry_run": what, "next": "call again with dry_run=false"}
    snap = snapshot(f"set_panel {panel_id}")
    result = await shell.run("""
var p = panelById(ARGS.id);
for (var k in ARGS.changes) p[k] = ARGS.changes[k];
out(panelInfo(p));
""", id=int(panel_id), changes=changes)
    return _done(what, snap, result)


async def add_panel(location: str = "top", screen: int = 0, widgets: list[str] | None = None,
                    dry_run: bool = True) -> dict:
    policy.require("dangerous")
    _panel_changes(location=location)
    widgets = list(widgets or [])
    state = await shell.run("""
var bad = ARGS.widgets.filter(function (w) { return knownWidgetTypes.indexOf(w) < 0; });
if (bad.length) fail("unknown widget plugins " + JSON.stringify(bad) + " (see list_widget_types)");
if (ARGS.screen < 0 || ARGS.screen >= screenCount) fail("screen must be 0.." + (screenCount - 1));
out({locked: locked});
""", widgets=widgets, screen=int(screen))
    _check_locked(state)
    what = f"add a {location} panel on screen {screen} with {widgets or 'no widgets'}"
    if dry_run:
        return {"dry_run": what, "next": "call again with dry_run=false"}
    snap = snapshot(what)
    result = await shell.run("""
var p = new Panel; p.location = ARGS.location; p.screen = ARGS.screen;
ARGS.widgets.forEach(function (w) { p.addWidget(w); });
out(panelInfo(p));
""", location=location, screen=int(screen), widgets=widgets)
    return _done(what, snap, result)


async def remove_panel(panel_id: int, dry_run: bool = True) -> dict:
    policy.require("dangerous")
    state = await shell.run("""
var p = panelById(ARGS.id); if (!p) fail("no panel with id " + ARGS.id + " (see list_panels)");
out({locked: locked, panel: panelInfo(p), panels: panels().length});
""", id=int(panel_id))
    _check_locked(state)
    what = f"remove panel {panel_id} and its widgets {[w['plugin'] for w in state['panel']['widgets']]}"
    if dry_run:
        return {"dry_run": what, "panel": state["panel"], "next": "call again with dry_run=false"}
    snap = snapshot(f"remove_panel {panel_id}")
    await shell.run("panelById(ARGS.id).remove(); out(null);", id=int(panel_id))
    return _done(what, snap, {"removed": panel_id})


async def set_widget_config(widget_id: int, group: str, key: str, value: str,
                            dry_run: bool = True) -> dict:
    policy.require("dangerous")
    state = await shell.run("""
var f = findWidget(ARGS.id), w = f.w;
w.currentConfigGroup = ARGS.group ? ARGS.group.split("/") : [];
out({locked: locked, plugin: w.type, old: w.readConfig(ARGS.key, null), keys: w.configKeys});
""", id=int(widget_id), group=group, key=key)
    _check_locked(state)
    what = f"widget {widget_id} ({state['plugin']}) [{group}] {key}: {state['old']!r} -> {value!r}"
    if dry_run:
        known = key in state["keys"]
        return {"dry_run": what, "existing_keys": state["keys"],
                "note": None if known else f"'{key}' isn't set in this group yet; check the spelling",
                "next": "call again with dry_run=false"}
    snap = snapshot(f"set_widget_config {widget_id} {key}")
    result = await shell.run("""
var w = findWidget(ARGS.id).w;
w.currentConfigGroup = ARGS.group ? ARGS.group.split("/") : [];
w.writeConfig(ARGS.key, ARGS.value); w.reloadConfig();
out({value: w.readConfig(ARGS.key)});
""", id=int(widget_id), group=group, key=key, value=value)
    return _done(what, snap, result)
