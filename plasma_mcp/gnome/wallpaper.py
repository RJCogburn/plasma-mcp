"""Desktop background on GNOME: gsettings org.gnome.desktop.background (picture-uri for the
light style, picture-uri-dark for the dark style, picture-options for the fill)."""
from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import unquote, urlparse

from .. import policy, snapshots
from ..tools.wallpaper import package_image, resolve
from . import gsettings as gs

SCHEMA = "org.gnome.desktop.background"
FILLS = {"stretch": "stretched", "fit": "scaled", "crop": "zoom", "tile": "wallpaper",
         "center": "centered", "span": "spanned"}
FILL_NAMES = {v: k for k, v in FILLS.items()}


def _str(v: str) -> str:
    v = v.strip()
    return v[1:-1] if len(v) >= 2 and v[0] == v[-1] == "'" else v


def _path(uri: str) -> str | None:
    return (unquote(urlparse(uri).path) if uri.startswith("file://") else uri) or None


async def get_wallpaper() -> dict:
    policy.require("read")
    g = lambda k: _str(gs.get(SCHEMA, k))  # noqa: E731
    opt = g("picture-options")
    return {"image": _path(g("picture-uri")), "image_dark": _path(g("picture-uri-dark")),
            "fill": FILL_NAMES.get(opt, opt), "color": g("primary-color")}


async def set_wallpaper(image: str, screen: int | None = None, fill: str | None = None,
                        dry_run: bool = True) -> dict:
    policy.require("write")
    if screen is not None:
        raise ValueError("GNOME uses one background for all screens; leave `screen` out")
    if fill is not None and fill not in FILLS:
        raise ValueError(f"fill must be one of {list(FILLS)}")
    path, kind = resolve(image, allow=("image", "package", "slideshow"))
    if kind == "package":
        img = package_image(path)
        if img is None:
            raise ValueError(f"wallpaper package {path} has no images")
        path = img
    uri = Path(path).as_uri()
    want = {"picture-uri": json.dumps(uri), "picture-uri-dark": json.dumps(uri)}
    if fill:
        want["picture-options"] = json.dumps(FILLS[fill])
    prev = await get_wallpaper()
    plan = {"image": str(path), "previous": prev, **({"fill": fill} if fill else {})}
    if dry_run:
        return {"dry_run": True, **plan}
    snap = gs.snapshot([(SCHEMA, k) for k in want], f"wallpaper {Path(path).name}")
    try:
        for k, v in want.items():
            gs.set_raw(SCHEMA, k, v)
    except gs.GSettingsError:
        snapshots.restore(snap)
        raise
    return {**plan, "done": True}
