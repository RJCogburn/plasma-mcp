"""Idle power settings (tools/powersettings.py, gnome/powersettings.py) and sleep
inhibition (tools/inhibit.py)."""
import asyncio

import pytest

from plasma_mcp import policy, snapshots
from plasma_mcp.gnome import gsettings as gs
from plasma_mcp.gnome import powersettings as gp
from plasma_mcp.tools import inhibit
from plasma_mcp.tools import powersettings as kp


@pytest.fixture(autouse=True)
def tiers(monkeypatch):
    monkeypatch.setattr(policy, "tiers", lambda: dict(policy.DEFAULTS))


@pytest.fixture
def kde(monkeypatch, tmp_path):
    store = {("powerdevilrc", "AC/SuspendAndShutdown", "AutoSuspendAction"): "0"}
    monkeypatch.setattr(kp.settings, "read_raw", lambda f, g, k: store.get((f, g, k)))
    monkeypatch.setattr(kp, "_auto_suspend_default", lambda: 1)
    ran = []

    def fake_run(cmd, **kw):
        ran.append(cmd)
        if cmd[0] == "kwriteconfig6":
            f, k = cmd[cmd.index("--file") + 1], cmd[cmd.index("--key") + 1]
            groups = [cmd[i + 1] for i, a in enumerate(cmd) if a == "--group"]
            store[(f, "/".join(groups), k)] = cmd[-1]
        return type("R", (), {"returncode": 0, "stdout": ""})()
    monkeypatch.setattr(kp.subprocess, "run", fake_run)
    monkeypatch.setattr(snapshots, "STORE", tmp_path / "snaps")
    monkeypatch.setattr(snapshots, "CONFIG_HOME", tmp_path)
    return {"store": store, "ran": ran}


def test_kde_defaults_and_overrides(kde):
    s = kp.get_power_settings()
    assert s["profiles"]["ac"] == {"dim_minutes": 5, "screen_off_minutes": 10, "suspend_minutes": 0,
                                   "suspend_action": "none"}
    assert s["profiles"]["battery"]["suspend_action"] == "sleep"
    assert s["profiles"]["low_battery"]["screen_off_minutes"] == 2
    assert s["lock"] == {"auto_lock": True, "lock_minutes": 5, "lock_on_resume": True}


def test_kde_plan_and_unchanged(kde):
    r = kp.set_power_settings("ac", screen_off_minutes=10, dim_minutes=5)
    assert r["unchanged"]  # effective defaults already match
    r = kp.set_power_settings("ac", screen_off_minutes=0, suspend_minutes=30)
    assert r["dry_run"] and r["writes"] == [
        "powerdevilrc [AC/Display] TurnOffDisplayWhenIdle=false",
        "powerdevilrc [AC/SuspendAndShutdown] AutoSuspendIdleTimeoutSec=1800",
        "powerdevilrc [AC/SuspendAndShutdown] AutoSuspendAction=1"]  # off before -> sleep
    with pytest.raises(ValueError, match="profile must be"):
        kp.set_power_settings("nope", dim_minutes=1)
    with pytest.raises(ValueError, match="nothing to change"):
        kp.set_power_settings("ac")
    with pytest.raises(ValueError, match="0 \\(off\\) to 1440"):
        kp.set_power_settings("ac", dim_minutes=-1)


def test_kde_apply_reloads_and_undo_reloads(kde):
    r = kp.set_power_settings("battery", suspend_action="hibernate", lock_minutes=7, dry_run=False)
    assert r["after"]["profile"]["suspend_action"] == "hibernate"
    assert r["after"]["lock"]["lock_minutes"] == 7
    assert kp.RELOAD_POWER[0] in kde["ran"] and kp.RELOAD_LOCK[0] in kde["ran"]
    import json
    manifest = json.loads((snapshots.latest() / "manifest.json").read_text())
    assert manifest["after"] == kp.RELOAD_POWER + kp.RELOAD_LOCK
    assert set(manifest["files"]) == {"powerdevilrc", "kscreenlockerrc"}


