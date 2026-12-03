"""GNOME backend: desktop detection, gsettings undo, theme, shortcuts, events. gsettings and
dconf are faked; the server registration check runs in a subprocess as GNOME."""
import asyncio
import json
import os
import subprocess
import sys

import pytest
from dbus_next import Message, MessageType

from plasma_mcp import desktop, events, policy, snapshots
from plasma_mcp.gnome import gsettings as gs
from plasma_mcp.gnome import shortcuts as sc
from plasma_mcp.gnome import theme


@pytest.mark.parametrize("env,want", [
    ({"XDG_CURRENT_DESKTOP": "KDE"}, "kde"), ({"XDG_CURRENT_DESKTOP": "GNOME"}, "gnome"),
    ({"XDG_CURRENT_DESKTOP": "ubuntu:GNOME"}, "gnome"), ({"XDG_CURRENT_DESKTOP": "XFCE"}, "other"),
    ({}, "other"), ({"XDG_CURRENT_DESKTOP": "KDE", "PLASMA_MCP_DESKTOP": "gnome"}, "gnome")])
def test_detect(env, want):
    assert desktop.detect(env) == want


def test_server_tools_per_desktop():
    code = ("import asyncio, json; from plasma_mcp import server; "
            "print(json.dumps(sorted(t.name for t in asyncio.run(server.mcp.list_tools()))))")
    names = {}
    for d in ("kde", "gnome", "other"):
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                             env={**os.environ, "PLASMA_MCP_DESKTOP": d}, check=True).stdout
        names[d] = set(json.loads(out))
    assert {"list_panels", "list_windows", "apply_theme", "get_clipboard"} <= names["kde"]
    assert {"get_setting", "set_setting", "list_settings", "set_theme", "theme_options",
            "current_theme", "list_shortcuts", "set_shortcut", "power_status", "list_windows",
            "focus_window", "move_to_desktop", "tile_window", "get_clipboard",
            "set_clipboard"} <= names["gnome"]
    assert not {"list_panels", "clipboard_history", "invoke_shortcut", "apply_theme"} & names["gnome"]
    assert names["other"] < names["gnome"] and "get_setting" not in names["other"]


# -- fake gsettings / dconf ---------------------------------------------------------
@pytest.fixture
def fake(monkeypatch):
    db = {  # (schema, key) -> GVariant text
        ("org.gnome.desktop.interface", "color-scheme"): "'default'",
        ("org.gnome.desktop.interface", "accent-color"): "'blue'",
        ("org.gnome.desktop.interface", "gtk-theme"): "'Adwaita'",
        ("org.gnome.desktop.interface", "icon-theme"): "'Adwaita'",
        ("org.gnome.desktop.interface", "cursor-theme"): "'Adwaita'",
        ("org.gnome.desktop.wm.keybindings", "close"): "['<Alt>F4']",
        ("org.gnome.desktop.wm.keybindings", "maximize"): "@as []",
        ("org.gnome.shell.keybindings", "toggle-overview"): "['<Super>s']",
        ("org.gnome.settings-daemon.plugins.media-keys", "home"): "['<Super>e']",
        ("org.gnome.settings-daemon.plugins.media-keys", "custom-keybindings"): "@as []",
    }
    user_set = {("org.gnome.desktop.interface", "accent-color")}
    calls = []
    ranges = {"color-scheme": "enum\n'default'\n'prefer-dark'\n'prefer-light'",
              "accent-color": "enum\n'blue'\n'teal'\n'green'"}

    def run(*args):
        calls.append(args)
        cmd = args[0]
        if cmd == "get":
            return db[(args[1], args[2])]
        if cmd == "set":
            v = args[3]
            db[(args[1], args[2])] = v if v[:1] in "['@" else repr(v)
            user_set.add((args[1], args[2]))
            return ""
        if cmd == "range":
            return ranges.get(args[2], "type s")
        if cmd == "list-recursively":
            rows = [f"{s} {k} {v}" for (s, k), v in db.items() if s == args[1]]
            if not rows:
                raise gs.GSettingsError(f"No such schema “{args[1]}”")
            return "\n".join(rows)
        if cmd == "list-schemas":
            return "\n".join(sorted({s for s, _ in db}))
        raise AssertionError(args)
    monkeypatch.setattr(gs, "_run", run)
    monkeypatch.setattr(gs, "is_user_set", lambda s, k: (s, k) in user_set)
    monkeypatch.setattr(gs, "schema_xml", lambda: {
        "org.gnome.desktop.wm.keybindings": {"path": "/org/gnome/desktop/wm/keybindings/", "keys": {
            "close": {"type": "as", "default": "['<Alt>F4']", "summary": "Close window"},
            "maximize": {"type": "as", "default": "['<Super>Up']", "summary": "Maximize window"}}},
        "org.gnome.settings-daemon.plugins.media-keys": {"path": "/x/", "keys": {
            "home": {"type": "as", "default": "['<Super>e']", "summary": "Home folder"}}}})
    monkeypatch.setattr(theme, "_available", lambda key: (
        [x.strip("'") for x in ranges[key].splitlines()[1:]] if key in ranges else ["Adwaita", "HighContrast"]))
    taken = []

    def take(files, reason, reapply=None, after=None):
        taken.append({"files": files, "reason": reason, "reapply": reapply})
        from pathlib import Path
        return Path("/tmp/snap-test")
    monkeypatch.setattr(snapshots, "take", take)
    return {"db": db, "calls": calls, "snaps": taken}


