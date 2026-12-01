"""Undo helper: re-apply a previous display layout.

set_display snapshots record `python -m plasma_mcp.display_restore '{"desktop": ..., "layout": ...}'`
as a reapply command: on KDE `layout` is kscreen-doctor arguments, on GNOME a per-connector
dict for Mutter's ApplyMonitorsConfig (GNOME then asks the user to keep the restored layout).
"""
from __future__ import annotations

import asyncio
import json
import sys


async def restore(desktop: str, layout) -> None:
    if desktop == "kde":
        from .tools.displays import _doctor
        await _doctor(*layout)
    else:
        from .gnome.displays import apply
        await apply(layout)


if __name__ == "__main__":
    data = json.loads(sys.argv[1])
    asyncio.run(restore(data["desktop"], data["layout"]))
