"""Read-only accessibility tree (AT-SPI) of a window: roles, names, states, text, values and
window-relative bounds. Nothing is clicked or typed (no synthetic input in v1).

Qt/KDE (and Chromium) apps only join the accessibility bus while org.a11y.Status.IsEnabled
is true; GTK apps always do. set_accessibility toggles it (undoable)."""
from __future__ import annotations

import asyncio

from dbus_next import Message, MessageType, Variant
from dbus_next.aio import MessageBus

from .. import policy, snapshots

ACC = "org.a11y.atspi.Accessible"
ROOT = "/org/a11y/atspi/accessible/root"
REGISTRY = "org.a11y.atspi.Registry"
CALL_TIMEOUT = 3.0
MAX_TEXT = 500
WINDOW_COORDS = 1  # ATSPI_COORD_TYPE_WINDOW (screen coordinates are meaningless on Wayland)

# AtspiStateType bit numbers (two 32-bit words)
STATES = {1: "active", 4: "checked", 5: "collapsed", 7: "editable", 8: "enabled", 10: "expanded",
          11: "focusable", 12: "focused", 16: "modal", 17: "multi_line", 20: "pressed",
          23: "selected", 25: "showing", 30: "visible", 32: "indeterminate", 33: "required",
          36: "invalid_entry", 41: "checkable", 43: "read_only"}
SHOWING = 25
# States not worth a token: implied for almost everything shown.
QUIET = {"enabled", "showing", "visible", "focusable", "checkable"}
# Unnamed containers of these roles are hoisted away (their children take their place).
CONTAINERS = {"filler", "panel", "section", "grouping", "unknown", "layered pane", "scroll pane",
              "viewport", "split pane", "internal frame", "redundant object",
              "generic", "group", "tab panel"}  # the last three: GTK4
# Unnamed leaves of these roles carry nothing (blank labels, separators).
EMPTY_LEAVES = {"label", "separator", "static", "image", "icon", "filler", "panel"}
TEXT_ROLES = {"text", "text box", "entry", "password text", "document text", "paragraph", "terminal",
              "document frame", "editbar", "spin button", "combo box", "heading", "static"}


class A11yError(RuntimeError):
    pass


async def _bus_address(session: MessageBus) -> str:
    r = await session.call(Message(destination="org.a11y.Bus", path="/org/a11y/bus",
                                   interface="org.a11y.Bus", member="GetAddress"))
    if r.message_type == MessageType.ERROR:
        raise A11yError("the accessibility bus (at-spi) isn't running")
    return r.body[0]


async def _get_enabled(session: MessageBus) -> bool:
    r = await session.call(Message(destination="org.a11y.Bus", path="/org/a11y/bus",
                                   interface="org.freedesktop.DBus.Properties", member="Get",
                                   signature="ss", body=["org.a11y.Status", "IsEnabled"]))
    if r.message_type == MessageType.ERROR:
        raise A11yError("the accessibility bus (at-spi) isn't running")
    return bool(r.body[0].value)


