"""list_audio / set_volume / set_default_audio (tools/audio.py) against a fake pactl."""
import asyncio
import json

import pytest

from plasma_mcp import policy, snapshots
from plasma_mcp.tools import audio


def run(coro):
    return asyncio.run(coro)


def vol(*raw):
    return {f"ch{i}": {"value": r, "value_percent": f"{round(r / 655.36)}%"} for i, r in enumerate(raw)}


DATA = {
    "sinks": [
        {"index": 1, "name": "hdmi", "description": "HDMI Output", "volume": vol(36045, 36045),
         "mute": False, "state": "RUNNING", "active_port": "hdmi-output-0"},
        {"index": 2, "name": "usb", "description": "USB Headset", "volume": vol(6554, 7864),
         "mute": True, "state": "SUSPENDED"},
    ],
    "sources": [
        {"index": 3, "name": "hdmi.monitor", "description": "Monitor of HDMI", "volume": vol(65536),
         "properties": {"device.class": "monitor"}},
        {"index": 4, "name": "mic", "description": "USB Headset Mic", "volume": vol(65536),
         "mute": False, "state": "IDLE"},
    ],
    "sink-inputs": [
        {"index": 40, "sink": 1, "volume": vol(65536, 65536), "mute": False, "corked": False,
         "properties": {"application.name": "Firefox", "media.name": "Video"}},
        {"index": 41, "sink": 1, "volume": vol(32768, 32768), "mute": False, "corked": True,
         "properties": {"application.name": "Firefox", "media.name": "Firefox"}},
    ],
    "source-outputs": [
        {"index": 50, "source": 4, "properties": {"application.name": "Recorder"}},
        {"index": 51, "source": 3, "properties": {"application.name": "pavucontrol",
                                                  "stream.monitor": "true"}},
    ],
}


@pytest.fixture
def pactl(monkeypatch, tmp_path):
    calls = []

    async def fake(*args):
        if args[:3] == ("-f", "json", "list"):
            return json.dumps(DATA[args[3]])
        if args[0] == "get-default-sink":
            return "hdmi\n"
        if args[0] == "get-default-source":
            return "mic\n"
        calls.append(list(args))
        return ""

    monkeypatch.setattr(audio, "_pactl", fake)
    monkeypatch.setattr(policy, "tiers", lambda: dict(policy.DEFAULTS))
    monkeypatch.setattr(snapshots, "STORE", tmp_path / "snaps")
    return calls


def manifest():
    return json.loads(next(snapshots.STORE.glob("**/manifest.json")).read_text())


def test_list_audio(pactl):
    r = run(audio.list_audio())
    assert r["outputs"] == [
        {"name": "hdmi", "description": "HDMI Output", "volume": 55, "muted": False, "default": True,
         "state": "running", "port": "hdmi-output-0"},
        {"name": "usb", "description": "USB Headset", "volume": 11, "muted": True, "default": False,
         "state": "suspended"}]
    assert [i["name"] for i in r["inputs"]] == ["mic"]  # monitors left out
    assert r["playing"][0] == {"id": 40, "app": "Firefox", "device": "hdmi", "media": "Video",
                               "volume": 100, "muted": False}
    assert r["playing"][1]["paused"] and "media" not in r["playing"][1]
    assert r["recording"] == [{"id": 50, "app": "Recorder", "device": "mic"}]


@pytest.mark.parametrize("ref,name", [("default-output", "hdmi"), ("default", "hdmi"),
                                      ("default-input", "mic"), ("usb", "usb"),
                                      ("usb headset mic", "mic"), ("HDMI Output", "hdmi")])
def test_find_device(pactl, ref, name):
    st = run(audio.state())
    assert audio.find_device(st, ref)[1]["name"] == name


def test_find_device_errors(pactl):
    st = run(audio.state())
    with pytest.raises(ValueError, match="several"):
        audio.find_device(st, "usb head")
    with pytest.raises(ValueError, match="no audio device"):
        audio.find_device(st, "speaker")


def test_set_volume_dry_run_and_validation(pactl):
    r = run(audio.set_volume(device="default-output", volume=30))
    assert r["would_run"] == [["pactl", "set-sink-volume", "hdmi", "30%"]] and pactl == []
    for kw, match in [({}, "either device"), ({"device": "a", "stream": "b"}, "either device"),
                      ({"device": "usb"}, "volume"), ({"device": "usb", "volume": 120}, "0-100")]:
        with pytest.raises(ValueError, match=match):
            run(audio.set_volume(**kw))


def test_set_volume_device_applies_and_snapshots(pactl):
    run(audio.set_volume(device="usb", volume=20, muted=False, dry_run=False))
    assert pactl == [["set-sink-volume", "usb", "20%"], ["set-sink-mute", "usb", "0"]]
    assert manifest()["reapply"] == [["pactl", "set-sink-volume", "usb", "6554", "7864"],
                                     ["pactl", "set-sink-mute", "usb", "1"]]


def test_set_volume_input_uses_source_commands(pactl):
    run(audio.set_volume(device="default-input", muted=True, dry_run=False))
    assert pactl == [["set-source-mute", "mic", "1"]]


def test_set_volume_stream_by_app_hits_all_its_streams(pactl):
    run(audio.set_volume(stream="firefox", muted=True, dry_run=False))
    assert pactl == [["set-sink-input-mute", "40", "1"], ["set-sink-input-mute", "41", "1"]]
    run(audio.set_volume(stream=41, volume=50, dry_run=False))
    assert pactl[-1] == ["set-sink-input-volume", "41", "50%"]
    with pytest.raises(ValueError, match="no playing stream"):
        run(audio.set_volume(stream="Spotify", muted=True))


def test_set_default(pactl):
    r = run(audio.set_default("USB Headset", dry_run=True))
    assert r["would_run"] == ["pactl", "set-default-sink", "usb"] and r["previous"] == "hdmi"
    assert run(audio.set_default("mic"))["note"] == "already the default"
    run(audio.set_default("usb", dry_run=False))
    assert pactl == [["set-default-sink", "usb"]]
    assert manifest()["reapply"] == [["pactl", "set-default-sink", "hdmi"]]


def test_needs_write_tier(pactl, monkeypatch):
    monkeypatch.setattr(policy, "tiers", lambda: {**policy.DEFAULTS, "write": False})
    with pytest.raises(policy.Denied):
        run(audio.set_volume(device="usb", volume=1))

