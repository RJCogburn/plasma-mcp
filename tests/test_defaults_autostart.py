"""Default applications (tools/defaults.py), autostart (tools/autostart.py), inifile edits."""
import pytest

from plasma_mcp import inifile, policy, snapshots
from plasma_mcp.tools import autostart, defaults, settings


def desktop(**kv):
    body = "\n".join(f"{k}={v}" for k, v in {"Type": "Application", "Exec": "x %U", **kv}.items())
    return f"[Desktop Entry]\n{body}\n"


@pytest.fixture
def xdg(tmp_path, monkeypatch):
    cfg, sysdir = tmp_path / "cfg", tmp_path / "etc"
    data, sysdata = tmp_path / "data" / "applications", tmp_path / "sys" / "applications"
    for d in (cfg, sysdir / "autostart", data, sysdata):
        d.mkdir(parents=True)
    (sysdata / "kate.desktop").write_text(desktop(Name="Kate", MimeType="text/plain;"))
    (sysdata / "okular.desktop").write_text(desktop(Name="Okular", MimeType="application/pdf;text/plain;"))
    (sysdata / "handler.desktop").write_text(desktop(Name="Handler", NoDisplay="true",
                                                     MimeType="x-scheme-handler/foo;"))
    (sysdata / "calc.desktop").write_text(desktop(Name="Calc"))
    (sysdir / "autostart" / "agent.desktop").write_text(desktop(Name="Agent"))
    (sysdir / "autostart" / "gnomeonly.desktop").write_text(desktop(Name="G", OnlyShowIn="GNOME;"))
    monkeypatch.setattr(snapshots, "CONFIG_HOME", cfg)
    monkeypatch.setattr(snapshots, "STORE", tmp_path / "snaps")
    monkeypatch.setenv("XDG_CONFIG_DIRS", str(sysdir))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_DATA_DIRS", str(tmp_path / "sys"))
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "KDE")
    monkeypatch.setattr(policy, "tiers", lambda: dict(policy.DEFAULTS))
    monkeypatch.setattr(defaults, "_xdg_query", lambda mime: None)
    monkeypatch.setattr(defaults.shutil, "which", lambda name: None)  # no kbuildsycoca6
    kde = {}
    monkeypatch.setattr(settings, "read_raw", lambda f, g, k: kde.get(k))
    ran = []
    monkeypatch.setattr(defaults.subprocess, "run", lambda cmd, **kw: ran.append(cmd))
    return {"cfg": cfg, "kde": kde, "ran": ran}


def test_inifile_set_key_preserves_layout():
    text = "# c\n[A]\nx=1\n\n[B]\ny=2\n"
    assert inifile.set_key(text, "A", "z", "3") == "# c\n[A]\nx=1\nz=3\n\n[B]\ny=2\n"
    assert inifile.set_key(text, "B", "y", "5") == "# c\n[A]\nx=1\n\n[B]\ny=5\n"
    assert inifile.set_key(text, "A", "x", None) == "# c\n[A]\n\n[B]\ny=2\n"
    assert inifile.set_key(text, "C", "k", "v").endswith("y=2\n\n[C]\nk=v\n")
    assert inifile.set_key("", "C", "k", "v") == "[C]\nk=v\n"
    assert inifile.read_group(text, "B") == {"y": "2"}


def test_default_lookup_order(xdg):
    installed = defaults.apps.index(include_hidden=True)
    assert "handler.desktop" in installed
    (xdg["cfg"] / "mimeapps.list").write_text("[Default Applications]\ntext/plain=gone.desktop;kate.desktop;\n")
    assert defaults.default_for("text/plain", installed) == "kate.desktop"  # first installed
    (xdg["cfg"] / "kde-mimeapps.list").write_text("[Default Applications]\ntext/plain=okular.desktop\n")
    assert defaults.default_for("text/plain", installed) == "okular.desktop"  # desktop-specific wins
    assert defaults.candidates("text/plain", installed) == ["kate.desktop", "okular.desktop"]


def test_list_default_apps(xdg):
    (xdg["cfg"] / "mimeapps.list").write_text("[Default Applications]\nimage/jpeg=kate.desktop\n")
    rows = {r["category"]: r for r in defaults.list_default_apps()["defaults"]}
    assert rows["image_viewer"]["app"] is None
    assert rows["image_viewer"]["differs"] == {"image/jpeg": "kate.desktop"}
    assert rows["terminal"]["app"]["id"] == "org.kde.konsole.desktop"
    r = defaults.list_default_apps("pdf_viewer")
    assert r["mime_types"][0]["candidates"] == [{"id": "okular.desktop", "name": "Okular"}]
    with pytest.raises(ValueError, match="neither a category"):
        defaults.list_default_apps("text/plain\nx=y")


