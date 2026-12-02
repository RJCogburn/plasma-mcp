"""Network (NetworkManager) and Bluetooth (BlueZ) tools and events, system bus faked out."""
import asyncio
import json

import pytest
from dbus_next import Message, MessageType, Variant

from plasma_mcp import events, policy, snapshots
from plasma_mcp.tools import bluetooth, network

NMP = network.NM_PATH


def run(coro):
    return asyncio.run(coro)


def v(sig, val):
    return Variant(sig, val)


class FakeBus:
    def disconnect(self):
        pass


@pytest.fixture
def fake(monkeypatch, tmp_path):
    """A desktop on wired ethernet (primary), with a spare ethernet port and a Wi-Fi card."""
    w = {"calls": [], "sets": [], "nm": {
        "State": 70, "Connectivity": 4, "PrimaryConnection": "/A/1", "NetworkingEnabled": True,
        "WirelessEnabled": True, "WirelessHardwareEnabled": True, "ActiveConnections": ["/A/1"]}}
    objs = {
        NMP: w["nm"],
        "/D/1": {"Interface": "lo", "DeviceType": 32, "State": 100, "ActiveConnection": "/"},
        "/D/2": {"Interface": "enp1", "DeviceType": 1, "State": 100, "ActiveConnection": "/A/1",
                 "Ip4Config": "/IP/1"},
        "/D/3": {"Interface": "enp2", "DeviceType": 1, "State": 30, "ActiveConnection": "/"},
        "/D/4": {"Interface": "wlan0", "DeviceType": 2, "State": 30, "ActiveConnection": "/"},
        "/D/4w": {"ActiveAccessPoint": "/"},
        "/A/1": {"Id": "Wired 1", "Uuid": "u-w1", "Type": "802-3-ethernet", "State": 2},
        "/A/9": {"Id": "Home", "Uuid": "u-home", "Type": "802-11-wireless", "State": 2},
        "/IP/1": {"AddressData": [{"address": v("s", "192.168.1.5"), "prefix": v("u", 24)}]},
        "/AP/1": {"Ssid": b"Home", "Strength": 70, "Frequency": 5180, "RsnFlags": 0x100},
        "/AP/2": {"Ssid": b"Home", "Strength": 40, "Frequency": 2412, "RsnFlags": 0x100},
        "/AP/3": {"Ssid": b"Cafe", "Strength": 55, "Frequency": 2437},
        "/AP/4": {"Ssid": b"", "Strength": 90, "Frequency": 2437},
    }
    saved = {"/S/1": ("Wired 1", "u-w1", "802-3-ethernet", None, None),
             "/S/2": ("Wired 2", "u-w2", "802-3-ethernet", "enp2", None),
             "/S/3": ("Home", "u-home", "802-11-wireless", None, b"Home"),
             "/S/4": ("lo", "u-lo", "loopback", "lo", None)}

    async def system_bus():
        return FakeBus()

    async def get_all(bus, dest, path, iface):
        key = path + "w" if iface == network.WIFI else path
        if key not in objs:
            raise RuntimeError("UnknownObject")
        return dict(objs[key])

    async def call(bus, dest, path, iface, member, signature="", body=None):
        if member == "GetDevices":
            return [["/D/1", "/D/2", "/D/3", "/D/4"]]
        if member == "ListConnections":
            return [list(saved)]
        if member == "GetSettings":
            name, uuid, typ, ifname, ssid = saved[path]
            s = {"connection": {"id": v("s", name), "uuid": v("s", uuid), "type": v("s", typ)}}
            if ifname:
                s["connection"]["interface-name"] = v("s", ifname)
            if ssid:
                s["802-11-wireless"] = {"ssid": v("ay", ssid)}
            return [s]
        if member == "GetAllAccessPoints":
            return [["/AP/1", "/AP/2", "/AP/3", "/AP/4"]]
        if member == "Set":
            w["sets"].append(body[:2] + [body[2].value])
            return []
        w["calls"].append([member, *(body or [])])
        if member == "ActivateConnection":
            return ["/A/9"]
        return []

    for mod in (network,):
        monkeypatch.setattr(mod, "system_bus", system_bus)
        monkeypatch.setattr(mod, "get_all", get_all)
        monkeypatch.setattr(mod, "call", call)
    monkeypatch.setattr(policy, "tiers", lambda: dict(policy.DEFAULTS))
    monkeypatch.setattr(snapshots, "STORE", tmp_path / "snaps")
    return w


