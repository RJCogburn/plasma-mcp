"""Panel/widget tool tests with plasmashell faked out (no session needed)."""
import asyncio
import json

import pytest
from dbus_next import MessageType

from plasma_mcp import panel_restore, policy, shell, snapshots
from plasma_mcp.tools import panels

PANEL = {"id": 5, "screen": 0, "location": "bottom", "height": 44, "alignment": "center",
         "hiding": "none", "length_mode": "fill", "floating": False,
         "widgets": [{"id": 6, "plugin": "org.kde.plasma.kickoff"}]}


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def tiers(monkeypatch):
    def set_(**on):
        monkeypatch.setattr(policy, "tiers", lambda: {**policy.DEFAULTS, **on})
    set_(dangerous=True)
    return set_


@pytest.fixture
def fake_shell(monkeypatch):
    calls = []
    replies = []

    async def fake(body, **args):
        calls.append((body, args))
        return replies.pop(0) if replies else None
    monkeypatch.setattr(shell, "run", fake)
    return calls, replies


@pytest.fixture
def snaps(monkeypatch):
    taken = []

    def take(files, reason, reapply=None, after=None):
        taken.append({"files": files, "reason": reason, "reapply": reapply, "after": after})
        from pathlib import Path
        return Path("/tmp/snap-test")
    monkeypatch.setattr(snapshots, "take", take)
    monkeypatch.setattr(panel_restore, "capture", lambda: [LIVE])
    return taken


LIVE = {"id": 5, "location": "bottom", "height": 44, "alignment": "center", "hiding": "none",
        "length_mode": "fill", "floating": False}


def test_writes_need_dangerous_tier(tiers, fake_shell):
    tiers(dangerous=False)
    for coro in (panels.add_widget("x", 1), panels.remove_widget(1), panels.set_panel(1, height=40),
                 panels.add_panel(), panels.remove_panel(1), panels.set_widget_config(1, "G", "k", "v")):
        with pytest.raises(policy.Denied):
            run(coro)
    assert fake_shell[0] == []  # nothing reached plasmashell


def test_reads_need_only_read_tier(tiers, fake_shell):
    tiers(dangerous=False)
    calls, replies = fake_shell
    replies.append({"panels": [PANEL], "desktops": [], "locked": False})
    assert run(panels.list_panels())["panels"][0]["id"] == 5


def test_set_panel_validation(tiers, fake_shell):
    with pytest.raises(ValueError):
        run(panels.set_panel(5, location="middle"))
    with pytest.raises(ValueError):
        run(panels.set_panel(5, height=5))
    with pytest.raises(ValueError):
        run(panels.set_panel(5))
    with pytest.raises(ValueError):
        run(panels.add_panel(location="diagonal"))
    assert fake_shell[0] == []


def test_dry_run_never_snapshots_or_changes(tiers, fake_shell, snaps):
    calls, replies = fake_shell
    replies.append({"locked": False, "panel": PANEL})
    r = run(panels.set_panel(5, height=60, length_mode="fit"))
    assert "dry_run" in r and "44" in r["dry_run"] and "60" in r["dry_run"]
    assert snaps == [] and len(calls) == 1


def test_real_change_snapshots_with_stop_start(tiers, fake_shell, snaps):
    calls, replies = fake_shell
    replies += [{"locked": False, "panel": PANEL}, dict(PANEL, height=60)]
    r = run(panels.set_panel(5, height=60, dry_run=False))
    assert r["result"]["height"] == 60 and r["snapshot"] == "snap-test"
    (s,) = snaps
    assert s["files"] == panels.LAYOUT_FILES
    assert s["reapply"] == [["systemctl", "--user", "stop", "plasma-plasmashell.service"]]
    start, restore = s["after"]
    assert start == ["systemctl", "--user", "start", "plasma-plasmashell.service"]
    assert restore[1:3] == ["-m", "plasma_mcp.panel_restore"] and json.loads(restore[3]) == [LIVE]
    assert calls[1][1]["changes"] == {"height": 60}


