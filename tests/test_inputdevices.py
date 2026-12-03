"""Input devices: KDE (KWin InputDevice D-Bus + kcminputrc/kxkbrc; faked) and GNOME (gsettings; faked)."""
import asyncio
import json

import pytest

from plasma_mcp import input_restore, policy, snapshots
from plasma_mcp.gnome import gsettings as gs
from plasma_mcp.gnome import inputdevices as gi
from plasma_mcp.tools import inputdevices as ki


def run(coro):
    return asyncio.run(coro)


def manifests():
    return [json.loads(p.read_text()) for p in sorted(snapshots.STORE.glob("**/manifest.json"))]


@pytest.fixture(autouse=True)
def tiers(monkeypatch, tmp_path):
    monkeypatch.setattr(policy, "tiers", lambda: {**policy.DEFAULTS, "dangerous": True})
    monkeypatch.setattr(snapshots, "STORE", tmp_path / "snaps")
    monkeypatch.setattr(snapshots, "CONFIG_HOME", tmp_path / "cfg")
    (tmp_path / "cfg").mkdir()


MOUSE = {"sysName": "event3", "name": "G502", "vendor": 1133, "product": 16511, "pointer": True,
         "keyboard": False, "enabled": True, "pointerAcceleration": 0.6, "naturalScroll": False,
         "leftHanded": False, "scrollFactor": 7.0, "middleEmulation": False, "tapToClick": False,
         "tapFingerCount": 0, "disableWhileTyping": False, "supportsPointerAcceleration": True,
         "supportsNaturalScroll": True, "supportsLeftHanded": True, "supportsMiddleEmulation": True,
         "supportsDisableWhileTyping": False, "supportsPointerAccelerationProfileFlat": True,
         "pointerAccelerationProfileFlat": False, "pointerAccelerationProfileAdaptive": True}
PAD = {**MOUSE, "sysName": "event9", "name": "Pad", "product": 1, "touchpad": True, "tapFingerCount": 3,
       "supportsDisableWhileTyping": True, "supportsScrollTwoFinger": True, "supportsScrollEdge": True,
       "scrollTwoFinger": True, "scrollEdge": False}
KBD = {"sysName": "event2", "name": "Board", "keyboard": True, "alphaNumericKeyboard": True,
       "pointer": False, "enabled": True}


@pytest.fixture
def kwin(monkeypatch):
    w = {"devs": [dict(MOUSE), dict(PAD), dict(KBD)], "sets": [], "rc": {}, "ran": [],
         "layouts": [("us", "", "English (US)"), ("de", "nodeadkeys", "German (no dead keys)")], "cur": 0}

    async def devices():
        return [dict(d) for d in w["devs"]]

    async def set_prop(n, prop, sig, val):
        w["sets"].append((n, prop, sig, val))

    async def call(path, iface, member, signature="", body=None, dest=ki.KWIN):
        if member == "getLayoutsList":
            return [w["layouts"]]
        if member == "getLayout":
            return [w["cur"]]
        if member == "setLayout":
            w["cur"] = body[0]
            return [True]
        raise AssertionError(member)
    monkeypatch.setattr(ki, "devices", devices)
    monkeypatch.setattr(ki, "set_prop", set_prop)
    monkeypatch.setattr(ki, "_call", call)
    monkeypatch.setattr(ki, "read_raw", lambda f, g, k: w["rc"].get(k))
    monkeypatch.setattr(ki.subprocess, "run", lambda cmd, **kw: w["ran"].append(cmd))
    return w


def test_kde_list(kwin):
    r = run(ki.list_input_devices())
    mouse, pad = r["pointers"]
    assert mouse["acceleration"] == "adaptive" and "tap_to_click" not in mouse and "scroll_method" not in mouse
    assert pad["kind"] == "touchpad" and pad["tap_to_click"] is False and pad["scroll_method"] == "two_finger"
    assert r["keyboards"] == [{"id": "event2", "name": "Board", "enabled": True}]
    assert r["keyboard"]["repeat_delay_ms"] == 600 and r["keyboard"]["current"] == "English (US)"