def manifests():
    return [json.loads(p.read_text()) for p in sorted(snapshots.STORE.glob("**/manifest.json"))]


def test_network_status(fake):
    st = run(network.network_status())
    assert st["state"] == "connected" and st["internet"] == "full" and st["primary"] == "Wired 1"
    assert [d["interface"] for d in st["devices"]] == ["enp1", "enp2", "wlan0"]  # lo hidden
    assert st["devices"][0] == {"interface": "enp1", "type": "ethernet", "state": "connected",
                                "connection": "Wired 1", "ipv4": ["192.168.1.5/24"]}
    assert st["wifi_hardware"] is True
    assert {"name": "Home", "type": "wifi", "active": False, "autoconnect": True,
            "ssid": "Home"} in st["saved"]
    assert all(c["name"] != "lo" for c in st["saved"])


def test_list_wifi_dedupes_by_ssid(fake):
    nets = run(network.list_wifi())["networks"]
    assert nets == [
        {"ssid": "Home", "signal": 70, "band": "5 GHz", "security": "wpa", "saved": True,
         "connected": False},
        {"ssid": "Cafe", "signal": 55, "band": "2.4 GHz", "security": "open", "saved": False,
         "connected": False}]


def test_find_saved(fake):
    st = run(network.state(None))
    assert network.find_saved(st, "home")["uuid"] == "u-home"
    assert network.find_saved(st, "u-w2")["name"] == "Wired 2"
    with pytest.raises(ValueError, match="only saved connections"):
        network.find_saved(st, "Cafe")


def test_set_network_validation(fake):
    for kw in [{}, {"wifi": True, "connect": "Home"}]:
        with pytest.raises(ValueError, match="exactly one"):
            run(network.set_network(**kw))
    assert run(network.set_network(wifi=True))["note"] == "Wi-Fi is already on"
    assert run(network.set_network(connect="Wired 1"))["note"] == "already connected"
    with pytest.raises(ValueError, match="isn't connected"):
        run(network.set_network(disconnect="Wired 2"))


def test_connect_spare_port_is_write_tier(fake):
    r = run(network.set_network(connect="Wired 2"))
    assert r == {"dry_run": True, "connect": "Wired 2", "type": "ethernet", "device": "enp2"}
    r = run(network.set_network(connect="Wired 2", dry_run=False))
    assert r["result"] == "connected"
    assert fake["calls"] == [["ActivateConnection", "/S/2", "/D/3", "/"]]
    assert manifests()[0]["reapply"] == [["nmcli", "connection", "down", "uuid", "u-w2"]]


def test_disconnect_primary_needs_dangerous(fake):
    r = run(network.set_network(disconnect="enp1"))
    assert r["disconnect"] == "Wired 1" and "dangerous" in r["warning"]
    with pytest.raises(policy.Denied):
        run(network.set_network(disconnect="Wired 1", dry_run=False))
    assert fake["calls"] == [] and manifests() == []


def test_disconnect_primary_with_dangerous(fake, monkeypatch):
    monkeypatch.setattr(policy, "tiers", lambda: {**policy.DEFAULTS, "dangerous": True})
    assert run(network.set_network(disconnect="Wired 1", dry_run=False))["done"]
    assert fake["calls"] == [["DeactivateConnection", "/A/1"]]
    assert manifests()[0]["reapply"] == [["nmcli", "connection", "up", "uuid", "u-w1"]]


def test_wifi_off_and_undo_command(fake):
    r = run(network.set_network(wifi=False, dry_run=False))
    assert r["done"] and "warning" not in r  # primary is wired
    assert fake["sets"] == [[network.NM, "WirelessEnabled", False]]
    assert manifests()[0]["reapply"] == [["nmcli", "radio", "wifi", "on"]]


def test_wifi_off_on_wifi_primary_is_dangerous(fake):
    fake["nm"]["PrimaryConnection"] = "/A/9"
    fake["nm"]["ActiveConnections"] = ["/A/9"]
    assert "dangerous" in run(network.set_network(wifi=False))["warning"]


