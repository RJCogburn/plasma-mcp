"""Desktop wallpaper. Listing installed wallpapers is shared by all desktops; get/set here are
KDE (plasmashell scripting, the same calls plasma-apply-wallpaperimage makes).

Undo doesn't copy plasma-org.kde.plasma.desktop-appletsrc back (plasmashell owns it while
running); it re-applies each desktop's previous wallpaper plugin and settings through
wallpaper_restore."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from urllib.parse import unquote, urlparse

from .. import policy, shell, snapshots

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".svg", ".svgz", ".bmp", ".gif", ".jxl",
             ".avif", ".heic", ".tif", ".tiff"}
FILLS = {"stretch": 0, "fit": 1, "crop": 2, "tile": 3, "center": 6}
FILL_NAMES = {v: k for k, v in FILLS.items()} | {4: "tile vertically", 5: "tile horizontally"}
IMAGE_PLUGIN = "org.kde.image"

GET_JS = """
var res = [];
desktops().forEach(function (d) {
  d.currentConfigGroup = ["Wallpaper", d.wallpaperPlugin, "General"];
  var c = {};
  d.configKeys.forEach(function (k) { c[k] = d.readConfig(k); });
  res.push({id: d.id, screen: d.screen, plugin: d.wallpaperPlugin, config: c});
});
out(res);
"""

SET_JS = """
var res = [];
desktops().forEach(function (d) {
  if (ARGS.screen !== null && d.screen != ARGS.screen) return;
  d.wallpaperPlugin = "org.kde.image";
  d.currentConfigGroup = ["Wallpaper", "org.kde.image", "General"];
  d.writeConfig("Image", ARGS.url);
  if (ARGS.fill !== null) d.writeConfig("FillMode", ARGS.fill);
  res.push(d.id);
});
out(res);
"""


# -- installed wallpapers (all desktops) ---------------------------------------------
def roots() -> list[Path]:
    data = [os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")]
    data += (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":")
    seen, out = set(), []
    for d in data:
        for sub in ("wallpapers", "backgrounds"):
            p = Path(d) / sub
            if d and p.is_dir() and p.resolve() not in seen:
                seen.add(p.resolve())
                out.append(p)
    return out


def is_package(p: Path) -> bool:
    return p.is_dir() and (p / "contents").is_dir() and any(
        (p / m).exists() for m in ("metadata.json", "metadata.desktop"))


def package_name(p: Path) -> str:
    try:
        return json.loads((p / "metadata.json").read_text())["KPlugin"]["Name"]
    except Exception:
        pass
    try:
        for line in (p / "metadata.desktop").read_text().splitlines():
            if line.startswith("Name="):
                return line[5:]
    except Exception:
        pass
    return p.name


def package_image(p: Path) -> Path | None:
    """The largest image of a wallpaper package (for desktops that need a single file)."""
    imgs = [f for f in (p / "contents" / "images").glob("*") if f.suffix.lower() in IMAGE_EXT]
    return max(imgs, key=lambda f: f.stat().st_size, default=None)


def _scan(root: Path, depth: int = 2):
    try:
        entries = sorted(root.iterdir())
    except OSError:
        return
    for e in entries:
        if is_package(e):
            yield {"name": package_name(e), "path": str(e), "kind": "package"}
        elif e.is_dir() and depth > 1:
            yield from _scan(e, depth - 1)
        elif e.is_file() and e.suffix.lower() in IMAGE_EXT:
            yield {"name": e.stem, "path": str(e), "kind": "image"}
        elif e.is_file() and e.suffix.lower() == ".xml" and depth < 2:
            yield {"name": e.stem, "path": str(e), "kind": "slideshow"}  # GNOME timed XML


def installed() -> list[dict]:
    out, seen = [], set()
    for r in roots():
        for w in _scan(r):
            if w["path"] not in seen:
                seen.add(w["path"])
                out.append(w)
    return out


def list_wallpapers(query: str | None = None, limit: int = 100) -> dict:
    policy.require("read")
    ws = installed()
    if query:
        words = query.lower().split()
        ws = [w for w in ws if all(x in (w["name"] + " " + w["path"]).lower() for x in words)]
    return {"wallpapers": ws[:limit], "total": len(ws), "folders": [str(r) for r in roots()]}


def resolve(image: str, allow: tuple[str, ...] = ("image", "package")) -> tuple[Path, str]:
    """A path, file:// URL or installed wallpaper name -> (absolute path, kind)."""
    s = image.strip()
    if s.startswith("file://"):
        s = unquote(urlparse(s).path)
    p = Path(os.path.expanduser(s))
    if not p.is_absolute() or not p.exists():
        want = image.strip().lower()
        hits = [w for w in installed() if want in (w["name"].lower(), Path(w["path"]).name.lower(),
                                                   Path(w["path"]).stem.lower())]
        if not hits:
            raise ValueError(f"no image file or installed wallpaper {image!r} (absolute path, "
                             "or a name from list_wallpapers)")
        p = Path(hits[0]["path"])
    p = p.resolve()
    kind = ("package" if is_package(p) else "image" if p.is_file() and p.suffix.lower() in IMAGE_EXT
            else "slideshow" if p.is_file() and p.suffix.lower() == ".xml" else None)
    if kind not in allow:
        raise ValueError(f"{p} isn't a usable wallpaper here (want: {', '.join(allow)})")
    return p, kind


def _path(url: str) -> str:
    return unquote(urlparse(url).path) if str(url).startswith("file://") else str(url)


def restore_command(desks: list[dict]) -> list[str]:
    return [sys.executable, "-m", "plasma_mcp.wallpaper_restore", json.dumps(desks)]


# -- KDE ---------------------------------------------------------------------------------
async def _desks() -> list[dict]:
    return await shell.run(GET_JS) or []


async def get_wallpaper() -> dict:
    policy.require("read")
    out = []
    for d in await _desks():
        c = d["config"]
        row = {"screen": d["screen"], "plugin": d["plugin"]}
        if d["plugin"] == IMAGE_PLUGIN:
            row["image"] = _path(c.get("Image", "")) or None
            row["fill"] = FILL_NAMES.get(int(c.get("FillMode", 2)), str(c.get("FillMode")))
        else:
            row["settings"] = c
        out.append(row)
    return {"desktops": out}


async def set_wallpaper(image: str, screen: int | None = None, fill: str | None = None,
                        dry_run: bool = True) -> dict:
    policy.require("write")
    if fill is not None and fill not in FILLS:
        raise ValueError(f"fill must be one of {list(FILLS)}")
    path, kind = resolve(image)
    desks = await _desks()
    target = [d for d in desks if screen is None or d["screen"] == screen]
    if not target:
        raise ValueError(f"no desktop on screen {screen}; screens: {sorted({d['screen'] for d in desks})}")
    plan = {"image": str(path), "kind": kind, "screens": sorted({d["screen"] for d in target}),
            "previous": [{"screen": d["screen"], "plugin": d["plugin"],
                          "image": _path(d["config"].get("Image", "")) or None} for d in target]}
    if fill:
        plan["fill"] = fill
    if dry_run:
        return {"dry_run": True, **plan}
    snapshots.take([], f"wallpaper {path.name}",
                   reapply=[restore_command([{**d, "reset_fill": fill is not None} for d in target])])
    await shell.run(SET_JS, url=path.as_uri(), screen=screen,
                    fill=FILLS[fill] if fill else None)
    return {**plan, "done": True}
