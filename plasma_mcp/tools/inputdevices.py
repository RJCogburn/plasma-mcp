"""Mice, touchpads and keyboards on KDE.

Pointer settings: KWin's org.kde.KWin.InputDevice D-Bus objects (one per device, by sysName
such as event3). Setting a property applies it live and KWin itself saves it to kcminputrc
[Libinput][vendor][product][name], so undo sets the old values back over D-Bus
(input_restore, which finds the device by vendor/product/name: event numbers change across
reboots) and then copies kcminputrc back.

Keyboard repeat: kcminputrc [Keyboard] (KWin watches it -> kwriteconfig6 --notify).
Layouts: kxkbrc [Layout] + the org.kde.keyboard reloadConfig signal; switching between the
configured layouts goes through org.kde.KeyboardLayouts on /Layouts."""
from __future__ import annotations

import difflib
import json
import subprocess
import sys
from pathlib import Path

from dbus_next import Message, MessageType, Variant
from dbus_next.aio import MessageBus

from .. import policy, snapshots
from .settings import kwrite_command, read_raw

KWIN, ROOT, IFACE = "org.kde.KWin", "/org/kde/KWin/InputDevice", "org.kde.KWin.InputDevice"
MANAGER = "org.kde.KWin.InputDeviceManager"
PROPS = "org.freedesktop.DBus.Properties"
XKB_RULES = Path("/usr/share/X11/xkb/rules/evdev.lst")

# tool argument -> (D-Bus property, signature, property saying the device supports it)
POINTER = {
    "speed": ("pointerAcceleration", "d", "supportsPointerAcceleration"),
    "natural_scroll": ("naturalScroll", "b", "supportsNaturalScroll"),
    "left_handed": ("leftHanded", "b", "supportsLeftHanded"),
    "scroll_speed": ("scrollFactor", "d", None),
    "middle_click_emulation": ("middleEmulation", "b", "supportsMiddleEmulation"),
    "tap_to_click": ("tapToClick", "b", "tapFingerCount"),
    "disable_while_typing": ("disableWhileTyping", "b", "supportsDisableWhileTyping"),
}
ACCEL = {"flat": "pointerAccelerationProfileFlat", "adaptive": "pointerAccelerationProfileAdaptive"}
SCROLL = {"two_finger": "scrollTwoFinger", "edge": "scrollEdge"}
SCROLL_SUPPORT = {"two_finger": "supportsScrollTwoFinger", "edge": "supportsScrollEdge"}

KB_FILE, KB_GROUP = "kcminputrc", "Keyboard"
KB_DEFAULTS = {"KeyRepeat": "repeat", "RepeatDelay": "600", "RepeatRate": "25"}
LAYOUT_FILE, LAYOUT_GROUP = "kxkbrc", "Layout"
RELOAD_LAYOUTS = ["dbus-send", "--session", "--type=signal", "/Layouts", "org.kde.keyboard.reloadConfig"]


# -- D-Bus ---------------------------------------------------------------------------------
async def _call(path: str, iface: str, member: str, signature: str = "", body=None,
                dest: str = KWIN):
    bus = await MessageBus().connect()
    try:
        r = await bus.call(Message(destination=dest, path=path, interface=iface, member=member,
                                   signature=signature, body=body or []))
    finally:
        bus.disconnect()
    if r.message_type == MessageType.ERROR:
        raise RuntimeError(f"{member}: {(r.body or [r.error_name])[0]}")
    return r.body


async def devices() -> list[dict]:
    """Every KWin input device's properties (plain values), keyed like D-Bus."""
    (names,) = await _call(ROOT, PROPS, "Get", "ss", [MANAGER, "devicesSysNames"])
    out = []
    for n in names.value:
        try:
            (props,) = await _call(f"{ROOT}/{n}", PROPS, "GetAll", "s", [IFACE])
        except RuntimeError:
            continue  # unplugged meanwhile
        out.append({k: v.value for k, v in props.items()})
    return out


async def set_prop(sysname: str, prop: str, sig: str, value) -> None:
    await _call(f"{ROOT}/{sysname}", PROPS, "Set", "ssv", [IFACE, prop, Variant(sig, value)])


# -- reading ------------------------------------------------------------------------------
def _kind(d: dict) -> str:
    return "touchpad" if d.get("touchpad") else "tablet" if d.get("tabletTool") else (
        "touchscreen" if d.get("touch") else "mouse")


