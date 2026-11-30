"""Which desktop backend this server drives: 'kde', 'gnome' or 'other'.

Read from XDG_CURRENT_DESKTOP (e.g. 'KDE', 'GNOME', 'ubuntu:GNOME'); PLASMA_MCP_DESKTOP
overrides it. The server registers only the tools the detected desktop supports.
"""
from __future__ import annotations

import os

KDE, GNOME, OTHER = "kde", "gnome", "other"


def detect(env=os.environ) -> str:
    forced = env.get("PLASMA_MCP_DESKTOP", "").strip().lower()
    if forced in (KDE, GNOME, OTHER):
        return forced
    names = [n.strip().lower() for n in env.get("XDG_CURRENT_DESKTOP", "").split(":")]
    if "kde" in names:
        return KDE
    if "gnome" in names:
        return GNOME
    return OTHER


DESKTOP = detect()
