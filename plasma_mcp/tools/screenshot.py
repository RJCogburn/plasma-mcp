"""Screenshots through xdg-desktop-portal: the user consents in the portal (a dialog per shot
with interactive=True, or a one-time grant the portal remembers for non-interactive shots).
Never a direct compositor grab.

The portal's full-resolution file is moved into ~/.cache/plasma-mcp/screenshots (the newest
KEEP are kept); the agent gets a scaled copy, optionally cropped to one window."""
from __future__ import annotations

import asyncio
import io
import os
import secrets
import shutil
import time
from pathlib import Path
from urllib.parse import unquote, urlparse

from dbus_next import Message, MessageType, Variant
from dbus_next.aio import MessageBus

from .. import policy

PORTAL = "org.freedesktop.portal.Desktop"
OBJ = "/org/freedesktop/portal/desktop"
RESPONSE_TIMEOUT = 120.0  # the user may be answering a dialog
KEEP = 20
MAX_EDGE = 1568  # longest edge sent to the agent by default (larger gets downscaled by models anyway)


def cache_dir() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    return Path(base) / "plasma-mcp" / "screenshots"


def request_path(unique_name: str, token: str) -> str:
    return f"{OBJ}/request/{unique_name.lstrip(':').replace('.', '_')}/{token}"


async def portal_capture(interactive: bool, bus: MessageBus | None = None) -> Path:
    """Ask the portal for a screenshot; returns the file it wrote."""
    own = bus is None
    if own:
        bus = await MessageBus().connect()
    token = "plasma_mcp_" + secrets.token_hex(4)
    paths = {request_path(bus.unique_name, token)}
    fut = asyncio.get_running_loop().create_future()

    def on_message(m):
        if (m.message_type == MessageType.SIGNAL and m.member == "Response" and m.path in paths
                and not fut.done()):
            fut.set_result(m.body)

    bus.add_message_handler(on_message)
    try:
        await bus.call(Message(
            destination="org.freedesktop.DBus", path="/org/freedesktop/DBus",
            interface="org.freedesktop.DBus", member="AddMatch", signature="s",
            body=["type='signal',interface='org.freedesktop.portal.Request',member='Response'"]))
        try:  # GNOME asks for consent before it even replies with the request handle
            reply = await asyncio.wait_for(bus.call(Message(
                destination=PORTAL, path=OBJ, interface="org.freedesktop.portal.Screenshot",
                member="Screenshot", signature="sa{sv}",
                body=["", {"handle_token": Variant("s", token), "modal": Variant("b", True),
                           "interactive": Variant("b", interactive)}])), RESPONSE_TIMEOUT)
            if reply.message_type == MessageType.ERROR:
                raise RuntimeError(f"screenshot portal: {reply.error_name}: {(reply.body or [''])[0]}")
            paths.add(reply.body[0])  # portals older than 0.9 pick their own handle path
            code, results = await asyncio.wait_for(fut, RESPONSE_TIMEOUT)
        except asyncio.TimeoutError:
            for handle in paths:  # dismisses a dialog nobody answered (if the portal still listens)
                try:
                    await asyncio.wait_for(bus.call(Message(
                        destination=PORTAL, path=handle, member="Close",
                        interface="org.freedesktop.portal.Request")), 2)
                except asyncio.TimeoutError:
                    pass
            raise RuntimeError(
                f"no answer from the screenshot portal within {RESPONSE_TIMEOUT:.0f} s: a consent "
                "dialog is probably waiting on screen (while it is open the portal answers nobody); "
                "answer it, or `systemctl --user restart xdg-desktop-portal`") from None
    finally:
        bus.remove_message_handler(on_message)
        if own:
            bus.disconnect()
    if code == 1:
        raise RuntimeError("screenshot cancelled by the user")
    if code != 0 or "uri" not in results:
        raise RuntimeError("the portal refused the screenshot (permission denied, or no screenshot "
                           "backend for this desktop)")
    return Path(unquote(urlparse(results["uri"].value).path))


