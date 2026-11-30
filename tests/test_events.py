"""Event hub tests: buffer/cursor/long-poll logic and signal parsing, fed synthetic D-Bus
messages (no session bus needed)."""
import asyncio

import pytest
from dbus_next import Message, MessageType, Variant

from plasma_mcp import events, policy


def sig(path, iface, member, signature, body, sender=":1.5"):
    return Message(message_type=MessageType.SIGNAL, path=path, interface=iface, member=member,
                   signature=signature, body=body, sender=sender)


def hub(*kinds):
    h = events.Hub()
    h.active = set(kinds)
    return h


def run(coro):
    return asyncio.run(coro)


def test_cursor_and_filter():
    h = hub()
    for i in range(3):
        h.emit("media", "track", n=i)
    h.emit("config", "config_changed")
    r = run(h.poll(0))
    assert [e["seq"] for e in r["events"]] == [1, 2, 3, 4] and r["cursor"] == 4
    r = run(h.poll(2, kinds=["media"]))
    assert [e["seq"] for e in r["events"]] == [3] and r["cursor"] == 4
    assert run(h.poll(4))["events"] == []


def test_max_count_cursor_resumes():
    h = hub()
    for i in range(5):
        h.emit("media", "track", n=i)
    r = run(h.poll(0, max_count=2))
    assert [e["seq"] for e in r["events"]] == [1, 2] and r["cursor"] == 2
    assert [e["seq"] for e in run(h.poll(r["cursor"]))["events"]] == [3, 4, 5]


def test_missed_when_buffer_overflows():
    h = events.Hub(maxlen=3)
    for i in range(6):
        h.emit("media", "track", n=i)
    r = run(h.poll(1))
    assert [e["seq"] for e in r["events"]] == [4, 5, 6] and r["missed"] == 2


def test_allowed_hides_private_kinds():
    h = hub()
    h.emit("notifications", "notification", app="x")
    h.emit("media", "track")
    assert [e["kind"] for e in run(h.poll(0, allowed={"media"}))["events"]] == ["media"]


def test_long_poll_wakes_on_event_and_times_out():
    async def go():
        h = hub()
        asyncio.get_running_loop().call_later(0.1, h.emit, "screen", "screen_locked")
        t = asyncio.get_running_loop().time()
        r = await h.poll(0, wait=5)
        woke = asyncio.get_running_loop().time() - t
        t = asyncio.get_running_loop().time()
        empty = await h.poll(r["cursor"], wait=0.2)
        return r, woke, empty, asyncio.get_running_loop().time() - t
    r, woke, empty, waited = run(go())
    assert r["events"][0]["type"] == "screen_locked" and woke < 1
    assert empty["events"] == [] and 0.15 < waited < 1


def test_long_poll_ignores_filtered_kinds():
    async def go():
        h = hub()
        loop = asyncio.get_running_loop()
        loop.call_later(0.05, h.emit, "config", "config_changed")
        loop.call_later(0.15, h.emit, "media", "track")
        return await h.poll(0, wait=5, kinds=["media"])
    assert [e["type"] for e in run(go())["events"]] == ["track"]


def test_config_signal(tmp_path, monkeypatch):
    monkeypatch.setattr(events, "CONFIG_DIR", tmp_path)
    (tmp_path / "plasma-mcp-testrc").write_text("")
    h = hub("config")
    h._on_message(sig("/plasma_mcp_testrc", "org.kde.kconfig.notify", "ConfigChanged",
                      "a{saay}", [{"General": [b"b", b"a"]}]))
    h._on_message(sig("/kwinrc", "org.kde.kconfig.notify", "ConfigChanged",
                      "a{saay}", [{"Windows": [b"FocusPolicy"]}]))
    e1, e2 = h.buf
    assert e1["file"] == "plasma-mcp-testrc" and e1["changes"] == {"General": ["a", "b"]}
    assert e2["file"] == "kwinrc" and e2["type"] == "config_changed"


