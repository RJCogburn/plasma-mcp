"""Displays on GNOME through org.gnome.Mutter.DisplayConfig (what GNOME Settings uses).

Changes are applied persistently, so GNOME Shell shows its own "Keep these display
settings?" dialog and reverts by itself unless the user keeps them. Brightness isn't
available (Mutter has no API for external monitors)."""
from __future__ import annotations

import asyncio
import shutil

from dbus_next import Message, MessageType
from dbus_next.aio import MessageBus

from .. import policy, snapshots
from ..tools.displays import CONFIRM_SECONDS, CLI_ROTATION, mode_name, restore_command

DEST, PATH = "org.gnome.Mutter.DisplayConfig", "/org/gnome/Mutter/DisplayConfig"
TRANSFORMS = {0: "normal", 1: "left", 2: "inverted", 3: "right"}
PERSISTENT = 2
POLL, GRACE = 1.0, 3.0  # seconds: state polling while the shell's dialog is up


async def _call(member: str, signature: str = "", body=None):
    bus = await MessageBus().connect()
    try:
        r = await bus.call(Message(destination=DEST, path=PATH, interface=DEST, member=member,
                                   signature=signature, body=body or []))
    finally:
        bus.disconnect()
    if r.message_type == MessageType.ERROR:
        raise RuntimeError(f"Mutter: {(r.body or [r.error_name])[0]}")
    return r.body


def parse(state) -> tuple[int, list[dict]]:
    serial, monitors, logical, props = state
    physical = props.get("layout-mode") is not None and props["layout-mode"].value == 2
    placed = {}
    for x, y, scale, transform, primary, mons, _ in logical:
        for m in mons:
            placed[m[0]] = (x, y, scale, transform, primary)
    out = []
    for (connector, *_), modes, mprops in monitors:
        ms = [(m[0], m[1], m[2], m[3], list(m[5])) for m in modes]
        cur = next((m for m in modes if m[6].get("is-current") and m[6]["is-current"].value), None)
        pref = next((m[0] for m in modes if m[6].get("is-preferred") and m[6]["is-preferred"].value),
                    None)
        p = placed.get(connector)
        d = {"name": connector, "enabled": p is not None, "primary": bool(p and p[4]),
             "scale": p[2] if p else 1.0, "rotation": TRANSFORMS.get(p[3] % 4, "normal") if p else "normal",
             "_modes": ms, "_preferred": pref, "_mode_id": cur[0] if cur else None,
             "_pos": (p[0], p[1]) if p else (0, 0), "_transform": p[3] if p else 0}
        if mprops.get("display-name"):
            d["description"] = mprops["display-name"].value
        if cur:
            w, h = cur[1], cur[2]
            d["mode"] = mode_name(w, h, cur[3])
            d["refresh"] = round(cur[3], 2)
            if p:
                if p[3] % 2:
                    w, h = h, w
                div = 1 if physical else p[2]
                d["geometry"] = {"x": p[0], "y": p[1], "width": round(w / div),
                                 "height": round(h / div)}
        out.append(d)
    return serial, out


def public(d: dict) -> dict:
    from ..tools.displays import public as kde_public
    return kde_public({**d, "_modes": [m[:4] for m in d["_modes"]]})


async def read() -> tuple[int, list[dict]]:
    return parse(await _call("GetCurrentState"))


def layout_of(displays: list[dict]) -> dict:
    return {d["name"]: {"enabled": d["enabled"], "mode": d["_mode_id"], "scale": d["scale"],
                        "transform": d["_transform"], "x": d["_pos"][0], "y": d["_pos"][1],
                        "primary": d["primary"]} for d in displays}


async def apply(layout: dict, serial: int | None = None) -> None:
    if serial is None:
        serial, _ = await read()
    groups = [[c["x"], c["y"], float(c["scale"]), int(c["transform"]), bool(c["primary"]),
               [[name, c["mode"], {}]]] for name, c in layout.items() if c["enabled"]]
    if groups and not any(g[4] for g in groups):
        groups[0][4] = True  # (dbus-next wants structs as lists)
    await _call("ApplyMonitorsConfig", "uua(iiduba(ssa{sv}))a{sv}",
                [serial, PERSISTENT, groups, {}])