def test_failed_activation_leaves_no_snapshot(fake, monkeypatch):
    async def failed(bus, path):
        return "failed"
    monkeypatch.setattr(network, "_wait_active", failed)
    r = run(network.set_network(connect="Wired 2", dry_run=False))
    assert r["result"] == "failed" and "hint" in r and manifests() == []


# -- Bluetooth --------------------------------------------------------------------------

def bt_objects():
    return {
        "/org/bluez/hci0": {bluetooth.ADAPTER: {"Address": v("s", "AA"), "Alias": v("s", "pc"),
                                                "Powered": v("b", True), "Discoverable": v("b", False),
                                                "DiscoverableTimeout": v("u", 180)}},
        "/org/bluez/hci0/dev_K": {bluetooth.DEVICE: {
            "Address": v("s", "11:22:33:44:55:66"), "Alias": v("s", "Keyboard K1"),
            "Icon": v("s", "input-keyboard"), "Paired": v("b", True), "Connected": v("b", True),
            "Trusted": v("b", True), "Adapter": v("o", "/org/bluez/hci0")}},
        "/org/bluez/hci0/dev_H": {
            bluetooth.DEVICE: {"Address": v("s", "AA:BB:CC:DD:EE:FF"), "Alias": v("s", "Headphones"),
                               "Icon": v("s", "audio-headphones"), "Paired": v("b", True),
                               "Connected": v("b", False), "Adapter": v("o", "/org/bluez/hci0")},
            bluetooth.BATTERY: {"Percentage": v("y", 80)}},
        "/org/bluez/hci0/dev_X": {bluetooth.DEVICE: {
            "Address": v("s", "00:00:00:00:00:01"), "Alias": v("s", "Stranger TV"),
            "Paired": v("b", False), "Connected": v("b", False), "Adapter": v("o", "/org/bluez/hci0")}},
    }


@pytest.fixture
def bt(monkeypatch, tmp_path):
    w = {"calls": [], "sets": [], "fail": False}

    async def system_bus():
        return FakeBus()

    async def call(bus, dest, path, iface, member, signature="", body=None):
        if member == "GetManagedObjects":
            return [bt_objects()]
        if member == "Set":
            w["sets"].append([path, body[1], body[2].value])
            return []
        if w["fail"]:
            raise RuntimeError("org.bluez.Error.Failed")
        w["calls"].append([path, member])
        return []

    monkeypatch.setattr(bluetooth, "system_bus", system_bus)
    monkeypatch.setattr(bluetooth, "call", call)
    monkeypatch.setattr(policy, "tiers", lambda: dict(policy.DEFAULTS))
    monkeypatch.setattr(snapshots, "STORE", tmp_path / "snaps")
    return w


def test_bluetooth_status(bt):
    st = run(bluetooth.bluetooth_status())
    assert st["adapters"] == [{"name": "hci0", "alias": "pc", "address": "AA", "powered": True,
                               "discoverable": False, "discovering": False}]
    assert [d["name"] for d in st["devices"]] == ["Headphones", "Keyboard K1"]  # unpaired hidden
    assert st["devices"][0]["battery"] == 80 and st["devices"][1]["kind"] == "input-keyboard"
    assert len(run(bluetooth.bluetooth_status(include_unpaired=True))["devices"]) == 3


def test_find_device(bt):
    st = run(bluetooth.state(None))
    for ref, name in [("aa:bb:cc:dd:ee:ff", "Headphones"), ("headphones", "Headphones"),
                      ("keyboard", "Keyboard K1")]:
        assert bluetooth.find_device(st, ref)["Alias"] == name
    with pytest.raises(ValueError, match="no Bluetooth device"):
        bluetooth.find_device(st, "mouse")


def test_connect_paired_device(bt):
    r = run(bluetooth.set_bluetooth(connect="Headphones", dry_run=False))
    assert r["done"] and bt["calls"] == [["/org/bluez/hci0/dev_H", "Connect"]]
    assert manifests()[0]["reapply"] == [["busctl", "--system", "call", "org.bluez",
                                          "/org/bluez/hci0/dev_H", bluetooth.DEVICE, "Disconnect"]]
    with pytest.raises(ValueError, match="isn't paired"):
        run(bluetooth.set_bluetooth(connect="Stranger"))


