"""Network through NetworkManager (system bus, the same on every desktop): status, Wi-Fi
networks in range, Wi-Fi on/off, and bringing saved connections up or down.

Only SAVED connections can be connected (no passwords pass through the agent; a network
that needs one is set up in the system's network settings). Anything that would take down
the connection carrying the internet route (which the agent itself may be using) needs the
'dangerous' tier. Changes are snapshotted; undo runs the reverse nmcli command."""
from __future__ import annotations

import asyncio

from dbus_next import Variant

from .. import policy, snapshots
from .power import PROPS, call, get_all, system_bus

NM = "org.freedesktop.NetworkManager"
NM_PATH = "/org/freedesktop/NetworkManager"
SETTINGS_PATH = NM_PATH + "/Settings"
DEV = NM + ".Device"
WIFI = DEV + ".Wireless"
AP = NM + ".AccessPoint"
ACTIVE = NM + ".Connection.Active"
CONN = NM + ".Settings.Connection"
ACTIVATE_TIMEOUT = 30

STATES = {10: "asleep", 20: "disconnected", 30: "disconnecting", 40: "connecting",
          50: "connected (local only)", 60: "connected (site only)", 70: "connected"}
CONNECTIVITY = {1: "none", 2: "captive portal", 3: "limited", 4: "full"}
DEV_TYPES = {1: "ethernet", 2: "wifi", 5: "bluetooth", 8: "modem", 10: "bond", 11: "vlan",
             13: "bridge", 16: "tun", 20: "veth", 22: "dummy", 23: "ppp", 29: "wireguard",
             32: "loopback"}
DEV_STATES = {10: "unmanaged", 20: "unavailable", 30: "disconnected", 40: "connecting",
              50: "connecting", 60: "needs password", 70: "connecting", 80: "connecting",
              90: "connecting", 100: "connected", 110: "disconnecting", 120: "failed"}
CONN_TYPES = {"802-3-ethernet": "ethernet", "802-11-wireless": "wifi", "bluetooth": "bluetooth",
              "gsm": "modem", "cdma": "modem"}
NEEDS_DANGEROUS = ("this would take down the connection carrying the internet route (which the "
                   "agent may be using); it needs the 'dangerous' tier")


def _ssid(raw) -> str:
    return bytes(raw or b"").decode("utf-8", errors="replace")


def _security(p: dict) -> str:
    if p.get("RsnFlags", 0) & 0x200 or p.get("WpaFlags", 0) & 0x200:
        return "enterprise"
    if p.get("RsnFlags", 0) & 0x400:
        return "wpa3"
    if p.get("RsnFlags") or p.get("WpaFlags"):
        return "wpa"
    return "wep" if p.get("Flags", 0) & 1 else "open"


async def state(bus) -> dict:
    """Everything the tools need, read in one go."""
    nm = await get_all(bus, NM, NM_PATH, NM)
    devices = []
    (paths,) = await call(bus, NM, NM_PATH, NM, "GetDevices")
    for p in paths:
        d = await get_all(bus, NM, p, DEV)
        d["_path"] = p
        if d.get("DeviceType") == 2:
            d["_wifi"] = await get_all(bus, NM, p, WIFI)
        devices.append(d)
    active = {}
    for p in nm.get("ActiveConnections", []):
        try:
            a = await get_all(bus, NM, p, ACTIVE)
        except RuntimeError:
            continue  # went away meanwhile
        a["_path"] = p
        active[p] = a
    saved = []
    (conns,) = await call(bus, NM, SETTINGS_PATH, NM + ".Settings", "ListConnections")
    for p in conns:
        try:
            (s,) = await call(bus, NM, p, CONN, "GetSettings")
        except RuntimeError:
            continue
        c = {k: v.value for k, v in s.get("connection", {}).items()}
        entry = {"_path": p, "name": c.get("id", "?"), "uuid": c.get("uuid", ""),
                 "type": c.get("type", ""), "interface": c.get("interface-name"),
                 "autoconnect": c.get("autoconnect", True)}
        if "802-11-wireless" in s and "ssid" in s["802-11-wireless"]:
            entry["ssid"] = _ssid(s["802-11-wireless"]["ssid"].value)
        saved.append(entry)
    return {"nm": nm, "devices": devices, "active": active, "saved": saved}


async def _ip4(bus, path: str) -> list[str]:
    if not path or path == "/":
        return []
    try:
        p = await get_all(bus, NM, path, NM + ".IP4Config")
    except RuntimeError:
        return []
    return [f"{a['address'].value}/{a['prefix'].value}" for a in p.get("AddressData", [])]


def _shown(d: dict) -> bool:
    return d.get("Interface") != "lo" and d.get("DeviceType") != 32 and d.get("State") != 10


def _primary(st: dict) -> dict | None:
    return st["active"].get(st["nm"].get("PrimaryConnection"))