def test_undo_command_resets_defaults_and_sets_user_values(fake):
    assert gs.undo_command("org.gnome.desktop.interface", "color-scheme") == \
        ["gsettings", "reset", "org.gnome.desktop.interface", "color-scheme"]
    assert gs.undo_command("org.gnome.desktop.interface", "accent-color") == \
        ["gsettings", "set", "org.gnome.desktop.interface", "accent-color", "'blue'"]


def test_set_setting_dry_run_and_real(fake):
    out = gs.set_setting("org.gnome.desktop.interface", "color-scheme", "prefer-dark")
    assert "[dry run]" in out and "'prefer-dark'" in out and fake["snaps"] == []
    gs.set_setting("org.gnome.desktop.interface", "color-scheme", "prefer-dark", dry_run=False)
    assert fake["db"][("org.gnome.desktop.interface", "color-scheme")] == "'prefer-dark'"
    (s,) = fake["snaps"]
    assert s["files"] == [] and s["reapply"][0][:2] == ["gsettings", "reset"]


def test_dconf_path_from_schema_xml(fake):
    assert gs.dconf_path("org.gnome.desktop.wm.keybindings", "close") == "/org/gnome/desktop/wm/keybindings/close"
    assert gs.dconf_path("org.example.custom:/a/b/", "name") == "/a/b/name"
    assert gs.dconf_path("org.unknown", "k") is None


def test_theme(fake):
    assert theme.current_theme()["color_scheme"] == "default"
    with pytest.raises(ValueError, match="must be one of"):
        theme.set_theme(accent_color="mauve")
    with pytest.raises(ValueError, match="nothing"):
        theme.set_theme()
    assert "[dry run]" in theme.set_theme(color_scheme="prefer-dark", accent_color="teal")
    theme.set_theme(color_scheme="prefer-dark", accent_color="teal", dry_run=False)
    assert fake["db"][("org.gnome.desktop.interface", "accent-color")] == "'teal'"
    assert [c[:2] for c in fake["snaps"][0]["reapply"]] == [["gsettings", "reset"], ["gsettings", "set"]]


@pytest.mark.parametrize("text,accel", [
    ("Super+Shift+Left", "<Super><Shift>Left"), ("meta+e", "<Super>e"), ("Win+E", "<Super>e"),
    ("Ctrl+Alt+T", "<Control><Alt>t"), ("<Super>e", "<Super>e"), ("Ctrl++", "<Control>plus")])
def test_to_accel(text, accel):
    assert sc.to_accel(text) == accel


def test_display_and_norm():
    assert sc.display("<Super><Shift>Page_Up") == "Super+Shift+Page_Up"
    assert sc.display("<Primary><Alt>t") == "Ctrl+Alt+T"
    assert sc.norm("<Primary>t") == sc.norm("<Control>T")
    assert sc.parse_accels("@as []") == [] and sc.parse_accels("['<Super>e', 'disabled']") == ["<Super>e"]
    assert sc.parse_accels("true") is None