def store(src: Path) -> Path:
    """Move the portal's file into our cache dir and prune old shots."""
    d = cache_dir()
    d.mkdir(parents=True, exist_ok=True)
    dest = d / f"screenshot-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}{src.suffix or '.png'}"
    shutil.move(src, dest)
    for old in sorted(d.glob("screenshot-*"), key=lambda p: p.stat().st_mtime)[:-KEEP]:
        old.unlink(missing_ok=True)
    return dest


def crop_box(geometry: dict, screens: list[dict], size: tuple[int, int]) -> tuple[int, int, int, int]:
    """A window's logical frame geometry -> a pixel box in the full-desktop image. The image spans
    the screens' bounding box; one uniform scale is assumed (mixed per-screen scales are approximate)."""
    if not screens:
        raise ValueError("no screen layout available to crop to a window")
    x0 = min(s["x"] for s in screens)
    y0 = min(s["y"] for s in screens)
    x1 = max(s["x"] + s["width"] for s in screens)
    y1 = max(s["y"] + s["height"] for s in screens)
    sx, sy = size[0] / (x1 - x0), size[1] / (y1 - y0)
    g = geometry
    box = (round((g["x"] - x0) * sx), round((g["y"] - y0) * sy),
           round((g["x"] + g["width"] - x0) * sx), round((g["y"] + g["height"] - y0) * sy))
    box = (max(0, box[0]), max(0, box[1]), min(size[0], box[2]), min(size[1], box[3]))
    if box[2] <= box[0] or box[3] <= box[1]:
        raise ValueError("the window is outside the visible screens")
    return box


def render(path: Path, box=None, max_edge: int = MAX_EDGE, fmt: str = "png") -> tuple[bytes, dict]:
    from PIL import Image as PImage

    with PImage.open(path) as im:
        im.load()
    info = {"full_size": list(im.size)}
    if box:
        im = im.crop(box)
        info["crop"] = list(box)
    if max(im.size) > max_edge:
        im.thumbnail((max_edge, max_edge), PImage.Resampling.LANCZOS)
    info["image_size"] = list(im.size)
    buf = io.BytesIO()
    if fmt == "jpeg":
        im.convert("RGB").save(buf, "JPEG", quality=85)
    else:
        im.save(buf, "PNG")
    return buf.getvalue(), info


async def screenshot(window_id: str | None = None, interactive: bool = False,
                     max_size: int = MAX_EDGE, fmt: str = "png",
                     list_windows=None, screens=None) -> tuple[bytes, dict]:
    """Capture through the portal; crop to window_id (needs list_windows + screens callables)."""
    policy.require("read" if interactive else "private")
    if fmt not in ("png", "jpeg"):
        raise ValueError("format must be 'png' or 'jpeg'")
    if not 64 <= max_size <= 8192:
        raise ValueError("max_size must be between 64 and 8192")
    if window_id is not None and interactive:
        raise ValueError("window_id needs interactive=False (in the dialog the user picks the area)")
    win = None
    if window_id is not None:
        if list_windows is None or screens is None:
            raise ValueError("cropping to a window isn't supported on this desktop")
        listing = await list_windows()
        win = next((w for w in listing["windows"] if w["id"] == str(window_id)), None)
        if win is None:
            raise ValueError(f"no window with id {window_id}")
        if win["minimized"]:
            raise ValueError("the window is minimized; restore it first (minimize_window minimized=false)")
        if not (win["on_all_desktops"] or listing["current_desktop"] in win["desktops"]):
            raise ValueError("the window is on another desktop; focus it first")
    shot = store(await portal_capture(interactive))
    box = None
    if win is not None:
        from PIL import Image as PImage
        with PImage.open(shot) as im:
            size = im.size
        box = crop_box(win["geometry"], (await screens())["screens"], size)
    data, info = await asyncio.to_thread(render, shot, box, max_size, fmt)
    info["path"] = str(shot)
    if win is not None:
        info["window"] = {k: win[k] for k in ("id", "caption", "app")}
        if not win.get("active"):
            info["note"] = "the window isn't active: other windows may cover part of it"
    return data, info