def test_failed_connect_leaves_no_snapshot(bt):
    bt["fail"] = True
    r = run(bluetooth.set_bluetooth(connect="Headphones", dry_run=False))
    assert r["result"] == "failed" and manifests() == []


def test_input_device_needs_dangerous(bt, monkeypatch):
    r = run(bluetooth.set_bluetooth(powered=False))
    assert r["disconnects"] == ["Keyboard K1"] and "Keyboard K1" in r["warning"]
    for kw in [{"powered": False}, {"disconnect": "Keyboard"}]:
        with pytest.raises(policy.Denied):
            run(bluetooth.set_bluetooth(**kw, dry_run=False))
    assert bt["sets"] == [] and bt["calls"] == []
    monkeypatch.setattr(policy, "tiers", lambda: {**policy.DEFAULTS, "dangerous": True})
    run(bluetooth.set_bluetooth(powered=False, dry_run=False))
    assert bt["sets"] == [["/org/bluez/hci0", "Powered", False]]
    assert manifests()[0]["reapply"][0][-3:] == ["Powered", "b", "true"]


def test_discoverable_and_validation(bt):
    r = run(bluetooth.set_bluetooth(discoverable=True))
    assert r["note"].startswith("visible") and "warning" not in r
    assert run(bluetooth.set_bluetooth(powered=True))["note"] == "already on"
    with pytest.raises(ValueError, match="exactly one"):
        run(bluetooth.set_bluetooth())


# -- events -----------------------------------------------------------------------------

def props(path, iface, changed):
    return Message(message_type=MessageType.SIGNAL, path=path, interface=network.PROPS,
                   member="PropertiesChanged", signature="sa{sv}as",
                   body=[iface, {k: Variant(s, x) for k, (s, x) in changed.items()}, []])


def test_bluetooth_events():
    h = events.Hub()
    h.active = {"bluetooth"}
    h._bt = {p: {"_path": p, **{k: x.value for k, x in i.get(bluetooth.DEVICE, i.get(bluetooth.ADAPTER)).items()}}
             for p, i in bt_objects().items()}
    h._on_bluetooth(props("/org/bluez/hci0/dev_H", bluetooth.DEVICE, {"Connected": ("b", True)}))
    h._on_bluetooth(props("/org/bluez/hci0/dev_H", bluetooth.DEVICE, {"Connected": ("b", True)}))
    h._on_bluetooth(props("/org/bluez/hci0/dev_H", bluetooth.DEVICE, {"RSSI": ("n", -40)}))
    h._on_bluetooth(props("/org/bluez/hci0", bluetooth.ADAPTER, {"Powered": ("b", False)}))
    h._on_bluetooth(props("/org/bluez/hci0/dev_X", bluetooth.DEVICE, {"Paired": ("b", True)}))
    got = [(e["type"], e.get("name") or e.get("adapter")) for e in run(h.poll(0))["events"]]
    assert got == [("device_connected", "Headphones"), ("adapter_off", "hci0"),
                   ("device_paired", "Stranger TV")]


def test_network_events(monkeypatch):
    h = events.Hub()
    h.active = {"network"}
    h._sys["network"] = FakeBus()
    h._net = {"state": "connected", "internet": "full", "primary": "Wired 1", "wifi_enabled": True}
    now = {"state": "connecting", "internet": "none", "primary": None, "wifi_enabled": True}

    async def summary(b):
        return dict(now)
    monkeypatch.setattr(h, "_net_summary", summary)

    async def go():
        h._on_network(props(NMP, network.NM, {"State": ("u", 40)}))
        h._on_network(props(NMP, network.NM, {"Metered": ("u", 4)}))  # ignored key
        await asyncio.sleep(0.01)
        await h._net_refresh()  # same state again: nothing new
        return await h.poll(0)
    evs = run(go())["events"]
    assert len(evs) == 1 and evs[0]["type"] == "network_changed"
    assert evs[0]["changed"] == ["internet", "primary", "state"] and evs[0]["primary"] is None
