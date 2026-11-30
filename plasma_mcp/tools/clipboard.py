"""Clipboard through Klipper (org.kde.klipper, part of plasmashell in Plasma 6).

Reading the clipboard or its history needs the 'private' tier: it routinely holds
passwords, messages and personal data. Writing needs 'write' and is a dry run by default.
There's no file snapshot for it; the previous contents stay in Klipper's history.
Password managers mark secrets so Klipper doesn't record them, and we never see those.
"""
from __future__ import annotations

from dbus_next import Message, MessageType
from dbus_next.aio import MessageBus

from .. import policy

SVC = "org.kde.klipper"
PATH = "/klipper"
IFACE = "org.kde.klipper.klipper"
MAX_CHARS = 100_000


async def call(bus: MessageBus, member: str, signature: str = "", body=None):
    r = await bus.call(Message(destination=SVC, path=PATH, interface=IFACE, member=member,
                               signature=signature, body=body or []))
    if r.message_type == MessageType.ERROR:
        if r.error_name == "org.freedesktop.DBus.Error.ServiceUnknown":
            raise RuntimeError("Klipper isn't running (is the Clipboard widget in the system tray?)")
        raise RuntimeError(f"klipper {member}: {r.error_name} {r.body}")
    return r.body


def clip(text: str, max_chars: int) -> dict:
    max_chars = max(1, min(int(max_chars), MAX_CHARS))
    out = {"text": text[:max_chars], "length": len(text)}
    if len(text) > max_chars:
        out["truncated"] = True
    return out


async def get_clipboard(max_chars: int = 10_000) -> dict:
    policy.require("private")
    bus = await MessageBus().connect()
    try:
        (text,) = await call(bus, "getClipboardContents")
    finally:
        bus.disconnect()
    return clip(text, max_chars)


async def clipboard_history(max_items: int = 10, max_chars: int = 2_000) -> list[dict]:
    """Newest first. Item 0 is the current clipboard."""
    policy.require("private")
    bus = await MessageBus().connect()
    try:
        (items,) = await call(bus, "getClipboardHistoryMenu")
    finally:
        bus.disconnect()
    return [{"index": i, **clip(t, max_chars)} for i, t in enumerate(items[:max(1, int(max_items))])]


async def set_clipboard(text: str, dry_run: bool = True) -> str:
    policy.require("write")
    if not text:
        raise ValueError("text is empty (clearing the clipboard isn't supported)")
    if len(text) > MAX_CHARS:
        raise ValueError(f"text is longer than {MAX_CHARS} characters")
    preview = text if len(text) <= 200 else text[:200] + f"... ({len(text)} chars)"
    if dry_run:
        return (f"[dry run] would put {preview!r} on the clipboard, replacing what's there "
                "(the old contents stay in clipboard history). Call again with dry_run=false.")
    bus = await MessageBus().connect()
    try:
        await call(bus, "setClipboardContents", "s", [text])
    finally:
        bus.disconnect()
    return f"clipboard set to {preview!r}; the previous contents are still in clipboard history"
