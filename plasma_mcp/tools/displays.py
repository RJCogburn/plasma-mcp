"""Displays (monitors) on KDE through kscreen-doctor: layout, mode, scale, rotation, primary,
brightness.

Layout changes are confirmed by the user: a notification asks "Keep these display
settings?" and the previous layout comes back unless they click Keep within CONFIRM_SECONDS
(a bad mode can leave a screen black, and the agent can't see that). Brightness changes
need no confirmation. Every applied change is snapshotted; undo re-applies the whole
previous layout (display_restore)."""
from __future__ import annotations

import asyncio
import json
import shutil
import sys

from dbus_next import Message, MessageType, Variant
from dbus_next.aio import MessageBus

from .. import policy, snapshots

CONFIRM_SECONDS = 20
ROTATIONS = {1: "normal", 2: "left", 4: "inverted", 8: "right"}
CLI_ROTATION = {"normal": "none", "left": "left", "right": "right", "inverted": "inverted"}
NOTIFY = ("org.freedesktop.Notifications", "/org/freedesktop/Notifications",
          "org.freedesktop.Notifications")


async def _doctor(*args: str) -> str:
    proc = await asyncio.create_subprocess_exec(
        "kscreen-doctor", *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), 20)
    except asyncio.TimeoutError:
        proc.kill()
        raise RuntimeError("kscreen-doctor timed out") from None
    if proc.returncode:
        raise RuntimeError(f"kscreen-doctor failed: {(err or out).decode(errors='replace').strip()[:300]}")
    return out.decode()


def mode_name(w: int, h: int, rate: float) -> str:
    return f"{w}x{h}@{round(rate)}"


def parse(j: dict) -> list[dict]:
    """kscreen-doctor -j -> internal display dicts (keys starting with _ are not shown)."""
    out = []
    for o in j.get("outputs", []):
        if not o.get("connected"):
            continue
        modes = [(m["id"], m["size"]["width"], m["size"]["height"], m["refreshRate"])
                 for m in o.get("modes", [])]
        cur = next((m for m in modes if m[0] == o.get("currentModeId")), None)
        rotation = ROTATIONS.get(o.get("rotation", 1), "normal")
        scale = o.get("scale", 1) or 1
        d = {"name": o["name"], "enabled": bool(o.get("enabled")), "primary": o.get("priority") == 1,
             "scale": scale, "rotation": rotation, "_modes": modes,
             "_preferred": (o.get("preferredModes") or [None])[0], "_priority": o.get("priority", 0),
             "_pos": (o["pos"]["x"], o["pos"]["y"]), "_mode_id": o.get("currentModeId")}
        if cur:
            w, h = cur[1], cur[2]
            d["mode"] = mode_name(w, h, cur[3])
            d["refresh"] = round(cur[3], 2)
            if rotation in ("left", "right"):
                w, h = h, w
            if d["enabled"]:
                d["geometry"] = {"x": o["pos"]["x"], "y": o["pos"]["y"],
                                 "width": round(w / scale), "height": round(h / scale)}
        if o.get("hdr") is not None:
            d["hdr"] = bool(o["hdr"])
        if "brightness" in o and not o.get("hdr"):
            d["brightness"] = round(o["brightness"] * 100)
        out.append(d)
    return out


def public(d: dict) -> dict:
    p = {k: v for k, v in d.items() if not k.startswith("_")}
    seen, names = set(), []
    for _, w, h, rate in sorted(d["_modes"], key=lambda m: (-m[1] * m[2], -m[3])):
        n = mode_name(w, h, rate)
        if n not in seen:
            seen.add(n)
            names.append(n)
    p["modes"] = names
    return p


async def read() -> list[dict]:
    return parse(json.loads(await _doctor("-j")))


def find(displays: list[dict], name: str) -> dict:
    for d in displays:
        if d["name"] == name:
            return d
    raise ValueError(f"no display {name!r}; connected: {[d['name'] for d in displays]}")


def match_mode(d: dict, spec: str) -> str:
    """'3840x2160@60', '3840x2160' (highest refresh) or 'preferred' -> kscreen mode id."""
    modes = d["_modes"]
    if spec == "preferred":
        if not d["_preferred"]:
            raise ValueError(f"{d['name']} reports no preferred mode")
        return d["_preferred"]
    size, _, rate = spec.partition("@")
    try:
        w, h = (int(v) for v in size.lower().split("x"))
        want = float(rate) if rate else None
    except ValueError:
        raise ValueError("mode must look like '1920x1080@60', '1920x1080' or 'preferred'") from None
    same = [m for m in modes if m[1] == w and m[2] == h]
    if want is not None:
        same = [m for m in same if abs(m[3] - want) < 0.6]
    if not same:
        raise ValueError(f"{d['name']} has no mode {spec}; see list_displays")
    if want is not None:
        return min(same, key=lambda m: abs(m[3] - want))[0]
    return max(same, key=lambda m: m[3])[0]


def layout_args(displays: list[dict]) -> list[str]:
    """kscreen-doctor arguments that recreate the whole layout (used to revert and undo)."""
    args = []
    for d in displays:
        p = f"output.{d['name']}."
        if not d["enabled"]:
            args.append(p + "disable")
            continue
        args += [p + "enable", p + f"mode.{d['_mode_id']}", p + f"scale.{d['scale']}",
                 p + f"rotation.{CLI_ROTATION[d['rotation']]}",
                 p + f"position.{d['_pos'][0]},{d['_pos'][1]}"]
        if d["_priority"]:
            args.append(p + f"priority.{d['_priority']}")
        if "brightness" in d:
            args.append(p + f"brightness.{d['brightness']}")
    return args