def test_panel_restore_retries_until_panels_exist(monkeypatch):
    attempts = []

    def fake(body, timeout=10, **args):
        attempts.append(args)
        if len(attempts) == 1:
            raise shell.ShellError("plasmashell not up yet")
        return {"missing": [5]} if len(attempts) == 2 else {"missing": []}
    monkeypatch.setattr(shell, "run_sync", fake)
    monkeypatch.setattr(panel_restore.time, "sleep", lambda s: None)
    assert panel_restore.apply([LIVE]) == []
    assert len(attempts) == 3 and attempts[-1]["panels"] == [LIVE]
    assert attempts[-1]["props"][0] == ("location", "location")  # location set first


def test_panel_restore_reports_missing(monkeypatch):
    monkeypatch.setattr(shell, "run_sync", lambda body, timeout=10, **a: {"missing": [5]})
    monkeypatch.setattr(panel_restore.time, "sleep", lambda s: None)
    assert panel_restore.apply([LIVE], timeout=0.01) == [5]


def test_capture_survives_plasmashell_down(monkeypatch):
    def boom(*a, **k):
        raise shell.ShellError("down")
    monkeypatch.setattr(shell, "run_sync", boom)
    assert panel_restore.capture() == []


def test_locked_widgets_refused(tiers, fake_shell, snaps):
    calls, replies = fake_shell
    replies.append({"locked": True, "widget": {"id": 6, "plugin": "p"}, "container": 5})
    with pytest.raises(shell.ShellError, match="locked"):
        run(panels.remove_widget(6, dry_run=False))
    assert snaps == []


def test_add_widget_passes_position(tiers, fake_shell, snaps):
    calls, replies = fake_shell
    replies += [{"locked": False, "container": PANEL},
                {"added": {"id": 9, "plugin": "org.kde.plasma.digitalclock"}, "container": PANEL}, PANEL]
    run(panels.add_widget("org.kde.plasma.digitalclock", 5, before_widget_id=6, dry_run=False))
    assert calls[1][1] == {"plugin": "org.kde.plasma.digitalclock", "cid": 5, "before": 6}
    assert "before widget 6" in snaps[0]["reason"]


class _Reply:
    message_type = MessageType.METHOD_RETURN

    def __init__(self, body):
        self.body = body


def test_shell_args_are_json_not_code(monkeypatch):
    sent = {}

    class Bus:
        async def connect(self):
            return self

        async def call(self, msg):
            sent["script"] = msg.body[0]
            return _Reply(['{"ok": true}'])

        def disconnect(self):
            pass
    monkeypatch.setattr(shell, "MessageBus", Bus)
    evil = '"; panels().forEach(function(p){p.remove()}); "'
    assert run(shell.run("out({ok: true});", plugin=evil)) == {"ok": True}
    line = next(x for x in sent["script"].splitlines() if x.startswith("var ARGS = "))
    assert json.loads(line.removeprefix("var ARGS = ").rstrip(";")) == {"plugin": evil}


def test_shell_error_is_trimmed(monkeypatch):
    class Err:
        message_type = MessageType.ERROR
        error_name = "org.freedesktop.DBus.Error.Failed"
        body = ["Error: no widget with id 99 (see list_panels)\n\nBacktrace:\n%entry@:1"]

    class Bus:
        async def connect(self):
            return self

        async def call(self, msg):
            return Err()

        def disconnect(self):
            pass
    monkeypatch.setattr(shell, "MessageBus", Bus)
    with pytest.raises(shell.ShellError) as e:
        run(shell.run("x"))
    assert str(e.value) == "plasmashell: no widget with id 99 (see list_panels)"


def test_theme_layout_undo_stops_plasmashell_before_restore():
    import inspect
    from plasma_mcp.tools import theme
    src = inspect.getsource(theme.apply_theme)
    assert "stop, start = panels.undo_commands()" in src
    assert "reapply += stop" in src and "after += start" in src


def test_server_registers_panel_tools():
    from plasma_mcp import server
    names = {t.name for t in asyncio.run(server.mcp.list_tools())}
    assert {"list_panels", "list_widget_types", "get_widget_config", "add_widget",
            "remove_widget", "set_panel", "add_panel", "remove_panel",
            "set_widget_config"} <= names
