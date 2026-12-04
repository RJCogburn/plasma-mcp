"""System fonts (tools/fonts.py KDE, gnome/fonts.py)."""
import json

import pytest

from plasma_mcp import policy, snapshots
from plasma_mcp.gnome import fonts as gf
from plasma_mcp.gnome import gsettings as gs
from plasma_mcp.tools import fonts as kf

FAMILIES = {"fira sans": "Fira Sans", "hack": "Hack", "inter": "Inter", "dejavu sans mono": "DejaVu Sans Mono"}


@pytest.fixture(autouse=True)
def base(monkeypatch):
    monkeypatch.setattr(policy, "tiers", lambda: dict(policy.DEFAULTS))
    monkeypatch.setattr(kf, "families", lambda: FAMILIES)


@pytest.fixture
def kde(monkeypatch, tmp_path):
    store = {("kdeglobals", "General", "font"): "Fira Sans,10,-1,5,400,0,0,0,0,0,0,0,0,0,0,1",
             ("kdeglobals", "WM", "activeFont"): "Fira Sans,11,-1,5,400,0,0,0,0,0,0,0,0,0,0,1,Regular"}
    monkeypatch.setattr(kf, "read_raw", lambda f, g, k: store.get((f, g, k)))
    ran = []

    def fake_run(cmd, **kw):
        ran.append(cmd)
        if cmd[0] == "kwriteconfig6":
            store[(cmd[cmd.index("--file") + 1], cmd[cmd.index("--group") + 1], cmd[cmd.index("--key") + 1])] = cmd[-1]
        return type("R", (), {"returncode": 0})()
    monkeypatch.setattr(kf.subprocess, "run", fake_run)
    monkeypatch.setattr(snapshots, "STORE", tmp_path / "snaps")
    monkeypatch.setattr(snapshots, "CONFIG_HOME", tmp_path)
    return {"store": store, "ran": ran}


def test_kde_get(kde):
    f = kf.get_fonts()["fonts"]
    assert f["general"] == {"family": "Fira Sans", "size": 10, "weight": 400, "italic": False}
    assert f["fixed"] == {"family": "Hack", "size": 10, "weight": 400, "italic": False, "style": "Regular",
                          "default": True}
    assert f["window_title"]["style"] == "Regular"


def test_kde_build():
    cur = "Fira Sans,11,-1,5,400,0,0,0,0,0,0,0,0,0,0,1,Regular"
    assert kf.build_qfont(cur, {"size": 10.5}) == "Fira Sans,10.5,-1,5,400,0,0,0,0,0,0,0,0,0,0,1,Regular"
    assert kf.build_qfont(cur, {"weight": 700}) == "Fira Sans,11,-1,5,700,0,0,0,0,0,0,0,0,0,0,1"
    assert kf.build_qfont(cur, kf.split_spec("inter 9")) == "Inter,9,-1,5,400,0,0,0,0,0,0,0,0,0,0,1"
    assert kf.split_spec(12) == {"size": 12}
    with pytest.raises(ValueError, match="did you mean \\['Inter'\\]"):
        kf.build_qfont(cur, {"family": "Intr"})
    for bad, err in (({"size": 2}, "4-72"), ({"weight": 1000}, "100-900"), ({"italic": "yes"}, "true or false")):
        with pytest.raises(ValueError, match=err):
            kf.build_qfont(cur, bad)
    with pytest.raises(ValueError, match="font fields"):
        kf.split_spec({"colour": "red"})