def test_kde_set_pointer(kwin):
    d = run(ki.set_pointer("g502", speed=0.2, acceleration="flat"))
    assert d["changes"] == {"pointerAcceleration": [0.6, 0.2], "pointerAccelerationProfileFlat": [False, True]}
    assert kwin["sets"] == []
    run(ki.set_pointer("event3", speed=0.2, acceleration="flat", natural_scroll=False, dry_run=False))
    assert kwin["sets"] == [("event3", "pointerAcceleration", "d", 0.2),
                            ("event3", "pointerAccelerationProfileFlat", "b", True)]
    (cmd,) = manifests()[0]["reapply"]
    op = json.loads(cmd[-1])
    assert (op["vendor"], op["product"], op["name"]) == (1133, 16511, "G502")
    assert op["props"] == {"pointerAcceleration": ["d", 0.6], "pointerAccelerationProfileAdaptive": ["b", True],
                           "pointerAccelerationProfileFlat": ["b", False]}


def test_kde_set_pointer_refusals(kwin):
    with pytest.raises(ValueError, match="doesn't support tap_to_click"):
        run(ki.set_pointer("G502", tap_to_click=True))
    with pytest.raises(ValueError, match="-1"):
        run(ki.set_pointer("G502", speed=2))
    with pytest.raises(ValueError, match="no pointer device"):
        run(ki.set_pointer("Board", speed=0))
    assert run(ki.set_pointer("Pad", scroll_method="two_finger"))["note"].startswith("already")
    d = run(ki.set_pointer("Pad", scroll_method="edge", tap_to_click=True))
    assert set(d["changes"]) == {"scrollEdge", "tapToClick"}


def test_input_restore_sets_true_half_last(kwin, monkeypatch):
    monkeypatch.setattr(input_restore, "inp", ki)
    run(input_restore.main({"vendor": 1133, "product": 16511, "name": "G502",
                            "props": {"pointerAcceleration": ["d", 0.6],
                                      "pointerAccelerationProfileAdaptive": ["b", True],
                                      "pointerAccelerationProfileFlat": ["b", False]}}))
    assert kwin["sets"] == [("event3", "pointerAcceleration", "d", 0.6),
                            ("event3", "pointerAccelerationProfileAdaptive", "b", True)]
    kwin["sets"].clear()
    run(input_restore.main({"vendor": 1, "product": 1, "name": "gone", "props": {"x": ["b", True]}}))
    assert kwin["sets"] == []  # unplugged: nothing to do


def test_kde_keyboard_repeat(kwin):
    assert run(ki.set_keyboard(repeat_delay_ms=400, repeat_rate=30))["changes"] == {
        "RepeatDelay": ["600", "400"], "RepeatRate": ["25", "30"]}
    run(ki.set_keyboard(repeat=False, dry_run=False))
    assert kwin["ran"] == [ki.kwrite_command("kcminputrc", "Keyboard", "KeyRepeat", "nothing")]
    assert manifests()[0]["reapply"] == [ki.kwrite_command("kcminputrc", "Keyboard", "KeyRepeat", None)]
    with pytest.raises(ValueError, match="100-5000"):
        run(ki.set_keyboard(repeat_delay_ms=10))


def test_layout_parsing_and_validation():
    assert ki.parse_layout("de(nodeadkeys)") == ("de", "nodeadkeys") == ki.parse_layout("de+nodeadkeys")
    assert ki.check_layouts(["us", "de(nodeadkeys)"]) == [("us", ""), ("de", "nodeadkeys")]
    with pytest.raises(ValueError, match=r"did you mean: .*de \(German\)"):
        ki.check_layouts(["german"])
    with pytest.raises(ValueError, match="no variant 'nope'"):
        ki.check_layouts(["de(nope)"])
    with pytest.raises(ValueError, match="at least one"):
        ki.check_layouts([])


def test_kde_layouts_and_switch(kwin):
    d = run(ki.set_keyboard_layouts(["us", "fr"]))
    assert d == {"dry_run": True, "from": ["us", "de(nodeadkeys)"], "to": ["us", "fr"]}
    run(ki.set_keyboard_layouts(["us", "fr"], dry_run=False))
    assert ki.kwrite_command("kxkbrc", "Layout", "LayoutList", "us,fr") in kwin["ran"]
    assert kwin["ran"][-1] == ki.RELOAD_LAYOUTS
    m = manifests()[0]
    assert m["files"] == {"kxkbrc": False} and m["after"] == [ki.RELOAD_LAYOUTS]
    assert m["reapply"] == ki.layout_commands([("us", ""), ("de", "nodeadkeys")]) + [ki.RELOAD_LAYOUTS]
    assert m["reapply"][1] == ki.kwrite_command("kxkbrc", "Layout", "LayoutList", "us,de")
    assert run(ki.switch_keyboard_layout("de")) == {"current": "German (no dead keys)", "previous": "English (US)"}
    assert run(ki.switch_keyboard_layout("1"))["current"] == "English (US)"
    with pytest.raises(ValueError, match="no configured layout"):
        run(ki.switch_keyboard_layout("fr"))


