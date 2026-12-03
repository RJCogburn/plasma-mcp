"""Mice, touchpads and keyboards on GNOME: gsettings org.gnome.desktop.peripherals.{mouse,
touchpad,keyboard} (GNOME applies them per device class, not per device) and
org.gnome.desktop.input-sources for layouts. The connected devices come from
/proc/bus/input/devices."""
from __future__ import annotations

from pathlib import Path

from .. import policy, snapshots
from ..tools.inputdevices import check_layouts
from . import gsettings as gs

PERI = "org.gnome.desktop.peripherals"
SOURCES = "org.gnome.desktop.input-sources"
CLASSES = ("mouse", "touchpad")
# tool argument -> gsettings key per class (None = not on that class)
KEYS = {
    "speed": {"mouse": "speed", "touchpad": "speed"},
    "acceleration": {"mouse": "accel-profile", "touchpad": "accel-profile"},
    "natural_scroll": {"mouse": "natural-scroll", "touchpad": "natural-scroll"},
    "left_handed": {"mouse": "left-handed", "touchpad": "left-handed"},
    "middle_click_emulation": {"mouse": "middle-click-emulation", "touchpad": None},
    "tap_to_click": {"mouse": None, "touchpad": "tap-to-click"},
    "disable_while_typing": {"mouse": None, "touchpad": "disable-while-typing"},
}


def proc_devices(path: str = "/proc/bus/input/devices") -> dict:
    ptrs, kbds = [], []
    try:
        blocks = Path(path).read_text().split("\n\n")
    except OSError:
        return {"pointers": [], "keyboards": []}
    for b in blocks:
        name = handlers = ""
        for line in b.splitlines():
            if line.startswith("N: Name="):
                name = line[8:].strip().strip('"')
            elif line.startswith("H: Handlers="):
                handlers = line[12:].split()
        if not name:
            continue
        if any(h.startswith("mouse") for h in handlers):
            ptrs.append(name)
        elif "kbd" in handlers and "leds" in handlers:
            kbds.append(name)
    return {"pointers": list(dict.fromkeys(ptrs)), "keyboards": list(dict.fromkeys(kbds))}


def _get(cls: str, key: str) -> str | None:
    try:
        return gs.get(f"{PERI}.{cls}", key)
    except gs.GSettingsError:
        return None


def _val(raw: str | None):
    if raw is None:
        return None
    v = raw.split()[-1].strip("'")
    if v in ("true", "false"):
        return v == "true"
    try:
        return round(float(v), 3)
    except ValueError:
        return v


def _pairs() -> list[tuple[str, str]]:
    import ast
    try:
        return list(ast.literal_eval(gs.get(SOURCES, "sources").removeprefix("@a(ss) ")))
    except Exception:
        return []


def _sources() -> list[str]:
    return [s.replace("+", "(") + ")" if "+" in s else s for t, s in _pairs() if t == "xkb"]


async def list_input_devices() -> dict:
    policy.require("read")
    classes = {}
    for cls in CLASSES:
        row = {arg: _val(_get(cls, k[cls])) for arg, k in KEYS.items() if k[cls]}
        if cls == "touchpad":
            two, edge = _val(_get(cls, "two-finger-scrolling-enabled")), _val(_get(cls, "edge-scrolling-enabled"))
            row["scroll_method"] = "two_finger" if two else "edge" if edge else "none"
        classes[cls] = row
    kb = f"{PERI}.keyboard"
    interval = _val(gs.get(kb, "repeat-interval")) or 30
    return {"devices": proc_devices(), "settings": classes,
            "keyboard": {"repeat": _val(gs.get(kb, "repeat")),
                         "repeat_delay_ms": int(_val(gs.get(kb, "delay")) or 500),
                         "repeat_rate": round(1000 / interval, 1), "layouts": _sources()},
            "note": "GNOME applies pointer settings per class: device = 'mouse' or 'touchpad'"}


def _apply(changes: dict[tuple[str, str], str], reason: str) -> None:
    snap = gs.snapshot(list(changes), reason)
    try:
        for (schema, key), v in changes.items():
            gs.set_raw(schema, key, v)
    except gs.GSettingsError:
        snapshots.restore(snap)
        raise


def _plan(want: dict[tuple[str, str], str]) -> tuple[dict, dict]:
    old = {sk: gs.get(*sk) for sk in want}
    changes = {sk: v for sk, v in want.items() if _val(old[sk]) != _val(v)}
    return changes, {f"{s.rsplit('.', 1)[-1]} {k}": [old[(s, k)], v] for (s, k), v in changes.items()}


