"""GNOME Shell extension client side: window tools, clipboard, events, installer (the
extension itself is tested live in the GNOME VM)."""
import asyncio
import json
import zipfile

import pytest
from dbus_next import Message, MessageType

from plasma_mcp import events, policy
from plasma_mcp.gnome import clipboard as gclip
from plasma_mcp.gnome import install, shellext
from plasma_mcp.gnome import windows as gw

WIN = {"id": "123", "caption": "Notes", "app": "org.gnome.TextEditor", "pid": 42, "workspace": 1,
       "on_all_workspaces": False, "minimized": False, "maximized": False, "active": True,
       "type": "normal", "geometry": {"x": 0, "y": 0, "width": 800, "height": 600}}


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def ext(monkeypatch):
    calls = []

    async def call(member, signature="", body=None, bus=None):
        calls.append((member, body))
        if member == "ListWindows":
            return {"windows": [WIN], "workspaces": 3, "current_workspace": 1}
        if member in ("FocusWindow", "MoveToWorkspace", "TileWindow"):
            return dict(WIN, workspace=body[1] if member == "MoveToWorkspace" else 1)
        if member == "GetClipboard":
            return "copied text"
        return None
    monkeypatch.setattr(shellext, "call", call)
    monkeypatch.setattr(gw, "workspace_names", lambda n:
                        [x or f"Workspace {i + 1}" for i, x in enumerate(["Main", "", "Play"][:n])])
    return calls


def test_list_windows_shape(ext):
    r = run(gw.list_windows())
    assert r["desktops"] == ["Main", "Workspace 2", "Play"] and r["current_desktop"] == "Workspace 2"
    w = r["windows"][0]
    assert w["desktops"] == ["Workspace 2"] and w["on_all_desktops"] is False and w["id"] == "123"
    assert set(w) >= {"id", "caption", "app", "pid", "desktops", "minimized", "active", "geometry"}


def test_move_to_desktop_by_name_or_number(ext):
    assert run(gw.move_to_desktop("123", "Play"))["desktops"] == ["Play"]
    assert ext[-1] == ("MoveToWorkspace", ["123", 2])
    run(gw.move_to_desktop("123", "1"))
    assert ext[-1] == ("MoveToWorkspace", ["123", 0])
    with pytest.raises(ValueError, match="no workspace"):
        run(gw.move_to_desktop("123", "9"))


def test_tile_validates(ext):
    with pytest.raises(ValueError):
        run(gw.tile("123", "diagonal"))
    run(gw.tile("123", "left"))
    assert ("TileWindow", ["123", "left"]) in ext


def test_tiers(ext, monkeypatch):
    monkeypatch.setattr(policy, "tiers", lambda: dict(policy.DEFAULTS))
    with pytest.raises(policy.Denied):
        run(gclip.get_clipboard())
    assert run(gw.list_windows())["windows"]
    monkeypatch.setattr(policy, "tiers", lambda: {**policy.DEFAULTS, "write": False})
    for coro in (gw.focus("1"), gw.tile("1", "left"), gw.move_to_desktop("1", "1"),
                 gclip.set_clipboard("x", dry_run=False)):
        with pytest.raises(policy.Denied):
            run(coro)


def test_clipboard(ext, monkeypatch):
    monkeypatch.setattr(policy, "tiers", lambda: {**policy.DEFAULTS, "private": True})
    assert run(gclip.get_clipboard()) == {"text": "copied text", "length": 11}
    assert "[dry run]" in run(gclip.set_clipboard("hi")) and ("SetClipboard", ["hi"]) not in ext
    run(gclip.set_clipboard("hi", dry_run=False))
    assert ext[-1] == ("SetClipboard", ["hi"])


def test_missing_extension_gives_install_hint(monkeypatch):
    class Bus:
        async def connect(self):
            return self

        async def call(self, msg):
            class R:
                message_type = MessageType.ERROR
                error_name = "org.freedesktop.DBus.Error.ServiceUnknown"
                body = ["The name is not activatable"]
            return R()

        def disconnect(self):
            pass
    monkeypatch.setattr(shellext, "MessageBus", Bus)
    with pytest.raises(shellext.ExtensionError, match="install-gnome-extension"):
        run(shellext.call("ListWindows"))


def sig(member, body, signature="s"):
    return Message(message_type=MessageType.SIGNAL, path=shellext.PATH, interface=shellext.SVC,
                   member=member, signature=signature if body else "", body=body, sender=":1.40")


def test_extension_signals_feed_events(ext, monkeypatch):
    texts = ["copied text"]

    async def go():
        h = events.Hub()
        h.active = {"windows", "desktops", "clipboard"}
        h._clip = "before"
        monkeypatch.setattr(events, "DESKTOP", "gnome")
        h._on_message(sig("WindowEvent", [json.dumps({"type": "window_opened", "window": WIN})]))
        h._on_message(sig("WorkspaceEvent", [json.dumps({"type": "desktop_switched", "index": 2})]))
        h._on_message(sig("ClipboardChanged", []))
        await asyncio.sleep(0)
        await asyncio.gather(*list(h._tasks))
        return list(h.buf)
    evs = run(go())
    assert [(e["kind"], e["type"]) for e in evs] == [("windows", "window_opened"),
                                                     ("desktops", "desktop_switched"),
                                                     ("clipboard", "clipboard_changed")]
    assert evs[0]["window"]["desktops"] == ["Workspace 2"]
    assert evs[1]["name"] == "Play" and evs[2]["text"] == "copied text"


def test_install_and_uninstall(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    enabled = ["other@ext"]
    monkeypatch.setattr(install, "_enabled", lambda: list(enabled))
    monkeypatch.setattr(install, "_set_enabled", lambda u: (enabled.clear(), enabled.extend(u)))

    class R:
        stdout = "false"
    monkeypatch.setattr(install.subprocess, "run", lambda *a, **k: R())
    out = install.install()
    dst = tmp_path / "gnome-shell/extensions" / shellext.UUID
    assert (dst / "extension.js").exists() and (dst / "metadata.json").exists()
    assert json.loads((dst / "metadata.json").read_text())["uuid"] == shellext.UUID
    assert enabled == ["other@ext", shellext.UUID] and "Log out" in out
    install.install()  # idempotent
    assert enabled.count(shellext.UUID) == 1
    install.uninstall()
    assert not dst.exists() and enabled == ["other@ext"]


def test_wheel_ships_extension(tmp_path):
    import subprocess
    import sys
    from pathlib import Path
    root = Path(__file__).parents[1]
    subprocess.run(["uv", "build", "--wheel", "-q", "-o", str(tmp_path)], cwd=root, check=True)
    (whl,) = tmp_path.glob("*.whl")
    names = zipfile.ZipFile(whl).namelist()
    assert "plasma_mcp/gnome/extension/extension.js" in names
    assert "plasma_mcp/gnome/extension/metadata.json" in names
