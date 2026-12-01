"""list_displays / set_display: KDE (kscreen-doctor) and GNOME (Mutter DisplayConfig)."""
import asyncio
import json

import pytest
from dbus_next import MessageType, Variant

from plasma_mcp import display_restore, policy, snapshots
from plasma_mcp.gnome import displays as gd
from plasma_mcp.tools import displays as kd


def run(coro):
    return asyncio.run(coro)


def mode(i, w, h, r):
    return {"id": str(i), "name": f"{w}x{h}@{round(r)}", "refreshRate": r,
            "size": {"width": w, "height": h}}


KSCREEN = {"outputs": [
    {"name": "HDMI-A-3", "connected": True, "enabled": True, "priority": 2, "scale": 1.25,
     "rotation": 1, "pos": {"x": 3840, "y": 1008}, "currentModeId": "5", "preferredModes": ["1"],
     "hdr": True, "brightness": 0.84,
     "modes": [mode(1, 3440, 1440, 59.97), mode(5, 3440, 1440, 99.98), mode(10, 1920, 1080, 119.88)]},
    {"name": "HDMI-A-1", "connected": True, "enabled": True, "priority": 1, "scale": 1,
     "rotation": 2, "pos": {"x": 0, "y": 0}, "currentModeId": "47", "preferredModes": ["47"],
     "hdr": False, "brightness": 0.95,
     "modes": [mode(47, 3840, 2160, 60), mode(48, 3840, 2160, 119.88), mode(49, 3840, 2160, 60.0)]},
    {"name": "DP-9", "connected": False, "modes": []},
]}


@pytest.fixture
def kde(monkeypatch, tmp_path):
    calls = []

    async def doctor(*args):
        calls.append(list(args))
        return json.dumps(KSCREEN) if args == ("-j",) else ""

    monkeypatch.setattr(kd, "_doctor", doctor)
    monkeypatch.setattr(policy, "tiers", lambda: dict(policy.DEFAULTS))
    monkeypatch.setattr(snapshots, "STORE", tmp_path / "snaps")
    return calls


def test_parse_and_public():
    a, b = kd.parse(KSCREEN)
    assert kd.public(a) == {
        "name": "HDMI-A-3", "enabled": True, "primary": False, "scale": 1.25, "rotation": "normal",
        "mode": "3440x1440@100", "refresh": 99.98, "hdr": True,
        "geometry": {"x": 3840, "y": 1008, "width": 2752, "height": 1152},
        "modes": ["3440x1440@100", "3440x1440@60", "1920x1080@120"]}
    assert b["primary"] and b["brightness"] == 95 and b["rotation"] == "left"
    assert b["geometry"] == {"x": 0, "y": 0, "width": 2160, "height": 3840}  # rotated
    assert kd.public(b)["modes"] == ["3840x2160@120", "3840x2160@60"]  # duplicates merged


def test_match_mode():
    _, b = kd.parse(KSCREEN)
    assert kd.match_mode(b, "3840x2160@120") == "48"
    assert kd.match_mode(b, "3840x2160") == "48"
    assert kd.match_mode(b, "preferred") == "47"
    with pytest.raises(ValueError, match="no mode"):
        kd.match_mode(b, "1920x1080@60")
    with pytest.raises(ValueError, match="look like"):
        kd.match_mode(b, "big")


def test_build_args_and_guards():
    ds = kd.parse(KSCREEN)
    a, b = ds
    args, layout = kd.build_args(ds, a, mode="1920x1080", scale=1.5, rotation="right",
                                 position=[3840, 0], primary=True)
    assert args == ["output.HDMI-A-3.mode.10", "output.HDMI-A-3.scale.1.5",
                    "output.HDMI-A-3.rotation.right", "output.HDMI-A-3.position.3840,0",
                    "output.HDMI-A-3.priority.1"] and layout
    assert kd.build_args(ds, b, brightness=40) == (["output.HDMI-A-1.brightness.40"], False)
    for kw, match in [({"brightness": 40}, "HDR"), ({}, "nothing to change"),
                      ({"scale": 9}, "scale"), ({"rotation": "up"}, "rotation")]:
        with pytest.raises(ValueError, match=match):
            kd.build_args(ds, a, **kw)
    with pytest.raises(ValueError, match="another display primary"):
        kd.build_args(ds, b, primary=False)
    assert kd.build_args(ds, a, enabled=False) == (["output.HDMI-A-3.disable"], True)
    with pytest.raises(ValueError, match="only enabled display"):
        kd.build_args([b], b, enabled=False)