def _mode(d: dict, spec: str):
    from ..tools.displays import match_mode
    return next(m for m in d["_modes"] if m[0] == match_mode({**d, "_modes": [m[:4] for m in d["_modes"]]}, spec))


def change(displays: list[dict], name: str, mode=None, scale=None, rotation=None, position=None,
           enabled=None, primary=None, brightness=None) -> dict:
    """-> the new layout dict (validated against the monitor's modes and scales)."""
    if brightness is not None:
        raise ValueError("GNOME has no brightness control for external monitors")
    d = next((x for x in displays if x["name"] == name), None)
    if d is None:
        raise ValueError(f"no display {name!r}; connected: {[x['name'] for x in displays]}")
    layout = layout_of(displays)
    c = layout[name]
    if enabled is False:
        if not any(x["enabled"] for x in displays if x is not d):
            raise ValueError("refusing to turn off the only enabled display")
        c["enabled"] = False
        return layout
    if not any(v is not None for v in (mode, scale, rotation, position, enabled, primary)):
        raise ValueError("nothing to change: pass mode, scale, rotation, position, enabled or primary")
    if enabled:
        c["enabled"] = True
    m = _mode(d, mode) if mode is not None else next(
        (x for x in d["_modes"] if x[0] == (c["mode"] or d["_preferred"])), d["_modes"][0])
    c["mode"] = m[0]
    if scale is not None:
        close = [s for s in m[4] if abs(s - scale) < 0.01]
        if not close:
            raise ValueError(f"scale {scale} isn't supported at {mode_name(*m[1:4])}; supported: "
                             f"{[round(s, 4) for s in m[4]]}")
        c["scale"] = close[0]
    elif c["scale"] not in m[4] and m[4]:
        c["scale"] = min(m[4], key=lambda s: abs(s - c["scale"]))
    if rotation is not None:
        if rotation not in CLI_ROTATION:
            raise ValueError(f"rotation must be one of {list(CLI_ROTATION)}")
        c["transform"] = {v: k for k, v in TRANSFORMS.items()}[rotation]
    if position is not None:
        if len(position) != 2:
            raise ValueError("position must be [x, y]")
        c["x"], c["y"] = int(position[0]), int(position[1])
    if primary:
        for v in layout.values():
            v["primary"] = False
        c["primary"] = True
    elif primary is False and c["primary"]:
        raise ValueError("make another display primary instead (primary=true on it)")
    return layout


async def list_displays() -> dict:
    policy.require("read")
    _, displays = await read()
    return {"displays": [public(d) for d in displays]}


async def set_display(name: str, mode=None, scale=None, rotation=None, position=None,
                      enabled=None, primary=None, brightness=None, dry_run: bool = True) -> dict:
    policy.require("write")
    serial, displays = await read()
    new = change(displays, name, mode, scale, rotation, position, enabled, primary, brightness)
    before = layout_of(displays)
    if dry_run:
        return {"dry_run": True, "display": public(next(d for d in displays if d["name"] == name)),
                "would_apply": new[name], "needs_confirmation": True}
    snap = snapshots.take([], f"set_display {name}", reapply=[restore_command("gnome", before)])
    await apply(new, serial)
    # GNOME Shell asks "Keep these display settings?" and reverts on its own; watch for that.
    outcome = "kept"
    loop = asyncio.get_running_loop()
    deadline = loop.time() + CONFIRM_SECONDS + GRACE
    while loop.time() < deadline:
        await asyncio.sleep(POLL)
        _, now = await read()
        if layout_of(now) == before:
            outcome = "reverted"
            shutil.rmtree(snap, ignore_errors=True)  # nothing left to undo
            break
    _, now = await read()
    return {"applied": new[name], "confirmation": outcome,
            **({"reverted": True} if outcome == "reverted" else {}),
            "display": public(next(d for d in now if d["name"] == name))}
