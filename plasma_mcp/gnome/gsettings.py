"""gsettings get/set/list with dry run and undo.

Values are GVariant text, exactly as `gsettings get` prints them ('Adwaita', true,
['<Super>Up'], uint32 5). `gsettings set` also accepts a bare word for string keys.
Relocatable schemas take 'schema:/path/'.

Undo: settings live in the binary dconf database, so a snapshot stores commands instead
of files: `gsettings reset` if the key was at its default (nothing stored in dconf), else
`gsettings set` back to the old value. The dconf path comes from the installed schema XML.
"""
from __future__ import annotations

import functools
import glob
import os
import subprocess
import xml.etree.ElementTree as ET

from .. import policy, snapshots

SCHEMA_DIRS = [os.path.join(d, "glib-2.0/schemas") for d in
               [os.environ.get("XDG_DATA_HOME", os.path.expanduser("~/.local/share"))] +
               os.environ.get("XDG_DATA_DIRS", "/usr/local/share:/usr/share").split(":") if d]


class GSettingsError(RuntimeError):
    pass


def _run(*args: str) -> str:
    r = subprocess.run(["gsettings", *args], capture_output=True, text=True, timeout=10)
    if r.returncode != 0:
        raise GSettingsError((r.stderr or r.stdout).strip() or f"gsettings {args[0]} failed")
    return r.stdout.rstrip("\n")


def get(schema: str, key: str) -> str:
    return _run("get", schema, key)


def set_raw(schema: str, key: str, value: str) -> None:
    _run("set", schema, key, value)


def value_range(schema: str, key: str) -> str:
    """'type s', 'enum\\n'default'\\n'prefer-dark'...' etc."""
    return _run("range", schema, key)


def list_keys(schema: str) -> dict[str, str]:
    out = {}
    for line in _run("list-recursively", schema).splitlines():
        parts = line.split(" ", 2)
        if len(parts) == 3:
            out[parts[1]] = parts[2]
    return out


def schemas() -> list[str]:
    return sorted(_run("list-schemas").split())


@functools.lru_cache(maxsize=1)
def schema_xml() -> dict[str, dict]:
    """schema id -> {path, keys: {name: {type, default, summary}}} from installed XML."""
    out: dict[str, dict] = {}
    for d in SCHEMA_DIRS:
        for f in glob.glob(os.path.join(d, "*.gschema.xml")):
            try:
                root = ET.parse(f).getroot()
            except (ET.ParseError, OSError):
                continue
            for s in root.iter("schema"):
                keys = {}
                for k in s.iter("key"):
                    keys[k.get("name")] = {
                        "type": k.get("type") or ("enum" if k.get("enum") else None),
                        "default": (k.findtext("default") or "").strip(),
                        "summary": " ".join((k.findtext("summary") or "").split())}
                out.setdefault(s.get("id"), {"path": s.get("path"), "keys": keys})
    return out


def dconf_path(schema: str, key: str) -> str | None:
    if ":" in schema:  # relocatable: schema:/path/
        return schema.split(":", 1)[1].rstrip("/") + "/" + key
    path = (schema_xml().get(schema) or {}).get("path")
    return path + key if path else None


def is_user_set(schema: str, key: str) -> bool | None:
    """True if dconf stores a value, False if at default, None if unknown."""
    path = dconf_path(schema, key)
    if not path:
        return None
    r = subprocess.run(["dconf", "read", path], capture_output=True, text=True, timeout=10)
    return bool(r.stdout.strip()) if r.returncode == 0 else None


def undo_command(schema: str, key: str) -> list[str]:
    if is_user_set(schema, key) is False:
        return ["gsettings", "reset", schema, key]
    return ["gsettings", "set", schema, key, get(schema, key)]


def snapshot(changes: list[tuple[str, str]], reason: str):
    """Snapshot (no files) whose undo puts each (schema, key) back."""
    return snapshots.take([], reason, reapply=[undo_command(s, k) for s, k in changes])


# -- tools ---------------------------------------------------------------------------
def get_setting(schema: str, key: str) -> str:
    policy.require("read")
    return get(schema, key)


def list_settings(schema: str | None = None, search: str | None = None) -> dict:
    policy.require("read")
    if not schema:
        names = schemas()
        if search:
            names = [n for n in names if search.lower() in n.lower()]
        return {"schemas": names}
    keys = list_keys(schema)
    info = (schema_xml().get(schema.split(":")[0]) or {}).get("keys", {})
    rows = {k: {"value": v, "summary": info.get(k, {}).get("summary") or None} for k, v in keys.items()}
    if search:
        q = search.lower()
        rows = {k: r for k, r in rows.items() if q in k.lower() or q in (r["summary"] or "").lower()}
    return {"schema": schema, "keys": rows}


def set_setting(schema: str, key: str, value: str, dry_run: bool = True) -> str:
    policy.require("write")
    old = get(schema, key)
    if dry_run:
        return (f"[dry run] {schema} {key}: {old} -> {value} (allowed: {value_range(schema, key)!r}). "
                "Call again with dry_run=false.")
    snap = snapshot([(schema, key)], f"gsettings {schema} {key}")
    try:
        set_raw(schema, key, value)
    except GSettingsError:
        import shutil
        shutil.rmtree(snap, ignore_errors=True)
        raise
    return f"{schema} {key}: {old} -> {get(schema, key)} (snapshot {snap.name}; undo_last to revert)"
