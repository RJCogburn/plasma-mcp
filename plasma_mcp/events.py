"""Event streaming: a background hub that buffers desktop events for agents to poll.

subscribe(kinds) starts D-Bus listeners on one shared session-bus connection (plus a
monitor connection for notifications, and a long-running KWin script for windows).
Events go into a bounded ring buffer with increasing sequence numbers; poll(cursor, wait)
returns the events after `cursor`, long-polling up to `wait` seconds when there are none.
Nothing listens until something subscribes; close() (server shutdown) tears it all down.
"""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
import time
from collections import deque
from datetime import datetime
from pathlib import Path

from dbus_next import Message, MessageType
from dbus_next.aio import MessageBus
from dbus_next.service import ServiceInterface, method

from . import kwin, policy
from .desktop import DESKTOP, GNOME, KDE, OTHER
from .gnome import shellext
from .gnome import windows as gnome_windows
from .tools import bluetooth, clipboard, network, notifications, power

# kind -> permission tier needed to subscribe to / read it
KINDS = {"windows": "read", "desktops": "read", "media": "read", "config": "read",
         "screen": "read", "notifications": "private", "clipboard": "private", "power": "read",
         "network": "read", "bluetooth": "read"}
BATTERY_STEP = 5  # report battery_level each time the percentage crosses a multiple of this
# Kinds each desktop can deliver (windows/desktops need KWin, clipboard needs Klipper).
DESKTOP_KINDS = {KDE: set(KINDS), GNOME: set(KINDS),  # GNOME windows/desktops/clipboard: Shell extension
                 OTHER: {"media", "notifications", "power", "network", "bluetooth"}}
_EXT = f"type='signal',sender='{shellext.SVC}',path='{shellext.PATH}',interface='{shellext.SVC}'"
DCONF = "ca.desrt.dconf.Writer"
GNOME_SCREENSAVER = "org.gnome.ScreenSaver"
GNOME_MATCHES = {  # replace the KDE rules for these kinds on GNOME
    "config": [f"type='signal',interface='{DCONF}',member='Notify'"],
    "screen": [f"type='signal',interface='{GNOME_SCREENSAVER}',member='ActiveChanged'"],
    "windows": [_EXT + ",member='WindowEvent'"],
    "desktops": [_EXT + ",member='WorkspaceEvent'"],
    "clipboard": [_EXT + ",member='ClipboardChanged'"],
}


def available_kinds() -> set[str]:
    return DESKTOP_KINDS.get(DESKTOP, DESKTOP_KINDS[OTHER])


def _matches(kind: str) -> list[str]:
    if DESKTOP == GNOME and kind in GNOME_MATCHES:
        return GNOME_MATCHES[kind]
    return MATCHES.get(kind, [])

SYSTEM_MATCHES = [  # power kind, on the system bus
    f"type='signal',sender='{power.UPOWER}',interface='{power.PROPS}',member='PropertiesChanged'",
    f"type='signal',sender='{power.UPOWER}',interface='{power.UPOWER}'",
    f"type='signal',sender='{power.PROFILES}',path='{power.PROFILES_PATH}',"
    f"interface='{power.PROPS}',member='PropertiesChanged'",
    "type='signal',sender='org.freedesktop.login1',path='/org/freedesktop/login1',"
    "interface='org.freedesktop.login1.Manager'",
]
CLIP_CHARS = 2_000
MAX_WAIT = 120.0
BUFFER = 1000
MPRIS = "org.mpris.MediaPlayer2."
MPRIS_PATH = "/org/mpris/MediaPlayer2"
VDM = "org.kde.KWin.VirtualDesktopManager"
SCRIPT = "plasma_mcp_events"
EV_IFACE = "org.plasmamcp.Events"
EV_PATH = "/org/plasmamcp/Events"
CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))