def test_kde_set_and_undo(kde):
    assert kf.set_fonts({"general": "Fira Sans 10"})["unchanged"]
    plan = kf.set_fonts({"general": 11, "fixed": "DejaVu Sans Mono"})
    assert plan["dry_run"] and plan["changes"]["general"]["to"]["size"] == 11
    with pytest.raises(ValueError, match="unknown font roles"):
        kf.set_fonts({"title": 10})
    kf.set_fonts({"general": 11, "fixed": "DejaVu Sans Mono"}, dry_run=False)
    assert kde["store"][("kdeglobals", "General", "font")].startswith("Fira Sans,11,")
    assert kf.REFRESH in kde["ran"] and kf.XWAYLAND in kde["ran"]
    m = json.loads((snapshots.latest() / "manifest.json").read_text())
    assert m["after"] == [kf.REFRESH, kf.XWAYLAND] and m["files"] == {"kdeglobals": False}
    assert m["reapply"][0][-1] == "Fira Sans,10,-1,5,400,0,0,0,0,0,0,0,0,0,0,1"
    assert m["reapply"][1][-1] == "--delete"  # fixed was unset: undo deletes it


@pytest.fixture
def gnome(monkeypatch):
    store = {(gf.IFACE, "font-name"): "'Adwaita Sans 11'", (gf.IFACE, "document-font-name"): "'Adwaita Sans 12'",
             (gf.IFACE, "monospace-font-name"): "'Adwaita Mono 11'", (gf.WM, "titlebar-font"): "'Adwaita Sans Bold 11'",
             (gf.WM, "titlebar-uses-system-font"): "true", (gf.IFACE, "text-scaling-factor"): "1.0",
             (gf.IFACE, "font-antialiasing"): "'grayscale'", (gf.IFACE, "font-hinting"): "'slight'",
             (gf.IFACE, "font-rendering"): "'automatic'"}
    monkeypatch.setattr(gs, "get", lambda s, k: store[(s, k)])
    monkeypatch.setattr(gs, "set_raw", lambda s, k, v: store.__setitem__((s, k), v))
    monkeypatch.setattr(gf, "_has", lambda s, k: True)
    snaps = []
    monkeypatch.setattr(gs, "snapshot", lambda changes, reason: snaps.append(changes))
    monkeypatch.setattr(kf, "families", lambda: {**FAMILIES, "adwaita sans": "Adwaita Sans"})
    return {"store": store, "snaps": snaps}


def test_gnome_get(gnome):
    r = gf.get_fonts()
    assert r["fonts"]["window_title"] == {"family": "Adwaita Sans Bold", "size": 11}
    assert r["rendering"] == {"text_scale": 1.0, "antialiasing": "grayscale", "hinting": "slight",
                              "mode": "automatic"}


def test_gnome_set(gnome):
    assert gf.build_pango("Adwaita Sans Bold 11", "Inter Bold Italic") == "Inter Bold Italic 11"
    assert gf.build_pango("Adwaita Sans 11", 12.5) == "Adwaita Sans 12.5"
    with pytest.raises(ValueError, match="isn't installed"):
        gf.build_pango("Adwaita Sans 11", "Comic Neue 10")
    with pytest.raises(ValueError, match="style in the"):
        gf.build_pango("Adwaita Sans 11", {"weight": 700})
    assert gf.set_fonts(text_scale=1)["unchanged"]
    plan = gf.set_fonts({"window_title": 12}, hinting="full")
    assert plan["changes"] == {
        f"{gf.WM} titlebar-font": ["'Adwaita Sans Bold 11'", "'Adwaita Sans Bold 12'"],
        f"{gf.IFACE} font-hinting": ["'slight'", "'full'"],
        f"{gf.IFACE} font-rendering": ["'automatic'", "'manual'"],
        f"{gf.WM} titlebar-uses-system-font": ["true", "false"]}
    gf.set_fonts({"general": "Inter 10"}, text_scale=1.25, dry_run=False)
    assert gnome["store"][(gf.IFACE, "font-name")] == "'Inter 10'"
    assert set(gnome["snaps"][0]) == {(gf.IFACE, "font-name"), (gf.IFACE, "text-scaling-factor")}
    with pytest.raises(ValueError, match="0.5-3.0"):
        gf.set_fonts(text_scale=5)
    with pytest.raises(ValueError, match="nothing to change"):
        gf.set_fonts()
