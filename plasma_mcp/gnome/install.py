"""`plasma-mcp install-gnome-extension` / `uninstall-gnome-extension`.

Copies the bundled extension to ~/.local/share/gnome-shell/extensions/<uuid>/ and adds it
to org.gnome.shell enabled-extensions. GNOME Shell on Wayland only loads new extensions
at login, so the user logs out and back in once.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

from .shellext import UUID

SRC = Path(__file__).parent / "extension"


def target() -> Path:
    data = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share"))
    return data / "gnome-shell" / "extensions" / UUID


def _enabled() -> list[str]:
    out = subprocess.run(["gsettings", "get", "org.gnome.shell", "enabled-extensions"],
                         capture_output=True, text=True, check=True).stdout
    return re.findall(r"'([^']*)'", out)


def _set_enabled(uuids: list[str]) -> None:
    value = "[" + ", ".join(repr(u) for u in uuids) + "]" if uuids else "@as []"
    subprocess.run(["gsettings", "set", "org.gnome.shell", "enabled-extensions", value], check=True)


def install() -> str:
    dst = target()
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(SRC, dst)
    if UUID not in _enabled():
        _set_enabled(_enabled() + [UUID])
    disabled = subprocess.run(["gsettings", "get", "org.gnome.shell", "disable-user-extensions"],
                              capture_output=True, text=True).stdout.strip()
    note = ("\nNote: user extensions are switched off (org.gnome.shell disable-user-extensions); "
            "turn them on in the Extensions app.") if disabled == "true" else ""
    return (f"Installed the plasma-mcp GNOME Shell extension to {dst} and enabled it.\n"
            f"Log out and back in once so GNOME Shell loads it.{note}")


def uninstall() -> str:
    if UUID in _enabled():
        _set_enabled([u for u in _enabled() if u != UUID])
    dst = target()
    if dst.exists():
        shutil.rmtree(dst)
    return f"Removed the plasma-mcp GNOME Shell extension ({UUID}). It stops at the next login."