MATCHES = {
    "desktops": [f"type='signal',sender='org.kde.KWin',path='/VirtualDesktopManager',interface='{VDM}'"],
    "screen": ["type='signal',interface='org.freedesktop.ScreenSaver',member='ActiveChanged'"],
    "config": ["type='signal',interface='org.kde.kconfig.notify',member='ConfigChanged'"],
    "media": [f"type='signal',interface='org.freedesktop.DBus.Properties',member='PropertiesChanged',"
              f"path='{MPRIS_PATH}',arg0='org.mpris.MediaPlayer2.Player'",
              "type='signal',sender='org.freedesktop.DBus',interface='org.freedesktop.DBus',"
              "member='NameOwnerChanged',arg0namespace='org.mpris.MediaPlayer2'"],
    "clipboard": [f"type='signal',sender='{clipboard.SVC}',path='{clipboard.PATH}',"
                  f"interface='{clipboard.IFACE}',member='clipboardHistoryUpdated'"],
}

WINDOWS_JS = kwin.WININFO_JS + """
function send(type, w) {
  var o = {type: type};
  try { o.window = winInfo(w); } catch (e) { o.window = {id: String(w.internalId)}; }
  callDBus(%(service)s, %(path)s, %(iface)s, "Event", JSON.stringify(o));
}
workspace.windowAdded.connect(function (w) { if (w.normalWindow) send("window_opened", w); });
workspace.windowRemoved.connect(function (w) { if (w.normalWindow) send("window_closed", w); });
workspace.windowActivated.connect(function (w) { if (w && w.normalWindow) send("window_focused", w); });
"""


class _Endpoint(ServiceInterface):
    """Receives window events from the KWin script."""

    def __init__(self, hub: Hub):
        super().__init__(EV_IFACE)
        self._hub = hub

    @method()
    def Event(self, payload: "s"):  # noqa: F821 (dbus-next signature annotation)
        if "windows" in self._hub.active:
            o = json.loads(payload)
            self._hub.emit("windows", o.pop("type", "window"), **o)


def _config_file(path: str) -> str:
    """kconfig notify paths are '/' + file name with '-' turned into '_'; undo that if we can."""
    name = path.lstrip("/")
    alt = name.replace("_", "-")
    if not (CONFIG_DIR / name).exists() and (CONFIG_DIR / alt).exists():
        return alt
    return name


def _str(v) -> str:
    return v.decode(errors="replace") if isinstance(v, (bytes, bytearray)) else str(v)


