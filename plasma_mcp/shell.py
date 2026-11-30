"""Run plasmashell desktop scripts (org.kde.PlasmaShell.evaluateScript) and get JSON back.

Arguments are passed as a JSON literal (`ARGS`), never spliced into the script text, so
caller-supplied strings can't inject code. The script reports with out(obj) exactly once.
"""
from __future__ import annotations

import json
import subprocess
from typing import Any

from dbus_next import Message, MessageType
from dbus_next.aio import MessageBus

PRELUDE = r"""
function out(o) { print(JSON.stringify(o)); }
function fail(msg) { throw new Error(msg); }
function containers() { return panels().concat(desktops()); }
function ordered(c) {  // live visual order (AppletOrder in the config can lag behind)
  var ws = c.widgets().slice();
  if (c.type !== "org.kde.panel") return ws;
  var v = c.formFactor === "vertical";
  ws.sort(function (a, b) { return v ? a.geometry.y - b.geometry.y : a.geometry.x - b.geometry.x; });
  return ws;
}
function widgetInfo(w) { return {id: w.id, plugin: w.type}; }
function panelInfo(p) {
  return {id: p.id, screen: p.screen, location: p.location, height: p.height,
          alignment: p.alignment, hiding: p.hiding, length_mode: p.lengthMode,
          floating: p.floating, widgets: ordered(p).map(widgetInfo)};
}
function desktopInfo(d) {
  return {id: d.id, screen: d.screen, wallpaper_plugin: d.wallpaperPlugin,
          widgets: d.widgets().map(widgetInfo)};
}
function container(id) {
  var cs = containers();
  for (var i = 0; i < cs.length; i++) if (cs[i].id == id) return cs[i];
  fail("no panel or desktop with id " + id + " (see list_panels)");
}
function findWidget(id) {
  var cs = containers();
  for (var i = 0; i < cs.length; i++) {
    var ws = cs[i].widgets();
    for (var j = 0; j < ws.length; j++) if (ws[j].id == id) return {w: ws[j], c: cs[i]};
  }
  fail("no widget with id " + id + " (see list_panels)");
}
"""


class ShellError(RuntimeError):
    pass


def _script(body: str, args: dict) -> str:
    return PRELUDE + f"var ARGS = {json.dumps(args)};\n" + body


def run_sync(body: str, timeout: float = 10, **args: Any) -> Any:
    """Blocking variant (qdbus6) for sync callers such as snapshots and undo commands."""
    r = subprocess.run(["qdbus6", "org.kde.plasmashell", "/PlasmaShell",
                        "org.kde.PlasmaShell.evaluateScript", _script(body, args)],
                       capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise ShellError(f"plasmashell: {(r.stderr or r.stdout).strip().splitlines()[-1:]}")
    text = r.stdout.strip()
    return json.loads(text) if text else None


async def run(body: str, **args: Any) -> Any:
    """Evaluate PRELUDE + `var ARGS = {...};` + body in plasmashell; return out()'s value."""
    script = _script(body, args)
    bus = await MessageBus().connect()
    try:
        r = await bus.call(Message(destination="org.kde.plasmashell", path="/PlasmaShell",
                                   interface="org.kde.PlasmaShell", member="evaluateScript",
                                   signature="s", body=[script]))
    finally:
        bus.disconnect()
    if r.message_type == MessageType.ERROR:
        msg = str(r.body[0]) if r.body else r.error_name
        msg = msg.split("\n\nBacktrace")[0].removeprefix("Error: ")
        raise ShellError(f"plasmashell: {msg}")
    text = (r.body[0] if r.body else "").strip()
    return json.loads(text) if text else None
