"""list_apps / launch_app (tools/apps.py) and the new window actions (minimize, move/resize,
close) on KDE (KWin script) and GNOME (Shell extension)."""
import asyncio

import pytest
from dbus_next import MessageType

from plasma_mcp import kwin, policy
from plasma_mcp.gnome import shellext
from plasma_mcp.gnome import windows as gw
from plasma_mcp.tools import apps
from plasma_mcp.tools import windows as kw


def run(coro):
    return asyncio.run(coro)


def entry(**kv):
    body = "\n".join(f"{k}={v}" for k, v in {"Type": "Application", "Exec": "true", **kv}.items())
    return f"[Desktop Entry]\n{body}\nName[de]=Lokalisiert\n\n[Desktop Action new]\nName=Other\n"


@pytest.fixture
def xdg(tmp_path, monkeypatch):
    user, system = tmp_path / "user" / "applications", tmp_path / "sys" / "applications"
    (system / "kde").mkdir(parents=True)
    user.mkdir(parents=True)
    (system / "editor.desktop").write_text(entry(Name="Editor", GenericName="Text Editor",
                                                 Categories="Utility;TextEditor;"))
    (system / "kde" / "tool.desktop").write_text(entry(Name="Tool", Keywords="hammer;"))
    (system / "hidden.desktop").write_text(entry(Name="Hidden", NoDisplay="true"))
    (system / "gnomeonly.desktop").write_text(entry(Name="GnomeOnly", OnlyShowIn="GNOME;"))
    (system / "kdeno.desktop").write_text(entry(Name="NotOnKDE", NotShowIn="KDE;"))
    (system / "missing.desktop").write_text(entry(Name="Missing", TryExec="no-such-binary-xyz"))
    (system / "masked.desktop").write_text(entry(Name="Masked"))
    (user / "masked.desktop").write_text(entry(Name="Masked", Hidden="true"))
    (system / "link.desktop").write_text("[Desktop Entry]\nType=Link\nName=Link\nURL=x\n")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "user"))
    monkeypatch.setenv("XDG_DATA_DIRS", str(tmp_path / "sys"))
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "KDE")
    monkeypatch.setattr(policy, "tiers", lambda: dict(policy.DEFAULTS))


def test_index_filters_and_ids(xdg):
    assert sorted(apps.index()) == ["editor.desktop", "kde-tool.desktop"]


def test_list_apps_query_and_fields(xdg):
    r = apps.list_apps("text editor")
    assert r["total"] == 1
    assert r["apps"][0] == {"id": "editor.desktop", "name": "Editor", "generic_name": "Text Editor",
                            "categories": ["Utility", "TextEditor"]}
    assert [a["id"] for a in apps.list_apps("hammer")["apps"]] == ["kde-tool.desktop"]


def test_resolve_suffix_and_suggestions(xdg):
    assert apps.resolve("editor")[0] == "editor.desktop"
    with pytest.raises(ValueError, match="did you mean"):
        apps.resolve("edit")
    with pytest.raises(ValueError, match="see list_apps"):
        apps.resolve("zzz")


def test_launch_dry_run_uses_kstart_on_kde(xdg, monkeypatch):
    monkeypatch.setattr(apps, "DESKTOP", "kde")
    monkeypatch.setattr(apps.shutil, "which", lambda b: f"/usr/bin/{b}")
    r = run(apps.launch_app("kde-tool"))
    assert r["dry_run"] and r["command"] == ["kstart", "--application", "kde-tool"]
    monkeypatch.setattr(apps, "DESKTOP", "gnome")
    assert run(apps.launch_app("editor"))["command"][:2] == ["gio", "launch"]


def test_launch_reports_new_windows(xdg, monkeypatch):
    monkeypatch.setattr(apps, "_command", lambda i, p: ["true"])
    calls = iter([{"windows": [{"id": "a"}]}, {"windows": [{"id": "a"}]},
                  {"windows": [{"id": "a"}, {"id": "b", "caption": "Editor"}]}])

    async def lister():
        return next(calls)

    r = run(apps.launch_app("editor", dry_run=False, list_windows=lister))
    assert r["launched"]["id"] == "editor.desktop"
    assert r["new_windows"] == [{"id": "b", "caption": "Editor"}]


