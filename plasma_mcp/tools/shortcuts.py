"""Global shortcuts through kglobalaccel (org.kde.kglobalaccel).

Keys travel over D-Bus as Qt key codes; qtkeys.py (generated from Qt) maps them to the
names System Settings shows, e.g. "Meta+Ctrl+A". kglobalaccel keeps shortcuts in memory,
so undo re-sets the previous keys over D-Bus (shortcut_restore) before the file copy.
"""
from __future__ import annotations

import json
import shutil
import sys

from dbus_next import Message, MessageType
from dbus_next.aio import MessageBus

from .. import policy, qtkeys, snapshots

SVC = "org.kde.kglobalaccel"
PATH = "/kglobalaccel"
IFACE = "org.kde.KGlobalAccel"
COMPONENT_IFACE = "org.kde.kglobalaccel.Component"
FILE = "kglobalshortcutsrc"

_NAME = {v: k for k, v in qtkeys.KEYS.items()}
_LOWER = {k.lower(): v for k, v in qtkeys.KEYS.items()}
_MOD_ALIASES = {"meta": "Meta", "super": "Meta", "win": "Meta", "windows": "Meta", "logo": "Meta",
                "ctrl": "Ctrl", "control": "Ctrl", "alt": "Alt", "shift": "Shift",
                "num": "Num", "keypad": "Num"}
_MOD_MASK = sum(qtkeys.MODIFIERS.values())


# -- key names <-> Qt codes ------------------------------------------------------------
def parse_key(text: str) -> int:
    """'Meta+Ctrl+A' -> Qt key code. Case-insensitive; Super/Win mean Meta."""
    s = text.strip()
    if not s:
        raise ValueError("empty key")
    if s.endswith("++"):
        key, mods = "+", [m for m in s[:-2].split("+") if m]
    else:
        *mods, key = s.split("+")
    code = 0
    for m in mods:
        canon = _MOD_ALIASES.get(m.strip().lower())
        if not canon:
            raise ValueError(f"unknown modifier '{m}' in '{text}' (use Meta, Ctrl, Alt, Shift)")
        code |= qtkeys.MODIFIERS[canon]
    k = _LOWER.get(key.strip().lower())
    if k is None:
        raise ValueError(f"unknown key '{key}' in '{text}'")
    return code | k


def format_key(code: int) -> str:
    mods = [m for m, bit in qtkeys.MODIFIERS.items() if code & bit]
    key = code & ~_MOD_MASK & 0x01FFFFFF
    return "+".join(mods + [_NAME.get(key, f"0x{key:x}")])


# -- D-Bus ---------------------------------------------------------------------------
async def _call(bus: MessageBus, member: str, signature: str = "", body=None,
                path: str = PATH, iface: str = IFACE):
    r = await bus.call(Message(destination=SVC, path=path, interface=iface, member=member,
                               signature=signature, body=body or []))
    if r.message_type == MessageType.ERROR:
        raise RuntimeError(f"kglobalaccel {member}: {r.error_name} {r.body}")
    return r.body


async def _all(bus: MessageBus) -> list[dict]:
    (paths,) = await _call(bus, "allComponents")
    out = []
    for p in paths:
        try:
            (infos,) = await _call(bus, "allShortcutInfos", path=p, iface=COMPONENT_IFACE)
        except RuntimeError:
            continue  # component went away
        for action, name, comp, comp_name, _ctx, _ctx_name, keys, defaults in infos:
            out.append({"component": comp, "component_name": comp_name, "action": action,
                        "name": name, "keys": [format_key(k) for k in keys if k],
                        "default_keys": [format_key(k) for k in defaults if k],
                        "_codes": [k for k in keys if k]})
    return out


def _public(s: dict) -> dict:
    return {k: v for k, v in s.items() if not k.startswith("_")}


def action_id(s: dict) -> list[str]:
    return [s["component"], s["action"], s["component_name"], s["name"]]


