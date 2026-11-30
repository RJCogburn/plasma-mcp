"""Power: UPower (AC, batteries incl. wireless peripherals, lid), power-profiles-daemon,
and logind sleep/shutdown signals (events.py). All on the SYSTEM bus.

set_power_profile changes daemon state, not a config file, so there's no snapshot; the
response names the previous profile so it can be set back.
"""
from __future__ import annotations

from dbus_next import BusType, Message, MessageType, Variant
from dbus_next.aio import MessageBus

from .. import policy

UPOWER = "org.freedesktop.UPower"
UPOWER_PATH = "/org/freedesktop/UPower"
DEVICE_IFACE = "org.freedesktop.UPower.Device"
DISPLAY_DEVICE = "/org/freedesktop/UPower/devices/DisplayDevice"
PROFILES = "org.freedesktop.UPower.PowerProfiles"
PROFILES_PATH = "/org/freedesktop/UPower/PowerProfiles"
PROPS = "org.freedesktop.DBus.Properties"

TYPES = ["unknown", "line-power", "battery", "ups", "monitor", "mouse", "keyboard", "pda",
         "phone", "media-player", "tablet", "computer", "gaming-input", "pen", "touchpad",
         "modem", "network", "headset", "speakers", "headphones", "video", "other-audio",
         "remote-control", "printer", "scanner", "camera", "wearable", "toy", "bluetooth"]
STATES = ["unknown", "charging", "discharging", "empty", "fully-charged", "pending-charge",
          "pending-discharge"]
WARNINGS = ["unknown", "none", "discharging", "low", "critical", "action"]


def _enum(table: list[str], v) -> str:
    return table[v] if isinstance(v, int) and 0 <= v < len(table) else "unknown"


async def system_bus() -> MessageBus:
    return await MessageBus(bus_type=BusType.SYSTEM).connect()


async def call(bus: MessageBus, dest: str, path: str, iface: str, member: str,
               signature: str = "", body=None):
    r = await bus.call(Message(destination=dest, path=path, interface=iface, member=member,
                               signature=signature, body=body or []))
    if r.message_type == MessageType.ERROR:
        raise RuntimeError(f"{dest} {member}: {r.error_name} {r.body}")
    return r.body


async def get_all(bus: MessageBus, dest: str, path: str, iface: str) -> dict:
    (props,) = await call(bus, dest, path, PROPS, "GetAll", "s", [iface])
    return {k: v.value for k, v in props.items()}


def device_info(path: str, p: dict) -> dict:
    """UPower device properties -> the fields an agent needs."""
    d = {"device": path.rsplit("/", 1)[-1], "device_type": _enum(TYPES, p.get("Type")),
         "model": p.get("Model") or None, "percentage": round(p.get("Percentage", 0)),
         "state": _enum(STATES, p.get("State")), "warning": _enum(WARNINGS, p.get("WarningLevel"))}
    if p.get("TimeToEmpty"):
        d["minutes_to_empty"] = round(p["TimeToEmpty"] / 60)
    if p.get("TimeToFull"):
        d["minutes_to_full"] = round(p["TimeToFull"] / 60)
    return d


async def devices(bus: MessageBus) -> dict[str, dict]:
    """Battery-bearing UPower devices by path (line power and empty slots skipped)."""
    (paths,) = await call(bus, UPOWER, UPOWER_PATH, UPOWER, "EnumerateDevices")
    out = {}
    for path in paths:
        try:
            p = await get_all(bus, UPOWER, path, DEVICE_IFACE)
        except RuntimeError:
            continue
        if p.get("Type") != 1 and p.get("IsPresent", True):
            out[path] = p
    return out


async def power_status() -> dict:
    policy.require("read")
    bus = await system_bus()
    try:
        up = await get_all(bus, UPOWER, UPOWER_PATH, UPOWER)
        devs = await devices(bus)
        try:
            prof = await get_all(bus, PROFILES, PROFILES_PATH, PROFILES)
            profile = {"active": prof.get("ActiveProfile"),
                       "available": [p["Profile"].value for p in prof.get("Profiles", [])],
                       "degraded": prof.get("PerformanceDegraded") or None}
        except RuntimeError:
            profile = None  # power-profiles-daemon not installed
    finally:
        bus.disconnect()
    main = [device_info(p, d) for p, d in devs.items() if d.get("PowerSupply")]
    return {"on_battery": up.get("OnBattery"),
            "lid": {"present": up.get("LidIsPresent"), "closed": up.get("LidIsClosed")},
            "batteries": main, "peripherals": [device_info(p, d) for p, d in devs.items()
                                                if not d.get("PowerSupply")],
            "profile": profile}


async def set_power_profile(profile: str, dry_run: bool = True) -> str:
    policy.require("write")
    bus = await system_bus()
    try:
        prof = await get_all(bus, PROFILES, PROFILES_PATH, PROFILES)
        available = [p["Profile"].value for p in prof.get("Profiles", [])]
        if profile not in available:
            raise ValueError(f"profile must be one of {available}")
        old = prof.get("ActiveProfile")
        if dry_run:
            return f"[dry run] power profile {old!r} -> {profile!r}. Call again with dry_run=false."
        await call(bus, PROFILES, PROFILES_PATH, PROPS, "Set", "ssv",
                   [PROFILES, "ActiveProfile", Variant("s", profile)])
        now = (await get_all(bus, PROFILES, PROFILES_PATH, PROFILES)).get("ActiveProfile")
    finally:
        bus.disconnect()
    return f"power profile {old!r} -> {now!r} (set it back with set_power_profile({old!r}))"
