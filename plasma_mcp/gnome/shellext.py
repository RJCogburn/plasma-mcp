"""Client for the plasma-mcp GNOME Shell extension (org.plasmamcp.Shell, see extension/)."""
from __future__ import annotations

import json
from typing import Any

from dbus_next import Message, MessageType
from dbus_next.aio import MessageBus

SVC = "org.plasmamcp.Shell"
PATH = "/org/plasmamcp/Shell"
UUID = "plasma-mcp@rjcogburn.github.io"
INSTALL_HINT = ("the plasma-mcp GNOME Shell extension isn't running: run `plasma-mcp "
                "install-gnome-extension`, then log out and back in")


UPDATE_HINT = ("the running plasma-mcp GNOME Shell extension is older than this plasma-mcp: run "
               "`plasma-mcp install-gnome-extension`, then log out and back in")


class ExtensionError(RuntimeError):
    pass


async def call(member: str, signature: str = "", body=None, bus: MessageBus | None = None) -> Any:
    """Call a bridge method; JSON string replies are decoded."""
    own = bus is None
    bus = bus or await MessageBus().connect()
    try:
        r = await bus.call(Message(destination=SVC, path=PATH, interface=SVC, member=member,
                                   signature=signature, body=body or []))
    finally:
        if own:
            bus.disconnect()
    if r.message_type == MessageType.ERROR:
        if r.error_name in ("org.freedesktop.DBus.Error.ServiceUnknown",
                            "org.freedesktop.DBus.Error.NameHasNoOwner"):
            raise ExtensionError(INSTALL_HINT)
        if r.error_name == "org.freedesktop.DBus.Error.UnknownMethod":
            raise ExtensionError(UPDATE_HINT)
        msg = str(r.body[0]) if r.body else r.error_name
        raise ExtensionError(msg.removeprefix("Error: "))
    if not r.body:
        return None
    try:
        return json.loads(r.body[0])
    except (TypeError, ValueError):
        return r.body[0]
