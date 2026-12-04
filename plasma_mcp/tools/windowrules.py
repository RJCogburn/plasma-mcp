"""KWin window rules (~/.config/kwinrulesrc, KDE only): what System Settings > Window
Management > Window Rules edits. A rule matches windows by app (resource class, the `app`
field of list_windows) and/or title, and sets properties such as desktop, position, size,
keep above or opacity. Each property has a mode: apply (when the window opens), force,
remember, apply_now (existing windows, once), force_temporarily (until the window closes).

The file is [General] Order=<id,...> plus one group per rule (schema: kwin
src/rulesettings.kcfg). After a write, KWin is told to reconfigure; undo does the same."""
from __future__ import annotations

import re
import subprocess
import uuid

from .. import inifile, policy, snapshots
from . import desktops

FILE = "kwinrulesrc"
RECONFIGURE = ["busctl", "--user", "--expect-reply=false", "call", "org.kde.KWin", "/KWin",
               "org.kde.KWin", "reconfigure"]
MODES = {"dont_affect": 1, "force": 2, "apply": 3, "remember": 4, "apply_now": 5,
         "force_temporarily": 6}
MODE_NAMES = {v: k for k, v in MODES.items()}
FORCE_MODES = {"dont_affect", "force", "force_temporarily"}
MATCHES = {"exact": 1, "substring": 2, "regex": 3}
MATCH_NAMES = {v: k for k, v in MATCHES.items()}
NORMAL_WINDOWS = "1"  # NET::NormalMask: dialogs, menus and tooltips aren't matched

# name -> (kwinrulesrc key, value kind, force-only)
PROPS: dict[str, tuple[str, str, bool]] = {
    "desktop": ("desktops", "desktop", False),
    "screen": ("screen", "int", False),
    "position": ("position", "point", False),
    "size": ("size", "size", False),
    "min_size": ("minsize", "size", True),
    "max_size": ("maxsize", "size", True),
    "keep_above": ("above", "bool", False),
    "keep_below": ("below", "bool", False),
    "fullscreen": ("fullscreen", "bool", False),
    "maximize_horizontal": ("maximizehoriz", "bool", False),
    "maximize_vertical": ("maximizevert", "bool", False),
    "minimized": ("minimize", "bool", False),
    "no_border": ("noborder", "bool", False),
    "skip_taskbar": ("skiptaskbar", "bool", False),
    "skip_pager": ("skippager", "bool", False),
    "skip_switcher": ("skipswitcher", "bool", False),
    "opacity_active": ("opacityactive", "percent", True),
    "opacity_inactive": ("opacityinactive", "percent", True),
    "accept_focus": ("acceptfocus", "bool", True),
    "closeable": ("closeable", "bool", True),
    "exclude_from_capture": ("excludefromcapture", "bool", False),
}
KEY_NAMES = {key: name for name, (key, _, _) in PROPS.items()}
MATCH_KEYS = {"Description", "description", "Enabled", "wmclass", "wmclassmatch", "wmclasscomplete",
              "title", "titlematch", "types"}


def _escape(s: str) -> str:
    if any(ord(c) < 32 for c in s):
        raise ValueError("control characters (newlines, tabs) aren't allowed in rule text")
    s = s.replace("\\", "\\\\")
    return "\\s" + s[1:] if s.startswith(" ") else s


def _unescape(s: str) -> str:
    return re.sub(r"\\(.)", lambda m: {"s": " ", "n": "\n", "t": "\t", "r": "\r"}.get(m[1], m[1]), s)


def _read() -> str:
    try:
        return (snapshots.CONFIG_HOME / FILE).read_text(errors="replace")
    except OSError:
        return ""


def order(text: str) -> list[str]:
    g = inifile.read_group(text, "General")
    ids = [i for i in (g.get("Order") or g.get("rules") or "").split(",") if i]
    if not ids:  # very old files: count=N with groups 1..N
        ids = [str(n) for n in range(1, int(g.get("count", "0") or 0) + 1)]
    return [i for i in ids if i in inifile.groups(text)]


