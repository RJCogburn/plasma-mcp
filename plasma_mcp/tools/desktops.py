"""Virtual desktops on KDE through KWin's VirtualDesktopManager (D-Bus): list, switch,
add, remove, rename.

Switching is navigation (like focus_window): no dry run, no snapshot. add / remove /
rename default to dry_run and are undoable; undoing a removal brings the desktop back
(same name and position) but the windows that moved off it stay where they went."""
from __future__ import annotations

import json
import sys

from dbus_next import Message, MessageType, Variant
from dbus_next.aio import MessageBus

from .. import kwin, policy, snapshots

VDM = "org.kde.KWin.VirtualDesktopManager"
VDM_PATH = "/VirtualDesktopManager"
ACTIONS = ("add", "remove", "rename")

COUNT_JS = """
var c = {};
var ws = workspace.windowList();
for (var i = 0; i < ws.length; i++) {
  var w = ws[i];
  if (!w.normalWindow || w.onAllDesktops) continue;
  for (var j = 0; j < w.desktops.length; j++) {
    var id = String(w.desktops[j].id);
    c[id] = (c[id] || 0) + 1;
  }
}
reply({counts: c});
"""


async def _call(member: str, signature: str = "", body=None, iface: str = VDM):
    bus = await MessageBus().connect()
    try:
        r = await bus.call(Message(destination="org.kde.KWin", path=VDM_PATH, interface=iface,
                                   member=member, signature=signature, body=body or []))
    finally:
        bus.disconnect()
    if r.message_type == MessageType.ERROR:
        raise RuntimeError(f"KWin {member}: {(r.body or [r.error_name])[0]}")
    return r.body


async def read() -> dict:
    (props,) = await _call("GetAll", "s", [VDM], iface="org.freedesktop.DBus.Properties")
    p = {k: v.value for k, v in props.items()}
    desks = [{"number": pos + 1, "id": did, "name": name}
             for pos, did, name in sorted(p.get("desktops", []))]
    return {"desktops": desks, "current": p.get("current"), "rows": p.get("rows", 1)}


def find(desks: list[dict], ref) -> dict:
    """A desktop by name, or by 1-based number."""
    want = str(ref).strip()
    for d in desks:
        if d["name"] == want:
            return d
    if want.isdigit() and 1 <= int(want) <= len(desks):
        return desks[int(want) - 1]
    raise ValueError(f"no desktop {ref!r}; desktops: {[d['name'] for d in desks]}")


def restore_command(**op) -> list[str]:
    """Undo via desktop_restore, which finds desktops by name + position (ids change when a
    removed desktop is brought back)."""
    return [sys.executable, "-m", "plasma_mcp.desktop_restore", json.dumps(op)]


async def _counts() -> dict[str, int]:
    try:
        return (await kwin.run(COUNT_JS)).get("counts", {})
    except Exception:
        return {}


async def list_desktops() -> dict:
    policy.require("read")
    st = await read()
    counts = await _counts()
    cur = next((d["name"] for d in st["desktops"] if d["id"] == st["current"]), None)
    return {"desktops": [{"number": d["number"], "name": d["name"], "current": d["id"] == st["current"],
                          "windows": counts.get(d["id"], 0)} for d in st["desktops"]],
            "current": cur, "rows": st["rows"]}


async def switch_desktop(desktop: str) -> dict:
    policy.require("write")
    st = await read()
    d = find(st["desktops"], desktop)
    prev = next((x["name"] for x in st["desktops"] if x["id"] == st["current"]), None)
    if d["id"] != st["current"]:
        await _call("Set", "ssv", [VDM, "current", Variant("s", d["id"])],
                    iface="org.freedesktop.DBus.Properties")
    return {"current": d["name"], "number": d["number"], "previous": prev}


async def manage_desktops(action: str, desktop: str | None = None, name: str | None = None,
                          dry_run: bool = True) -> dict:
    policy.require("write")
    if action not in ACTIONS:
        raise ValueError(f"action must be one of {list(ACTIONS)}")
    st = await read()
    desks = st["desktops"]
    if action == "add":
        new_name = (name or "").strip() or f"Desktop {len(desks) + 1}"
        plan = {"add": new_name, "number": len(desks) + 1}
        if dry_run:
            return {"dry_run": True, **plan}
        await _call("createDesktop", "us", [len(desks), new_name])
        after = (await read())["desktops"]
        old_ids = {d["id"] for d in desks}
        new = next((d for d in after if d["id"] not in old_ids), None)
        if new is None:
            raise RuntimeError("KWin didn't add the desktop (is the maximum of 20 reached?)")
        snapshots.take([], f"add desktop {new_name}", reapply=[restore_command(op="remove", name=new_name, position=new["number"] - 1)])
        return {**plan, "number": new["number"], "done": True}
    if desktop is None:
        raise ValueError(f"{action} needs `desktop` (a name or 1-based number)")
    d = find(desks, desktop)
    if action == "rename":
        new_name = (name or "").strip()
        if not new_name:
            raise ValueError("rename needs a non-empty `name`")
        plan = {"rename": d["name"], "to": new_name, "number": d["number"]}
        if dry_run:
            return {"dry_run": True, **plan}
        snapshots.take([], f"rename desktop {d['name']}",
                       reapply=[restore_command(op="rename", current=new_name, name=d["name"],
                                                position=d["number"] - 1)])
        await _call("setDesktopName", "ss", [d["id"], new_name])
        return {**plan, "done": True}
    # remove
    if len(desks) == 1:
        raise ValueError("refusing to remove the only desktop")
    moving = (await _counts()).get(d["id"], 0)
    plan = {"remove": d["name"], "number": d["number"], "windows_moved_off": moving}
    if moving:
        plan["note"] = ("its windows move to a neighbouring desktop; undo brings the desktop "
                        "back but not the windows")
    if dry_run:
        return {"dry_run": True, **plan}
    snapshots.take([], f"remove desktop {d['name']}",
                   reapply=[restore_command(op="create", name=d["name"], position=d["number"] - 1)])
    await _call("removeDesktop", "s", [d["id"]])
    return {**plan, "done": True}