def test_layout_args_restore_everything():
    args = kd.layout_args(kd.parse(KSCREEN))
    assert args[:6] == ["output.HDMI-A-3.enable", "output.HDMI-A-3.mode.5", "output.HDMI-A-3.scale.1.25",
                        "output.HDMI-A-3.rotation.none", "output.HDMI-A-3.position.3840,1008",
                        "output.HDMI-A-3.priority.2"]
    assert "output.HDMI-A-1.rotation.left" in args and "output.HDMI-A-1.brightness.95" in args
    assert not any("HDMI-A-3.brightness" in a for a in args)  # HDR: brightness not settable


def test_set_display_dry_run(kde):
    r = run(kd.set_display("HDMI-A-1", mode="3840x2160@120"))
    assert r["would_run"] == ["kscreen-doctor", "output.HDMI-A-1.mode.48"] and r["needs_confirmation"]
    assert kde == [["-j"]]


@pytest.mark.parametrize("answer,reverted", [("kept", False), ("timeout", True), ("reverted", True)])
def test_set_display_confirmation(kde, monkeypatch, answer, reverted):
    asked = []

    async def ask(summary, body, seconds=20):
        asked.append(summary)
        return answer

    monkeypatch.setattr(kd, "ask_keep", ask)
    r = run(kd.set_display("HDMI-A-1", mode="3840x2160@120", dry_run=False))
    assert r["confirmation"] == answer and bool(r.get("reverted")) == reverted
    applied = [c for c in kde if c != ["-j"]]
    assert applied[0] == ["output.HDMI-A-1.mode.48"]
    assert (applied[1:] == [kd.layout_args(kd.parse(KSCREEN))]) == reverted
    manifests = list(snapshots.STORE.glob("**/manifest.json"))
    assert len(manifests) == (0 if reverted else 1)  # a reverted change leaves nothing to undo
    if reverted:
        return
    cmd = json.loads(manifests[0].read_text())["reapply"][0]
    assert cmd[1:3] == ["-m", "plasma_mcp.display_restore"]
    assert json.loads(cmd[3]) == {"desktop": "kde", "layout": kd.layout_args(kd.parse(KSCREEN))}


def test_brightness_needs_no_confirmation(kde, monkeypatch):
    async def ask(*a, **k):
        raise AssertionError("asked")

    monkeypatch.setattr(kd, "ask_keep", ask)
    r = run(kd.set_display("HDMI-A-1", brightness=40, dry_run=False))
    assert "confirmation" not in r and ["output.HDMI-A-1.brightness.40"] in kde


class NotifyBus:
    """Fake session bus: Notify returns id 7 and then emits the given signal."""

    def __init__(self, signal):
        self.signal, self.handlers, self.calls = signal, [], []

    async def connect(self):
        return self

    def add_message_handler(self, h):
        self.handlers.append(h)

    def remove_message_handler(self, h):
        self.handlers.remove(h)

    def disconnect(self):
        pass

    async def call(self, msg):
        import types
        self.calls.append((msg.member, msg.body))
        if msg.member == "Notify" and self.signal:
            member, body = self.signal
            sig = types.SimpleNamespace(message_type=MessageType.SIGNAL, member=member,
                                        interface=kd.NOTIFY[2], body=body)
            asyncio.get_running_loop().call_soon(lambda: [h(sig) for h in self.handlers])
        return types.SimpleNamespace(message_type=MessageType.METHOD_RETURN,
                                     body=[7] if msg.member == "Notify" else [])


@pytest.mark.parametrize("signal,answer", [
    (("ActionInvoked", [7, "keep"]), "kept"), (("ActionInvoked", [7, "revert"]), "reverted"),
    (("NotificationClosed", [7, 2]), "reverted"), (("NotificationClosed", [7, 1]), "timeout"),
    (("ActionInvoked", [8, "keep"]), "timeout"), (None, "timeout")])
def test_ask_keep(monkeypatch, signal, answer):
    bus = NotifyBus(signal)
    monkeypatch.setattr(kd, "MessageBus", lambda: bus)
    assert run(kd.ask_keep("Keep?", "body", seconds=0.2)) == answer
    notify = next(b for m, b in bus.calls if m == "Notify")
    assert notify[5] == ["keep", "Keep", "revert", "Revert"] and notify[6]["urgency"].value == 2
    assert bus.calls[-1] == ("CloseNotification", [7])


# --- GNOME ---

def gmode(mid, w, h, r, scales, current=False, preferred=False):
    props = {}
    if current:
        props["is-current"] = Variant("b", True)
    if preferred:
        props["is-preferred"] = Variant("b", True)
    return (mid, w, h, r, 1.0, scales, props)