@pytest.fixture
def gnome(monkeypatch):
    store = {(gp.SESSION, "idle-delay"): "uint32 300", (gp.POWER, "idle-dim"): "true",
             (gp.POWER, "sleep-inactive-ac-timeout"): "900", (gp.POWER, "sleep-inactive-ac-type"): "'nothing'",
             (gp.POWER, "sleep-inactive-battery-timeout"): "900",
             (gp.POWER, "sleep-inactive-battery-type"): "'suspend'",
             (gp.SAVER, "lock-enabled"): "true", (gp.SAVER, "lock-delay"): "uint32 0"}
    monkeypatch.setattr(gs, "get", lambda s, k: store[(s, k)])
    monkeypatch.setattr(gs, "set_raw", lambda s, k, v: store.__setitem__((s, k), v))
    snaps = []
    monkeypatch.setattr(gs, "snapshot", lambda changes, reason: snaps.append(changes))
    return {"store": store, "snaps": snaps}


def test_gnome_state(gnome):
    s = asyncio.run(gp.get_power_settings())
    assert s["display"] == {"screen_off_minutes": 5, "dim": True}
    assert s["profiles"] == {"ac": {"suspend_minutes": 0, "suspend_action": "none"},
                             "battery": {"suspend_minutes": 15, "suspend_action": "suspend"}}
    assert s["lock"] == {"auto_lock": True, "lock_delay_seconds": 0}


def test_gnome_set(gnome):
    assert asyncio.run(gp.set_power_settings("ac", screen_off_minutes=5))["unchanged"]
    plan = asyncio.run(gp.set_power_settings("ac", suspend_minutes=20))
    assert plan["changes"] == {f"{gp.POWER} sleep-inactive-ac-timeout": ["900", "1200"],
                               f"{gp.POWER} sleep-inactive-ac-type": ["'nothing'", "'suspend'"]}
    r = asyncio.run(gp.set_power_settings("battery", suspend_minutes=0, dim=False, dry_run=False))
    assert r["after"]["profiles"]["battery"]["suspend_action"] == "none"
    assert r["after"]["display"]["dim"] is False
    assert set(gnome["snaps"][0]) == {(gp.POWER, "sleep-inactive-battery-type"), (gp.POWER, "idle-dim")}
    with pytest.raises(ValueError, match="on GNOME"):
        asyncio.run(gp.set_power_settings("low_battery", dim=True))


def test_inhibit_kde_hold_release_expire(monkeypatch):
    calls = []

    async def fake_call(dest, path, iface, member, sig="", body=None):
        calls.append((dest, member, body))
        return [len(calls)] if member == "Inhibit" else []
    monkeypatch.setattr(inhibit, "_call", fake_call)
    monkeypatch.setattr(inhibit, "DESKTOP", "kde")

    async def main():
        r = await inhibit.inhibit_sleep(10, "  long\nbuild ", screen=True)
        assert r["inhibiting"]["reason"] == "long build"
        assert [c[0] for c in calls] == ["org.freedesktop.PowerManagement", "org.freedesktop.ScreenSaver"]
        rid = r["inhibiting"]["id"]
        assert [h["id"] for h in inhibit.ours()] == [rid]
        await inhibit.release_inhibit(rid)
        assert [c[1] for c in calls[2:]] == ["UnInhibit", "UnInhibit"] and inhibit.ours() == []
        with pytest.raises(ValueError, match="no inhibition"):
            await inhibit.release_inhibit(rid)
        await inhibit.inhibit_sleep(0.001)  # 60 ms
        await asyncio.sleep(0.2)
        assert inhibit.ours() == [] and calls[-1][1] == "UnInhibit"
        with pytest.raises(ValueError, match="minutes"):
            await inhibit.inhibit_sleep(0)
    asyncio.run(main())


def test_inhibit_gnome_flags(monkeypatch):
    calls = []

    async def fake_call(dest, path, iface, member, sig="", body=None):
        calls.append((member, body))
        return [7]
    monkeypatch.setattr(inhibit, "_call", fake_call)
    monkeypatch.setattr(inhibit, "DESKTOP", "gnome")

    async def main():
        await inhibit.inhibit_sleep(5, "x", screen=True)
        assert calls[0] == ("Inhibit", ["plasma-mcp", 0, "x", 12])
        await inhibit.release_inhibit()
        assert calls[-1] == ("Uninhibit", [7])
    asyncio.run(main())