def _value(kind: str, raw: str, desk_names: dict[str, str]):
    if kind == "bool":
        return raw.lower() == "true"
    if kind in ("int", "percent"):
        return int(raw) if raw.lstrip("-").isdigit() else raw
    if kind in ("point", "size"):
        parts = raw.split(",")
        return [int(p) for p in parts] if all(p.strip().lstrip("-").isdigit() for p in parts) else raw
    if kind == "desktop":
        return [desk_names.get(i, i) for i in raw.split(",") if i]
    return raw


def describe(rule_id: str, g: dict[str, str], desk_names: dict[str, str]) -> dict:
    out = {"id": rule_id, "description": _unescape(g.get("Description") or g.get("description") or ""),
           "enabled": g.get("Enabled", "true").lower() != "false", "match": {}}
    for field, key in (("app", "wmclass"), ("title", "title")):
        how = int(g.get(f"{key}match", "0") or 0)
        if how and g.get(key):
            out["match"][field] = _unescape(g[key])
            out["match"][f"{field}_match"] = MATCH_NAMES.get(how, str(how))
    if g.get("types", NORMAL_WINDOWS) != NORMAL_WINDOWS:
        out["match"]["window_types_mask"] = g.get("types")
    props, other = {}, {}
    for key, raw in g.items():
        if key in MATCH_KEYS or key.endswith("rule") or key.endswith("match") or key == "wmclasscomplete":
            continue
        mode = int(g.get(f"{key}rule", "0") or 0)
        if not mode:
            continue
        if key in KEY_NAMES:
            name = KEY_NAMES[key]
            props[name] = {"value": _value(PROPS[name][1], raw, desk_names),
                           "mode": MODE_NAMES.get(mode, str(mode))}
        else:
            other[key] = {"value": raw, "mode": MODE_NAMES.get(mode, str(mode))}
    out["set"] = props
    if other:
        out["other"] = other
    return out


async def _desktops() -> list[dict]:
    try:
        return (await desktops.read())["desktops"]
    except Exception:
        return []


async def list_window_rules() -> dict:
    policy.require("read")
    text = _read()
    names = {d["id"]: d["name"] for d in await _desktops()}
    return {"rules": [describe(i, inifile.read_group(text, i), names) for i in order(text)]}


def _pair(name: str, v) -> str:
    if isinstance(v, str):
        v = re.split(r"[x,\s]+", v.strip())
    if not isinstance(v, (list, tuple)) or len(v) != 2:
        raise ValueError(f"{name} takes two numbers, e.g. [800, 600] or '800x600'")
    try:
        a, b = (int(x) for x in v)
    except (TypeError, ValueError):
        raise ValueError(f"{name} takes two whole numbers") from None
    return f"{a},{b}"


def _encode(name: str, v, desks: list[dict]) -> str:
    kind = PROPS[name][1]
    if kind == "bool":
        if not isinstance(v, bool):
            raise ValueError(f"{name} takes true or false")
        return "true" if v else "false"
    if kind == "percent":
        if not isinstance(v, int) or isinstance(v, bool) or not 0 <= v <= 100:
            raise ValueError(f"{name} takes a whole percentage 0-100")
        return str(v)
    if kind == "int":
        if not isinstance(v, int) or isinstance(v, bool) or v < 0:
            raise ValueError(f"{name} takes a screen number (0 = first)")
        return str(v)
    if kind in ("point", "size"):
        return _pair(name, v)
    refs = v if isinstance(v, list) else [v]
    if not desks:
        raise RuntimeError("can't read KWin's virtual desktops")
    return ",".join(desktops.find(desks, r)["id"] for r in refs)