async def network_status() -> dict:
    policy.require("read")
    bus = await system_bus()
    try:
        st = await state(bus)
        nm = st["nm"]
        prim = _primary(st)
        devices = []
        for d in st["devices"]:
            if not _shown(d):
                continue
            a = st["active"].get(d.get("ActiveConnection"))
            out = {"interface": d.get("Interface"), "type": DEV_TYPES.get(d.get("DeviceType"), "other"),
                   "state": DEV_STATES.get(d.get("State"), "unknown")}
            if a:
                out["connection"] = a.get("Id")
            ips = await _ip4(bus, d.get("Ip4Config"))
            if ips:
                out["ipv4"] = ips
            ap = d.get("_wifi", {}).get("ActiveAccessPoint")
            if ap and ap != "/":
                try:
                    a_p = await get_all(bus, NM, ap, AP)
                    out["wifi"] = {"ssid": _ssid(a_p.get("Ssid")), "signal": a_p.get("Strength")}
                except RuntimeError:
                    pass
            devices.append(out)
        active_uuids = {a.get("Uuid") for a in st["active"].values()}
        return {"state": STATES.get(nm.get("State"), "unknown"),
                "internet": CONNECTIVITY.get(nm.get("Connectivity"), "unknown"),
                "primary": prim.get("Id") if prim else None,
                "networking_enabled": nm.get("NetworkingEnabled"),
                "wifi_enabled": nm.get("WirelessEnabled"),
                "wifi_hardware": nm.get("WirelessHardwareEnabled") and any(
                    d.get("DeviceType") == 2 for d in st["devices"]),
                "devices": devices,
                "saved": [{"name": c["name"], "type": CONN_TYPES.get(c["type"], c["type"]),
                           "active": c["uuid"] in active_uuids, "autoconnect": c["autoconnect"],
                           **({"ssid": c["ssid"]} if "ssid" in c else {})}
                          for c in st["saved"] if c["type"] != "loopback"]}
    finally:
        bus.disconnect()


async def list_wifi(rescan: bool = False) -> dict:
    policy.require("read")
    bus = await system_bus()
    try:
        st = await state(bus)
        wifis = [d for d in st["devices"] if d.get("DeviceType") == 2]
        if not wifis:
            return {"networks": [], "note": "no Wi-Fi device"}
        if rescan:
            for d in wifis:
                try:
                    await call(bus, NM, d["_path"], WIFI, "RequestScan", "a{sv}", [{}])
                except RuntimeError:
                    pass  # scanning too often is refused; the cached list is still fine
            await asyncio.sleep(4)
        known = {c["ssid"] for c in st["saved"] if "ssid" in c}
        best: dict[str, dict] = {}
        for d in wifis:
            active_ap = d["_wifi"].get("ActiveAccessPoint")
            (aps,) = await call(bus, NM, d["_path"], WIFI, "GetAllAccessPoints")
            for p in aps:
                try:
                    a = await get_all(bus, NM, p, AP)
                except RuntimeError:
                    continue
                ssid = _ssid(a.get("Ssid"))
                if not ssid:
                    continue  # hidden network
                n = {"ssid": ssid, "signal": a.get("Strength", 0),
                     "band": "5 GHz" if a.get("Frequency", 0) > 4900 else "2.4 GHz",
                     "security": _security(a), "saved": ssid in known,
                     "connected": p == active_ap}
                if a.get("Frequency", 0) > 5900:
                    n["band"] = "6 GHz"
                old = best.get(ssid)
                if old is None or n["connected"] or (not old["connected"] and n["signal"] > old["signal"]):
                    best[ssid] = n
        return {"networks": sorted(best.values(), key=lambda n: (-n["connected"], -n["signal"]))}
    finally:
        bus.disconnect()


def find_saved(st: dict, ref: str) -> dict:
    """A saved connection by name, uuid or Wi-Fi SSID (exact, then case-insensitive)."""
    pool = [c for c in st["saved"] if c["type"] != "loopback"]
    for test in (lambda c: ref in (c["name"], c["uuid"], c.get("ssid")),
                 lambda c: ref.lower() in (c["name"].lower(), str(c.get("ssid", "")).lower())):
        hits = [c for c in pool if test(c)]
        if len(hits) == 1:
            return hits[0]
        if hits:
            raise ValueError(f"{ref!r} matches several saved connections: {[c['name'] for c in hits]}")
    raise ValueError(f"no saved connection {ref!r} (only saved connections can be connected; "
                     "set up new ones, e.g. a Wi-Fi password, in the network settings). "
                     "See network_status 'saved'")


def _active_for(st: dict, ref: str) -> dict:
    """An active connection by name/uuid/SSID, or by its device's interface name."""
    for a in st["active"].values():
        if ref in (a.get("Id"), a.get("Uuid")):
            return a
    for d in st["devices"]:
        if d.get("Interface") == ref and d.get("ActiveConnection") in st["active"]:
            return st["active"][d["ActiveConnection"]]
    try:
        c = find_saved(st, ref)
    except ValueError:
        c = None
    if c:
        for a in st["active"].values():
            if a.get("Uuid") == c["uuid"]:
                return a
    raise ValueError(f"{ref!r} isn't connected; see network_status")


