"""Virtual desktops: KDE (KWin VirtualDesktopManager, faked) and GNOME (extension + gsettings)."""
import asyncio
import json

import pytest

from plasma_mcp import policy, snapshots
from plasma_mcp.gnome import desktops as gd
from plasma_mcp.gnome import gsettings as gs
from plasma_mcp.gnome import shellext
from plasma_mcp.tools import desktops as kd


def run(coro):
    return asyncio.run(coro)


def manifests():
    return [json.loads(p.read_text()) for p in sorted(snapshots.STORE.glob("**/manifest.json"))]


@pytest.fixture(autouse=True)
def tiers(monkeypatch, tmp_path):
    monkeypatch.setattr(policy, "tiers", lambda: dict(policy.DEFAULTS))
    monkeypatch.setattr(snapshots, "STORE", tmp_path / "snaps")


@pytest.fixture
def kwin(monkeypatch):
    w = {"desks": [(0, "id-a", "Main"), (1, "id-b", "Web")], "current": "id-a", "calls": []}

    async def read():
        return {"desktops": [{"number": p + 1, "id": i, "name": n} for p, i, n in sorted(w["desks"])],
                "current": w["current"], "rows": 1}

    async def call(member, signature="", body=None, iface=kd.VDM):
        w["calls"].append([member, *(body or [])])
        if member == "createDesktop":
            w["desks"].append((body[0], "id-new", body[1]))
        elif member == "Set":
            w["current"] = body[2].value
        return []

    async def counts():
        return {"id-b": 2}
    monkeypatch.setattr(kd, "read", read)
    monkeypatch.setattr(kd, "_call", call)
    monkeypatch.setattr(kd, "_counts", counts)
    return w


def test_kde_list(kwin):
    r = run(kd.list_desktops())
    assert r["desktops"] == [{"number": 1, "name": "Main", "current": True, "windows": 0},
                             {"number": 2, "name": "Web", "current": False, "windows": 2}]
    assert r["current"] == "Main"


def test_kde_switch_by_name_or_number(kwin):
    assert run(kd.switch_desktop("Web")) == {"current": "Web", "number": 2, "previous": "Main"}
    assert kwin["current"] == "id-b"
    assert run(kd.switch_desktop("1"))["current"] == "Main"
    with pytest.raises(ValueError, match="no desktop"):
        run(kd.switch_desktop("9"))


def test_kde_add_and_undo_command(kwin):
    assert run(kd.manage_desktops("add", name="Chat")) == {"dry_run": True, "add": "Chat", "number": 3}
    assert kwin["calls"] == []
    assert run(kd.manage_desktops("add", name="Chat", dry_run=False))["done"]
    assert kwin["calls"] == [["createDesktop", 2, "Chat"]]
    assert manifests()[0]["reapply"] == [kd.restore_command(op="remove", name="Chat", position=2)]


def test_kde_rename(kwin):
    run(kd.manage_desktops("rename", desktop="Web", name="Browsing", dry_run=False))
    assert kwin["calls"] == [["setDesktopName", "id-b", "Browsing"]]
    assert manifests()[0]["reapply"] == [kd.restore_command(op="rename", current="Browsing", name="Web", position=1)]
    with pytest.raises(ValueError, match="non-empty"):
        run(kd.manage_desktops("rename", desktop="Web", name=" "))


def test_kde_remove(kwin):
    r = run(kd.manage_desktops("remove", desktop="2"))
    assert r["windows_moved_off"] == 2 and "not the windows" in r["note"]
    run(kd.manage_desktops("remove", desktop="Web", dry_run=False))
    assert kwin["calls"] == [["removeDesktop", "id-b"]]
    assert manifests()[0]["reapply"] == [kd.restore_command(op="create", name="Web", position=1)]
    kwin["desks"] = kwin["desks"][:1]
    with pytest.raises(ValueError, match="only desktop"):
        run(kd.manage_desktops("remove", desktop="Main"))


def test_validation(kwin):
    with pytest.raises(ValueError, match="action"):
        run(kd.manage_desktops("move"))
    with pytest.raises(ValueError, match="needs `desktop`"):
        run(kd.manage_desktops("remove"))