async def plan_rule(description: str, app: str | None, title: str | None, app_match: str,
                    title_match: str, properties: dict, mode: str | None) -> tuple[dict[str, str], list[str]]:
    """The new rule's keys, plus notes about adjusted modes."""
    if not (app or title):
        raise ValueError("a rule needs `app` (see list_windows) and/or `title` to match windows")
    if not properties:
        raise ValueError(f"nothing to set: properties is empty; choose from {list(PROPS)}")
    for which, m in (("app_match", app_match), ("title_match", title_match)):
        if m not in MATCHES:
            raise ValueError(f"{which} must be one of {list(MATCHES)}")
    if mode is not None and mode not in MODES:
        raise ValueError(f"mode must be one of {list(MODES)}")
    unknown = [p for p in properties if p not in PROPS]
    if unknown:
        raise ValueError(f"unknown properties {unknown}; choose from {list(PROPS)}")
    for which, pattern, m in (("app", app, app_match), ("title", title, title_match)):
        if pattern and m == "regex":
            try:
                re.compile(pattern)
            except re.error as e:
                raise ValueError(f"{which} isn't a valid regular expression: {e}") from None
    keys = {"Description": _escape(description.strip() or "plasma-mcp rule"), "types": NORMAL_WINDOWS}
    if app:
        keys.update(wmclass=_escape(app), wmclassmatch=str(MATCHES[app_match]), wmclasscomplete="false")
    if title:
        keys.update(title=_escape(title), titlematch=str(MATCHES[title_match]))
    desks = await _desktops() if "desktop" in properties else []
    notes = []
    for name, v in properties.items():
        key, _, force_only = PROPS[name]
        m = mode or ("force" if force_only else "apply")
        if force_only and m not in FORCE_MODES:
            notes.append(f"{name} only supports force modes; used force")
            m = "force"
        keys[key] = _encode(name, v, desks)
        keys[f"{key}rule"] = str(MODES[m])
    return keys, notes


def _write(text: str) -> None:
    (snapshots.CONFIG_HOME / FILE).write_text(text)
    subprocess.run(RECONFIGURE, capture_output=True, timeout=10)


async def add_window_rule(description: str, properties: dict, app: str | None = None,
                          title: str | None = None, app_match: str = "exact",
                          title_match: str = "substring", mode: str | None = None,
                          dry_run: bool = True) -> dict:
    policy.require("write")
    keys, notes = await plan_rule(description, app, title, app_match, title_match, properties, mode)
    rule_id = str(uuid.uuid4())
    names = {d["id"]: d["name"] for d in await _desktops()}
    rule = describe(rule_id, keys, names)
    out = {"rule": rule, **({"notes": notes} if notes else {})}
    if dry_run:
        return {"dry_run": True, **out}
    text = _read()
    ids = order(text) + [rule_id]
    snap = snapshots.take([FILE], f"add window rule {rule['description']!r}", after=[RECONFIGURE])
    text = inifile.set_key(text, "General", "Order", ",".join(ids))
    for k, v in keys.items():
        text = inifile.set_key(text, rule_id, k, v)
    _write(text)
    return {**out, "snapshot": snap.name,
            "note": "applies to windows opened from now on (force modes also to open ones); undo_last reverts"}


async def remove_window_rule(rule_id: str, dry_run: bool = True) -> dict:
    policy.require("write")
    text = _read()
    ids = order(text)
    if rule_id not in ids:
        raise ValueError(f"no window rule {rule_id!r}; see list_window_rules")
    names = {d["id"]: d["name"] for d in await _desktops()}
    rule = describe(rule_id, inifile.read_group(text, rule_id), names)
    if dry_run:
        return {"dry_run": True, "would_remove": rule}
    snap = snapshots.take([FILE], f"remove window rule {rule['description']!r}", after=[RECONFIGURE])
    text = inifile.set_key(inifile.remove_group(text, rule_id), "General", "Order",
                           ",".join(i for i in ids if i != rule_id))
    _write(text)
    return {"removed": rule, "snapshot": snap.name, "note": "undo_last restores it"}