def test_launch_failure_is_reported(xdg, monkeypatch):
    monkeypatch.setattr(apps, "_command", lambda i, p: ["false"])
    with pytest.raises(RuntimeError, match="false failed"):
        run(apps.launch_app("editor", dry_run=False))


def test_launch_needs_write_tier(xdg, monkeypatch):
    monkeypatch.setattr(policy, "tiers", lambda: {**policy.DEFAULTS, "write": False})
    with pytest.raises(policy.Denied):
        run(apps.launch_app("editor"))


@pytest.fixture
def kwin_js(monkeypatch):
    sent = []

    async def fake_run(js):
        sent.append(js)
        return {"id": "w1"}

    monkeypatch.setattr(kwin, "run", fake_run)
    monkeypatch.setattr(policy, "tiers", lambda: dict(policy.DEFAULTS))
    return sent


def test_kde_minimize_and_move_resize(kwin_js):
    run(kw.set_minimized("w1", False))
    assert "w.minimized = false;" in kwin_js[-1]
    run(kw.move_resize("w1", 10, 20, 800, 600))
    js = kwin_js[-1]
    assert '"width": 800' in js and "w.setMaximize(false, false);" in js and "frameGeometry" in js
    with pytest.raises(ValueError, match="at least 50"):
        run(kw.move_resize("w1", 0, 0, 10, 600))


def test_kde_close_needs_dangerous(kwin_js, monkeypatch):
    with pytest.raises(policy.Denied):
        run(kw.close("w1"))
    monkeypatch.setattr(policy, "tiers", lambda: {**policy.DEFAULTS, "dangerous": True})
    run(kw.close("w1"))
    assert "w.closeWindow();" in kwin_js[-1]


def test_close_window_tool_dry_run(kwin_js, monkeypatch):
    from plasma_mcp import server
    monkeypatch.setattr(policy, "tiers", lambda: {**policy.DEFAULTS, "dangerous": True})
    r = run(server.close_window("w1"))
    assert r == {"dry_run": True, "would_close": {"id": "w1"}}
    assert "closeWindow" not in kwin_js[-1]


def test_gnome_window_calls(monkeypatch):
    calls = []
    win = {"id": "7", "caption": "c", "app": "a", "pid": 1, "workspace": 0, "on_all_workspaces": False,
           "minimized": False, "maximized": False, "active": True, "type": "normal",
           "geometry": {"x": 0, "y": 0, "width": 100, "height": 100}}

    async def fake_call(member, signature="", body=None, bus=None):
        calls.append((member, signature, body))
        return {"windows": [win], "workspaces": 1, "current_workspace": 0} if member == "ListWindows" else win

    monkeypatch.setattr(shellext, "call", fake_call)
    monkeypatch.setattr(gw, "workspace_names", lambda n: ["Workspace 1"])
    monkeypatch.setattr(policy, "tiers", lambda: {**policy.DEFAULTS, "dangerous": True})
    run(gw.set_minimized("7", True))
    run(gw.move_resize("7", 1, 2, 300, 400))
    run(gw.close("7"))
    assert [c for c in calls if c[0] != "ListWindows"] == [
        ("MinimizeWindow", "sb", ["7", True]), ("MoveResizeWindow", "siiii", ["7", 1, 2, 300, 400]),
        ("CloseWindow", "s", ["7"])]
    assert run(gw.describe("7"))["desktops"] == ["Workspace 1"]


def test_old_extension_gets_update_hint(monkeypatch):
    class Reply:
        message_type = MessageType.ERROR
        error_name = "org.freedesktop.DBus.Error.UnknownMethod"
        body = ["No such method"]

    class Bus:
        async def call(self, msg):
            return Reply()

    with pytest.raises(shellext.ExtensionError, match="older than this plasma-mcp"):
        run(shellext.call("CloseWindow", "s", ["1"], bus=Bus()))