def pointer_info(d: dict) -> dict:
    row = {"id": d["sysName"], "name": d["name"], "kind": _kind(d), "enabled": d.get("enabled")}
    for arg, (prop, _sig, sup) in POINTER.items():
        if sup is None or d.get(sup):
            v = d.get(prop)
            row[arg] = round(v, 3) if isinstance(v, float) else v
    if d.get("supportsPointerAccelerationProfileFlat"):
        row["acceleration"] = next((k for k, p in ACCEL.items() if d.get(p)), None)
    methods = [m for m, s in SCROLL_SUPPORT.items() if d.get(s)]
    if len(methods) > 1:
        row["scroll_method"] = next((m for m in methods if d.get(SCROLL[m])), "none")
    return row


def _is_keyboard(d: dict) -> bool:
    return bool(d.get("keyboard") and d.get("alphaNumericKeyboard") and not d.get("pointer"))


def keyboard_settings() -> dict:
    kb = {k: read_raw(KB_FILE, KB_GROUP, k) or v for k, v in KB_DEFAULTS.items()}
    return {"repeat": kb["KeyRepeat"] == "repeat", "repeat_delay_ms": int(float(kb["RepeatDelay"])),
            "repeat_rate": float(kb["RepeatRate"])}


async def layouts() -> dict:
    try:
        (lst,) = await _call("/Layouts", "org.kde.KeyboardLayouts", "getLayoutsList", dest="org.kde.keyboard")
        (cur,) = await _call("/Layouts", "org.kde.KeyboardLayouts", "getLayout", dest="org.kde.keyboard")
    except Exception:
        return {"layouts": [], "current": None}
    rows = [{"layout": s, "variant": v or None, "name": n} for s, v, n in lst]
    return {"layouts": rows, "current": rows[cur]["name"] if cur < len(rows) else None}


async def list_input_devices() -> dict:
    policy.require("read")
    devs = await devices()
    return {"pointers": [pointer_info(d) for d in devs if d.get("pointer") and not _is_keyboard(d)],
            "keyboards": [{"id": d["sysName"], "name": d["name"], "enabled": d.get("enabled")}
                          for d in devs if _is_keyboard(d)],
            "keyboard": {**keyboard_settings(), **await layouts()}}


def find(devs: list[dict], ref: str) -> dict:
    ptrs = [d for d in devs if d.get("pointer")]
    want = str(ref).strip()
    hit = [d for d in ptrs if d["sysName"] == want] or [d for d in ptrs if d["name"].lower() == want.lower()]
    if len(hit) == 1:
        return hit[0]
    names = [f"{d['sysName']} ({d['name']})" for d in ptrs]
    if hit:
        raise ValueError(f"{ref!r} matches several devices; use the id: {names}")
    raise ValueError(f"no pointer device {ref!r}; devices: {names}")


# -- pointer settings ----------------------------------------------------------------------
def restore_command(d: dict, props: dict) -> list[str]:
    op = {"vendor": d["vendor"], "product": d["product"], "name": d["name"], "props": props}
    return [sys.executable, "-m", "plasma_mcp.input_restore", json.dumps(op)]


