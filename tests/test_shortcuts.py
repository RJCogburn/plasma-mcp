"""Global shortcut tools with kglobalaccel faked out."""
import asyncio
import json

import pytest

from plasma_mcp import policy, qtkeys, snapshots
from plasma_mcp.tools import shortcuts as s

META, CTRL, SHIFT = qtkeys.MODIFIERS["Meta"], qtkeys.MODIFIERS["Ctrl"], qtkeys.MODIFIERS["Shift"]
K = qtkeys.KEYS


def run(coro):
    return asyncio.run(coro)


@pytest.mark.parametrize("text,code", [
    ("Meta+E", META | K["E"]),
    ("meta+ctrl+a", META | CTRL | K["A"]),
    ("Super+Shift+Left", META | SHIFT | K["Left"]),
    ("Win+E", META | K["E"]),
    ("Ctrl++", CTRL | K["+"]),
    ("Meta+Volume Up", META | K["Volume Up"]),
    ("Print", K["Print"]),
    ("Meta", K["Meta"]),
])
def test_parse_key(text, code):
    assert s.parse_key(text) == code


@pytest.mark.parametrize("bad", ["", "Hyper+E", "Meta+Nope", "Ctrl+"])
def test_parse_key_rejects(bad):
    with pytest.raises(ValueError):
        s.parse_key(bad)


def test_format_is_qt_order_and_round_trips():
    assert s.format_key(SHIFT | CTRL | META | K["A"]) == "Meta+Ctrl+Shift+A"
    for name in ["Meta+Ctrl+Alt+Shift+F12", "Alt+`", "Meta+Shift+Tab", "Ctrl++", "PgUp", "Meta"]:
        assert s.format_key(s.parse_key(name)) == name


ROWS = [  # (action, name, component, component_name, ctx, ctx_name, keys, defaults)
    ("Expose", "Toggle Present Windows", "kwin", "KWin", "default", "Default", [CTRL | K["F9"]], [CTRL | K["F9"]]),
    ("Decrease Opacity", "Decrease Opacity", "kwin", "KWin", "default", "Default", [], []),
    ("_launch", "Dolphin", "org.kde.dolphin.desktop", "Dolphin", "default", "Default", [META | K["E"]], [META | K["E"]]),
]


@pytest.fixture
def kga(monkeypatch):
    state = {"rows": [list(r) for r in ROWS], "set": [], "invoked": []}

    class Bus:
        async def connect(self):
            return self

        def disconnect(self):
            pass

    async def call(bus, member, signature="", body=None, path=s.PATH, iface=s.IFACE):
        if member == "allComponents":
            return [["/component/all"]]
        if member == "allShortcutInfos":
            return [[tuple(r) for r in state["rows"]]]
        if member == "setForeignShortcutKeys":
            aid, keys = body
            state["set"].append((aid, keys))
            for r in state["rows"]:
                if r[2] == aid[0] and r[0] == aid[1]:
                    r[6] = [k[0][0] for k in keys]  # a(ai): struct -> int array -> key
            return []
        if member == "getComponent":
            return ["/component/" + body[0]]
        if member == "invokeShortcut":
            state["invoked"].append((path, body[0]))
            return []
        raise AssertionError(member)
    monkeypatch.setattr(s, "MessageBus", Bus)
    monkeypatch.setattr(s, "_call", call)
    return state


@pytest.fixture
def snaps(monkeypatch):
    taken = []

    def take(files, reason, reapply=None, after=None):
        taken.append({"files": files, "reapply": reapply})
        from pathlib import Path
        return Path("/tmp/snap-test")
    monkeypatch.setattr(snapshots, "take", take)
    return taken


def test_list_filters(kga):
    r = run(s.list_shortcuts(key="meta+e"))
    assert [x["name"] for x in r["shortcuts"]] == ["Dolphin"] and r["total"] == 1
    assert run(s.list_shortcuts(component="KWin"))["total"] == 2
    assert run(s.list_shortcuts(assigned_only=True))["total"] == 2
    assert run(s.list_shortcuts(search="present"))["shortcuts"][0]["keys"] == ["Ctrl+F9"]
    assert "_codes" not in run(s.list_shortcuts())["shortcuts"][0]


def test_set_refuses_conflicts(kga, snaps):
    with pytest.raises(ValueError, match="already in use") as e:
        run(s.set_shortcut("kwin", "Decrease Opacity", ["Meta+E"], dry_run=False))
    assert "Dolphin" in str(e.value)
    assert kga["set"] == [] and snaps == []


def test_set_dry_run_then_real_with_undo_command(kga, snaps):
    r = run(s.set_shortcut("kwin", "Decrease Opacity", ["Meta+Ctrl+Alt+Shift+F12"]))
    assert "dry_run" in r and kga["set"] == [] and snaps == []
    r = run(s.set_shortcut("kwin", "Decrease Opacity", ["Meta+Ctrl+Alt+Shift+F12"], dry_run=False))
    assert r["keys_now"] == ["Meta+Ctrl+Alt+Shift+F12"]
    aid, keys = kga["set"][0]
    assert aid == ["kwin", "Decrease Opacity", "KWin", "Decrease Opacity"]
    assert keys == [[[s.parse_key("Meta+Ctrl+Alt+Shift+F12")]]]
    from dbus_next._private.marshaller import Marshaller
    Marshaller("asa(ai)", [aid, keys]).marshall()  # the real D-Bus type check
    (snap,) = snaps
    assert snap["files"] == ["kglobalshortcutsrc"]
    cmd = snap["reapply"][0]
    assert cmd[1:3] == ["-m", "plasma_mcp.shortcut_restore"]
    assert json.loads(cmd[3]) == {"id": aid, "keys": []}  # previous keys: none


def test_failed_set_removes_its_snapshot(kga, monkeypatch, tmp_path):
    snap = tmp_path / "snap"
    snap.mkdir()
    monkeypatch.setattr(snapshots, "take", lambda *a, **k: snap)

    async def boom(*a):
        raise RuntimeError("kglobalaccel said no")
    monkeypatch.setattr(s, "set_keys", boom)
    with pytest.raises(RuntimeError):
        run(s.set_shortcut("kwin", "Decrease Opacity", ["Meta+F12"], dry_run=False))
    assert not snap.exists()


def test_set_unknown_action(kga):
    with pytest.raises(ValueError, match="no action"):
        run(s.set_shortcut("kwin", "Nope", []))


def test_tiers(kga, monkeypatch):
    monkeypatch.setattr(policy, "tiers", lambda: {**policy.DEFAULTS, "write": False})
    with pytest.raises(policy.Denied):
        run(s.set_shortcut("kwin", "Expose", []))
    monkeypatch.setattr(policy, "tiers", lambda: dict(policy.DEFAULTS))
    with pytest.raises(policy.Denied):
        run(s.invoke_shortcut("kwin", "Expose"))


def test_invoke(kga, monkeypatch):
    monkeypatch.setattr(policy, "tiers", lambda: {**policy.DEFAULTS, "dangerous": True})
    assert "[dry run]" in run(s.invoke_shortcut("kwin", "Expose"))
    assert kga["invoked"] == []
    run(s.invoke_shortcut("kwin", "Expose", dry_run=False))
    assert kga["invoked"] == [("/component/kwin", "Expose")]


def test_server_registers_shortcut_tools():
    from plasma_mcp import server
    names = {t.name for t in asyncio.run(server.mcp.list_tools())}
    assert {"list_shortcuts", "set_shortcut", "invoke_shortcut"} <= names
