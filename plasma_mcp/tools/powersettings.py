"""KDE idle power settings: dim / screen off / auto suspend per power profile (powerdevilrc
[AC|Battery|LowBattery][Display|SuspendAndShutdown]) and the screen locker (kscreenlockerrc
[Daemon]). Absent keys use defaults computed in powerdevil's code (Plasma 6.8
daemon/powerdevilsettingsdefaults.cpp, non-mobile values), mirrored here.

After a write PowerDevil is told to reparse its config and the screen locker to reconfigure;
undo runs the same calls after copying the files back."""
from __future__ import annotations

import subprocess

from .. import policy, snapshots
from . import settings

PROFILES = {"ac": "AC", "battery": "Battery", "low_battery": "LowBattery"}
DIM_DEFAULT = {"AC": 300, "Battery": 120, "LowBattery": 60}
OFF_DEFAULT = {"AC": 600, "Battery": 300, "LowBattery": 120}
SUSPEND_DEFAULT = {"AC": 900, "Battery": 600, "LowBattery": 300}
ACTIONS = {0: "none", 1: "sleep", 2: "hibernate", 8: "shutdown", 16: "logout_dialog", 32: "lock",
           64: "screen_off"}
SUSPEND_ACTIONS = {"sleep": 1, "hibernate": 2, "shutdown": 8, "lock": 32}
LOCK_DEFAULTS = {"Autolock": "true", "Timeout": "5", "LockOnResume": "true"}
MAX_MINUTES = 24 * 60

PD = ["busctl", "--user", "call", "org.kde.Solid.PowerManagement", "/org/kde/Solid/PowerManagement",
      "org.kde.Solid.PowerManagement"]
RELOAD_POWER = [PD + ["reparseConfiguration"], PD + ["refreshStatus"]]
RELOAD_LOCK = [["busctl", "--user", "call", "org.freedesktop.ScreenSaver", "/ScreenSaver",
                "org.kde.screensaver", "configure"]]


def _run(cmd: list[str], timeout: int = 10) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def _auto_suspend_default() -> int:
    """powerdevil: Sleep when the machine can suspend and isn't a VM, else no action."""
    try:
        if _run(["systemd-detect-virt", "--vm", "--quiet"]).returncode == 0:
            return 0
        r = _run(["busctl", "call", "org.freedesktop.login1", "/org/freedesktop/login1",
                  "org.freedesktop.login1.Manager", "CanSuspend"])
        return 1 if r.stdout.split()[-1:] == ['"yes"'] else 0
    except (OSError, subprocess.TimeoutExpired):
        return 0


def _read(group: str, key: str, default: str) -> str:
    v = settings.read_raw("powerdevilrc", group, key)
    return default if v is None else v


def _minutes(sec: str) -> float:
    m = int(sec) / 60
    return int(m) if m == int(m) else round(m, 2)


def _bool(v: str) -> bool:
    return v.strip().lower() == "true"


def active_profile() -> str | None:
    try:
        r = _run(PD + ["currentProfile"])
    except (OSError, subprocess.TimeoutExpired):
        return None
    name = r.stdout.split('"')[1] if r.returncode == 0 and '"' in r.stdout else None
    return next((k for k, v in PROFILES.items() if v == name), name)


def profile_state(group: str, suspend_default: int) -> dict:
    dim = _bool(_read(f"{group}/Display", "DimDisplayWhenIdle", "true"))
    off = _bool(_read(f"{group}/Display", "TurnOffDisplayWhenIdle", "true"))
    action = int(_read(f"{group}/SuspendAndShutdown", "AutoSuspendAction", str(suspend_default)))
    return {
        "dim_minutes": _minutes(_read(f"{group}/Display", "DimDisplayIdleTimeoutSec",
                                      str(DIM_DEFAULT[group]))) if dim else 0,
        "screen_off_minutes": _minutes(_read(f"{group}/Display", "TurnOffDisplayIdleTimeoutSec",
                                             str(OFF_DEFAULT[group]))) if off else 0,
        "suspend_minutes": _minutes(_read(f"{group}/SuspendAndShutdown", "AutoSuspendIdleTimeoutSec",
                                          str(SUSPEND_DEFAULT[group]))) if action else 0,
        "suspend_action": ACTIONS.get(action, str(action)),
    }


def lock_state() -> dict:
    r = {k: settings.read_raw("kscreenlockerrc", "Daemon", k) or d for k, d in LOCK_DEFAULTS.items()}
    t = float(r["Timeout"])
    return {"auto_lock": _bool(r["Autolock"]), "lock_minutes": int(t) if t == int(t) else t,
            "lock_on_resume": _bool(r["LockOnResume"])}


def get_power_settings() -> dict:
    policy.require("read")
    suspend_default = _auto_suspend_default()
    return {"active_profile": active_profile(),
            "profiles": {k: profile_state(g, suspend_default) for k, g in PROFILES.items()},
            "lock": lock_state(),
            "note": "0 minutes = off. Battery profiles apply only on battery power."}


def _sec(name: str, minutes: float) -> int:
    if not 0 <= minutes <= MAX_MINUTES:
        raise ValueError(f"{name} must be 0 (off) to {MAX_MINUTES} minutes")
    return round(minutes * 60)