async def set_keys(bus: MessageBus, aid: list[str], codes: list[int]) -> None:
    """One key combination per shortcut. a(ai) = list of structs, each holding one key
    sequence (kglobalaccel sequences are up to 4 chords; we use one)."""
    await _call(bus, "setForeignShortcutKeys", "asa(ai)", [aid, [[[c]] for c in codes]])


# -- tools ---------------------------------------------------------------------------
async def list_shortcuts(search: str | None = None, key: str | None = None,
                         component: str | None = None, assigned_only: bool = False,
                         max_results: int = 200) -> dict:
    policy.require("read")
    code = parse_key(key) if key else None
    bus = await MessageBus().connect()
    try:
        rows = await _all(bus)
    finally:
        bus.disconnect()
    q = (search or "").lower()
    hits = [s for s in rows
            if (not component or component.lower() in (s["component"].lower(), s["component_name"].lower()))
            and (not assigned_only or s["keys"])
            and (code is None or code in s["_codes"])
            and (not q or q in json.dumps(_public(s)).lower())]
    n = max(1, int(max_results))
    return {"shortcuts": [_public(s) for s in hits[:n]], "total": len(hits),
            "truncated": len(hits) > n}


async def _find(bus: MessageBus, component: str, action: str) -> tuple[dict, list[dict]]:
    rows = await _all(bus)
    for s in rows:
        if s["component"] == component and s["action"] == action:
            return s, rows
    raise ValueError(f"no action '{action}' in component '{component}' "
                     "(use the component/action ids from list_shortcuts)")


async def set_shortcut(component: str, action: str, keys: list[str],
                       dry_run: bool = True) -> dict:
    policy.require("write")
    codes = [parse_key(k) for k in keys]
    if len(set(codes)) != len(codes):
        raise ValueError("the same key is listed twice")
    bus = await MessageBus().connect()
    try:
        target, rows = await _find(bus, component, action)
        conflicts = [dict(_public(s), clashing_keys=[format_key(c) for c in codes if c in s["_codes"]])
                     for s in rows if s is not target and set(codes) & set(s["_codes"])]
        if conflicts:
            raise ValueError("key already in use; free it first with set_shortcut(..., keys=[]): "
                             + json.dumps(conflicts))
        new = [format_key(c) for c in codes]
        what = f"{target['component_name']} / {target['name']}: {target['keys'] or 'none'} -> {new or 'none'}"
        if dry_run:
            return {"dry_run": what, "default_keys": target["default_keys"],
                    "next": "call again with dry_run=false"}
        aid = action_id(target)
        snap = snapshots.take([FILE], f"set_shortcut {component}/{action}",
                              reapply=[restore_command(aid, target["_codes"])])
        try:
            await set_keys(bus, aid, codes)
        except Exception:
            shutil.rmtree(snap, ignore_errors=True)  # nothing changed: don't leave an undo step
            raise
        after, _ = await _find(bus, component, action)
    finally:
        bus.disconnect()
    return {"done": what, "keys_now": after["keys"], "snapshot": snap.name,
            "undo": "undo_last restores the previous keys"}


def restore_command(aid: list[str], codes: list[int]) -> list[str]:
    return [sys.executable, "-m", "plasma_mcp.shortcut_restore", json.dumps({"id": aid, "keys": codes})]


async def invoke_shortcut(component: str, action: str, dry_run: bool = True) -> str:
    policy.require("dangerous")
    bus = await MessageBus().connect()
    try:
        target, _ = await _find(bus, component, action)
        what = f"{target['component_name']} / {target['name']}"
        if dry_run:
            return f"[dry run] would trigger '{what}' now. Call again with dry_run=false."
        (path,) = await _call(bus, "getComponent", "s", [component])
        await _call(bus, "invokeShortcut", "s", [action], path=path, iface=COMPONENT_IFACE)
    finally:
        bus.disconnect()
    return f"triggered '{what}'"