def restore_command(desktop: str, payload) -> list[str]:
    return [sys.executable, "-m", "plasma_mcp.display_restore",
            json.dumps({"desktop": desktop, "layout": payload})]


def build_args(displays: list[dict], d: dict, mode=None, scale=None, rotation=None, position=None,
               enabled=None, primary=None, brightness=None) -> tuple[list[str], bool]:
    """-> (kscreen-doctor args, whether the layout changes and needs confirmation)."""
    p = f"output.{d['name']}."
    args, layout = [], False
    if enabled is False:
        if not any(o["enabled"] for o in displays if o is not d):
            raise ValueError("refusing to turn off the only enabled display")
        if primary:
            raise ValueError("a disabled display can't be primary")
        return [p + "disable"], True
    if enabled is True and not d["enabled"]:
        args.append(p + "enable")
    if mode is not None:
        args.append(p + f"mode.{match_mode(d, mode)}")
    if scale is not None:
        if not 0.5 <= scale <= 4:
            raise ValueError("scale must be between 0.5 and 4")
        args.append(p + f"scale.{scale:g}")
    if rotation is not None:
        if rotation not in CLI_ROTATION:
            raise ValueError(f"rotation must be one of {list(CLI_ROTATION)}")
        args.append(p + f"rotation.{CLI_ROTATION[rotation]}")
    if position is not None:
        if len(position) != 2:
            raise ValueError("position must be [x, y]")
        args.append(p + f"position.{int(position[0])},{int(position[1])}")
    if primary:
        args.append(p + "priority.1")
    elif primary is False and d["primary"]:
        raise ValueError("make another display primary instead (primary=true on it)")
    layout = bool(args)
    if brightness is not None:
        if d.get("hdr"):
            raise ValueError(f"{d['name']} is in HDR mode; kscreen only sets brightness on SDR screens")
        if "brightness" not in d:
            raise ValueError(f"{d['name']} doesn't support brightness control (DDC/CI)")
        if not 0 <= brightness <= 100:
            raise ValueError("brightness must be 0-100")
        args.append(p + f"brightness.{int(brightness)}")
    if not args:
        raise ValueError("nothing to change: pass mode, scale, rotation, position, enabled, "
                         "primary or brightness")
    return args, layout


async def ask_keep(summary: str, body: str, seconds: int = CONFIRM_SECONDS) -> str:
    """Notification with Keep/Revert buttons -> 'kept', 'reverted' (button or dismissed) or
    'timeout'."""
    bus = await MessageBus().connect()
    try:
        await bus.call(Message(destination="org.freedesktop.DBus", path="/org/freedesktop/DBus",
                               interface="org.freedesktop.DBus", member="AddMatch", signature="s",
                               body=[f"type='signal',interface='{NOTIFY[2]}'"]))
        events: asyncio.Queue = asyncio.Queue()

        def on_message(m):
            if m.message_type == MessageType.SIGNAL and m.interface == NOTIFY[2]:
                events.put_nowait((m.member, m.body))

        bus.add_message_handler(on_message)
        reply = await bus.call(Message(
            destination=NOTIFY[0], path=NOTIFY[1], interface=NOTIFY[2], member="Notify",
            signature="susssasa{sv}i",
            body=["plasma-mcp", 0, "video-display", summary, body,
                  ["keep", "Keep", "revert", "Revert"],
                  {"urgency": Variant("y", 2), "resident": Variant("b", True)}, seconds * 1000]))
        if reply.message_type == MessageType.ERROR:
            return "timeout"  # no notification server: nobody can confirm, so revert
        nid = reply.body[0]
        deadline = asyncio.get_running_loop().time() + seconds
        try:
            while True:
                left = deadline - asyncio.get_running_loop().time()
                if left <= 0:
                    return "timeout"
                try:
                    member, args = await asyncio.wait_for(events.get(), left)
                except asyncio.TimeoutError:
                    return "timeout"
                if args and args[0] == nid:
                    if member == "ActionInvoked":
                        return "kept" if args[1] == "keep" else "reverted"
                    if member == "NotificationClosed":
                        return "timeout" if args[1] == 1 else "reverted"
        finally:
            await bus.call(Message(destination=NOTIFY[0], path=NOTIFY[1], interface=NOTIFY[2],
                                   member="CloseNotification", signature="u", body=[nid]))
            bus.remove_message_handler(on_message)
    finally:
        bus.disconnect()


async def list_displays() -> dict:
    policy.require("read")
    return {"displays": [public(d) for d in await read()]}


async def set_display(name: str, mode: str | None = None, scale: float | None = None,
                      rotation: str | None = None, position: list[int] | None = None,
                      enabled: bool | None = None, primary: bool | None = None,
                      brightness: int | None = None, dry_run: bool = True) -> dict:
    policy.require("write")
    displays = await read()
    d = find(displays, name)
    args, layout = build_args(displays, d, mode, scale, rotation, position, enabled, primary,
                              brightness)
    if dry_run:
        return {"dry_run": True, "display": public(d), "would_run": ["kscreen-doctor", *args],
                "needs_confirmation": layout}
    before = layout_args(displays)
    snap = snapshots.take([], f"set_display {name}", reapply=[restore_command("kde", before)])
    await _doctor(*args)
    out: dict = {"applied": ["kscreen-doctor", *args]}
    if layout:
        answer = await ask_keep("Keep these display settings?",
                                f"plasma-mcp changed {name}. Reverting in {CONFIRM_SECONDS} s "
                                "unless you click Keep.")
        out["confirmation"] = answer
        if answer != "kept":
            await _doctor(*before)
            shutil.rmtree(snap, ignore_errors=True)  # nothing left to undo
            out["reverted"] = True
    out["display"] = public(find(await read(), name))
    return out