def plan(profile: str, dim_minutes, screen_off_minutes, suspend_minutes, suspend_action,
         auto_lock, lock_minutes, lock_on_resume) -> list[tuple[str, str, str, str]]:
    """(file, group, key, new value) writes, before dropping ones that are already so."""
    if profile not in PROFILES:
        raise ValueError(f"profile must be one of {list(PROFILES)}")
    g = PROFILES[profile]
    w: list[tuple[str, str, str, str]] = []
    for minutes, when, key in ((dim_minutes, "DimDisplayWhenIdle", "DimDisplayIdleTimeoutSec"),
                               (screen_off_minutes, "TurnOffDisplayWhenIdle", "TurnOffDisplayIdleTimeoutSec")):
        if minutes is not None:
            sec = _sec(key, minutes)
            w.append(("powerdevilrc", f"{g}/Display", when, "true" if sec else "false"))
            if sec:
                w.append(("powerdevilrc", f"{g}/Display", key, str(sec)))
    if suspend_action is not None and suspend_action not in SUSPEND_ACTIONS:
        raise ValueError(f"suspend_action must be one of {list(SUSPEND_ACTIONS)}")
    grp = f"{g}/SuspendAndShutdown"
    if suspend_minutes is not None:
        sec = _sec("suspend_minutes", suspend_minutes)
        if sec:
            w.append(("powerdevilrc", grp, "AutoSuspendIdleTimeoutSec", str(sec)))
            current = int(_read(grp, "AutoSuspendAction", str(_auto_suspend_default())))
            action = SUSPEND_ACTIONS[suspend_action] if suspend_action else (current or 1)
            w.append(("powerdevilrc", grp, "AutoSuspendAction", str(action)))
        else:
            w.append(("powerdevilrc", grp, "AutoSuspendAction", "0"))
    elif suspend_action is not None:
        w.append(("powerdevilrc", grp, "AutoSuspendAction", str(SUSPEND_ACTIONS[suspend_action])))
    if auto_lock is not None:
        w.append(("kscreenlockerrc", "Daemon", "Autolock", "true" if auto_lock else "false"))
    if lock_minutes is not None:
        if not 1 <= lock_minutes <= MAX_MINUTES:
            raise ValueError(f"lock_minutes must be 1 to {MAX_MINUTES}")
        w.append(("kscreenlockerrc", "Daemon", "Timeout", str(int(lock_minutes))))
    if lock_on_resume is not None:
        w.append(("kscreenlockerrc", "Daemon", "LockOnResume", "true" if lock_on_resume else "false"))
    if not w:
        raise ValueError("nothing to change: pass dim_minutes, screen_off_minutes, suspend_minutes, "
                         "suspend_action, auto_lock, lock_minutes or lock_on_resume")
    return w


def _default(file: str, group: str, key: str) -> str:
    if file == "kscreenlockerrc":
        return LOCK_DEFAULTS[key]
    profile = group.split("/")[0]
    return {"DimDisplayWhenIdle": "true", "TurnOffDisplayWhenIdle": "true",
            "DimDisplayIdleTimeoutSec": str(DIM_DEFAULT[profile]),
            "TurnOffDisplayIdleTimeoutSec": str(OFF_DEFAULT[profile]),
            "AutoSuspendIdleTimeoutSec": str(SUSPEND_DEFAULT[profile])}.get(key) or \
        str(_auto_suspend_default())


def _current(file: str, group: str, key: str) -> str:
    v = settings.read_raw(file, group, key)
    return _default(file, group, key) if v is None else v


def _state(profile: str) -> dict:
    return {"profile": profile_state(PROFILES[profile], _auto_suspend_default()), "lock": lock_state()}


def set_power_settings(profile: str = "ac", dim_minutes: float | None = None,
                       screen_off_minutes: float | None = None, suspend_minutes: float | None = None,
                       suspend_action: str | None = None, auto_lock: bool | None = None,
                       lock_minutes: float | None = None, lock_on_resume: bool | None = None,
                       dry_run: bool = True) -> dict:
    policy.require("write")
    writes = plan(profile, dim_minutes, screen_off_minutes, suspend_minutes, suspend_action,
                  auto_lock, lock_minutes, lock_on_resume)
    writes = [(f, g, k, v) for f, g, k, v in writes if _current(f, g, k) != v]
    before = _state(profile)
    if not writes:
        return {"unchanged": True, **before}
    if dry_run:
        return {"dry_run": True, "profile": profile, "before": before,
                "writes": [f"{f} [{g}] {k}={v}" for f, g, k, v in writes]}
    files = sorted({f for f, *_ in writes})
    after = (RELOAD_POWER if "powerdevilrc" in files else []) + \
        (RELOAD_LOCK if "kscreenlockerrc" in files else [])
    snap = snapshots.take(files, f"power settings ({profile})", after=after)
    for f, g, k, v in writes:
        subprocess.run(settings.kwrite_command(f, g, k, v), check=True, timeout=10)
    failed = [" ".join(c[-1:]) for c in after if _run(c).returncode != 0]
    out = {"profile": profile, "before": before, "after": _state(profile), "snapshot": snap.name,
           "note": "undo_last reverts"}
    if failed:
        out["warning"] = f"reload call failed ({', '.join(failed)}); applies after re-login"
    return out
