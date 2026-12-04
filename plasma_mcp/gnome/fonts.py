"""System fonts on GNOME: gsettings org.gnome.desktop.interface font-name / document-font-name /
monospace-font-name / text-scaling-factor / font-antialiasing / font-hinting (+ font-rendering on
GNOME 47+, where antialiasing and hinting only count when it is 'manual'), and
org.gnome.desktop.wm.preferences titlebar-font. Fonts are Pango strings: 'Family [Style] Size'."""
from __future__ import annotations

from .. import policy, snapshots
from ..tools.fonts import MAX_SIZE, MIN_SIZE, _num, check_family
from . import gsettings as gs

IFACE, WM = "org.gnome.desktop.interface", "org.gnome.desktop.wm.preferences"
ROLES = {"general": (IFACE, "font-name"), "document": (IFACE, "document-font-name"),
         "fixed": (IFACE, "monospace-font-name"), "window_title": (WM, "titlebar-font")}
ANTIALIASING = ("none", "grayscale", "rgba")
HINTING = ("none", "slight", "medium", "full")
STYLE_WORDS = {"thin", "hairline", "extralight", "ultralight", "extra-light", "ultra-light", "light",
               "semilight", "semi-light", "book", "regular", "normal", "medium", "semibold", "semi-bold",
               "demibold", "demi-bold", "bold", "extrabold", "extra-bold", "ultrabold", "ultra-bold",
               "heavy", "black", "ultrablack", "italic", "oblique", "condensed", "semi-condensed",
               "expanded", "semi-expanded", "small-caps"}


def _unquote(v: str) -> str:
    return v[1:-1].replace("\\'", "'") if len(v) >= 2 and v[0] == v[-1] == "'" else v


def parse_pango(desc: str) -> dict:
    words = desc.split()
    out: dict = {}
    if words and words[-1].replace(".", "", 1).isdigit():
        size = float(words.pop())
        out["size"] = int(size) if size.is_integer() else size
    out["family"] = " ".join(words)
    return out


def _check(family: str) -> str:
    """Check the family part, allowing trailing Pango style words ('Inter Bold Italic')."""
    words = family.split()
    styles = []
    while len(words) > 1 and words[-1].lower() in STYLE_WORDS:
        styles.insert(0, words.pop())
    try:
        return " ".join([check_family(" ".join(words)), *styles])
    except ValueError:
        if styles:
            return check_family(family)  # a family whose name ends in a style word
        raise


def build_pango(current: str, spec) -> str:
    cur = parse_pango(current)
    if isinstance(spec, (int, float)) and not isinstance(spec, bool):
        change = {"size": spec}
    elif isinstance(spec, str):
        change = parse_pango(spec.replace(",", " "))
        if not change.get("family"):
            change.pop("family", None)
        if not change:
            raise ValueError("empty font; give e.g. 'Inter 11' or {'family': 'Inter', 'size': 11}")
    elif isinstance(spec, dict) and spec and set(spec) <= {"family", "size"}:
        change = dict(spec)
    else:
        raise ValueError("a GNOME font is 'Family [Style] Size' or {family, size}; put a style in the "
                         "family, e.g. 'Inter Bold'")
    if "family" in change:
        cur["family"] = _check(str(change["family"]).strip())
    if "size" in change:
        size = change["size"]
        if not isinstance(size, (int, float)) or isinstance(size, bool) or not MIN_SIZE <= size <= MAX_SIZE:
            raise ValueError(f"size must be {MIN_SIZE}-{MAX_SIZE} points")
        cur["size"] = size
    return f"{cur['family']} {_num(cur['size'])}" if cur.get("size") else cur["family"]


def _has(schema: str, key: str) -> bool:
    return key in gs.schema_xml().get(schema, {}).get("keys", {})


def get_fonts() -> dict:
    policy.require("read")
    fonts = {role: parse_pango(_unquote(gs.get(s, k))) for role, (s, k) in ROLES.items()}
    rendering = {"text_scale": float(gs.get(IFACE, "text-scaling-factor")),
                 "antialiasing": _unquote(gs.get(IFACE, "font-antialiasing")),
                 "hinting": _unquote(gs.get(IFACE, "font-hinting"))}
    if _has(IFACE, "font-rendering"):
        rendering["mode"] = _unquote(gs.get(IFACE, "font-rendering"))
    return {"fonts": fonts, "rendering": rendering}


def set_fonts(fonts: dict | None = None, text_scale: float | None = None, antialiasing: str | None = None,
              hinting: str | None = None, dry_run: bool = True) -> dict:
    policy.require("write")
    fonts = fonts or {}
    if not isinstance(fonts, dict):
        raise ValueError(f"fonts maps roles {list(ROLES)} to fonts, e.g. {{'general': 'Inter 11'}}")
    unknown = [r for r in fonts if r not in ROLES]
    if unknown:
        raise ValueError(f"unknown font roles {unknown}; choose from {list(ROLES)}")
    if not (fonts or text_scale is not None or antialiasing or hinting):
        raise ValueError("nothing to change: pass fonts, text_scale, antialiasing or hinting")
    want: dict[tuple[str, str], str] = {}
    for role, spec in fonts.items():
        schema, key = ROLES[role]
        want[(schema, key)] = "'" + build_pango(_unquote(gs.get(schema, key)), spec).replace("'", "\\'") + "'"
    if text_scale is not None:
        if not 0.5 <= text_scale <= 3:
            raise ValueError("text_scale must be 0.5-3.0 (1.0 = normal)")
        want[(IFACE, "text-scaling-factor")] = repr(float(text_scale))
    for name, v, allowed, key in (("antialiasing", antialiasing, ANTIALIASING, "font-antialiasing"),
                                  ("hinting", hinting, HINTING, "font-hinting")):
        if v is not None:
            if v not in allowed:
                raise ValueError(f"{name} must be one of {list(allowed)}")
            want[(IFACE, key)] = f"'{v}'"
    notes = []
    if (antialiasing or hinting) and _has(IFACE, "font-rendering"):
        want[(IFACE, "font-rendering")] = "'manual'"  # else GNOME 47+ ignores antialiasing/hinting
    if "window_title" in fonts and gs.get(WM, "titlebar-uses-system-font") == "true":
        want[(WM, "titlebar-uses-system-font")] = "false"
        notes.append("turned off titlebar-uses-system-font so the window title font is used")
    old = {sk: gs.get(*sk) for sk in want}
    changes = {sk: v for sk, v in want.items()
               if old[sk] != v and not (sk[1] == "text-scaling-factor" and float(old[sk]) == float(v))}
    if not changes:
        return {"unchanged": True, "note": "already set"}
    plan = {"changes": {f"{s} {k}": [old[(s, k)], v] for (s, k), v in changes.items()},
            **({"notes": notes} if notes else {})}
    if dry_run:
        return {"dry_run": True, **plan}
    snap = gs.snapshot(list(changes), "fonts " + ", ".join(k for _, k in changes))
    try:
        for (s, k), v in changes.items():
            gs.set_raw(s, k, v)
    except gs.GSettingsError:
        snapshots.restore(snap)
        raise
    return {**plan, "done": True, "note": "undo_last reverts"}