# -- GNOME ------------------------------------------------------------------------------

@pytest.fixture
def gnome(monkeypatch):
    w = {"calls": [], "gs": {(gd.MUTTER, "dynamic-workspaces"): "false",
                             (gd.WM, "num-workspaces"): "3",
                             (gd.WM, "workspace-names"): "['Main']"}}

    async def call(member, signature="", body=None, bus=None):
        w["calls"].append((member, body))
        if member == "ListWindows":
            n = int(w["gs"][(gd.WM, "num-workspaces")])
            return {"windows": [{"workspace": 2, "on_all_workspaces": False},
                                {"workspace": 0, "on_all_workspaces": True}],
                    "workspaces": n, "current_workspace": 0}
        return {}

    def get(schema, key):
        return w["gs"][(schema, key)]

    def set_raw(schema, key, value):
        w["gs"][(schema, key)] = value
    monkeypatch.setattr(shellext, "call", call)
    monkeypatch.setattr(gs, "get", get)
    monkeypatch.setattr(gs, "set_raw", set_raw)
    monkeypatch.setattr(gs, "undo_command", lambda s, k: ["gsettings", "set", s, k, w["gs"][(s, k)]])
    return w


def test_gnome_list_and_switch(gnome):
    r = run(gd.list_desktops())
    assert [d["name"] for d in r["desktops"]] == ["Main", "Workspace 2", "Workspace 3"]
    assert [d["windows"] for d in r["desktops"]] == [0, 0, 1] and r["dynamic"] is False
    assert run(gd.switch_desktop("3")) == {"current": "Workspace 3", "number": 3, "previous": "Main"}
    assert gnome["calls"][-1] == ("SwitchWorkspace", [2])


def test_gnome_add_with_name(gnome):
    run(gd.manage_desktops("add", name="Chat", dry_run=False))
    assert gnome["gs"][(gd.WM, "num-workspaces")] == "4"
    assert gnome["gs"][(gd.WM, "workspace-names")] == '["Main", "", "", "Chat"]'
    assert [c[3] for c in manifests()[0]["reapply"]] == ["num-workspaces", "workspace-names"]


def test_gnome_rename(gnome):
    run(gd.manage_desktops("rename", desktop="2", name="Web", dry_run=False))
    assert gnome["gs"][(gd.WM, "workspace-names")] == '["Main", "Web"]'


def test_gnome_remove_only_last(gnome):
    with pytest.raises(ValueError, match="from the end"):
        run(gd.manage_desktops("remove", desktop="Main"))
    r = run(gd.manage_desktops("remove", desktop="3", dry_run=False))
    assert r["windows_moved_off"] == 1 and gnome["gs"][(gd.WM, "num-workspaces")] == "2"


def test_gnome_dynamic_refuses_add_remove(gnome):
    gnome["gs"][(gd.MUTTER, "dynamic-workspaces")] = "true"
    for kw in [{"action": "add"}, {"action": "remove", "desktop": "3"}]:
        with pytest.raises(ValueError, match="dynamic-workspaces"):
            run(gd.manage_desktops(**kw))
    run(gd.manage_desktops("rename", desktop="1", name="Home", dry_run=False))  # still fine


def test_restore_finds_desktops_by_name_and_position(kwin):
    from plasma_mcp import desktop_restore as dr
    kwin["desks"] = [(0, "id-a", "Main"), (1, "id-x", "Web"), (2, "id-y", "Web")]
    run(dr.main({"op": "rename", "current": "Web", "name": "Old", "position": 2}))
    run(dr.main({"op": "remove", "name": "Web", "position": 7}))  # position gone: first match
    run(dr.main({"op": "create", "name": "Back", "position": 9}))  # clamped to the end
    assert kwin["calls"] == [["setDesktopName", "id-y", "Old"], ["removeDesktop", "id-x"],
                             ["createDesktop", 3, "Back"]]
    with pytest.raises(SystemExit, match="no desktop named"):
        run(dr.main({"op": "remove", "name": "Gone", "position": 0}))