def test_list_shortcuts(fake):
    r = sc.list_shortcuts()
    actions = {x["action"] for x in r["shortcuts"]}
    assert actions == {"close", "maximize", "toggle-overview", "home"}  # custom-keybindings skipped
    home = sc.list_shortcuts(key="Meta+E")["shortcuts"]
    assert [(x["name"], x["keys"]) for x in home] == [("Home folder", ["Super+E"])]
    mx = sc.list_shortcuts(search="maximize")["shortcuts"][0]
    assert mx["keys"] == [] and mx["default_keys"] == ["Super+Up"]
    assert sc.list_shortcuts(assigned_only=True)["total"] == 3


def test_set_shortcut(fake):
    with pytest.raises(ValueError, match="already in use"):
        sc.set_shortcut("org.gnome.desktop.wm.keybindings", "maximize", ["Super+S"], dry_run=False)
    assert "dry_run" in sc.set_shortcut("org.gnome.desktop.wm.keybindings", "maximize", ["Super+Up"])
    r = sc.set_shortcut("org.gnome.desktop.wm.keybindings", "maximize", ["Super+Up", "Super+K"], dry_run=False)
    assert r["keys_now"] == ["Super+Up", "Super+K"]
    assert fake["db"][("org.gnome.desktop.wm.keybindings", "maximize")] == "['<Super>Up', '<Super>k']"
    sc.set_shortcut("org.gnome.desktop.wm.keybindings", "close", [], dry_run=False)
    assert fake["db"][("org.gnome.desktop.wm.keybindings", "close")] == "@as []"
    with pytest.raises(ValueError, match="no shortcut"):
        sc.set_shortcut("org.gnome.desktop.wm.keybindings", "nope", [])


def test_tiers(fake, monkeypatch):
    monkeypatch.setattr(policy, "tiers", lambda: {**policy.DEFAULTS, "write": False})
    for f in (lambda: gs.set_setting("a", "b", "c"), lambda: theme.set_theme(color_scheme="default"),
              lambda: sc.set_shortcut("a", "b", [])):
        with pytest.raises(policy.Denied):
            f()


# -- events on GNOME ----------------------------------------------------------------
def test_gnome_event_kinds(monkeypatch):
    monkeypatch.setattr(events, "DESKTOP", "gnome")
    assert events.available_kinds() == set(events.KINDS)
    assert events._matches("config") == events.GNOME_MATCHES["config"]
    assert "org.plasmamcp.Shell" in events._matches("windows")[0]
    monkeypatch.setattr(events, "DESKTOP", "other")
    with pytest.raises(ValueError, match="unsupported"):
        asyncio.run(events.Hub().subscribe(["windows"]))


def test_dconf_and_gnome_screensaver_signals():
    h = events.Hub()
    h.active = {"config", "screen"}
    h._locked = False

    def sig(path, iface, member, signature, body):
        return Message(message_type=MessageType.SIGNAL, path=path, interface=iface, member=member,
                       signature=signature, body=body, sender=":1.9")
    h._on_message(sig("/ca/desrt/dconf/Writer/user", events.DCONF, "Notify", "sass",
                      ["/org/gnome/desktop/interface/color-scheme", [""], "tag"]))
    h._on_message(sig("/ca/desrt/dconf/Writer/user", events.DCONF, "Notify", "sass",
                      ["/org/gnome/desktop/wm/keybindings/", ["close", "maximize"], "tag"]))
    h._on_message(sig("/org/gnome/ScreenSaver", events.GNOME_SCREENSAVER, "ActiveChanged", "b", [True]))
    got = [(e["type"], e.get("keys")) for e in h.buf]
    assert got == [("config_changed", ["/org/gnome/desktop/interface/color-scheme"]),
                   ("config_changed", ["/org/gnome/desktop/wm/keybindings/close",
                                       "/org/gnome/desktop/wm/keybindings/maximize"]),
                   ("screen_locked", None)]


def test_forwarded_notify_copy_is_ignored():
    from dbus_next import Variant
    from plasma_mcp.tools import notifications as n
    body = ["app", 0, "", "hi", "there", [], {"urgency": Variant("y", 0)}, -1]
    real = Message(message_type=MessageType.METHOD_CALL, destination=n.SVC, path=n.PATH,
                   interface=n.SVC, member="Notify", signature="susssasa{sv}i", body=body)
    fwd = Message(message_type=MessageType.METHOD_CALL, destination=":1.15", path=n.PATH,
                  interface=n.SVC, member="Notify", signature="susssasa{sv}i", body=body)
    assert n.parse_notify(real)["summary"] == "hi" and n.parse_notify(fwd) is None
