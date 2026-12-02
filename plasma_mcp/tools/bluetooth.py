"""Bluetooth through BlueZ (system bus, the same on every desktop): adapters and devices,
adapter power / discoverable, connecting and disconnecting PAIRED devices.

Pairing isn't offered (it needs a PIN/confirmation agent; use the system's Bluetooth
settings). Anything that would cut off a connected keyboard, mouse or game controller
(the user may have no other way to type or click) needs the 'dangerous' tier. Changes are
snapshotted; undo runs the reverse busctl call."""
from __future__ import annotations

import asyncio

from dbus_next import Variant

from .. import policy, snapshots
from .power import PROPS, call, system_bus

BLUEZ = "org.bluez"
ADAPTER = BLUEZ + ".Adapter1"
DEVICE = BLUEZ + ".Device1"
BATTERY = BLUEZ + ".Battery1"
CONNECT_TIMEOUT = 30
NEEDS_DANGEROUS = ("this would cut off a connected input device ({}), possibly the user's only "
                   "keyboard or mouse; it needs the 'dangerous' tier")


def _plain(props: dict) -> dict:
    return {k: v.value for k, v in props.items()}


async def state(bus) -> dict:
    try:
        (objs,) = await call(bus, BLUEZ, "/", "org.freedesktop.DBus.ObjectManager", "GetManagedObjects")
    except RuntimeError as e:
        if "ServiceUnknown" in str(e) or "NameHasNoOwner" in str(e):
            raise RuntimeError("Bluetooth service (bluez) isn't running") from None
        raise
    adapters, devices = [], []
    for path, ifaces in objs.items():
        if ADAPTER in ifaces:
            adapters.append({"_path": path, **_plain(ifaces[ADAPTER])})
        if DEVICE in ifaces:
            d = {"_path": path, **_plain(ifaces[DEVICE])}
            if BATTERY in ifaces:
                d["_battery"] = ifaces[BATTERY]["Percentage"].value
            devices.append(d)
    return {"adapters": sorted(adapters, key=lambda a: a["_path"]),
            "devices": sorted(devices, key=lambda d: d["_path"])}


def is_input(d: dict) -> bool:
    return str(d.get("Icon", "")).startswith("input-")


def device_info(d: dict, adapters: list[dict]) -> dict:
    out = {"name": d.get("Alias") or d.get("Name") or d.get("Address"), "address": d.get("Address"),
           "kind": str(d.get("Icon") or "unknown"), "paired": bool(d.get("Paired")),
           "connected": bool(d.get("Connected")), "trusted": bool(d.get("Trusted"))}
    if d.get("Blocked"):
        out["blocked"] = True
    if "_battery" in d:
        out["battery"] = d["_battery"]
    if len(adapters) > 1:
        out["adapter"] = str(d.get("Adapter", "")).rsplit("/", 1)[-1]
    return out


async def bluetooth_status(include_unpaired: bool = False) -> dict:
    """include_unpaired: also list nearby devices BlueZ has seen but never paired."""
    policy.require("read")
    bus = await system_bus()
    try:
        st = await state(bus)
    finally:
        bus.disconnect()
    if not st["adapters"]:
        return {"adapters": [], "devices": [], "note": "no Bluetooth adapter"}
    return {"adapters": [{"name": a["_path"].rsplit("/", 1)[-1], "alias": a.get("Alias"),
                          "address": a.get("Address"), "powered": bool(a.get("Powered")),
                          "discoverable": bool(a.get("Discoverable")),
                          "discovering": bool(a.get("Discovering"))} for a in st["adapters"]],
            "devices": [device_info(d, st["adapters"]) for d in st["devices"]
                        if include_unpaired or d.get("Paired") or d.get("Connected")]}


def find_adapter(st: dict, name: str | None) -> dict:
    if not st["adapters"]:
        raise ValueError("no Bluetooth adapter")
    if name is None:
        return st["adapters"][0]
    for a in st["adapters"]:
        if name in (a["_path"].rsplit("/", 1)[-1], a.get("Address"), a.get("Alias")):
            return a
    raise ValueError(f"no adapter {name!r}; see bluetooth_status")


