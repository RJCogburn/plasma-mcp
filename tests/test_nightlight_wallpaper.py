"""Night Light and wallpaper: KDE (kwinrc + KWin D-Bus, plasmashell scripting; faked) and
GNOME (gsettings; faked)."""
import asyncio
import json

import pytest

from plasma_mcp import policy, snapshots, wallpaper_restore
from plasma_mcp.gnome import gsettings as gs
from plasma_mcp.gnome import nightlight as gn
from plasma_mcp.gnome import wallpaper as gw
from plasma_mcp.tools import nightlight as kn
from plasma_mcp.tools import wallpaper as kw


def run(coro):
    return asyncio.run(coro)


def manifests():
    return [json.loads(p.read_text()) for p in sorted(snapshots.STORE.glob("**/manifest.json"))]


@pytest.fixture(autouse=True)
def tiers(monkeypatch, tmp_path):
    monkeypatch.setattr(policy, "tiers", lambda: dict(policy.DEFAULTS))
    monkeypatch.setattr(snapshots, "STORE", tmp_path / "snaps")
    monkeypatch.setattr(snapshots, "CONFIG_HOME", tmp_path / "cfg")
    (tmp_path / "cfg").mkdir()


# -- KDE night light ----------------------------------------------------------------------
@pytest.fixture
def kwinrc(monkeypatch):
    w = {"rc": {"Active": "false"}, "ran": []}
    monkeypatch.setattr(kn, "read_raw", lambda f, g, k: w["rc"].get(k) if f == "kwinrc" else None)

    def fake_run(cmd, **kw):
        w["ran"].append(cmd)
    monkeypatch.setattr(kn.subprocess, "run", fake_run)

    async def props():
        return {"available": True, "enabled": False, "running": False, "inhibited": False, "mode": 1,
                "currentTemperature": 6500, "targetTemperature": 6500, "daylight": True,
                "scheduledTransitionDateTime": 1_800_000_000_000}
    monkeypatch.setattr(kn, "props", props)
    return w


def test_kde_status(kwinrc):
    r = run(kn.night_light_status())
    assert r["mode"] == "schedule" and r["night_temperature"] == 4500 and r["enabled"] is False
    assert r["next_transition"].startswith("2027-01-15")
    assert r["schedule"] == {"source": "location", "automatic_location": True}


def test_kde_set_dry_run_and_apply(kwinrc):
    r = run(kn.set_night_light(enabled=True, mode="constant", temperature=4000))
    assert r == {"dry_run": True, "changes": {"Active": ["false", "true"], "Mode": ["DarkLight", "Constant"],
                                              "NightTemperature": ["4500", "4000"]}}
    assert kwinrc["ran"] == []
    run(kn.set_night_light(enabled=True, temperature=4000, dry_run=False))
    assert kwinrc["ran"] == [kn.write_command("Active", "true"), kn.write_command("NightTemperature", "4000")]
    # undo writes the old value back (with --notify) or deletes a key that wasn't there
    assert manifests()[0]["reapply"] == [kn.write_command("Active", "false"),
                                         kn.write_command("NightTemperature", None)]
    assert kn.write_command("Mode", None)[-1] == "--delete"


def test_kde_set_validation(kwinrc):
    with pytest.raises(ValueError, match="1000-6500"):
        run(kn.set_night_light(temperature=9000))
    with pytest.raises(ValueError, match="mode"):
        run(kn.set_night_light(mode="sunset"))
    with pytest.raises(ValueError, match="nothing to change"):
        run(kn.set_night_light())
    assert run(kn.set_night_light(enabled=False, dry_run=False))["note"].startswith("already")
    assert manifests() == []


# -- GNOME night light --------------------------------------------------------------------
@pytest.fixture
def gsettings(monkeypatch):
    w = {(gn.SCHEMA, "night-light-enabled"): "false", (gn.SCHEMA, "night-light-temperature"): "uint32 2700",
         (gn.SCHEMA, "night-light-schedule-automatic"): "true",
         (gn.SCHEMA, "night-light-schedule-from"): "20.0", (gn.SCHEMA, "night-light-schedule-to"): "6.0",
         (gw.SCHEMA, "picture-uri"): "'file:///usr/share/backgrounds/a.jxl'",
         (gw.SCHEMA, "picture-uri-dark"): "'file:///usr/share/backgrounds/a-d.jxl'",
         (gw.SCHEMA, "picture-options"): "'zoom'", (gw.SCHEMA, "primary-color"): "'#023c88'"}
    monkeypatch.setattr(gs, "get", lambda s, k: w[(s, k)])
    monkeypatch.setattr(gs, "set_raw", lambda s, k, v: w.__setitem__((s, k), v))
    monkeypatch.setattr(gs, "undo_command", lambda s, k: ["gsettings", "set", s, k, w[(s, k)]])

    async def props():
        return {"NightLightActive": False, "Temperature": 6500, "DisabledUntilTomorrow": False,
                "Sunrise": 7.25, "Sunset": 16.5}
    monkeypatch.setattr(gn, "props", props)
    return w


