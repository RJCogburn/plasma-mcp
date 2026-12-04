"""Keep the machine awake: sleep (and optionally screen idle) inhibitions held by this
server process, released after `minutes`, by release_inhibit, or when the server exits (the
desktop drops a holder's inhibitions when its bus connection closes).

KDE: org.freedesktop.PowerManagement.Inhibit (no automatic sleep) + org.freedesktop.ScreenSaver
(no dim / screen off / lock); PowerDevil applies new inhibitions after ~5 s. GNOME:
org.gnome.SessionManager.Inhibit with flags suspend (4) and idle (8)."""
from __future__ import annotations

import asyncio
import itertools
import time

from dbus_next import Message, MessageType
from dbus_next.aio import MessageBus

from .. import policy
from ..desktop import DESKTOP, GNOME, KDE

APP = "plasma-mcp"
MAX_MINUTES = 24 * 60
GNOME_SUSPEND, GNOME_IDLE = 4, 8
_bus: MessageBus | None = None
_held: dict[int, dict] = {}
_ids = itertools.count(1)


async def _connection() -> MessageBus:
    global _bus
    if _bus is None or not _bus.connected:
        _bus = await MessageBus().connect()
    return _bus


async def _call(dest: str, path: str, iface: str, member: str, signature: str = "", body=None):
    r = await (await _connection()).call(Message(destination=dest, path=path, interface=iface,
                                                 member=member, signature=signature, body=body or []))
    if r.message_type == MessageType.ERROR:
        raise RuntimeError(f"{member}: {r.error_name} {r.body[0] if r.body else ''}")
    return r.body


KDE_SLEEP = ("org.freedesktop.PowerManagement", "/org/freedesktop/PowerManagement/Inhibit",
             "org.freedesktop.PowerManagement.Inhibit")
KDE_SCREEN = ("org.freedesktop.ScreenSaver", "/ScreenSaver", "org.freedesktop.ScreenSaver")
GNOME_SM = ("org.gnome.SessionManager", "/org/gnome/SessionManager", "org.gnome.SessionManager")


async def _take(reason: str, screen: bool) -> list[tuple]:
    """Inhibit; returns (service triple, cookie) pairs for release."""
    if DESKTOP == KDE:
        held = [(KDE_SLEEP, (await _call(*KDE_SLEEP, "Inhibit", "ss", [APP, reason]))[0])]
        if screen:
            held.append((KDE_SCREEN, (await _call(*KDE_SCREEN, "Inhibit", "ss", [APP, reason]))[0]))
        return held
    if DESKTOP == GNOME:
        flags = GNOME_SUSPEND | (GNOME_IDLE if screen else 0)
        return [(GNOME_SM, (await _call(*GNOME_SM, "Inhibit", "susu", [APP, 0, reason, flags]))[0])]
    raise RuntimeError("inhibiting sleep needs KDE Plasma or GNOME")


async def _drop(held: list[tuple]) -> None:
    for service, cookie in held:
        member = "Uninhibit" if service == GNOME_SM else "UnInhibit"
        try:
            await _call(*service, member, "u", [cookie])
        except RuntimeError:
            pass  # already gone (service restarted)


def _describe(i: int, h: dict) -> dict:
    return {"id": i, "reason": h["reason"], "screen": h["screen"],
            "minutes_left": max(0, round((h["until"] - time.time()) / 60, 1))}


async def _expire(i: int, minutes: float) -> None:
    await asyncio.sleep(minutes * 60)
    h = _held.pop(i, None)
    if h:
        await _drop(h["cookies"])


async def inhibit_sleep(minutes: float = 60, reason: str = "agent task", screen: bool = False) -> dict:
    policy.require("write")
    if not 0 < minutes <= MAX_MINUTES:
        raise ValueError(f"minutes must be more than 0 and at most {MAX_MINUTES}")
    reason = " ".join(reason.split())[:200] or "agent task"
    cookies = await _take(reason, screen)
    i = next(_ids)
    _held[i] = {"cookies": cookies, "reason": reason, "screen": screen,
                "until": time.time() + minutes * 60}
    _held[i]["task"] = asyncio.get_running_loop().create_task(_expire(i, minutes))
    return {"inhibiting": _describe(i, _held[i]),
            "note": "released after `minutes`, by release_inhibit, or when the MCP server stops"}


async def release_inhibit(inhibit_id: int | None = None) -> dict:
    policy.require("write")
    ids = list(_held) if inhibit_id is None else [inhibit_id]
    if inhibit_id is not None and inhibit_id not in _held:
        raise ValueError(f"no inhibition {inhibit_id}; active: {sorted(_held)}")
    released = []
    for i in ids:
        h = _held.pop(i)
        h["task"].cancel()
        await _drop(h["cookies"])
        released.append(_describe(i, h))
    return {"released": released}


def ours() -> list[dict]:
    return [_describe(i, h) for i, h in sorted(_held.items())]


async def _gnome_inhibitors(bus: MessageBus) -> list[dict]:
    r = await bus.call(Message(destination=GNOME_SM[0], path=GNOME_SM[1], interface=GNOME_SM[2],
                               member="GetInhibitors"))
    out = []
    for path in r.body[0] if r.message_type != MessageType.ERROR else []:
        vals = []
        for member in ("GetAppId", "GetReason", "GetFlags"):
            m = await bus.call(Message(destination=GNOME_SM[0], path=path,
                                       interface="org.gnome.SessionManager.Inhibitor", member=member))
            vals.append(m.body[0] if m.message_type != MessageType.ERROR else None)
        flags = vals[2] or 0
        what = [n for bit, n in ((1, "logout"), (2, "user-switch"), (4, "sleep"), (8, "idle"))
                if flags & bit]
        out.append({"app": vals[0], "reason": vals[1], "what": what})
    return out


async def list_inhibitors() -> list[dict] | None:
    """Every app's active inhibitions (None when the desktop doesn't say)."""
    try:
        bus = await MessageBus().connect()
    except Exception:
        return None
    try:
        if DESKTOP == KDE:
            r = await bus.call(Message(destination="org.kde.Solid.PowerManagement",
                                       path="/org/kde/Solid/PowerManagement/PolicyAgent",
                                       interface="org.freedesktop.DBus.Properties", member="Get",
                                       signature="ss", body=["org.kde.Solid.PowerManagement.PolicyAgent",
                                                             "RequestedInhibitions"]))
            if r.message_type == MessageType.ERROR:
                return None
            return [{"app": row[1], "reason": row[2], "what": row[0].split(":")} for row in r.body[0].value]
        if DESKTOP == GNOME:
            return await _gnome_inhibitors(bus)
        return None
    finally:
        bus.disconnect()
