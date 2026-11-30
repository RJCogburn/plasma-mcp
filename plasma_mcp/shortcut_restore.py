"""Undo helper: put a global shortcut's previous keys back through kglobalaccel.

kglobalaccel keeps shortcuts in memory and rewrites kglobalshortcutsrc itself, so copying
the file back alone changes nothing live. set_shortcut snapshots record
`python -m plasma_mcp.shortcut_restore '{"id": [...], "keys": [...]}'` as a reapply command.
"""
from __future__ import annotations

import asyncio
import json
import sys

from dbus_next.aio import MessageBus

from .tools import shortcuts


async def restore(aid: list[str], codes: list[int]) -> None:
    bus = await MessageBus().connect()
    try:
        await shortcuts.set_keys(bus, aid, codes)
    finally:
        bus.disconnect()


if __name__ == "__main__":
    data = json.loads(sys.argv[1])
    asyncio.run(restore(data["id"], data["keys"]))
