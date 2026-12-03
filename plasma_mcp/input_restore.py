"""Undo helper for KDE pointer settings (run by snapshots.restore):

    python -m plasma_mcp.input_restore '{"vendor": 1133, "product": 16511, "name": "...",
                                          "props": {"pointerAcceleration": ["d", 0.6], ...}}'

Finds the device by vendor, product and name (event numbers change across reboots and
replugs) and sets the old values over D-Bus; snapshots.restore then copies kcminputrc back.
An unplugged device is skipped: the restored kcminputrc applies when it comes back."""
from __future__ import annotations

import asyncio
import json
import sys

from .tools import inputdevices as inp


async def main(op: dict) -> None:
    devs = await inp.devices()
    d = next((x for x in devs if x.get("vendor") == op["vendor"] and x.get("product") == op["product"]
              and x.get("name") == op["name"]), None)
    if d is None:
        return
    # set the "true" half of a flat/adaptive or two-finger/edge pair last, so it wins
    for prop, (sig, val) in sorted(op["props"].items(), key=lambda kv: kv[1][1] is True):
        if sig == "b" and val is False and prop in (*inp.ACCEL.values(), *inp.SCROLL.values()):
            continue  # cleared by setting its partner
        await inp.set_prop(d["sysName"], prop, sig, val)


if __name__ == "__main__":
    asyncio.run(main(json.loads(sys.argv[1])))
