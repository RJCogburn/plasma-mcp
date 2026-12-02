"""Undo helper for KDE virtual desktop changes (run by snapshots.restore):

    python -m plasma_mcp.desktop_restore '{"op": "remove" | "rename" | "create", ...}'

Desktops are found by name and position, not by KWin's id: a desktop that was removed and
brought back by an undo gets a new id, and older undos must still find it."""
from __future__ import annotations

import asyncio
import json
import sys

from .tools import desktops


def locate(desks: list[dict], name: str, position: int) -> dict:
    """The desktop called `name`, preferring the one at 0-based `position`."""
    same = [d for d in desks if d["name"] == name]
    if not same:
        raise SystemExit(f"no desktop named {name!r} any more")
    return next((d for d in same if d["number"] - 1 == position), same[0])


async def main(op: dict) -> None:
    desks = (await desktops.read())["desktops"]
    if op["op"] == "create":
        await desktops._call("createDesktop", "us", [min(op["position"], len(desks)), op["name"]])
    elif op["op"] == "remove":
        d = locate(desks, op["name"], op["position"])
        await desktops._call("removeDesktop", "s", [d["id"]])
    elif op["op"] == "rename":
        d = locate(desks, op["current"], op["position"])
        await desktops._call("setDesktopName", "ss", [d["id"], op["name"]])
    else:
        raise SystemExit(f"unknown op {op['op']!r}")


if __name__ == "__main__":
    asyncio.run(main(json.loads(sys.argv[1])))