def test_set_default_app_writes_and_undoes(xdg):
    path = xdg["cfg"] / "mimeapps.list"
    original = "[Added Associations]\napplication/pdf=kate.desktop;\n\n[Removed Associations]\napplication/pdf=okular.desktop;\n"
    path.write_text(original)
    plan = defaults.set_default_app("pdf_viewer", "okular", dry_run=True)
    assert plan["dry_run"] and plan["files"] == ["mimeapps.list"] and path.read_text() == original
    r = defaults.set_default_app("pdf_viewer", "okular", dry_run=False)
    text = path.read_text()
    assert inifile.read_group(text, "Default Applications") == {"application/pdf": "okular.desktop"}
    assert inifile.read_group(text, "Added Associations") == {"application/pdf": "okular.desktop;kate.desktop;"}
    assert inifile.read_group(text, "Removed Associations") == {}
    assert "warning" not in r
    assert defaults.set_default_app("pdf_viewer", "okular", dry_run=False)["unchanged"]
    snapshots.restore(snapshots.latest())
    assert path.read_text() == original


def test_set_default_browser_syncs_kdeglobals(xdg):
    xdg["kde"]["BrowserApplication"] = "kate.desktop"
    r = defaults.set_default_app("browser", "okular.desktop", dry_run=False)
    assert "does not declare support" in r["warning"]
    cmds = [c for c in xdg["ran"] if "BrowserApplication" in c]
    assert cmds[-1][-1] == "okular.desktop"


def test_set_default_terminal_kde_only(xdg, monkeypatch):
    r = defaults.set_default_app("terminal", "kate", dry_run=True)
    assert r["from"]["id"] == "org.kde.konsole.desktop" and r["to"]["id"] == "kate.desktop"
    defaults.set_default_app("terminal", "kate", dry_run=False)
    assert ["kwriteconfig6", "--notify", "--file", "kdeglobals", "--group", "General",
            "--key", "TerminalApplication", "x"] in xdg["ran"]
    monkeypatch.setattr(defaults, "DESKTOP", "gnome")
    with pytest.raises(ValueError, match="only be set on KDE"):
        defaults.set_default_app("terminal", "kate", dry_run=True)


def test_list_autostart(xdg):
    (xdg["cfg"] / "autostart").mkdir()
    (xdg["cfg"] / "autostart" / "agent.desktop").write_text("[Desktop Entry]\nHidden=true\n")
    (xdg["cfg"] / "autostart" / "mine.desktop").write_text(desktop(Name="Mine", **{"X-GNOME-Autostart-enabled": "false"}))
    rows = {r["id"]: r for r in autostart.list_autostart()["entries"]}
    assert rows["agent.desktop"]["source"] == "user override" and not rows["agent.desktop"]["enabled"]
    assert rows["mine.desktop"] == {"id": "mine.desktop", "name": "Mine", "enabled": False,
                                    "source": "user", "command": "x %U"}
    assert rows["gnomeonly.desktop"]["not_on_this_desktop"]
    assert [r["id"] for r in autostart.list_autostart(include_system=False)["entries"]] == \
        ["agent.desktop", "mine.desktop"]


def test_autostart_add_disable_enable_undo(xdg):
    path = xdg["cfg"] / "autostart" / "calc.desktop"
    assert autostart.set_autostart("calc", True)["action"] == "add installed app"
    assert not path.exists()
    autostart.set_autostart("calc", True, dry_run=False)
    assert "Name=Calc" in path.read_text()
    autostart.set_autostart("calc.desktop", False, dry_run=False)
    assert inifile.read_group(path.read_text(), "Desktop Entry")["Hidden"] == "true"
    assert autostart.set_autostart("calc", False)["unchanged"]
    snapshots.restore(snapshots.latest())
    assert "Hidden" not in path.read_text()
    snapshots.restore(snapshots.latest())
    assert not path.exists()


def test_autostart_system_entries(xdg, monkeypatch):
    with pytest.raises(policy.Denied, match="dangerous"):
        autostart.set_autostart("agent", False)
    monkeypatch.setattr(policy, "tiers", lambda: {**policy.DEFAULTS, "dangerous": True})
    autostart.set_autostart("agent", False, dry_run=False)
    mask = xdg["cfg"] / "autostart" / "agent.desktop"
    assert inifile.read_group(mask.read_text(), "Desktop Entry")["Hidden"] == "true"
    mask.write_text("[Desktop Entry]\nHidden=true\n")  # a bare mask is removed to re-enable
    assert autostart.set_autostart("agent", True, dry_run=False)["action"] == "remove the user override"
    assert not mask.exists()


def test_autostart_refuses_unknown_and_paths(xdg):
    with pytest.raises(ValueError, match="bad autostart id"):
        autostart.set_autostart("../evil", True)
    with pytest.raises(ValueError, match="no autostart entry or installed app"):
        autostart.set_autostart("nope", True)
    with pytest.raises(ValueError, match="no autostart entry"):
        autostart.set_autostart("nope", False)
