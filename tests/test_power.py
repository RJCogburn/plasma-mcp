"""Power tools and power events, with the system bus faked out."""
import asyncio

import pytest
from dbus_next import Message, MessageType, Variant

from plasma_mcp import events, policy
from plasma_mcp.tools import power

MOUSE = "/org/freedesktop/UPower/devices/battery_hidpp_battery_1"
LAPTOP = "/org/freedesktop/UPower/devices/battery_BAT0"


def run(coro):
    return asyncio.run(coro)


def mouse_props(**kw):
    p = {"Type": 5, "Model": "G502", "Percentage": 81.0, "State": 2, "WarningLevel": 1,
         "PowerSupply": False, "IsPresent": True, "TimeToEmpty": 0, "TimeToFull": 0}
    p.update(kw)
    return p


@pytest.fixture
def sysbus(monkeypatch):
    state = {"profile": "balanced", "sets": [],
             "devices": {MOUSE: mouse_props(),
                         LAPTOP: mouse_props(Type=2, Model="BAT0", Percentage=55.4, PowerSupply=True,
                                             TimeToEmpty=5400),
                         "/org/freedesktop/UPower/devices/line_power_AC": {"Type": 1, "IsPresent": True}}}

    class Bus:
        def disconnect(self):
            pass

    async def system_bus():
        return Bus()

    async def get_all(bus, dest, path, iface):
        if iface == power.UPOWER:
            return {"OnBattery": False, "LidIsPresent": True, "LidIsClosed": False}
        if iface == power.PROFILES:
            return {"ActiveProfile": state["profile"], "PerformanceDegraded": "",
                    "Profiles": [{"Profile": Variant("s", p)} for p in
                                 ("power-saver", "balanced", "performance")]}
        return state["devices"][path]

    async def call(bus, dest, path, iface, member, signature="", body=None):
        if member == "EnumerateDevices":
            return [list(state["devices"])]
        if member == "Set":
            state["sets"].append(body)
            state["profile"] = body[2].value
            return []
        return []
    monkeypatch.setattr(power, "system_bus", system_bus)
    monkeypatch.setattr(power, "get_all", get_all)
    monkeypatch.setattr(power, "call", call)
    return state


def test_power_status(sysbus):
    st = run(power.power_status())
    assert st["on_battery"] is False and st["lid"] == {"present": True, "closed": False}
    assert st["batteries"] == [{"device": "battery_BAT0", "device_type": "battery", "model": "BAT0",
                                "percentage": 55, "state": "discharging", "warning": "none",
                                "minutes_to_empty": 90}]
    assert [p["model"] for p in st["peripherals"]] == ["G502"]  # line power skipped
    assert st["profile"] == {"active": "balanced",
                             "available": ["power-saver", "balanced", "performance"], "degraded": None}


def test_set_power_profile(sysbus, monkeypatch):
    assert "[dry run]" in run(power.set_power_profile("performance")) and sysbus["sets"] == []
    with pytest.raises(ValueError):
        run(power.set_power_profile("turbo", dry_run=False))
    out = run(power.set_power_profile("power-saver", dry_run=False))
    assert "'balanced' -> 'power-saver'" in out and "set_power_profile('balanced')" in out
    assert sysbus["sets"][0][:2] == [power.PROFILES, "ActiveProfile"]
    monkeypatch.setattr(policy, "tiers", lambda: {**policy.DEFAULTS, "write": False})
    with pytest.raises(policy.Denied):
        run(power.set_power_profile("balanced"))


def sig(path, iface, member, signature, body):
    return Message(message_type=MessageType.SIGNAL, path=path, interface=iface, member=member,
                   signature=signature, body=body, sender=":1.37")


def props(path, iface, changed):
    return sig(path, power.PROPS, "PropertiesChanged", "sa{sv}as",
               [iface, {k: Variant(t, v) for k, (t, v) in changed.items()}, []])


def power_hub():
    h = events.Hub()
    h.active = {"power"}
    h._power = {"on_battery": False, "lid_closed": False, "profile": "balanced"}
    h._batteries = {MOUSE: mouse_props()}
    return h