async def set_pointer(device: str, speed: float | None = None, acceleration: str | None = None,
                      natural_scroll: bool | None = None, left_handed: bool | None = None,
                      scroll_speed: float | None = None, middle_click_emulation: bool | None = None,
                      tap_to_click: bool | None = None, disable_while_typing: bool | None = None,
                      scroll_method: str | None = None, dry_run: bool = True) -> dict:
    policy.require("write")
    cls = device.strip().lower()
    if cls not in CLASSES:
        raise ValueError("on GNOME, device is 'mouse' or 'touchpad' (settings apply per class)")
    if scroll_speed is not None:
        raise ValueError("GNOME has no scroll speed setting")
    if speed is not None and not -1 <= speed <= 1:
        raise ValueError("speed is -1 (slowest) to 1 (fastest); 0 is the default")
    schema = f"{PERI}.{cls}"
    args = {"speed": speed, "acceleration": acceleration, "natural_scroll": natural_scroll,
            "left_handed": left_handed, "middle_click_emulation": middle_click_emulation,
            "tap_to_click": tap_to_click, "disable_while_typing": disable_while_typing}
    want: dict[tuple[str, str], str] = {}
    for arg, v in args.items():
        if v is None:
            continue
        key = KEYS[arg][cls]
        if key is None:
            raise ValueError(f"{arg} isn't a {cls} setting on GNOME")
        if arg == "acceleration":
            if v not in ("flat", "adaptive", "default"):
                raise ValueError("acceleration must be flat, adaptive or default")
            want[(schema, key)] = f"'{v}'"
        elif arg == "left_handed" and cls == "touchpad":
            want[(schema, key)] = "'left'" if v else "'right'"
        elif arg == "speed":
            want[(schema, key)] = repr(float(v))
        else:
            want[(schema, key)] = "true" if v else "false"
    if scroll_method is not None:
        if cls != "touchpad" or scroll_method not in ("two_finger", "edge"):
            raise ValueError("scroll_method (two_finger or edge) is a touchpad setting")
        want[(schema, "two-finger-scrolling-enabled")] = "true" if scroll_method == "two_finger" else "false"
        want[(schema, "edge-scrolling-enabled")] = "true" if scroll_method == "edge" else "false"
    if not want:
        raise ValueError("nothing to change")
    changes, shown = _plan(want)
    plan = {"device": cls, "changes": shown}
    if not changes:
        return {**plan, "note": "already set; nothing to do"}
    if dry_run:
        return {"dry_run": True, **plan}
    _apply(changes, f"{cls} settings")
    return {**plan, "done": True}


async def set_keyboard(repeat: bool | None = None, repeat_delay_ms: int | None = None,
                       repeat_rate: float | None = None, dry_run: bool = True) -> dict:
    policy.require("write")
    kb = f"{PERI}.keyboard"
    want = {}
    if repeat is not None:
        want[(kb, "repeat")] = "true" if repeat else "false"
    if repeat_delay_ms is not None:
        if not 100 <= repeat_delay_ms <= 5000:
            raise ValueError("repeat_delay_ms is 100-5000 (GNOME default 500)")
        want[(kb, "delay")] = f"uint32 {int(repeat_delay_ms)}"
    if repeat_rate is not None:
        if not 0.2 <= repeat_rate <= 100:
            raise ValueError("repeat_rate is repeats per second, 0.2-100")
        want[(kb, "repeat-interval")] = f"uint32 {max(1, round(1000 / repeat_rate))}"
    if not want:
        raise ValueError("nothing to change: pass repeat, repeat_delay_ms or repeat_rate")
    changes, shown = _plan(want)
    if not changes:
        return {"changes": shown, "note": "already set; nothing to do"}
    if dry_run:
        return {"dry_run": True, "changes": shown}
    _apply(changes, "keyboard repeat")
    return {"changes": shown, "done": True}


async def set_keyboard_layouts(layouts_: list[str], dry_run: bool = True) -> dict:
    policy.require("dangerous")
    new = check_layouts(layouts_)
    to = [lay + (f"({var})" if var else "") for lay, var in new]
    plan = {"from": _sources(), "to": to}
    if plan["from"] == to:
        return {**plan, "note": "already set; nothing to do"}
    if dry_run:
        return {"dry_run": True, **plan}
    pairs = [("xkb", lay + ("+" + var if var else "")) for lay, var in new]
    pairs += [p for p in _pairs() if p[0] != "xkb"]  # keep input methods (ibus) as they are
    value = "[" + ", ".join(f"('{t}', '{s}')" for t, s in pairs) + "]"
    _apply({(SOURCES, "sources"): value}, "keyboard layouts")
    return {**plan, "done": True}
