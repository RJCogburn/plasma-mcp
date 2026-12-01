"""Audio devices, volume and the default device through `pactl` (PipeWire's PulseAudio
interface, the same on every desktop).

Volumes are 0-100 % (never above: boosting past 100 % can clip or hurt). Every change is
snapshotted; undo puts the previous per-channel volumes, mute state or default device back."""
from __future__ import annotations

import asyncio
import json
import shutil

from .. import policy, snapshots

KINDS = {"output": "sink", "input": "source"}


async def _pactl(*args: str) -> str:
    if not shutil.which("pactl"):
        raise RuntimeError("pactl not found (install pipewire-pulse / pulseaudio-utils)")
    proc = await asyncio.create_subprocess_exec("pactl", *args, stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), 10)
    except asyncio.TimeoutError:
        proc.kill()
        raise RuntimeError("pactl timed out") from None
    if proc.returncode:
        raise RuntimeError(f"pactl {args[0]} failed: {err.decode(errors='replace').strip()[:200]}")
    return out.decode()


async def _list(what: str) -> list[dict]:
    return json.loads(await _pactl("-f", "json", "list", what) or "[]")


def percent(volume: dict) -> int:
    vals = [int(str(v["value_percent"]).rstrip("%")) for v in volume.values()]
    return round(sum(vals) / len(vals)) if vals else 0


def channels(volume: dict) -> list[str]:
    """Exact raw per-channel values (pactl takes plain integers), so undo is lossless."""
    return [str(v["value"]) for v in volume.values()]


def _device(d: dict, kind: str, default: str) -> dict:
    out = {"name": d["name"], "description": d.get("description", d["name"]),
           "volume": percent(d.get("volume", {})), "muted": d.get("mute", False),
           "default": d["name"] == default, "state": str(d.get("state", "")).lower()}
    if d.get("active_port"):
        out["port"] = d["active_port"]
    return out


def _is_monitor(d: dict) -> bool:
    return (d.get("properties", {}).get("device.class") == "monitor"
            or d["name"].endswith(".monitor"))


def _stream(s: dict, device_names: dict) -> dict:
    p = s.get("properties", {})
    out = {"id": s["index"], "app": p.get("application.name") or p.get("node.name") or "?",
           "device": device_names.get(s.get("sink", s.get("source")))}
    if p.get("media.name") and p.get("media.name") != out["app"]:
        out["media"] = p["media.name"]
    if "volume" in s:
        out["volume"] = percent(s["volume"])
        out["muted"] = s.get("mute", False)
    if s.get("corked"):
        out["paused"] = True
    return out


async def state() -> dict:
    sinks, sources, inputs, outputs = await asyncio.gather(
        _list("sinks"), _list("sources"), _list("sink-inputs"), _list("source-outputs"))
    dsink = (await _pactl("get-default-sink")).strip()
    dsource = (await _pactl("get-default-source")).strip()
    return {"sinks": sinks, "sources": [s for s in sources if not _is_monitor(s)],
            "sink_inputs": inputs, "source_outputs": outputs,
            "default_sink": dsink, "default_source": dsource}


async def list_audio() -> dict:
    policy.require("read")
    st = await state()
    sink_names = {s["index"]: s["name"] for s in st["sinks"]}
    source_names = {s["index"]: s["name"] for s in st["sources"]}
    return {"outputs": [_device(s, "sink", st["default_sink"]) for s in st["sinks"]],
            "inputs": [_device(s, "source", st["default_source"]) for s in st["sources"]],
            "playing": [_stream(s, sink_names) for s in st["sink_inputs"]],
            "recording": [_stream(s, source_names) for s in st["source_outputs"]
                          if not s.get("properties", {}).get("stream.monitor")]}


