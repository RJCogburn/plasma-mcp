"""screenshot (tools/screenshot.py): portal round trip, crop math, rendering, tiers; GNOME screens."""
import asyncio
import types

import pytest
from dbus_next import MessageType, Variant
from PIL import Image as PImage

from plasma_mcp import policy
from plasma_mcp.gnome import windows as gw
from plasma_mcp.tools import screenshot as ss

SCREENS = [{"name": "A", "x": 0, "y": 0, "width": 3840, "height": 2160, "scale": 1},
           {"name": "B", "x": 3840, "y": 1008, "width": 2752, "height": 1152, "scale": 1.25}]


def run(coro):
    return asyncio.run(coro)


class FakeBus:
    unique_name = ":1.42"

    def __init__(self, code=0, results=None, error=None, respond=True):
        self.handlers, self.calls = [], []
        self.code, self.results, self.error, self.respond = code, results, error, respond

    def add_message_handler(self, h):
        self.handlers.append(h)

    def remove_message_handler(self, h):
        self.handlers.remove(h)

    async def call(self, msg):
        self.calls.append((msg.member, msg.path, msg.body))
        if msg.member != "Screenshot":
            return types.SimpleNamespace(message_type=MessageType.METHOD_RETURN, body=[])
        if self.error:
            return types.SimpleNamespace(message_type=MessageType.ERROR, error_name=self.error,
                                         body=["nope"])
        token = msg.body[1]["handle_token"].value
        path = ss.request_path(self.unique_name, token)
        if self.respond:
            signal = types.SimpleNamespace(message_type=MessageType.SIGNAL, member="Response",
                                           path=path, body=[self.code, self.results or {}])
            asyncio.get_running_loop().call_soon(lambda: [h(signal) for h in list(self.handlers)])
        return types.SimpleNamespace(message_type=MessageType.METHOD_RETURN, body=[path])


def test_request_path():
    assert ss.request_path(":1.42", "t") == "/org/freedesktop/portal/desktop/request/1_42/t"


def test_portal_capture_ok_and_options():
    bus = FakeBus(results={"uri": Variant("s", "file:///tmp/My%20Shot.png")})
    assert run(ss.portal_capture(False, bus=bus)).as_posix() == "/tmp/My Shot.png"
    member, _, body = bus.calls[1]
    assert member == "Screenshot" and body[1]["interactive"].value is False
    assert bus.handlers == []


@pytest.mark.parametrize("code,match", [(1, "cancelled"), (2, "refused")])
def test_portal_capture_cancel_and_refuse(code, match):
    with pytest.raises(RuntimeError, match=match):
        run(ss.portal_capture(True, bus=FakeBus(code=code)))


def test_portal_capture_error_reply():
    with pytest.raises(RuntimeError, match="AccessDenied"):
        run(ss.portal_capture(True, bus=FakeBus(error="org.freedesktop.portal.Error.AccessDenied")))


def test_portal_timeout_closes_request(monkeypatch):
    monkeypatch.setattr(ss, "RESPONSE_TIMEOUT", 0.05)
    bus = FakeBus(respond=False)
    with pytest.raises(RuntimeError, match="no answer"):
        run(ss.portal_capture(True, bus=bus))
    assert bus.calls[-1][0] == "Close" and bus.calls[-1][1].endswith(bus.calls[1][2][1]["handle_token"].value)


def test_portal_timeout_before_reply(monkeypatch):
    monkeypatch.setattr(ss, "RESPONSE_TIMEOUT", 0.05)
    bus = FakeBus()

    async def slow(msg):
        if msg.member == "Screenshot":
            await asyncio.sleep(1)
        bus.calls.append((msg.member, msg.path, msg.body))
    bus.call = slow
    with pytest.raises(RuntimeError, match="no answer"):
        run(ss.portal_capture(False, bus=bus))
    assert bus.calls[-1][0] == "Close" and "/request/1_42/plasma_mcp_" in bus.calls[-1][1]


def test_crop_box_mixed_scale():
    # live KDE numbers: screens 1x + 1.25x, workspace rendered at 1.25 -> 8240x2700
    assert ss.crop_box({"x": 200, "y": 200, "width": 508, "height": 332}, SCREENS,
                       (8240, 2700)) == (250, 250, 885, 665)
    assert ss.crop_box({"x": 4300, "y": 1300, "width": 508, "height": 332}, SCREENS,
                       (8240, 2700)) == (5375, 1625, 6010, 2040)
    assert ss.crop_box({"x": -50, "y": 0, "width": 100, "height": 100}, SCREENS,
                       (8240, 2700))[0] == 0
    with pytest.raises(ValueError, match="outside"):
        ss.crop_box({"x": 9000, "y": 0, "width": 10, "height": 10}, SCREENS, (8240, 2700))