def _device_for(st: dict, conn: dict) -> dict | None:
    """The device NetworkManager would bring `conn` up on (best guess, for the safety check)."""
    want = {"802-3-ethernet": 1, "802-11-wireless": 2}.get(conn["type"])
    for d in st["devices"]:
        if conn["interface"] and d.get("Interface") == conn["interface"]:
            return d
    if want:
        devs = [d for d in st["devices"] if d.get("DeviceType") == want and d.get("State", 0) >= 30]
        return devs[0] if len(devs) == 1 else None
    return None


def _replaces_primary(st: dict, dev: dict | None, conn_type: str) -> bool:
    prim = _primary(st)
    if not prim:
        return False
    if dev is None:  # unknown device: assume the worst when it's the same kind of link
        return prim.get("Type") == conn_type
    return st["nm"].get("PrimaryConnection") == dev.get("ActiveConnection")


async def _wait_active(bus, path: str) -> str:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + ACTIVATE_TIMEOUT
    while loop.time() < deadline:
        try:
            s = (await get_all(bus, NM, path, ACTIVE)).get("State")
        except RuntimeError:
            return "failed"  # NM drops the object when activation fails
        if s == 2:
            return "connected"
        if s in (3, 4):
            return "failed"
        await asyncio.sleep(0.3)
    return "still connecting"


async def set_network(wifi: bool | None = None, connect: str | None = None,
                      disconnect: str | None = None, dry_run: bool = True) -> dict:
    policy.require("write")
    if sum(v is not None for v in (wifi, connect, disconnect)) != 1:
        raise ValueError("pass exactly one of wifi (true/false), connect (a saved connection "
                         "name or SSID) or disconnect (a connection or interface name)")
    bus = await system_bus()
    try:
        st = await state(bus)
        prim = _primary(st)
        if wifi is not None:
            was = bool(st["nm"].get("WirelessEnabled"))
            danger = not wifi and bool(prim) and prim.get("Type") == "802-11-wireless"
            plan = {"wifi": wifi, "previous": was}
            if was == wifi:
                return {**plan, "note": f"Wi-Fi is already {'on' if wifi else 'off'}"}
            undo = [["nmcli", "radio", "wifi", "on" if was else "off"]]
        elif connect is not None:
            conn = find_saved(st, connect)
            if any(a.get("Uuid") == conn["uuid"] and a.get("State") == 2 for a in st["active"].values()):
                return {"connection": conn["name"], "note": "already connected"}
            dev = _device_for(st, conn)
            kind = {"802-3-ethernet": 1, "802-11-wireless": 2}.get(conn["type"])
            if kind and not any(d.get("DeviceType") == kind for d in st["devices"]):
                raise ValueError(f"no {DEV_TYPES[kind]} device to bring {conn['name']} up on")
            danger = _replaces_primary(st, dev, conn["type"])
            plan = {"connect": conn["name"], "type": CONN_TYPES.get(conn["type"], conn["type"])}
            if dev is not None:
                plan["device"] = dev.get("Interface")
            prev = st["active"].get(dev.get("ActiveConnection")) if dev else None
            if prev:
                plan["replaces"] = prev.get("Id")
                undo = [["nmcli", "connection", "up", "uuid", prev["Uuid"]]]
            else:
                undo = [["nmcli", "connection", "down", "uuid", conn["uuid"]]]
        else:
            a = _active_for(st, disconnect)
            danger = a.get("_path") == st["nm"].get("PrimaryConnection")
            plan = {"disconnect": a.get("Id")}
            undo = [["nmcli", "connection", "up", "uuid", a["Uuid"]]]
        if danger:
            plan["warning"] = NEEDS_DANGEROUS
        if dry_run:
            return {"dry_run": True, **plan}
        if danger:
            policy.require("dangerous")
        snap = snapshots.take([], f"set_network {plan}", reapply=undo)
        if wifi is not None:
            await call(bus, NM, NM_PATH, PROPS, "Set", "ssv", [NM, "WirelessEnabled", Variant("b", wifi)])
            return {**plan, "done": True}
        if connect is not None:
            (path,) = await call(bus, NM, NM_PATH, NM, "ActivateConnection", "ooo",
                                 [conn["_path"], dev["_path"] if dev else "/", "/"])
            result = await _wait_active(bus, path)
            if result == "failed":
                snapshots.discard(snap)  # nothing changed
                plan["hint"] = ("activation failed: out of range, cable unplugged, or a password "
                                "was needed and not given")
            return {**plan, "result": result}
        await call(bus, NM, NM_PATH, NM, "DeactivateConnection", "o", [a["_path"]])
        return {**plan, "done": True}
    finally:
        bus.disconnect()
