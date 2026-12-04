"""System fonts on KDE: kdeglobals [General] font/fixed/smallestReadableFont/toolBarFont/menuFont
and [WM] activeFont (what System Settings > Text & Fonts edits; schema plasma-workspace
kcms/fonts/fontssettings.kcfg). Values are QFont::toString():
family,pointSize,pixelSize,styleHint,weight,style,underline,strikeOut,fixedPitch,0,capitalization,
letterSpacingType,letterSpacing,wordSpacing,stretch,styleStrategy[,styleName].

After a write, like the KCM: kwriteconfig6 --notify, the /KDEPlatformTheme refreshFonts signal
(running Qt apps re-read fonts) and plasma-setup-xwayland (X11 apps). Antialiasing/hinting live
in fontconfig files written by the KCM, so they're reported read-only."""
from __future__ import annotations

import difflib
import functools
import subprocess

from .. import policy, snapshots
from .settings import kwrite_command, read_raw

FILE = "kdeglobals"
# role -> (group, key, default)
ROLES: dict[str, tuple[str, str, str]] = {
    "general": ("General", "font", "Noto Sans,10,-1,5,400,0,0,0,0,0,0,0,0,0,0,1,Regular"),
    "fixed": ("General", "fixed", "Hack,10,-1,5,400,0,0,0,0,0,0,0,0,0,0,1,Regular"),
    "small": ("General", "smallestReadableFont", "Noto Sans,8,-1,5,400,0,0,0,0,0,0,0,0,0,0,1,Regular"),
    "toolbar": ("General", "toolBarFont", "Noto Sans,10,-1,5,400,0,0,0,0,0,0,0,0,0,0,1,Regular"),
    "menu": ("General", "menuFont", "Noto Sans,10,-1,5,400,0,0,0,0,0,0,0,0,0,0,1,Regular"),
    "window_title": ("WM", "activeFont", "Noto Sans,10,-1,5,400,0,0,0,0,0,0,0,0,0,0,1,Regular"),
}
REFRESH = ["busctl", "--user", "emit", "/KDEPlatformTheme", "org.kde.KDEPlatformTheme", "refreshFonts"]
XWAYLAND = ["/usr/lib/plasma-setup-xwayland"]
MIN_SIZE, MAX_SIZE = 4, 72  # the KCM refuses fonts under 4 pt


@functools.lru_cache(maxsize=1)
def families() -> dict[str, str]:
    """Installed font families (lowercase -> fontconfig spelling), every alias included."""
    r = subprocess.run(["fc-list", ":", "family"], capture_output=True, text=True, timeout=20)
    out = {}
    for line in r.stdout.splitlines():
        for name in line.split(","):
            name = name.replace("\\-", "-").strip()
            if name:
                out.setdefault(name.lower(), name)
    return out


def check_family(family: str) -> str:
    """The installed spelling of `family`, or ValueError with close matches."""
    fams = families()
    if not fams:
        return family  # fc-list missing: can't check
    if family.lower() in fams:
        return fams[family.lower()]
    close = difflib.get_close_matches(family.lower(), list(fams), n=5, cutoff=0.6)
    hint = f"; did you mean {[fams[c] for c in close]}?" if close else ""
    raise ValueError(f"font family {family!r} isn't installed{hint}")


def _num(v: float) -> str:
    return str(int(v)) if float(v).is_integer() else str(round(float(v), 2))


def parse_qfont(raw: str) -> dict:
    p = raw.split(",")
    out = {"family": p[0]}
    try:
        out["size"] = float(p[1]) if float(p[1]) > 0 else None
        if out["size"] and out["size"].is_integer():
            out["size"] = int(out["size"])
        if len(p) > 4:
            out["weight"] = int(p[4])
        if len(p) > 5:
            out["italic"] = p[5] != "0"
    except (ValueError, IndexError):
        pass
    if len(p) > 16 and p[16]:
        out["style"] = p[16]
    return out