def test_layouts_need_dangerous(kwin, monkeypatch):
    monkeypatch.setattr(policy, "tiers", lambda: dict(policy.DEFAULTS))
    with pytest.raises(policy.Denied):
        run(ki.set_keyboard_layouts(["us"]))


# -- GNOME --------------------------------------------------------------------------------
@pytest.fixture
def gnome(monkeypatch):
    P = gi.PERI
    w = {(f"{P}.mouse", "speed"): "0.0", (f"{P}.mouse", "accel-profile"): "'default'",
         (f"{P}.mouse", "natural-scroll"): "false", (f"{P}.mouse", "left-handed"): "false",
         (f"{P}.mouse", "middle-click-emulation"): "false",
         (f"{P}.touchpad", "speed"): "0.0", (f"{P}.touchpad", "accel-profile"): "'default'",
         (f"{P}.touchpad", "natural-scroll"): "true", (f"{P}.touchpad", "left-handed"): "'mouse'",
         (f"{P}.touchpad", "tap-to-click"): "false", (f"{P}.touchpad", "disable-while-typing"): "true",
         (f"{P}.touchpad", "two-finger-scrolling-enabled"): "true",
         (f"{P}.touchpad", "edge-scrolling-enabled"): "false",
         (f"{P}.keyboard", "repeat"): "true", (f"{P}.keyboard", "delay"): "uint32 500",
         (f"{P}.keyboard", "repeat-interval"): "uint32 30",
         (gi.SOURCES, "sources"): "[('xkb', 'us'), ('ibus', 'anthy')]"}

    def get(s, k):
        if (s, k) not in w:
            raise gs.GSettingsError("no key")
        return w[(s, k)]
    monkeypatch.setattr(gs, "get", get)
    monkeypatch.setattr(gs, "set_raw", lambda s, k, v: w.__setitem__((s, k), v))
    monkeypatch.setattr(gs, "undo_command", lambda s, k: ["gsettings", "set", s, k, w[(s, k)]])
    return w


def test_gnome_list(gnome, tmp_path):
    r = run(gi.list_input_devices())
    assert r["settings"]["mouse"]["acceleration"] == "default"
    assert r["settings"]["touchpad"]["scroll_method"] == "two_finger"
    assert r["keyboard"] == {"repeat": True, "repeat_delay_ms": 500, "repeat_rate": 33.3, "layouts": ["us"]}
    f = tmp_path / "devices"
    f.write_text('N: Name="G502"\nH: Handlers=sysrq kbd event3 leds mouse0\n\n'
                 'N: Name="Board"\nH: Handlers=sysrq kbd leds event2\n\nN: Name="Power"\nH: Handlers=kbd event0\n')
    assert gi.proc_devices(str(f)) == {"pointers": ["G502"], "keyboards": ["Board"]}


def test_gnome_set_pointer(gnome):
    d = run(gi.set_pointer("touchpad", speed=0.5, tap_to_click=True, left_handed=True, scroll_method="edge"))
    assert len(d["changes"]) == 5
    run(gi.set_pointer("touchpad", speed=0.5, tap_to_click=True, dry_run=False))
    assert gnome[(f"{gi.PERI}.touchpad", "tap-to-click")] == "true"
    assert len(manifests()[0]["reapply"]) == 2
    with pytest.raises(ValueError, match="isn't a mouse setting"):
        run(gi.set_pointer("mouse", tap_to_click=True))
    with pytest.raises(ValueError, match="'mouse' or 'touchpad'"):
        run(gi.set_pointer("event3", speed=0))
    assert run(gi.set_pointer("mouse", speed=0))["note"].startswith("already")


def test_gnome_keyboard_and_layouts(gnome):
    run(gi.set_keyboard(repeat_delay_ms=300, repeat_rate=40, dry_run=False))
    assert gnome[(f"{gi.PERI}.keyboard", "delay")] == "uint32 300"
    assert gnome[(f"{gi.PERI}.keyboard", "repeat-interval")] == "uint32 25"
    run(gi.set_keyboard_layouts(["us", "de(nodeadkeys)"], dry_run=False))
    assert gnome[(gi.SOURCES, "sources")] == "[('xkb', 'us'), ('xkb', 'de+nodeadkeys'), ('ibus', 'anthy')]"