async def set_pointer(device: str, speed: float | None = None, acceleration: str | None = None,
                      natural_scroll: bool | None = None, left_handed: bool | None = None,
                      scroll_speed: float | None = None, middle_click_emulation: bool | None = None,
                      tap_to_click: bool | None = None, disable_while_typing: bool | None = None,
                      scroll_method: str | None = None, dry_run: bool = True) -> dict:
    policy.require("write")
    d = find(await devices(), device)
    args = {"speed": speed, "natural_scroll": natural_scroll, "left_handed": left_handed,
            "scroll_speed": scroll_speed, "middle_click_emulation": middle_click_emulation,
            "tap_to_click": tap_to_click, "disable_while_typing": disable_while_typing}
    if speed is not None and not -1 <= speed <= 1:
        raise ValueError("speed is -1 (slowest) to 1 (fastest); 0 is the default")
    if scroll_speed is not None and not 0.1 <= scroll_speed <= 20:
        raise ValueError("scroll_speed is a multiplier, 0.1-20 (1 = default)")
    want: dict[str, tuple[str, object]] = {}  # prop -> (sig, value)
    for arg, v in args.items():
        if v is None:
            continue
        prop, sig, sup = POINTER[arg]
        if sup and not d.get(sup):
            raise ValueError(f"{d['name']} doesn't support {arg}")
        want[prop] = (sig, float(v) if sig == "d" else bool(v))
    if acceleration is not None:
        if acceleration not in ACCEL:
            raise ValueError(f"acceleration must be one of {list(ACCEL)}")
        if not d.get("supportsPointerAccelerationProfileFlat"):
            raise ValueError(f"{d['name']} doesn't support acceleration profiles")
        want[ACCEL[acceleration]] = ("b", True)
    if scroll_method is not None:
        if scroll_method not in SCROLL:
            raise ValueError(f"scroll_method must be one of {list(SCROLL)}")
        if not d.get(SCROLL_SUPPORT[scroll_method]):
            raise ValueError(f"{d['name']} doesn't support {scroll_method} scrolling")
        want[SCROLL[scroll_method]] = ("b", True)
    if not want:
        raise ValueError("nothing to change")
    changes = {p: sv for p, sv in want.items()
               if not (isinstance(d.get(p), float) and abs(d[p] - sv[1]) < 1e-6) and d.get(p) != sv[1]}
    plan = {"device": d["name"], "id": d["sysName"],
            "changes": {p: [d.get(p), v] for p, (_s, v) in changes.items()}}
    if not changes:
        return {**plan, "note": "already set; nothing to do"}
    if dry_run:
        return {"dry_run": True, **plan}
    # undo: the old values of everything we touch, plus the other half of a flat/adaptive
    # or two-finger/edge pair (setting one clears the other)
    touched = set(changes)
    for group in (ACCEL, SCROLL):
        if touched & set(group.values()):
            touched |= {p for p in group.values() if d.get(p)}
    old = {p: ["b" if isinstance(d.get(p), bool) else "d", d.get(p)] for p in sorted(touched)}
    snapshots.take([KB_FILE], f"pointer {d['name']}", reapply=[restore_command(d, old)])
    for p, (sig, v) in changes.items():
        await set_prop(d["sysName"], p, sig, v)
    return {**plan, "done": True}


# -- keyboard -----------------------------------------------------------------------------
async def set_keyboard(repeat: bool | None = None, repeat_delay_ms: int | None = None,
                       repeat_rate: float | None = None, dry_run: bool = True) -> dict:
    policy.require("write")
    want: dict[str, str] = {}
    if repeat is not None:
        want["KeyRepeat"] = "repeat" if repeat else "nothing"
    if repeat_delay_ms is not None:
        if not 100 <= repeat_delay_ms <= 5000:
            raise ValueError("repeat_delay_ms is 100-5000 (default 600)")
        want["RepeatDelay"] = str(int(repeat_delay_ms))
    if repeat_rate is not None:
        if not 0.2 <= repeat_rate <= 100:
            raise ValueError("repeat_rate is repeats per second, 0.2-100 (default 25)")
        want["RepeatRate"] = f"{float(repeat_rate):g}"
    if not want:
        raise ValueError("nothing to change: pass repeat, repeat_delay_ms or repeat_rate")
    old = {k: read_raw(KB_FILE, KB_GROUP, k) for k in want}
    changes = {k: v for k, v in want.items() if (old[k] or KB_DEFAULTS[k]) != v}
    plan = {"changes": {k: [old[k] or KB_DEFAULTS[k], v] for k, v in changes.items()}}
    if not changes:
        return {**plan, "note": "already set; nothing to do"}
    if dry_run:
        return {"dry_run": True, **plan}
    snapshots.take([KB_FILE], "keyboard " + ", ".join(changes),
                   reapply=[kwrite_command(KB_FILE, KB_GROUP, k, old[k]) for k in changes])
    for k, v in changes.items():
        subprocess.run(kwrite_command(KB_FILE, KB_GROUP, k, v), check=True, timeout=10)
    return {**plan, "done": True}


def xkb_catalog() -> tuple[dict[str, str], dict[tuple[str, str], str]]:
    """Installed XKB layouts {code: description} and variants {(layout, variant): description}."""
    layouts_, variants, section = {}, {}, None
    try:
        lines = XKB_RULES.read_text().splitlines()
    except OSError:
        return {}, {}
    for line in lines:
        if line.startswith("! "):
            section = line[2:].strip()
        elif line.strip() and section in ("layout", "variant"):
            code, _, desc = line.strip().partition(" ")
            desc = desc.strip()
            if section == "layout":
                layouts_[code] = desc
            elif ":" in desc:
                lay, _, d = desc.partition(":")
                variants[(lay.strip(), code)] = d.strip()
    return layouts_, variants