def split_spec(spec) -> dict:
    """'Inter 11' / 'Inter' / '11' / {family, size, weight, italic} -> the given fields."""
    if isinstance(spec, (int, float)) and not isinstance(spec, bool):
        return {"size": spec}
    if isinstance(spec, str):
        words = spec.replace(",", " ").split()
        out = {}
        if words and words[-1].replace(".", "", 1).isdigit():
            out["size"] = float(words.pop())
        if words:
            out["family"] = " ".join(words)
        if not out:
            raise ValueError("empty font; give e.g. 'Inter 10' or {'family': 'Inter', 'size': 10}")
        return out
    if isinstance(spec, dict):
        unknown = set(spec) - {"family", "size", "weight", "italic"}
        if unknown or not spec:
            raise ValueError(f"font fields are family, size, weight, italic (got {sorted(spec)})")
        return dict(spec)
    raise ValueError("a font is a string like 'Inter 10' or {'family': 'Inter', 'size': 10}")


def build_qfont(current: str, change: dict) -> str:
    p = current.split(",")
    p += ["0"] * (16 - len(p))
    styled = len(p) > 16
    if "family" in change:
        p[0] = check_family(str(change["family"]).strip())
    if "size" in change:
        size = change["size"]
        if not isinstance(size, (int, float)) or isinstance(size, bool) or not MIN_SIZE <= size <= MAX_SIZE:
            raise ValueError(f"size must be {MIN_SIZE}-{MAX_SIZE} points")
        p[1], p[2] = _num(size), "-1"
    if "weight" in change:
        w = change["weight"]
        if not isinstance(w, int) or isinstance(w, bool) or not 100 <= w <= 900:
            raise ValueError("weight must be 100-900 (400 regular, 700 bold)")
        p[4] = str(w)
    if "italic" in change:
        if not isinstance(change["italic"], bool):
            raise ValueError("italic takes true or false")
        p[5] = "1" if change["italic"] else "0"
    if styled and {"family", "weight", "italic"} & set(change):
        p = p[:16]  # a named style ('Regular', 'Bold') would override the new weight/slant
    return ",".join(p)


def _current(role: str) -> tuple[str | None, str]:
    group, key, default = ROLES[role]
    stored = read_raw(FILE, group, key)
    return stored, stored or default


def get_fonts() -> dict:
    policy.require("read")
    fonts = {}
    for role in ROLES:
        stored, raw = _current(role)
        fonts[role] = {**parse_qfont(raw), **({} if stored else {"default": True})}
    rendering = {"antialiasing": read_raw(FILE, "General", "XftAntialias"),
                 "hinting": read_raw(FILE, "General", "XftHintStyle"),
                 "subpixel": read_raw(FILE, "General", "XftSubPixel"),
                 "force_dpi": read_raw("kcmfonts", "General", "forceFontDPI")}
    return {"fonts": fonts, "rendering": {k: v for k, v in rendering.items() if v not in (None, "", "0")},
            "note": "rendering (antialiasing/hinting) is read-only here; change it in System Settings"}


def set_fonts(fonts: dict, dry_run: bool = True) -> dict:
    policy.require("write")
    if not isinstance(fonts, dict) or not fonts:
        raise ValueError(f"fonts maps roles {list(ROLES)} to fonts, e.g. {{'general': 'Inter 10'}}")
    unknown = [r for r in fonts if r not in ROLES]
    if unknown:
        raise ValueError(f"unknown font roles {unknown}; choose from {list(ROLES)}")
    writes: dict[str, tuple[str | None, str]] = {}
    plan = {}
    for role, spec in fonts.items():
        stored, raw = _current(role)
        new = build_qfont(raw, split_spec(spec))
        if new != raw:
            writes[role] = (stored, new)
            plan[role] = {"from": parse_qfont(raw), "to": parse_qfont(new)}
    if not writes:
        return {"unchanged": True, "note": "those fonts are already set"}
    if dry_run:
        return {"dry_run": True, "changes": plan}
    cmds = {r: ROLES[r][:2] for r in writes}
    snap = snapshots.take([FILE], "fonts " + ", ".join(writes),
                          reapply=[kwrite_command(FILE, *cmds[r], old) for r, (old, _) in writes.items()],
                          after=[REFRESH, XWAYLAND])
    for role, (_, new) in writes.items():
        subprocess.run(kwrite_command(FILE, *cmds[role], new), check=True, timeout=10)
    for cmd in (REFRESH, XWAYLAND):
        try:
            subprocess.run(cmd, capture_output=True, timeout=20)
        except (OSError, subprocess.TimeoutExpired):
            pass  # no X11 helper installed: Wayland apps still update
    return {"changes": plan, "snapshot": snap.name,
            "note": "running KDE apps update now; some other apps only after a restart. undo_last reverts"}
