"""Night Light on GNOME: gsettings org.gnome.settings-daemon.plugins.color (settings) + the
org.gnome.SettingsDaemon.Color D-Bus properties (live state)."""
from __future__ import annotations

from dbus_next import Message, MessageType
from dbus_next.aio import MessageBus

from .. import policy, snapshots
from . import gsettings as gs

SCHEMA = "org.gnome.settings-daemon.plugins.color"
SCHEDULES = ("automatic", "manual")


async def props() -> dict:
    try:
        bus = await MessageBus().connect()
    except Exception:
        return {}
    try:
        r = await bus.call(Message(destination="org.gnome.SettingsDaemon.Color",
                                   path="/org/gnome/SettingsDaemon/Color",
                                   interface="org.freedesktop.DBus.Properties", member="GetAll",
                                   signature="s", body=["org.gnome.SettingsDaemon.Color"]))
    finally:
        bus.disconnect()
    if r.message_type == MessageType.ERROR:
        return {}
    return {k: v.value for k, v in r.body[0].items()}


def _num(v: str) -> float:
    return float(v.split()[-1])  # "uint32 2700" / "20.0"


def _hhmm(h: float) -> str:
    m = round(h * 60) % (24 * 60)
    return f"{m // 60:02d}:{m % 60:02d}"


async def night_light_status() -> dict:
    policy.require("read")
    g = lambda k: gs.get(SCHEMA, k)  # noqa: E731
    p = await props()
    auto = g("night-light-schedule-automatic") == "true"
    out = {"enabled": g("night-light-enabled") == "true",
           "running": p.get("NightLightActive"),
           "paused_until_tomorrow": p.get("DisabledUntilTomorrow"),
           "temperature": int(_num(g("night-light-temperature"))),
           "current_temperature": p.get("Temperature"),
           "schedule": "automatic" if auto else "manual"}
    if auto:
        out.update(sunset=_hhmm(p["Sunset"]) if p.get("Sunset", -1) >= 0 else None,
                   sunrise=_hhmm(p["Sunrise"]) if p.get("Sunrise", -1) >= 0 else None)
    else:
        out.update(from_time=_hhmm(_num(g("night-light-schedule-from"))),
                   to_time=_hhmm(_num(g("night-light-schedule-to"))))
    return out


def _hour(name: str, v: float) -> str:
    if not 0 <= float(v) < 24:
        raise ValueError(f"{name} is an hour of the day, 0 to <24 (e.g. 20.5 = 20:30)")
    return repr(float(v))


async def set_night_light(enabled: bool | None = None, schedule: str | None = None,
                          from_hour: float | None = None, to_hour: float | None = None,
                          temperature: int | None = None, dry_run: bool = True) -> dict:
    policy.require("write")
    want: dict[str, str] = {}
    if enabled is not None:
        want["night-light-enabled"] = "true" if enabled else "false"
    if schedule is not None:
        if schedule not in SCHEDULES:
            raise ValueError(f"schedule must be one of {list(SCHEDULES)}")
        want["night-light-schedule-automatic"] = "true" if schedule == "automatic" else "false"
    if from_hour is not None:
        want["night-light-schedule-from"] = _hour("from_hour", from_hour)
    if to_hour is not None:
        want["night-light-schedule-to"] = _hour("to_hour", to_hour)
    if temperature is not None:
        want["night-light-temperature"] = f"uint32 {int(temperature)}"
    if not want:
        raise ValueError("nothing to change: pass enabled, schedule, from_hour, to_hour or temperature")
    old = {k: gs.get(SCHEMA, k) for k in want}
    changes = {k: v for k, v in want.items() if old[k] != v and
               not (k != "night-light-enabled" and k != "night-light-schedule-automatic"
                    and _num(old[k]) == _num(v))}
    plan = {"changes": {k: [old[k], v] for k, v in changes.items()}}
    if not changes:
        return {**plan, "note": "already set; nothing to do"}
    if dry_run:
        return {"dry_run": True, **plan}
    snap = gs.snapshot([(SCHEMA, k) for k in changes], "night light " + ", ".join(changes))
    try:
        for k, v in changes.items():
            gs.set_raw(SCHEMA, k, v)
    except gs.GSettingsError:
        snapshots.restore(snap)
        raise
    return {**plan, "done": True}