def test_screen_dedupes_double_signal():
    h = hub("screen")
    h._locked = False
    for path in ("/ScreenSaver", "/org/freedesktop/ScreenSaver", "/ScreenSaver"):
        h._on_message(sig(path, "org.freedesktop.ScreenSaver", "ActiveChanged", "b", [True]))
    h._on_message(sig("/ScreenSaver", "org.freedesktop.ScreenSaver", "ActiveChanged", "b", [False]))
    assert [e["type"] for e in h.buf] == ["screen_locked", "screen_unlocked"]


def test_desktop_signals():
    h = hub("desktops")
    h._desktops = {"d1": "Main"}
    vdm = events.VDM
    h._on_message(sig("/VirtualDesktopManager", vdm, "desktopCreated", "s(iss)", ["d2", [1, "d2", "Work"]]))
    h._on_message(sig("/VirtualDesktopManager", vdm, "currentChanged", "s", ["d2"]))
    h._on_message(sig("/VirtualDesktopManager", vdm, "desktopDataChanged", "s(iss)", ["d2", [1, "d2", "Work"]]))
    h._on_message(sig("/VirtualDesktopManager", vdm, "desktopDataChanged", "s(iss)", ["d2", [1, "d2", "Play"]]))
    h._on_message(sig("/VirtualDesktopManager", vdm, "desktopRemoved", "s", ["d2"]))
    got = [(e["type"], e.get("name")) for e in h.buf]
    assert got == [("desktop_added", "Work"), ("desktop_switched", "Work"),
                   ("desktop_renamed", "Play"), ("desktop_removed", "Play")]


def test_media_signals():
    h = hub("media")
    dbus = ("/org/freedesktop/DBus", "org.freedesktop.DBus", "NameOwnerChanged", "sss")
    h._on_message(sig(*dbus, ["org.mpris.MediaPlayer2.vlc", "", ":1.9"], sender="org.freedesktop.DBus"))
    meta = Variant("a{sv}", {"xesam:title": Variant("s", "Song"),
                             "xesam:artist": Variant("as", ["Band"])})
    props = ("/org/mpris/MediaPlayer2", "org.freedesktop.DBus.Properties", "PropertiesChanged", "sa{sv}as")
    h._on_message(sig(*props, ["org.mpris.MediaPlayer2.Player",
                               {"PlaybackStatus": Variant("s", "Playing"), "Metadata": meta}, []], sender=":1.9"))
    h._on_message(sig(*props, ["org.mpris.MediaPlayer2.Player", {"Metadata": meta}, []], sender=":1.9"))
    h._on_message(sig(*props, ["org.mpris.MediaPlayer2.Player",
                               {"PlaybackStatus": Variant("s", "Paused")}, []], sender=":1.9"))
    h._on_message(sig(*dbus, ["org.mpris.MediaPlayer2.vlc", ":1.9", ""], sender="org.freedesktop.DBus"))
    got = [(e["type"], e["player"], e.get("status") or e.get("title")) for e in h.buf]
    assert got == [("player_opened", "vlc", None), ("playback", "vlc", "Playing"),
                   ("track", "vlc", "Song"), ("playback", "vlc", "Paused"), ("player_closed", "vlc", None)]


def test_inactive_kinds_are_ignored():
    h = hub()
    h._on_message(sig("/kwinrc", "org.kde.kconfig.notify", "ConfigChanged", "a{saay}", [{"G": [b"k"]}]))
    assert not h.buf


def test_window_endpoint():
    h = hub("windows")
    ep = events._Endpoint(h)
    ep.Event('{"type": "window_opened", "window": {"id": "w1", "app": "kdialog"}}')
    h.active.clear()
    ep.Event('{"type": "window_closed", "window": {"id": "w1"}}')  # unsubscribed: dropped
    assert [(e["type"], e["window"]["id"]) for e in h.buf] == [("window_opened", "w1")]


def test_subscribe_validates_and_checks_tier(monkeypatch):
    monkeypatch.setattr(policy, "tiers", lambda: dict(policy.DEFAULTS))
    with pytest.raises(ValueError):
        run(events.Hub().subscribe(["bogus"]))
    with pytest.raises(policy.Denied):
        run(events.Hub().subscribe(["notifications"]))


def test_server_registers_event_tools():
    from plasma_mcp import server
    names = {t.name for t in asyncio.run(server.mcp.list_tools())}
    assert {"subscribe_events", "poll_events", "unsubscribe_events"} <= names
