"""KConfig read/write via kreadconfig6 / kwriteconfig6, with dry-run + snapshots."""
from __future__ import annotations

import subprocess

from .. import policy, snapshots


def _group_args(group: str) -> list[str]:
    # "Group/SubGroup" -> --group Group --group SubGroup
    out = []
    for g in group.split("/"):
        out += ["--group", g]
    return out


_ABSENT = "__plasma_mcp_absent__"


def read_raw(file: str, group: str, key: str) -> str | None:
    """The stored value, or None when the key isn't in the file (so undo can delete it)."""
    r = subprocess.run(["kreadconfig6", "--file", file, *_group_args(group), "--key", key,
                        "--default", _ABSENT], capture_output=True, text=True, timeout=10)
    v = r.stdout.rstrip("\n")
    return None if v == _ABSENT else v


def kwrite_command(file: str, group: str, key: str, value: str | None) -> list[str]:
    """kwriteconfig6 with --notify (apps watching the file reload); None deletes the key."""
    cmd = ["kwriteconfig6", "--notify", "--file", file, *_group_args(group), "--key", key]
    return cmd + (["--delete"] if value is None else [value])


def get_setting(file: str, group: str, key: str) -> str:
    policy.require("read")
    r = subprocess.run(["kreadconfig6", "--file", file, *_group_args(group), "--key", key],
                       capture_output=True, text=True, check=True)
    return r.stdout.rstrip("\n")


def set_setting(file: str, group: str, key: str, value: str, dry_run: bool = True) -> str:
    policy.require("write")
    old = get_setting(file, group, key)
    if dry_run:
        return f"[dry run] {file} [{group}] {key}: {old!r} -> {value!r}"
    snap = snapshots.take([file], f"set {file} [{group}] {key}")
    subprocess.run(["kwriteconfig6", "--file", file, *_group_args(group), "--key", key, value],
                   check=True)
    return f"{file} [{group}] {key}: {old!r} -> {value!r} (snapshot {snap.name}; undo_last to revert)"


def undo_last() -> str:
    policy.require("write")
    snap = snapshots.latest()
    if not snap:
        return "nothing to undo"
    import json
    reason = json.loads((snap / "manifest.json").read_text()).get("reason", "")
    restored = snapshots.restore(snap)
    return f"undid '{reason}'" + (f"; restored: {', '.join(restored)}" if restored else "")