def parse_layout(spec: str) -> tuple[str, str]:
    """'de' -> ('de', ''), 'de(nodeadkeys)' or 'de+nodeadkeys' -> ('de', 'nodeadkeys')."""
    s = spec.strip()
    if s.endswith(")") and "(" in s:
        lay, _, var = s[:-1].partition("(")
    else:
        lay, _, var = s.partition("+")
    return lay.strip(), var.strip()


def check_layouts(specs: list[str]) -> list[tuple[str, str]]:
    if not specs:
        raise ValueError("give at least one layout")
    if len(specs) > 8:
        raise ValueError("at most 8 layouts")
    lays, vars_ = xkb_catalog()
    out = []
    for spec in specs:
        lay, var = parse_layout(spec)
        if lays and lay not in lays:
            q = spec.lower()
            near = [f"{c} ({d})" for c, d in lays.items() if q in d.lower() or q in c][:10] or \
                [f"{c} ({lays[c]})" for c in difflib.get_close_matches(lay, list(lays), 5)]
            raise ValueError(f"unknown layout {spec!r}" + (f"; did you mean: {near}" if near else ""))
        if var and vars_ and (lay, var) not in vars_:
            opts = [v for (lay2, v) in vars_ if lay2 == lay][:20]
            raise ValueError(f"layout {lay!r} has no variant {var!r}; variants: {opts}")
        out.append((lay, var))
    return out


def layout_commands(layouts_: list[tuple[str, str]]) -> list[list[str]]:
    vals = {"Use": "true", "LayoutList": ",".join(lay for lay, _ in layouts_),
            "VariantList": ",".join(var for _, var in layouts_),
            "DisplayNames": "," * (len(layouts_) - 1)}
    return [kwrite_command(LAYOUT_FILE, LAYOUT_GROUP, k, v) for k, v in vals.items()]


async def set_keyboard_layouts(layouts_: list[str], dry_run: bool = True) -> dict:
    """Replace the configured layout list (first = default). Dangerous: a wrong list makes
    typing hard for the user."""
    policy.require("dangerous")
    new = check_layouts(layouts_)
    cur = await layouts()
    plan = {"from": [r["layout"] + (f"({r['variant']})" if r["variant"] else "") for r in cur["layouts"]],
            "to": [lay + (f"({var})" if var else "") for lay, var in new]}
    if plan["from"] == plan["to"]:
        return {**plan, "note": "already set; nothing to do"}
    if dry_run:
        return {"dry_run": True, **plan}
    # undo: load the old list explicitly first (KWin ignores a deleted/Use=false kxkbrc and
    # keeps the layouts it has), then copy the file back
    old = [(r["layout"], r["variant"] or "") for r in cur["layouts"]]
    reapply = layout_commands(old) + [RELOAD_LAYOUTS] if old else []
    snapshots.take([LAYOUT_FILE], "keyboard layouts", reapply=reapply, after=[RELOAD_LAYOUTS])
    for cmd in layout_commands(new):
        subprocess.run(cmd, check=True, timeout=10)
    subprocess.run(RELOAD_LAYOUTS, check=True, timeout=10)
    return {**plan, "done": True}


async def switch_keyboard_layout(layout: str) -> dict:
    policy.require("write")
    cur = await layouts()
    rows = cur["layouts"]
    want = layout.strip().lower()
    idx = next((i for i, r in enumerate(rows) if want in (
        r["name"].lower(), r["layout"], f"{r['layout']}({r['variant']})" if r["variant"] else r["layout"])), None)
    if idx is None and want.isdigit() and 1 <= int(want) <= len(rows):
        idx = int(want) - 1
    if idx is None:
        raise ValueError(f"no configured layout {layout!r}; configured: {[r['name'] for r in rows]}")
    (ok,) = await _call("/Layouts", "org.kde.KeyboardLayouts", "setLayout", "u", [idx],
                        dest="org.kde.keyboard")
    if not ok:
        raise RuntimeError("KWin refused the layout switch")
    return {"current": rows[idx]["name"], "previous": cur["current"]}