class Reader:
    """Calls on the accessibility bus with a per-call timeout (apps can hang)."""

    def __init__(self, bus: MessageBus):
        self.bus = bus

    async def call(self, dest, path, iface, member, sig="", body=None):
        r = await asyncio.wait_for(self.bus.call(Message(
            destination=dest, path=path, interface=iface, member=member, signature=sig,
            body=body or [])), CALL_TIMEOUT)
        if r.message_type == MessageType.ERROR:
            raise A11yError(f"{r.error_name}")
        return r.body

    async def prop(self, dest, path, iface, name):
        return (await self.call(dest, path, "org.freedesktop.DBus.Properties", "Get", "ss",
                                [iface, name]))[0].value

    async def pid(self, name: str) -> int | None:
        try:
            return (await self.call("org.freedesktop.DBus", "/org/freedesktop/DBus",
                                    "org.freedesktop.DBus", "GetConnectionUnixProcessID", "s",
                                    [name]))[0]
        except (A11yError, asyncio.TimeoutError):
            return None

    async def apps(self) -> list[tuple[str, str]]:
        return [tuple(c) for c in (await self.call(REGISTRY, ROOT, ACC, "GetChildren"))[0]]

    async def children(self, ref):
        return [tuple(c) for c in (await self.call(*ref, ACC, "GetChildren"))[0]]

    async def basics(self, ref) -> dict:
        name, role, state, ifaces = await asyncio.gather(
            self.prop(*ref, ACC, "Name"), self.call(*ref, ACC, "GetRoleName"),
            self.call(*ref, ACC, "GetState"), self.call(*ref, ACC, "GetInterfaces"))
        words = state[0]
        bits = {i for i in range(64) if (words[i // 32] if i // 32 < len(words) else 0) >> (i % 32) & 1}
        return {"name": name, "role": role[0], "bits": bits, "ifaces": set(ifaces[0])}

    async def details(self, ref, b: dict) -> dict:
        out = {}
        ifaces = b["ifaces"]
        if "org.a11y.atspi.Component" in ifaces:
            x, y, w, h = (await self.call(*ref, "org.a11y.atspi.Component", "GetExtents", "u",
                                          [WINDOW_COORDS]))[0]
            if w > 0 and h > 0:
                out["bounds"] = [x, y, w, h]
        if "org.a11y.atspi.Text" in ifaces and b["role"] in TEXT_ROLES:
            n = await self.prop(*ref, "org.a11y.atspi.Text", "CharacterCount")
            if n:
                text = (await self.call(*ref, "org.a11y.atspi.Text", "GetText", "ii",
                                        [0, min(n, MAX_TEXT)]))[0]
                if text and text != b["name"]:
                    out["text"] = text + ("…" if n > MAX_TEXT else "")
        if "org.a11y.atspi.Value" in ifaces:
            out["value"] = await self.prop(*ref, "org.a11y.atspi.Value", "CurrentValue")
        return out


def state_names(bits: set[int]) -> list[str]:
    return [STATES[b] for b in sorted(bits) if b in STATES and STATES[b] not in QUIET]


class Walk:
    def __init__(self, reader: Reader, max_depth: int, max_nodes: int, include_hidden: bool):
        self.r, self.max_depth, self.max_nodes = reader, max_depth, max_nodes
        self.include_hidden = include_hidden
        self.count = 0
        self.truncated = False
        self.focused: list[str] | None = None

    async def node(self, ref, depth: int, trail: list[str]) -> list[dict]:
        """One accessible -> a list of nodes (empty when pruned, several when hoisted)."""
        if self.count >= self.max_nodes:
            self.truncated = True
            return []
        try:
            b = await self.r.basics(ref)
        except (A11yError, asyncio.TimeoutError):
            return []
        if not self.include_hidden and SHOWING not in b["bits"] and depth > 0:
            return []
        label = b["name"] or b["role"]
        if 12 in b["bits"]:
            self.focused = trail + [f"{b['role']} {b['name']!r}" if b["name"] else b["role"]]
        kids_refs = []
        if depth < self.max_depth:
            try:
                kids_refs = await self.r.children(ref)
            except (A11yError, asyncio.TimeoutError):
                pass
        elif await self._has_children(ref):
            self.truncated = True
        hoist = depth > 0 and not b["name"] and b["role"] in CONTAINERS
        if not hoist:
            self.count += 1
        child_trail = trail if hoist else trail + [label]
        kids = []
        for k in kids_refs:
            kids.extend(await self.node(k, depth + 1, child_trail))
        if hoist:
            return kids
        if b["name"]:  # GTK4 buttons repeat their name in a child label
            kept = [k for k in kids if not (k["role"] == "label" and k.get("name") == b["name"]
                                            and "children" not in k)]
            self.count -= len(kids) - len(kept)
            kids = kept
        n = {"role": b["role"]}
        if b["name"]:
            n["name"] = b["name"]
        states = state_names(b["bits"])
        if states:
            n["states"] = states
        try:
            n.update(await self.r.details(ref, b))
        except (A11yError, asyncio.TimeoutError):
            pass
        if kids:
            n["children"] = kids
        elif (n["role"] in EMPTY_LEAVES and not b["name"] and "text" not in n
              and "value" not in n and "focused" not in n.get("states", [])):
            self.count -= 1
            return []
        return [n]

    async def _has_children(self, ref) -> bool:
        try:
            return bool(await self.r.prop(*ref, ACC, "ChildCount"))
        except (A11yError, asyncio.TimeoutError):
            return False


async def _connect() -> tuple[MessageBus, MessageBus, bool]:
    session = await MessageBus().connect()
    try:
        enabled = await _get_enabled(session)
        bus = await MessageBus(bus_address=await _bus_address(session)).connect()
    except BaseException:
        session.disconnect()
        raise
    return session, bus, enabled


async def find_frame(r: Reader, win: dict):
    """The AT-SPI frame for a window: same pid, then caption match (else the active frame)."""
    candidates = []
    for app in await r.apps():
        if await r.pid(app[0]) != win["pid"]:
            continue
        for ref in await r.children(app):
            try:
                b = await r.basics(ref)
            except (A11yError, asyncio.TimeoutError):
                continue
            candidates.append((ref, b))
    if not candidates:
        raise A11yError(f"{win['app'] or 'the app'} (pid {win['pid']}) isn't on the accessibility "
                        "bus: it may predate turning accessibility on (restart it) or not support it")
    caption = win["caption"]
    for pick in (lambda b: b["name"] == caption,
                 lambda b: bool(b["name"]) and (b["name"] in caption or caption in b["name"]),
                 lambda b: 1 in b["bits"],
                 lambda b: len(candidates) == 1):
        hits = [(ref, b) for ref, b in candidates if pick(b)]
        if hits:  # the most specific (longest) name wins: "Settings — KCalc" over "KCalc"
            return max(hits, key=lambda h: len(h[1]["name"]))[0]
    raise A11yError(f"no accessible window matching {caption!r} in that app "
                    f"(it has {[b['name'] for _, b in candidates]})")


def _matches(n: dict, words: list[str]) -> bool:
    hay = " ".join(str(n.get(k, "")) for k in ("role", "name", "text")).lower()
    return all(w in hay for w in words)


def flatten(nodes: list[dict], words: list[str], trail=()) -> list[dict]:
    out = []
    for n in nodes:
        label = n.get("name") or n["role"]
        if _matches(n, words):
            m = {k: v for k, v in n.items() if k != "children"}
            m["path"] = list(trail)
            out.append(m)
        out.extend(flatten(n.get("children", []), words, (*trail, label)))
    return out


async def accessibility_tree(window: dict, query: str | None = None, max_depth: int = 25,
                             max_nodes: int = 400, include_hidden: bool = False) -> dict:
    policy.require("private")
    if not 1 <= max_nodes <= 3000:
        raise ValueError("max_nodes must be between 1 and 3000")
    session, bus, enabled = await _connect()
    try:
        r = Reader(bus)
        try:
            frame = await find_frame(r, window)
        except A11yError as e:
            if enabled:
                raise
            raise A11yError(f"{e}. Accessibility is off, and Qt/KDE apps only expose their UI "
                            "while it is on: set_accessibility(enabled=true), then retry") from None
        walk = Walk(r, max_depth, max_nodes if not query else 3000, include_hidden)
        tree = await walk.node(frame, 0, [])
    finally:
        bus.disconnect()
        session.disconnect()
    out: dict = {"window": {k: window[k] for k in ("id", "caption", "app")}}
    if query:
        hits = flatten(tree, query.lower().split())
        out["matches"] = hits[:max_nodes]
        if len(hits) > max_nodes:
            out["truncated"] = True
    else:
        out["tree"] = tree[0] if tree else None
        out["nodes"] = walk.count
    if walk.truncated:
        out["truncated"] = True
    if walk.focused:
        out["focused"] = walk.focused
    out["coordinates"] = "bounds are [x, y, width, height] relative to the window's top-left"
    return out


async def status() -> dict:
    policy.require("read")
    session = await MessageBus().connect()
    try:
        enabled = await _get_enabled(session)
        bus = await MessageBus(bus_address=await _bus_address(session)).connect()
        try:
            apps = await Reader(bus).apps()
            names = []
            for ref in apps:
                try:
                    names.append(await Reader(bus).prop(*ref, ACC, "Name"))
                except (A11yError, asyncio.TimeoutError):
                    pass
        finally:
            bus.disconnect()
    finally:
        session.disconnect()
    return {"enabled": enabled, "apps": sorted(set(names), key=str.lower)}


def _set_cmd(enabled: bool) -> list[str]:
    return ["busctl", "--user", "set-property", "org.a11y.Bus", "/org/a11y/bus",
            "org.a11y.Status", "IsEnabled", "b", "true" if enabled else "false"]


async def set_accessibility(enabled: bool, dry_run: bool = True) -> dict:
    """Toggle org.a11y.Status.IsEnabled (apps then join or leave the accessibility bus)."""
    policy.require("write")
    session = await MessageBus().connect()
    try:
        old = await _get_enabled(session)
        if dry_run or old == enabled:
            return {"dry_run": dry_run, "enabled": old, "would_set": enabled,
                    **({"note": "already set"} if old == enabled else {})}
        snapshots.take([], f"set_accessibility {enabled}", reapply=[_set_cmd(old)])
        r = await session.call(Message(
            destination="org.a11y.Bus", path="/org/a11y/bus",
            interface="org.freedesktop.DBus.Properties", member="Set", signature="ssv",
            body=["org.a11y.Status", "IsEnabled", Variant("b", enabled)]))
        if r.message_type == MessageType.ERROR:
            raise A11yError(f"could not set IsEnabled: {r.error_name}")
    finally:
        session.disconnect()
    return {"enabled": enabled, "previous": old,
            "note": "apps join within a second; apps that ignore the change need a restart"}