class Hub:
    def __init__(self, maxlen: int = BUFFER):
        self.buf: deque[dict] = deque(maxlen=maxlen)
        self.seq = 0
        self.active: set[str] = set()
        self.bus: MessageBus | None = None
        self.monitor: MessageBus | None = None
        self._new: asyncio.Event | None = None
        self._owners: dict[str, str] = {}      # unique bus name -> MPRIS player name
        self._media: dict[str, dict] = {}      # player -> last {status, title, artist}
        self._desktops: dict[str, str] = {}    # desktop id -> name
        self._locked: bool | None = None
        self._script_file: str | None = None
        self._clip: str | None = None          # last clipboard text seen
        self._tasks: set[asyncio.Task] = set()
        self.sysbus: MessageBus | None = None   # system bus, for the power kind
        self._power: dict = {}                 # on_battery, lid_closed, profile
        self._sys: dict[str, MessageBus] = {}  # network / bluetooth: own system bus connections
        self._net: dict = {}                   # state, internet, primary, wifi_enabled
        self._bt: dict[str, dict] = {}         # object path -> Adapter1 / Device1 properties
        self._batteries: dict[str, dict] = {}  # UPower device path -> raw device properties
        self.listeners: list = []              # called with the kind on every emit (push.py)

    # -- buffer ---------------------------------------------------------------------------
    def emit(self, kind: str, type: str, **data) -> None:
        self.seq += 1
        self.buf.append({"seq": self.seq, "time": datetime.now().isoformat(timespec="seconds"),
                         "kind": kind, "type": type, **data})
        if self._new is not None:
            self._new.set()
            self._new = None
        for listener in self.listeners:
            listener(kind)

    async def poll(self, cursor: int = 0, wait: float = 0.0, max_count: int = 50,
                   kinds: list[str] | None = None, allowed: set[str] | None = None) -> dict:
        wait = max(0.0, min(float(wait), MAX_WAIT))
        max_count = max(1, min(int(max_count), 500))
        deadline = time.monotonic() + wait
        want = set(kinds) if kinds else None
        while True:
            evs = [e for e in self.buf if e["seq"] > cursor
                   and (want is None or e["kind"] in want)
                   and (allowed is None or e["kind"] in allowed)]
            left = deadline - time.monotonic()
            if evs or left <= 0:
                break
            if self._new is None:
                self._new = asyncio.Event()
            try:
                await asyncio.wait_for(self._new.wait(), left)
            except asyncio.TimeoutError:
                pass
        out = evs[:max_count]
        res = {"events": out, "cursor": out[-1]["seq"] if len(evs) > max_count else self.seq,
               "subscribed": sorted(self.active)}
        oldest = self.buf[0]["seq"] if self.buf else self.seq + 1
        if cursor and cursor < oldest - 1:
            res["missed"] = oldest - 1 - cursor  # fell out of the buffer before this poll
        return res

    # -- subscriptions ----------------------------------------------------------------------
    async def subscribe(self, kinds: list[str]) -> dict:
        bad = [k for k in kinds if k not in available_kinds()]
        if bad:
            raise ValueError(f"unknown or unsupported event kinds {bad} on this desktop "
                             f"({DESKTOP}); available: {sorted(available_kinds())}")
        for k in kinds:
            policy.require(KINDS[k])
        if self.bus is None:
            self.bus = await MessageBus().connect()
            self.bus.add_message_handler(self._on_message)
            self.bus.export(EV_PATH, _Endpoint(self))
        for k in kinds:
            if k not in self.active:
                for rule in _matches(k):
                    await self._dbus("AddMatch", rule)
                start = getattr(self, f"_start_{k}", None)
                try:
                    if start:
                        await start()
                except Exception:
                    for rule in _matches(k):  # don't leave half a subscription behind
                        await self._dbus("RemoveMatch", rule)
                    if not self.active:
                        self.bus.disconnect()
                        self.bus = None
                    raise
                self.active.add(k)
        return {"subscribed": sorted(self.active), "cursor": self.seq}

    async def unsubscribe(self, kinds: list[str] | None = None) -> dict:
        for k in list(kinds or self.active):
            if k not in self.active:
                continue
            self.active.discard(k)
            try:
                for rule in _matches(k):
                    await self._dbus("RemoveMatch", rule)
                stop = getattr(self, f"_stop_{k}", None)
                if stop:
                    await stop()
            except Exception:
                pass  # best effort: the bus may already be gone
        if not self.active and self.bus is not None:
            self.bus.disconnect()
            self.bus = None
        return {"subscribed": sorted(self.active), "cursor": self.seq}

    async def close(self) -> None:
        await self.unsubscribe()

    async def _dbus(self, member: str, rule: str) -> None:
        r = await self.bus.call(Message(destination="org.freedesktop.DBus", path="/org/freedesktop/DBus",
                                        interface="org.freedesktop.DBus", member=member,
                                        signature="s", body=[rule]))
        if r.message_type == MessageType.ERROR:
            raise RuntimeError(f"{member}: {r.error_name} {r.body}")

    async def _call(self, dest: str, path: str, iface: str, member: str,
                    signature: str = "", body=None):
        r = await self.bus.call(Message(destination=dest, path=path, interface=iface,
                                        member=member, signature=signature, body=body or []))
        if r.message_type == MessageType.ERROR:
            raise RuntimeError(f"{dest} {member}: {r.error_name} {r.body}")
        return r.body

    # -- per-kind setup (initial state, so the first change is reported correctly) --------
    async def _start_desktops(self):
        if DESKTOP == GNOME:
            await shellext.call("GetVersion", bus=self.bus)  # raises with an install hint
            return
        (v,) = await self._call("org.kde.KWin", "/VirtualDesktopManager",
                                "org.freedesktop.DBus.Properties", "Get", "ss", [VDM, "desktops"])
        self._desktops = {d[1]: d[2] for d in v.value}

    async def _start_screen(self):
        svc = (GNOME_SCREENSAVER, "/org/gnome/ScreenSaver") if DESKTOP == GNOME else \
            ("org.freedesktop.ScreenSaver", "/ScreenSaver")
        try:
            (self._locked,) = await self._call(svc[0], svc[1], svc[0], "GetActive")
        except RuntimeError:
            self._locked = None

    async def _start_media(self):
        (names,) = await self._call("org.freedesktop.DBus", "/org/freedesktop/DBus",
                                    "org.freedesktop.DBus", "ListNames")
        for n in names:
            if n.startswith(MPRIS):
                try:
                    (owner,) = await self._call("org.freedesktop.DBus", "/org/freedesktop/DBus",
                                                "org.freedesktop.DBus", "GetNameOwner", "s", [n])
                    self._owners[owner] = n.removeprefix(MPRIS)
                    (props,) = await self._call(n, MPRIS_PATH, "org.freedesktop.DBus.Properties",
                                                "GetAll", "s", ["org.mpris.MediaPlayer2.Player"])
                    self._media[n.removeprefix(MPRIS)] = self._media_state({}, props)
                except RuntimeError:
                    continue

    async def _stop_media(self):
        self._owners.clear()
        self._media.clear()

    async def _start_windows(self):
        if DESKTOP == GNOME:
            await shellext.call("GetVersion", bus=self.bus)  # raises with an install hint
            return
        b = self.bus
        try:
            await kwin._kwin_call(b, "unloadScript", "s", [SCRIPT])  # stale one from a crash
        except kwin.KWinError:
            pass
        src = WINDOWS_JS % {"service": json.dumps(b.unique_name), "path": json.dumps(EV_PATH),
                            "iface": json.dumps(EV_IFACE)}
        fd, self._script_file = tempfile.mkstemp(prefix=SCRIPT, suffix=".js")
        with os.fdopen(fd, "w") as f:
            f.write(src)
        await kwin._kwin_call(b, "loadScript", "ss", [self._script_file, SCRIPT])
        await kwin._kwin_call(b, "start")

    async def _stop_windows(self):
        if DESKTOP == GNOME:
            return
        try:
            await kwin._kwin_call(self.bus, "unloadScript", "s", [SCRIPT])
        finally:
            if self._script_file:
                os.unlink(self._script_file)
                self._script_file = None

    async def _start_clipboard(self):
        if DESKTOP == GNOME:
            self._clip = await shellext.call("GetClipboard", bus=self.bus)  # raises if no extension
            return
        try:
            (self._clip,) = await clipboard.call(self.bus, "getClipboardContents")
        except RuntimeError:
            self._clip = None

    async def _stop_clipboard(self):
        self._clip = None

    async def _read_clipboard(self):
        """clipboardHistoryUpdated carries no data and also fires for history-only changes
        (e.g. reordering), so read the current text and report only real changes."""
        try:
            if DESKTOP == GNOME:
                text = await shellext.call("GetClipboard", bus=self.bus) or ""
            else:
                (text,) = await clipboard.call(self.bus, "getClipboardContents")
        except Exception:
            return
        if "clipboard" in self.active and text != self._clip:
            self._clip = text
            self.emit("clipboard", "clipboard_changed", **clipboard.clip(text, CLIP_CHARS))

    async def _start_power(self):
        self.sysbus = await power.system_bus()
        self.sysbus.add_message_handler(self._on_system)
        for rule in SYSTEM_MATCHES:
            await power.call(self.sysbus, "org.freedesktop.DBus", "/org/freedesktop/DBus",
                             "org.freedesktop.DBus", "AddMatch", "s", [rule])
        up = await power.get_all(self.sysbus, power.UPOWER, power.UPOWER_PATH, power.UPOWER)
        self._power = {"on_battery": up.get("OnBattery"), "lid_closed": up.get("LidIsClosed")}
        try:
            prof = await power.get_all(self.sysbus, power.PROFILES, power.PROFILES_PATH, power.PROFILES)
            self._power["profile"] = prof.get("ActiveProfile")
        except RuntimeError:
            pass
        self._batteries = await power.devices(self.sysbus)

    async def _stop_power(self):
        if self.sysbus is not None:
            self.sysbus.disconnect()  # its matches go with it
            self.sysbus = None
        self._power, self._batteries = {}, {}

    def _spawn(self, coro):
        t = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)

    def _on_system(self, msg: Message):
        if msg.message_type != MessageType.SIGNAL or "power" not in self.active:
            return None
        m = msg.member
        if m == "PropertiesChanged":
            iface, changed = msg.body[0], {k: v.value for k, v in msg.body[1].items()}
            if iface == power.UPOWER:
                self._power_flag("on_battery", changed.get("OnBattery"), "on_battery", "on_ac")
                self._power_flag("lid_closed", changed.get("LidIsClosed"), "lid_closed", "lid_opened")
            elif iface == power.PROFILES and "ActiveProfile" in changed:
                new, old = changed["ActiveProfile"], self._power.get("profile")
                if new != old:
                    self._power["profile"] = new
                    self.emit("power", "profile_changed", profile=new, previous=old)
            elif iface == power.DEVICE_IFACE and msg.path in self._batteries:
                self._on_battery(msg.path, changed)
        elif m == "DeviceAdded":
            self._spawn(self._device_added(msg.body[0]))
        elif m == "DeviceRemoved":
            raw = self._batteries.pop(msg.body[0], None)
            if raw is not None:
                d = power.device_info(msg.body[0], raw)
                self.emit("power", "device_removed", device=d["device"], model=d["model"])
        elif m == "PrepareForSleep":
            self.emit("power", "suspending" if msg.body[0] else "resumed")
        elif m == "PrepareForShutdown" and msg.body[0]:
            self.emit("power", "shutting_down")
        return None

    def _power_flag(self, key: str, value, on: str, off: str):
        if value is not None and value != self._power.get(key):
            self._power[key] = value
            self.emit("power", on if value else off)

    def _on_battery(self, path: str, changed: dict):
        raw = self._batteries[path]
        prev = power.device_info(path, raw)
        raw.update(changed)
        now = power.device_info(path, raw)
        who = {"device": now["device"], "model": now["model"]}
        if now["state"] != prev["state"]:
            self.emit("power", "battery_state", **who, state=now["state"], percentage=now["percentage"])
        if now["warning"] != prev["warning"]:
            self.emit("power", "battery_warning", **who, warning=now["warning"],
                      percentage=now["percentage"])
        if now["percentage"] // BATTERY_STEP != prev["percentage"] // BATTERY_STEP:
            self.emit("power", "battery_level", **who, percentage=now["percentage"],
                      state=now["state"])

    async def _device_added(self, path: str):
        try:
            p = await power.get_all(self.sysbus, power.UPOWER, path, power.DEVICE_IFACE)
        except Exception:
            return
        if p.get("Type") == 1 or "power" not in self.active:
            return  # line power is reported as on_battery / on_ac
        self._batteries[path] = p
        self.emit("power", "device_added", **power.device_info(path, p))

    async def _sysconn(self, kind: str, handler, rules: list[str]) -> MessageBus:
        b = await power.system_bus()
        self._sys[kind] = b
        b.add_message_handler(handler)
        for rule in rules:
            await power.call(b, "org.freedesktop.DBus", "/org/freedesktop/DBus",
                             "org.freedesktop.DBus", "AddMatch", "s", [rule])
        return b

    async def _stop_sys(self, kind: str):
        b = self._sys.pop(kind, None)
        if b is not None:
            b.disconnect()

    # network: NetworkManager's main object (state, connectivity, primary connection, Wi-Fi)
    async def _net_summary(self, b: MessageBus) -> dict:
        nm = await power.get_all(b, network.NM, network.NM_PATH, network.NM)
        primary = None
        if nm.get("PrimaryConnection", "/") != "/":
            try:
                primary = (await power.get_all(b, network.NM, nm["PrimaryConnection"], network.ACTIVE)).get("Id")
            except RuntimeError:
                pass
        return {"state": network.STATES.get(nm.get("State"), "unknown"),
                "internet": network.CONNECTIVITY.get(nm.get("Connectivity"), "unknown"),
                "primary": primary, "wifi_enabled": nm.get("WirelessEnabled")}

    async def _start_network(self):
        b = await self._sysconn("network", self._on_network, [
            f"type='signal',sender='{network.NM}',path='{network.NM_PATH}',"
            f"interface='{power.PROPS}',member='PropertiesChanged'"])
        self._net = await self._net_summary(b)

    async def _stop_network(self):
        await self._stop_sys("network")
        self._net = {}

    def _on_network(self, msg: Message):
        if (msg.message_type == MessageType.SIGNAL and msg.member == "PropertiesChanged"
                and msg.path == network.NM_PATH and "network" in self.active
                and {"State", "Connectivity", "PrimaryConnection", "WirelessEnabled"} & set(msg.body[1])):
            self._spawn(self._net_refresh())
        return None

    async def _net_refresh(self):
        b = self._sys.get("network")
        if b is None:
            return
        try:
            now = await self._net_summary(b)
        except Exception:
            return
        changed = sorted(k for k in now if now[k] != self._net.get(k))
        if changed and "network" in self.active:
            self._net = now
            self.emit("network", "network_changed", changed=changed, **now)

    # bluetooth: BlueZ adapters (Powered) and devices (Connected, Paired)
    async def _start_bluetooth(self):
        b = await self._sysconn("bluetooth", self._on_bluetooth, [
            f"type='signal',sender='{bluetooth.BLUEZ}',interface='{power.PROPS}',member='PropertiesChanged'",
            f"type='signal',sender='{bluetooth.BLUEZ}',interface='org.freedesktop.DBus.ObjectManager'"])
        st = await bluetooth.state(b)
        self._bt = {o["_path"]: o for o in st["adapters"] + st["devices"]}

    async def _stop_bluetooth(self):
        await self._stop_sys("bluetooth")
        self._bt = {}

    def _on_bluetooth(self, msg: Message):
        if msg.message_type != MessageType.SIGNAL or "bluetooth" not in self.active:
            return None
        if msg.member == "InterfacesAdded":
            path, ifaces = msg.body
            for iface in (bluetooth.ADAPTER, bluetooth.DEVICE):
                if iface in ifaces:  # new nearby devices aren't reported (discovery noise)
                    self._bt[path] = {"_path": path, **{k: v.value for k, v in ifaces[iface].items()}}
        elif msg.member == "InterfacesRemoved":
            path, ifaces = msg.body
            if bluetooth.ADAPTER in ifaces or bluetooth.DEVICE in ifaces:
                gone = self._bt.pop(path, None)
                if gone is not None and bluetooth.ADAPTER in ifaces:
                    self.emit("bluetooth", "adapter_removed", adapter=path.rsplit("/", 1)[-1])
        elif msg.member == "PropertiesChanged":
            iface, changed = msg.body[0], {k: v.value for k, v in msg.body[1].items()}
            obj = self._bt.get(msg.path)
            if obj is None or iface not in (bluetooth.ADAPTER, bluetooth.DEVICE):
                return None
            before = dict(obj)
            obj.update(changed)
            if iface == bluetooth.ADAPTER:
                if "Powered" in changed and bool(changed["Powered"]) != bool(before.get("Powered")):
                    self.emit("bluetooth", "adapter_on" if changed["Powered"] else "adapter_off",
                              adapter=msg.path.rsplit("/", 1)[-1])
                return None
            who = {"name": obj.get("Alias") or obj.get("Name") or obj.get("Address"),
                   "address": obj.get("Address"), "device_kind": str(obj.get("Icon") or "unknown")}
            if "Connected" in changed and bool(changed["Connected"]) != bool(before.get("Connected")):
                self.emit("bluetooth", "device_connected" if changed["Connected"] else "device_disconnected",
                          **who)
            if changed.get("Paired") and not before.get("Paired"):
                self.emit("bluetooth", "device_paired", **who)
        return None

    async def _start_notifications(self):
        self.monitor = await MessageBus().connect()

        def handler(msg: Message):
            n = notifications.parse_notify(msg)
            if n and "notifications" in self.active:
                self.emit("notifications", "notification", **n)
            return True  # a monitor connection must never send replies
        await notifications.become_monitor(self.monitor, handler)

    async def _stop_notifications(self):
        if self.monitor is not None:
            self.monitor.disconnect()
            self.monitor = None

    # -- signal dispatch ---------------------------------------------------------------
    def _on_message(self, msg: Message):
        if msg.message_type != MessageType.SIGNAL:
            return None
        i, m, a = msg.interface, msg.member, self.active
        if i == VDM and "desktops" in a:
            self._on_desktop(m, msg.body)
        elif i in ("org.freedesktop.ScreenSaver", GNOME_SCREENSAVER) and m == "ActiveChanged" \
                and "screen" in a:
            locked = bool(msg.body[0])
            if locked != self._locked:  # KDE emits this on two object paths
                self._locked = locked
                self.emit("screen", "screen_locked" if locked else "screen_unlocked")
        elif i == "org.kde.kconfig.notify" and m == "ConfigChanged" and "config" in a:
            changes = {g: sorted(_str(k) for k in keys) for g, keys in msg.body[0].items()}
            self.emit("config", "config_changed", file=_config_file(msg.path), changes=changes)
        elif i == shellext.SVC:
            self._on_extension(m, msg.body)
        elif i == DCONF and m == "Notify" and "config" in a:
            # body: (prefix, relative keys, tag); a single changed key comes as prefix = full path
            prefix, rel = msg.body[0], list(msg.body[1]) or [""]
            self.emit("config", "config_changed", source="dconf",
                      keys=sorted(prefix + r for r in rel))
        elif i == "org.freedesktop.DBus.Properties" and m == "PropertiesChanged" \
                and msg.path == MPRIS_PATH and "media" in a:
            self._on_media(msg.sender, msg.body[1])
        elif i == clipboard.IFACE and m == "clipboardHistoryUpdated" and "clipboard" in a:
            self._spawn(self._read_clipboard())
        elif i == "org.freedesktop.DBus" and m == "NameOwnerChanged" and "media" in a \
                and msg.body[0].startswith(MPRIS):
            name, old, new = msg.body
            player = name.removeprefix(MPRIS)
            if old:
                self._owners.pop(old, None)
            if new:
                self._owners[new] = player
                if not old:
                    self.emit("media", "player_opened", player=player)
            elif old:
                self._media.pop(player, None)
                self.emit("media", "player_closed", player=player)
        return None

    def _on_extension(self, member: str, body: list):
        """Signals from the GNOME Shell extension (org.plasmamcp.Shell)."""
        a = self.active
        if member == "ClipboardChanged" and "clipboard" in a:
            self._spawn(self._read_clipboard())
            return
        if not body:
            return
        o = json.loads(body[0])
        if member == "WindowEvent" and "windows" in a:
            ws = o["window"].get("workspace")
            names = gnome_windows.workspace_names((ws or 0) + 1)
            self.emit("windows", o["type"], window=gnome_windows.shape(o["window"], names))
        elif member == "WorkspaceEvent" and "desktops" in a:
            idx = o["index"]
            self.emit("desktops", "desktop_switched", id=str(idx + 1),
                      name=gnome_windows.workspace_names(idx + 1)[idx])

    def _on_desktop(self, member: str, body: list):
        if member == "currentChanged":
            self.emit("desktops", "desktop_switched", id=body[0], name=self._desktops.get(body[0]))
        elif member == "desktopCreated":
            _pos, did, name = body[1]
            self._desktops[did] = name
            self.emit("desktops", "desktop_added", id=did, name=name)
        elif member == "desktopRemoved":
            self.emit("desktops", "desktop_removed", id=body[0], name=self._desktops.pop(body[0], None))
        elif member == "desktopDataChanged":
            _pos, did, name = body[1]
            if self._desktops.get(did) != name:
                old = self._desktops.get(did)
                self._desktops[did] = name
                self.emit("desktops", "desktop_renamed", id=did, name=name, old_name=old)

    @staticmethod
    def _media_state(prev: dict, changed: dict) -> dict:
        s = dict(prev)
        if "PlaybackStatus" in changed:
            s["status"] = changed["PlaybackStatus"].value
        if "Metadata" in changed:
            meta = changed["Metadata"].value
            s["title"] = meta["xesam:title"].value if "xesam:title" in meta else None
            artists = meta["xesam:artist"].value if "xesam:artist" in meta else None
            s["artist"] = artists[0] if artists else None
        return s

    def _on_media(self, sender: str, changed: dict):
        player = self._owners.get(sender, sender)
        prev = self._media.get(player, {})
        now = self._media_state(prev, changed)
        self._media[player] = now
        if now.get("status") and now.get("status") != prev.get("status"):
            self.emit("media", "playback", player=player, status=now["status"])
        if now.get("title") and (now.get("title"), now.get("artist")) != \
                (prev.get("title"), prev.get("artist")):
            self.emit("media", "track", player=player, title=now["title"], artist=now.get("artist"))


HUB = Hub()


def allowed_kinds() -> set[str]:
    t = policy.tiers()
    return {k for k, tier in KINDS.items() if t.get(tier, False)}