def test_gnome_night_light(gsettings):
    r = run(gn.night_light_status())
    assert r["temperature"] == 2700 and r["schedule"] == "automatic"
    assert (r["sunset"], r["sunrise"]) == ("16:30", "07:15")
    p = run(gn.set_night_light(schedule="manual", from_hour=21.5, to_hour=6, temperature=3000))
    assert set(p["changes"]) == {"night-light-schedule-automatic", "night-light-schedule-from",
                                 "night-light-temperature"}  # to_hour 6 == 6.0: unchanged
    run(gn.set_night_light(enabled=True, schedule="manual", from_hour=21.5, dry_run=False))
    assert gsettings[(gn.SCHEMA, "night-light-schedule-from")] == "21.5"
    assert [c[3] for c in manifests()[0]["reapply"]] == ["night-light-enabled",
                                                         "night-light-schedule-automatic",
                                                         "night-light-schedule-from"]
    assert run(gn.night_light_status())["from_time"] == "21:30"
    with pytest.raises(ValueError, match="hour"):
        run(gn.set_night_light(from_hour=24))


# -- wallpapers ---------------------------------------------------------------------------
@pytest.fixture
def walls(monkeypatch, tmp_path):
    data = tmp_path / "share"
    pkg = data / "wallpapers" / "Next"
    (pkg / "contents" / "images").mkdir(parents=True)
    (pkg / "metadata.json").write_text(json.dumps({"KPlugin": {"Name": "Hanabi"}}))
    (pkg / "contents" / "images" / "1920x1080.png").write_bytes(b"x" * 10)
    (pkg / "contents" / "images" / "5120x2880.png").write_bytes(b"x" * 99)
    (data / "backgrounds" / "gnome").mkdir(parents=True)
    (data / "backgrounds" / "gnome" / "blobs-l.svg").write_text("<svg/>")
    (data / "backgrounds" / "notes.txt").write_text("no")
    monkeypatch.setenv("XDG_DATA_HOME", str(data))
    monkeypatch.setenv("XDG_DATA_DIRS", str(tmp_path / "none"))
    return data


def test_list_and_resolve(walls):
    r = kw.list_wallpapers()
    assert [(w["name"], w["kind"]) for w in r["wallpapers"]] == [("Hanabi", "package"), ("blobs-l", "image")]
    assert kw.list_wallpapers("hana")["total"] == 1
    assert kw.resolve("Hanabi") == (walls / "wallpapers" / "Next", "package")
    assert kw.resolve("next")[1] == "package"  # folder name works too
    img = walls / "backgrounds" / "gnome" / "blobs-l.svg"
    assert kw.resolve(img.as_uri()) == (img, "image")
    with pytest.raises(ValueError, match="no image file"):
        kw.resolve("Nope")
    with pytest.raises(ValueError, match="usable"):
        kw.resolve(str(walls / "backgrounds" / "notes.txt"))
    assert kw.package_image(walls / "wallpapers" / "Next").name == "5120x2880.png"


@pytest.fixture
def plasma(monkeypatch):
    w = {"desks": [{"id": 7, "screen": 0, "plugin": "org.kde.image", "config": {"Image": "file:///old.png"}},
                   {"id": 8, "screen": 1, "plugin": "org.kde.color", "config": {"Color": "0,0,0"}}],
         "sets": []}

    async def run_js(body, **args):
        if body is kw.GET_JS:
            return w["desks"]
        w["sets"].append(args)
        return [7]
    monkeypatch.setattr(kw.shell, "run", run_js)
    return w


def test_kde_get_and_set(plasma, walls):
    r = run(kw.get_wallpaper())
    assert r["desktops"][0] == {"screen": 0, "plugin": "org.kde.image", "image": "/old.png", "fill": "crop"}
    assert r["desktops"][1]["settings"] == {"Color": "0,0,0"}
    d = run(kw.set_wallpaper("Hanabi", screen=1, fill="fit"))
    assert d["dry_run"] and d["screens"] == [1] and plasma["sets"] == []
    run(kw.set_wallpaper("Hanabi", fill="fit", dry_run=False))
    assert plasma["sets"] == [{"url": (walls / "wallpapers" / "Next").as_uri(), "screen": None, "fill": 1}]
    assert manifests()[0]["reapply"] == [kw.restore_command([{**d, "reset_fill": True} for d in plasma["desks"]])]
    with pytest.raises(ValueError, match="no desktop on screen 5"):
        run(kw.set_wallpaper("Hanabi", screen=5))


def test_wallpaper_restore_passes_desks(monkeypatch):
    seen = {}
    monkeypatch.setattr(wallpaper_restore.shell, "run_sync", lambda body, **a: seen.update(a))
    wallpaper_restore.main([{"id": 1}])
    assert seen == {"desks": [{"id": 1}]}


def test_gnome_wallpaper(gsettings, walls):
    assert run(gw.get_wallpaper()) == {"image": "/usr/share/backgrounds/a.jxl",
                                       "image_dark": "/usr/share/backgrounds/a-d.jxl",
                                       "fill": "crop", "color": "#023c88"}
    run(gw.set_wallpaper("Hanabi", fill="span", dry_run=False))  # package -> its largest image
    uri = (walls / "wallpapers" / "Next" / "contents" / "images" / "5120x2880.png").as_uri()
    assert gsettings[(gw.SCHEMA, "picture-uri")] == gsettings[(gw.SCHEMA, "picture-uri-dark")] == json.dumps(uri)
    assert gsettings[(gw.SCHEMA, "picture-options")] == '"spanned"'
    assert len(manifests()[0]["reapply"]) == 3
    with pytest.raises(ValueError, match="one background"):
        run(gw.set_wallpaper("Hanabi", screen=0))
