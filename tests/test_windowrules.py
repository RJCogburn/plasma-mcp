"""KWin window rules (tools/windowrules.py)."""
import asyncio

import pytest

from plasma_mcp import inifile, policy, snapshots
from plasma_mcp.tools import windowrules as wr

EXISTING = """[General]
Order=kdec-a

[kdec-a]
Description=Game: always fullscreen
fullscreen=true
fullscreenrule=2
types=1
wmclass=Game
wmclasscomplete=false
wmclassmatch=2
placement=1
placementrule=2
"""


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setattr(snapshots, "CONFIG_HOME", tmp_path)
    monkeypatch.setattr(snapshots, "STORE", tmp_path / "snaps")
    monkeypatch.setattr(policy, "tiers", lambda: dict(policy.DEFAULTS))
    ran = []
    monkeypatch.setattr(wr.subprocess, "run",
                        lambda cmd, **kw: ran.append(cmd) or type("R", (), {"returncode": 0})())

    async def read():
        return {"desktops": [{"number": 1, "id": "d-1", "name": "Main"},
                             {"number": 2, "id": "d-2", "name": "Chat"}]}
    monkeypatch.setattr(wr.desktops, "read", read)
    (tmp_path / "kwinrulesrc").write_text(EXISTING)
    return {"path": tmp_path / "kwinrulesrc", "ran": ran}


def run(c):
    return asyncio.run(c)


def test_list_existing(cfg):
    (rule,) = run(wr.list_window_rules())["rules"]
    assert rule == {"id": "kdec-a", "description": "Game: always fullscreen", "enabled": True,
                    "match": {"app": "Game", "app_match": "substring"},
                    "set": {"fullscreen": {"value": True, "mode": "force"}},
                    "other": {"placement": {"value": "1", "mode": "force"}}}


def test_add_rule_writes_and_undoes(cfg):
    props = {"desktop": "Chat", "size": "800x600", "keep_above": True, "opacity_active": 80}
    plan = run(wr.add_window_rule("Chat app", props, app="chat", title=r"^Chat \d", title_match="regex"))
    assert plan["dry_run"] and cfg["path"].read_text() == EXISTING
    r = run(wr.add_window_rule("Chat app", props, app="chat", title=r"^Chat \d", title_match="regex",
                               dry_run=False))
    rid = r["rule"]["id"]
    text = cfg["path"].read_text()
    assert inifile.read_group(text, "General")["Order"] == f"kdec-a,{rid}"
    g = inifile.read_group(text, rid)
    assert g["desktops"] == "d-2" and g["desktopsrule"] == "3"
    assert g["size"] == "800,600" and g["aboverule"] == "3"
    assert g["opacityactiverule"] == "2"  # force-only property
    assert g["title"] == r"^Chat \\d"  # KConfig escaping
    (listed,) = [x for x in run(wr.list_window_rules())["rules"] if x["id"] == rid]
    assert listed["match"]["title"] == r"^Chat \d"
    assert listed["set"]["desktop"] == {"value": ["Chat"], "mode": "apply"}
    assert wr.RECONFIGURE in cfg["ran"]
    snapshots.restore(snapshots.latest())
    assert cfg["path"].read_text() == EXISTING


def test_remove_rule(cfg):
    assert run(wr.remove_window_rule("kdec-a"))["dry_run"]
    run(wr.remove_window_rule("kdec-a", dry_run=False))
    text = cfg["path"].read_text()
    assert "kdec-a]" not in text and inifile.read_group(text, "General")["Order"] == ""
    assert run(wr.list_window_rules())["rules"] == []
    with pytest.raises(ValueError, match="no window rule"):
        run(wr.remove_window_rule("kdec-a"))


@pytest.mark.parametrize("kwargs, err", [
    ({"properties": {"keep_above": True}}, "needs `app`"),
    ({"properties": {}, "app": "x"}, "nothing to set"),
    ({"properties": {"wings": True}, "app": "x"}, "unknown properties"),
    ({"properties": {"keep_above": "yes"}, "app": "x"}, "true or false"),
    ({"properties": {"opacity_active": 150}, "app": "x"}, "0-100"),
    ({"properties": {"size": [1]}, "app": "x"}, "two numbers"),
    ({"properties": {"desktop": "Nope"}, "app": "x"}, "no desktop"),
    ({"properties": {"keep_above": True}, "app": "(", "app_match": "regex"}, "regular expression"),
    ({"properties": {"keep_above": True}, "app": "a\nb"}, "control characters"),
    ({"properties": {"keep_above": True}, "app": "x", "mode": "sometimes"}, "mode must be"),
])
def test_validation(cfg, kwargs, err):
    with pytest.raises(ValueError, match=err):
        run(wr.add_window_rule("d", **kwargs))


def test_force_only_note_and_order_fallback(cfg):
    r = run(wr.add_window_rule("d", {"min_size": [100, 100]}, app="x", mode="apply"))
    assert r["notes"] == ["min_size only supports force modes; used force"]
    assert r["rule"]["set"]["min_size"]["mode"] == "force"
    cfg["path"].write_text("[General]\ncount=1\n\n[1]\nwmclass=x\nwmclassmatch=1\nabove=true\naboverule=2\n")
    assert [x["id"] for x in run(wr.list_window_rules())["rules"]] == ["1"]


def test_inifile_remove_group():
    assert inifile.remove_group("[A]\nx=1\n\n[B]\ny=2\n", "A") == "[B]\ny=2\n"
    assert inifile.remove_group("[A]\nx=1\n\n[B]\ny=2\n", "B") == "[A]\nx=1\n"
    assert inifile.groups("[A]\n[B]\n") == ["A", "B"]