def find_device(st: dict, device: str) -> tuple[str, dict]:
    """'default-output', 'default-input', a device name, or (part of) its description."""
    if device in ("default", "default-output"):
        device = st["default_sink"]
    elif device == "default-input":
        device = st["default_source"]
    pool = [("sink", d) for d in st["sinks"]] + [("source", d) for d in st["sources"]]
    for kind, d in pool:
        if d["name"] == device:
            return kind, d
    want = device.lower()
    hits = [(k, d) for k, d in pool if want == d.get("description", "").lower()] or \
           [(k, d) for k, d in pool if want in d.get("description", "").lower()]
    if len(hits) == 1:
        return hits[0]
    if not hits:
        raise ValueError(f"no audio device {device!r}; see list_audio")
    raise ValueError(f"{device!r} matches several devices: {[d['description'] for _, d in hits]}")


def find_streams(st: dict, stream: str | int) -> list[dict]:
    """A playing stream's id, or an app name (all of that app's playing streams)."""
    s = str(stream)
    if s.isdigit():
        hits = [x for x in st["sink_inputs"] if x["index"] == int(s)]
    else:
        hits = [x for x in st["sink_inputs"]
                if s.lower() == str(x.get("properties", {}).get("application.name", "")).lower()]
    if not hits:
        raise ValueError(f"no playing stream {stream!r}; see list_audio 'playing'")
    return hits


def _commands(kind: str, ident: str, volume: int | None, muted: bool | None) -> list[list[str]]:
    cmds = []
    if volume is not None:
        cmds.append(["pactl", f"set-{kind}-volume", ident, f"{volume}%"])
    if muted is not None:
        cmds.append(["pactl", f"set-{kind}-mute", ident, "1" if muted else "0"])
    return cmds


def _restore(kind: str, ident: str, obj: dict) -> list[list[str]]:
    return [["pactl", f"set-{kind}-volume", ident, *channels(obj.get("volume", {}))],
            ["pactl", f"set-{kind}-mute", ident, "1" if obj.get("mute") else "0"]]


async def set_volume(device: str | None = None, stream: str | int | None = None,
                     volume: int | None = None, muted: bool | None = None,
                     dry_run: bool = True) -> dict:
    policy.require("write")
    if (device is None) == (stream is None):
        raise ValueError("pass either device (e.g. 'default-output') or stream (an id or app name)")
    if volume is None and muted is None:
        raise ValueError("pass volume (0-100) and/or muted")
    if volume is not None and not 0 <= volume <= 100:
        raise ValueError("volume must be 0-100 (%)")
    st = await state()
    targets = []
    if device is not None:
        kind, d = find_device(st, device)
        targets.append((kind, d["name"], d, d.get("description", d["name"])))
    else:
        for s in find_streams(st, stream):
            app = s.get("properties", {}).get("application.name", "?")
            targets.append(("sink-input", str(s["index"]), s, f"{app} (stream {s['index']})"))
    cmds = [c for kind, ident, _, _ in targets for c in _commands(kind, ident, volume, muted)]
    before = [{"target": label, "volume": percent(o.get("volume", {})), "muted": o.get("mute", False)}
              for _, _, o, label in targets]
    if dry_run:
        return {"dry_run": True, "current": before, "would_run": cmds}
    restore = [c for kind, ident, o, _ in targets for c in _restore(kind, ident, o)]
    snapshots.take([], f"set_volume {device or stream}", reapply=restore)
    for c in cmds:
        await _pactl(*c[1:])
    return {"changed": before, "to": {k: v for k, v in (("volume", volume), ("muted", muted))
                                      if v is not None}}


async def set_default(device: str, dry_run: bool = True) -> dict:
    policy.require("write")
    st = await state()
    kind, d = find_device(st, device)
    old = st["default_sink"] if kind == "sink" else st["default_source"]
    cmd = ["pactl", f"set-default-{kind}", d["name"]]
    info = {"kind": "output" if kind == "sink" else "input", "device": d["name"],
            "description": d.get("description", d["name"]), "previous": old}
    if old == d["name"]:
        return {**info, "note": "already the default"}
    if dry_run:
        return {"dry_run": True, **info, "would_run": cmd}
    snapshots.take([], f"set_default_audio {d['name']}",
                   reapply=[["pactl", f"set-default-{kind}", old]])
    await _pactl(*cmd[1:])
    return {**info, "note": "apps that follow the default move to it; apps pinned to a device stay"}