def test_render_crop_scale_jpeg(tmp_path):
    p = tmp_path / "s.png"
    PImage.new("RGBA", (4000, 1000), "red").save(p)
    data, info = ss.render(p, None, 1000)
    assert info == {"full_size": [4000, 1000], "image_size": [1000, 250]} and data[:4] == b"\x89PNG"
    data, info = ss.render(p, (0, 0, 300, 200), 1000, "jpeg")
    assert info["image_size"] == [300, 200] and data[:2] == b"\xff\xd8"


@pytest.fixture
def shot(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setattr(policy, "tiers", lambda: {**policy.DEFAULTS, "private": True})
    made = []

    async def capture(interactive, bus=None):
        p = tmp_path / f"Screenshot_{len(made)}.png"
        PImage.new("RGB", (8240, 2700), "blue").save(p)
        made.append(interactive)
        return p

    monkeypatch.setattr(ss, "portal_capture", capture)
    return made


def lister(**over):
    win = {"id": "w1", "caption": "c", "app": "a", "minimized": False, "on_all_desktops": False,
           "desktops": ["Desktop 1"], "active": True,
           "geometry": {"x": 200, "y": 200, "width": 508, "height": 332}, **over}

    async def list_windows():
        return {"windows": [win], "current_desktop": "Desktop 1"}
    return list_windows


async def screens():
    return {"screens": SCREENS}


def test_tiers(shot, monkeypatch):
    monkeypatch.setattr(policy, "tiers", lambda: dict(policy.DEFAULTS))
    with pytest.raises(policy.Denied, match="private"):
        run(ss.screenshot())
    assert run(ss.screenshot(interactive=True))[1]["image_size"] == [1568, 514]
    assert shot == [True]


def test_window_crop_and_store(shot, tmp_path):
    data, info = run(ss.screenshot("w1", list_windows=lister(active=False), screens=screens))
    assert info["crop"] == [250, 250, 885, 665] and info["image_size"] == [635, 415]
    assert info["window"] == {"id": "w1", "caption": "c", "app": "a"} and "note" in info
    assert info["path"].startswith(str(tmp_path / "cache" / "plasma-mcp" / "screenshots"))
    assert not (tmp_path / "Screenshot_0.png").exists()  # moved out of the portal's location


def test_store_prunes(shot, monkeypatch):
    monkeypatch.setattr(ss, "KEEP", 2)
    for _ in range(3):
        run(ss.screenshot(max_size=64))
    assert len(list(ss.cache_dir().iterdir())) == 2


@pytest.mark.parametrize("kwargs,match", [
    ({"window_id": "w1", "interactive": True}, "interactive=False"),
    ({"window_id": "w1"}, "isn't supported"),
    ({"fmt": "gif"}, "format"),
    ({"max_size": 10}, "max_size"),
])
def test_bad_arguments(shot, kwargs, match):
    with pytest.raises(ValueError, match=match):
        run(ss.screenshot(**kwargs))
    assert shot == []


@pytest.mark.parametrize("over,match", [({"minimized": True}, "minimized"),
                                        ({"desktops": ["Desktop 2"]}, "another desktop"),
                                        ({"id": "zz"}, "no window")])
def test_window_checks(shot, over, match):
    with pytest.raises(ValueError, match=match):
        run(ss.screenshot("w1", list_windows=lister(**over), screens=screens))
    assert shot == []


def test_gnome_logical_monitors():
    def mode(w, h, current):
        return ("m", w, h, 60.0, 1.0, [1.0], {"is-current": Variant("b", True)} if current else {})

    monitors = [(("DP-1", "v", "p", "s"), [mode(1920, 1080, False), mode(3840, 2160, True)], {}),
                (("HDMI-1", "v", "p", "s"), [mode(1080, 1920, True)], {})]
    logical = [(0, 0, 2.0, 0, True, [("DP-1", "v", "p", "s")], {}),
               (1920, 0, 1.0, 1, False, [("HDMI-1", "v", "p", "s")], {})]
    state = (1, monitors, logical, {"layout-mode": Variant("u", 1)})
    assert gw.logical_monitors(state) == [
        {"name": "DP-1", "x": 0, "y": 0, "width": 1920, "height": 1080, "scale": 2.0},
        {"name": "HDMI-1", "x": 1920, "y": 0, "width": 1920, "height": 1080, "scale": 1.0}]
    state = (1, monitors, logical, {"layout-mode": Variant("u", 2)})
    assert gw.logical_monitors(state)[0]["width"] == 3840


def test_tool_returns_image(shot):
    from plasma_mcp import server
    img, info = run(server.screenshot(format="jpeg", max_size=100))
    assert img.to_image_content().mime_type == "image/jpeg" and info["image_size"] == [100, 33]