def find_device(st: dict, ref: str) -> dict:
    """A device by address (any case), or by name: exact, then a unique part of it."""
    pool = st["devices"]
    for test in (lambda d: ref.upper() == str(d.get("Address", "")).upper(),
                 lambda d: ref.lower() in (str(d.get("Alias", "")).lower(), str(d.get("Name", "")).lower()),
                 lambda d: ref.lower() in str(d.get("Alias") or d.get("Name") or "").lower()):
        hits = [d for d in pool if test(d)]
        paired = [d for d in hits if d.get("Paired")]
        hits = paired if len(paired) == 1 else hits
        if len(hits) == 1:
            return hits[0]
        if hits:
            raise ValueError(f"{ref!r} matches several devices: "
                             f"{[d.get('Alias') or d.get('Address') for d in hits]}")
    raise ValueError(f"no Bluetooth device {ref!r}; see bluetooth_status")


def _busctl(*args: str) -> list[str]:
    return ["busctl", "--system", *args]


async def set_bluetooth(powered: bool | None = None, discoverable: bool | None = None,
                        connect: str | None = None, disconnect: str | None = None,
                        adapter: str | None = None, dry_run: bool = True) -> dict:
    policy.require("write")
    if sum(v is not None for v in (powered, discoverable, connect, disconnect)) != 1:
        raise ValueError("pass exactly one of powered, discoverable, connect or disconnect "
                         "(a paired device's name or address)")
    bus = await system_bus()
    try:
        st = await state(bus)
        danger_with: list[str] = []
        if powered is not None or discoverable is not None:
            a = find_adapter(st, adapter)
            prop, value = ("Powered", powered) if powered is not None else ("Discoverable", discoverable)
            name = a["_path"].rsplit("/", 1)[-1]
            plan = {"adapter": name, prop.lower(): value}
            if bool(a.get(prop)) == value:
                return {**plan, "note": f"already {'on' if value else 'off'}"}
            if prop == "Powered" and not value:
                connected = [d for d in st["devices"]
                             if d.get("Connected") and d.get("Adapter") == a["_path"]]
                if connected:
                    plan["disconnects"] = [d.get("Alias") or d.get("Address") for d in connected]
                danger_with = [d.get("Alias") or d.get("Address") for d in connected if is_input(d)]
            if prop == "Discoverable" and value:
                plan["note"] = f"visible to nearby devices for {a.get('DiscoverableTimeout', 180)} s"
            undo = [_busctl("set-property", BLUEZ, a["_path"], ADAPTER, prop, "b",
                            "true" if a.get(prop) else "false")]
        else:
            d = find_device(st, connect or disconnect)
            name = d.get("Alias") or d.get("Address")
            want = connect is not None
            plan = {"connect" if want else "disconnect": name, "kind": str(d.get("Icon") or "unknown")}
            if bool(d.get("Connected")) == want:
                return {**plan, "note": f"already {'connected' if want else 'disconnected'}"}
            if want and not d.get("Paired"):
                raise ValueError(f"{name} isn't paired; pair it in the system's Bluetooth settings first")
            if not want and is_input(d):
                danger_with = [name]
            undo = [_busctl("call", BLUEZ, d["_path"], DEVICE, "Disconnect" if want else "Connect")]
        if danger_with:
            plan["warning"] = NEEDS_DANGEROUS.format(", ".join(danger_with))
        if dry_run:
            return {"dry_run": True, **plan}
        if danger_with:
            policy.require("dangerous")
        snap = snapshots.take([], f"set_bluetooth {plan}", reapply=undo)
        if powered is not None or discoverable is not None:
            await call(bus, BLUEZ, a["_path"], PROPS, "Set", "ssv", [ADAPTER, prop, Variant("b", value)])
            return {**plan, "done": True}
        try:
            await asyncio.wait_for(call(bus, BLUEZ, d["_path"], DEVICE,
                                        "Connect" if want else "Disconnect"), CONNECT_TIMEOUT)
        except asyncio.TimeoutError:
            return {**plan, "result": "no answer yet (is the device on and in range?)"}
        except RuntimeError as e:
            snapshots.discard(snap)  # nothing changed
            return {**plan, "result": "failed", "error": str(e)[:200],
                    "hint": "is the device on, in range and not connected to another computer?"}
        return {**plan, "done": True}
    finally:
        bus.disconnect()
