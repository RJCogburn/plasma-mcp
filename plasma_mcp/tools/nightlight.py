"""Night Light on KDE: KWin's org.kde.KWin.NightLight D-Bus (live state) + kwinrc [NightColor]
(settings). KWin watches kwinrc, so settings are written with `kwriteconfig6 --notify`.

Modes (Plasma 6.8): Constant (always the night temperature) or DarkLight (night temperature
between sunset and sunrise, from the shared Night Time schedule in knighttimerc, which also
drives automatic light/dark theme switching; read-only here)."""
from __future__ import annotations

import datetime as dt
import subprocess

from dbus_next import Message, MessageType
from dbus_next.aio import MessageBus

from .. import policy, snapshots

FILE, GROUP = "kwinrc", "NightColor"
MODES = {"constant": "Constant", "schedule": "DarkLight"}  # tool name -> kwinrc value
DBUS_MODES = {0: "constant", 1: "schedule"}
MIN_T, MAX_T = 1000, 6500
DEFAULTS = {"Active": "false", "Mode": "DarkLight", "DayTemperature": "6500", "NightTemperature": "4500"}
_ABSENT = "__plasma_mcp_absent__"


def read_raw(file: str, group: str, key: str) -> str | None:
    """The stored value, or None when the key isn't in the file (so undo can delete it)."""
    r = subprocess.run(["kreadconfig6", "--file", file, "--group", group, "--key", key,
                        "--default", _ABSENT], capture_output=True, text=True, timeout=10)
    v = r.stdout.rstrip("\n")
    return None if v == _ABSENT else v


def write_command(key: str, value: str | None) -> list[str]:
    cmd = ["kwriteconfig6", "--notify", "--file", FILE, "--group", GROUP, "--key", key]
    return cmd + (["--delete"] if value is None else [value])


async def props() -> dict:
    bus = await MessageBus().connect()
    try:
        r = await bus.call(Message(destination="org.kde.KWin", path="/org/kde/KWin/NightLight",
                                   interface="org.freedesktop.DBus.Properties", member="GetAll",
                                   signature="s", body=["org.kde.KWin.NightLight"]))
    finally:
        bus.disconnect()
    if r.message_type == MessageType.ERROR:
        raise RuntimeError(f"KWin Night Light: {(r.body or [r.error_name])[0]}")
    return {k: v.value for k, v in r.body[0].items()}


def _when(v: int) -> str | None:
    if not v:
        return None
    secs = v / 1000 if v > 10**11 else v  # KWin sends ms since the epoch
    return dt.datetime.fromtimestamp(secs).isoformat(timespec="minutes")


def _schedule() -> dict:
    get = lambda g, k, d: read_raw("knighttimerc", g, k) or d  # noqa: E731
    source = get("General", "Source", "Location")
    out = {"source": source.lower()}
    if source == "Times":
        out.update(sunset=get("Times", "SunsetStart", "18:00:00")[:5],
                   sunrise=get("Times", "SunriseStart", "06:00:00")[:5],
                   transition_minutes=int(get("Times", "TransitionDuration", "1800")) // 60)
    else:
        auto = get("Location", "Automatic", "true") == "true"
        out["automatic_location"] = auto
        if not auto:
            out.update(latitude=float(get("Location", "Latitude", "0")),
                       longitude=float(get("Location", "Longitude", "0")))
    return out


def _settings() -> dict:
    return {k: read_raw(FILE, GROUP, k) or d for k, d in DEFAULTS.items()}


async def night_light_status() -> dict:
    policy.require("read")
    p = await props()
    s = _settings()
    return {"available": p.get("available"), "enabled": p.get("enabled"),
            "running": p.get("running"), "inhibited": p.get("inhibited"),
            "mode": DBUS_MODES.get(p.get("mode"), str(p.get("mode"))),
            "night_temperature": int(s["NightTemperature"]),
            "day_temperature": int(s["DayTemperature"]),
            "current_temperature": p.get("currentTemperature"),
            "target_temperature": p.get("targetTemperature"),
            "daytime": p.get("daylight"),
            "next_transition": _when(p.get("scheduledTransitionDateTime", 0)),
            "schedule": _schedule()}


def _temp(name: str, v: int) -> str:
    if not MIN_T <= int(v) <= MAX_T:
        raise ValueError(f"{name} must be {MIN_T}-{MAX_T} K (lower = warmer)")
    return str(int(v))


async def set_night_light(enabled: bool | None = None, mode: str | None = None,
                          temperature: int | None = None, day_temperature: int | None = None,
                          dry_run: bool = True) -> dict:
    policy.require("write")
    want: dict[str, str] = {}
    if enabled is not None:
        want["Active"] = "true" if enabled else "false"
    if mode is not None:
        if mode not in MODES:
            raise ValueError(f"mode must be one of {list(MODES)}")
        want["Mode"] = MODES[mode]
    if temperature is not None:
        want["NightTemperature"] = _temp("temperature", temperature)
    if day_temperature is not None:
        want["DayTemperature"] = _temp("day_temperature", day_temperature)
    if not want:
        raise ValueError("nothing to change: pass enabled, mode, temperature or day_temperature")
    old = {k: read_raw(FILE, GROUP, k) for k in want}
    changes = {k: v for k, v in want.items() if (old[k] or DEFAULTS[k]) != v}
    plan = {"changes": {k: [old[k] or DEFAULTS[k], v] for k, v in changes.items()}}
    if not changes:
        return {**plan, "note": "already set; nothing to do"}
    if dry_run:
        return {"dry_run": True, **plan}
    snapshots.take([FILE], "night light " + ", ".join(changes),
                   reapply=[write_command(k, old[k]) for k in changes])
    for k, v in changes.items():
        subprocess.run(write_command(k, v), check=True, timeout=10)
    return {**plan, "done": True, "note": "KWin applies it within a second; check night_light_status"}