def test_ac_lid_profile_sleep_events():
    h = power_hub()
    h._on_system(props(power.UPOWER_PATH, power.UPOWER, {"OnBattery": ("b", True)}))
    h._on_system(props(power.UPOWER_PATH, power.UPOWER, {"OnBattery": ("b", True)}))  # repeat
    h._on_system(props(power.UPOWER_PATH, power.UPOWER, {"LidIsClosed": ("b", True)}))
    h._on_system(props(power.PROFILES_PATH, power.PROFILES, {"ActiveProfile": ("s", "performance")}))
    m = "org.freedesktop.login1.Manager"
    h._on_system(sig("/org/freedesktop/login1", m, "PrepareForSleep", "b", [True]))
    h._on_system(sig("/org/freedesktop/login1", m, "PrepareForSleep", "b", [False]))
    h._on_system(sig("/org/freedesktop/login1", m, "PrepareForShutdown", "b", [True]))
    got = [(e["type"], e.get("profile")) for e in h.buf]
    assert got == [("on_battery", None), ("lid_closed", None), ("profile_changed", "performance"),
                   ("suspending", None), ("resumed", None), ("shutting_down", None)]
    assert h.buf[2]["previous"] == "balanced"


def test_battery_level_steps_state_and_warning():
    h = power_hub()
    for pct in (80.0, 79.6, 77.0, 74.9):  # 81 -> 80 same bucket; 79.6 rounds to 80; 74.9 -> 75
        h._on_system(props(MOUSE, power.DEVICE_IFACE, {"Percentage": ("d", pct)}))
    h._on_system(props(MOUSE, power.DEVICE_IFACE, {"Percentage": ("d", 74.0)}))
    h._on_system(props(MOUSE, power.DEVICE_IFACE, {"State": ("u", 1)}))
    h._on_system(props(MOUSE, power.DEVICE_IFACE, {"WarningLevel": ("u", 3), "UpdateTime": ("t", 9)}))
    h._on_system(props(MOUSE, power.DEVICE_IFACE, {"UpdateTime": ("t", 10)}))  # noise
    got = [(e["type"], e.get("percentage"), e.get("state") if e["type"] != "battery_warning"
            else e["warning"]) for e in h.buf]
    assert got == [("battery_level", 77, "discharging"), ("battery_level", 74, "discharging"),
                   ("battery_state", 74, "charging"), ("battery_warning", 74, "low")]
    assert h.buf[0]["model"] == "G502"


def test_untracked_device_and_inactive_kind_ignored():
    h = power_hub()
    h._on_system(props("/org/freedesktop/UPower/devices/DisplayDevice", power.DEVICE_IFACE,
                       {"Percentage": ("d", 10.0)}))
    h.active = set()
    h._on_system(props(power.UPOWER_PATH, power.UPOWER, {"OnBattery": ("b", True)}))
    assert not h.buf


def test_device_added_and_removed(sysbus):
    async def go():
        h = power_hub()
        h.sysbus = object()
        h._on_system(sig(power.UPOWER_PATH, power.UPOWER, "DeviceAdded", "o", [LAPTOP]))
        h._on_system(sig(power.UPOWER_PATH, power.UPOWER, "DeviceAdded", "o",
                         ["/org/freedesktop/UPower/devices/line_power_AC"]))
        await asyncio.gather(*list(h._tasks))
        h._on_system(sig(power.UPOWER_PATH, power.UPOWER, "DeviceRemoved", "o", [MOUSE]))
        return list(h.buf)
    evs = run(go())
    assert [(e["type"], e["model"]) for e in evs] == [("device_added", "BAT0"), ("device_removed", "G502")]


def test_power_kind_is_read_tier():
    assert events.KINDS["power"] == "read"


def test_server_registers_power_tools():
    from plasma_mcp import server
    names = {t.name for t in asyncio.run(server.mcp.list_tools())}
    assert {"power_status", "set_power_profile"} <= names