def gstate(scale=1.0, x=0):
    monitors = [
        (("Virtual-1", "v", "p", "s"), [gmode("1280x800@60", 1280, 800, 60.0, [1.0, 2.0], True, True),
                                        gmode("1024x768@60", 1024, 768, 60.0, [1.0])],
         {"display-name": Variant("s", "Virtual display")}),
        (("Virtual-2", "v", "p", "s"), [gmode("800x600@60", 800, 600, 60.0, [1.0], True)], {}),
    ]
    logical = [(0, 0, scale, 0, True, [("Virtual-1", "v", "p", "s")], {}),
               (x or 1280, 0, 1.0, 1, False, [("Virtual-2", "v", "p", "s")], {})]
    return (5, monitors, logical, {"layout-mode": Variant("u", 1)})


def test_gnome_parse():
    serial, (a, b) = gd.parse(gstate(scale=2.0))
    assert serial == 5
    assert gd.public(a) == {"name": "Virtual-1", "enabled": True, "primary": True, "scale": 2.0,
                            "rotation": "normal", "description": "Virtual display",
                            "mode": "1280x800@60", "refresh": 60.0,
                            "geometry": {"x": 0, "y": 0, "width": 640, "height": 400},
                            "modes": ["1280x800@60", "1024x768@60"]}
    assert b["rotation"] == "left" and b["geometry"]["width"] == 600


def test_gnome_change_validates_scale_and_mode():
    _, ds = gd.parse(gstate())
    new = gd.change(ds, "Virtual-1", scale=2)
    assert new["Virtual-1"]["scale"] == 2.0 and new["Virtual-2"] == gd.layout_of(ds)["Virtual-2"]
    with pytest.raises(ValueError, match="supported"):
        gd.change(ds, "Virtual-1", mode="1024x768", scale=2)
    new = gd.change(ds, "Virtual-2", primary=True, rotation="inverted")
    assert new["Virtual-2"]["primary"] and not new["Virtual-1"]["primary"]
    assert new["Virtual-2"]["transform"] == 2
    with pytest.raises(ValueError, match="brightness"):
        gd.change(ds, "Virtual-1", brightness=10)
    assert gd.change(ds, "Virtual-2", enabled=False)["Virtual-2"]["enabled"] is False


@pytest.fixture
def gnome(monkeypatch, tmp_path):
    state = {"s": gstate(), "applied": [], "revert": False}

    async def call(member, signature="", body=None):
        if member == "GetCurrentState":
            return state["s"]
        state["applied"].append(body)
        if not state["revert"]:
            g = body[2]
            state["s"] = gstate(scale=g[0][2])
        return []

    monkeypatch.setattr(gd, "_call", call)
    monkeypatch.setattr(gd, "CONFIRM_SECONDS", 0)
    monkeypatch.setattr(gd, "POLL", 0.01)
    monkeypatch.setattr(gd, "GRACE", 0.1)
    monkeypatch.setattr(policy, "tiers", lambda: dict(policy.DEFAULTS))
    monkeypatch.setattr(snapshots, "STORE", tmp_path / "snaps")
    return state


def test_gnome_set_display_kept(gnome):
    r = run(gd.set_display("Virtual-1", scale=2.0, dry_run=False))
    assert r["confirmation"] == "kept" and r["display"]["scale"] == 2.0
    serial, method, groups, _ = gnome["applied"][0]
    assert (serial, method) == (5, 2)
    assert groups[0] == [0, 0, 2.0, 0, True, [["Virtual-1", "1280x800@60", {}]]]


def test_gnome_set_display_reverted_by_shell(gnome):
    gnome["revert"] = True  # the shell's dialog timed out: the state never changes
    r = run(gd.set_display("Virtual-1", scale=2.0, dry_run=False))
    assert r["confirmation"] == "reverted" and r["reverted"]
    assert not list(snapshots.STORE.glob("**/manifest.json"))


def test_display_restore_dispatch(monkeypatch):
    got = []

    async def doctor(*args):
        got.append(("kde", args))

    async def apply(layout):
        got.append(("gnome", layout))

    monkeypatch.setattr(kd, "_doctor", doctor)
    monkeypatch.setattr(gd, "apply", apply)
    run(display_restore.restore("kde", ["output.A.enable"]))
    run(display_restore.restore("gnome", {"A": {}}))
    assert got == [("kde", ("output.A.enable",)), ("gnome", {"A": {}})]
