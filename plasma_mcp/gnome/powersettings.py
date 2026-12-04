"""GNOME idle power settings through gsettings: screen blank (org.gnome.desktop.session
idle-delay, shared by AC and battery), dimming (plugins.power idle-dim), automatic suspend
per power source (sleep-inactive-{ac,battery}-{timeout,type}) and the screen lock
(org.gnome.desktop.screensaver lock-enabled / lock-delay, seconds after the screen blanks)."""
from __future__ import annotations

from .. import policy, snapshots
from . import gsettings as gs

SESSION = "org.gnome.desktop.session"
POWER = "org.gnome.settings-daemon.plugins.power"
SAVER = "org.gnome.desktop.screensaver"
PROFILES = ("ac", "battery")
SUSPEND_ACTIONS = ("suspend", "hibernate", "shutdown", "logout", "interactive")
MAX_MINUTES = 24 * 60


def _num(v: str) -> int:
    return int(v.split()[-1])  # "uint32 300" / "1200"


def _str(v: str) -> str:
    return v.strip("'")


def _minutes(sec: int) -> float:
    m = sec / 60
    return int(m) if m == int(m) else round(m, 2)


def _profile(p: str) -> dict:
    kind = _str(gs.get(POWER, f"sleep-inactive-{p}-type"))
    sec = _num(gs.get(POWER, f"sleep-inactive-{p}-timeout"))
    on = kind not in ("nothing", "blank") and sec > 0
    return {"suspend_minutes": _minutes(sec) if on else 0, "suspend_action": kind if on else "none"}


def _state() -> dict:
    return {"display": {"screen_off_minutes": _minutes(_num(gs.get(SESSION, "idle-delay"))),
                        "dim": gs.get(POWER, "idle-dim") == "true"},
            "profiles": {p: _profile(p) for p in PROFILES},
            "lock": {"auto_lock": gs.get(SAVER, "lock-enabled") == "true",
                     "lock_delay_seconds": _num(gs.get(SAVER, "lock-delay"))}}


async def get_power_settings() -> dict:
    policy.require("read")
    return {**_state(), "note": "0 minutes = off. The screen locks lock_delay_seconds after it "
                                "blanks (screen_off_minutes)."}


def _sec(name: str, minutes: float) -> int:
    if not 0 <= minutes <= MAX_MINUTES:
        raise ValueError(f"{name} must be 0 (off) to {MAX_MINUTES} minutes")
    return round(minutes * 60)


def plan(profile: str, screen_off_minutes, dim, suspend_minutes, suspend_action, auto_lock,
         lock_delay_seconds) -> dict[tuple[str, str], str]:
    if profile not in PROFILES:
        raise ValueError(f"profile must be one of {list(PROFILES)} on GNOME")
    want: dict[tuple[str, str], str] = {}
    if screen_off_minutes is not None:
        want[(SESSION, "idle-delay")] = f"uint32 {_sec('screen_off_minutes', screen_off_minutes)}"
    if dim is not None:
        want[(POWER, "idle-dim")] = "true" if dim else "false"
    if suspend_action is not None and suspend_action not in SUSPEND_ACTIONS:
        raise ValueError(f"suspend_action must be one of {list(SUSPEND_ACTIONS)}")
    kind_key = (POWER, f"sleep-inactive-{profile}-type")
    if suspend_minutes is not None:
        sec = _sec("suspend_minutes", suspend_minutes)
        if sec:
            want[(POWER, f"sleep-inactive-{profile}-timeout")] = str(sec)
            current = _str(gs.get(*kind_key))
            kind = suspend_action or (current if current not in ("nothing", "blank") else "suspend")
            want[kind_key] = f"'{kind}'"
        else:
            want[kind_key] = "'nothing'"
    elif suspend_action is not None:
        want[kind_key] = f"'{suspend_action}'"
    if auto_lock is not None:
        want[(SAVER, "lock-enabled")] = "true" if auto_lock else "false"
    if lock_delay_seconds is not None:
        if not 0 <= lock_delay_seconds <= 3600:
            raise ValueError("lock_delay_seconds must be 0 to 3600")
        want[(SAVER, "lock-delay")] = f"uint32 {int(lock_delay_seconds)}"
    if not want:
        raise ValueError("nothing to change: pass screen_off_minutes, dim, suspend_minutes, "
                         "suspend_action, auto_lock or lock_delay_seconds")
    return want


async def set_power_settings(profile: str = "ac", screen_off_minutes: float | None = None,
                             dim: bool | None = None, suspend_minutes: float | None = None,
                             suspend_action: str | None = None, auto_lock: bool | None = None,
                             lock_delay_seconds: int | None = None, dry_run: bool = True) -> dict:
    policy.require("write")
    want = plan(profile, screen_off_minutes, dim, suspend_minutes, suspend_action, auto_lock,
                lock_delay_seconds)
    old = {k: gs.get(*k) for k in want}
    changes = {k: v for k, v in want.items() if old[k] != v and
               not (v.startswith("uint32 ") and _num(old[k]) == _num(v))}
    before = _state()
    if not changes:
        return {"unchanged": True, **before}
    if dry_run:
        return {"dry_run": True, "before": before,
                "changes": {f"{s} {k}": [old[(s, k)], v] for (s, k), v in changes.items()}}
    snap = gs.snapshot(list(changes), "power settings " + ", ".join(k for _, k in changes))
    try:
        for (s, k), v in changes.items():
            gs.set_raw(s, k, v)
    except gs.GSettingsError:
        snapshots.restore(snap)
        raise
    return {"before": before, "after": _state(), "note": "undo_last reverts"}
