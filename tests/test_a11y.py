"""accessibility_tree / set_accessibility (tools/a11y.py) with a fake AT-SPI reader."""
import asyncio

import pytest

from plasma_mcp import policy, snapshots
from plasma_mcp.tools import a11y

SHOWN = {8, 25, 30}  # enabled, showing, visible


def run(coro):
    return asyncio.run(coro)


class FakeReader:
    """refs are ("bus", "/path"); TREE maps path -> node spec."""

    def __init__(self, tree, apps=(("app", "/root"),), pids=None):
        self.tree, self._apps, self.pids = tree, list(apps), pids or {"app": 10}

    async def apps(self):
        return self._apps

    async def pid(self, name):
        return self.pids.get(name)

    async def children(self, ref):
        return [("app", p) for p in self.tree[ref[1]].get("kids", [])]

    async def basics(self, ref):
        n = self.tree[ref[1]]
        if n.get("broken"):
            raise a11y.A11yError("org.freedesktop.DBus.Error.UnknownObject")
        return {"name": n.get("name", ""), "role": n["role"], "bits": n.get("bits", SHOWN),
                "ifaces": set()}

    async def details(self, ref, b):
        n = self.tree[ref[1]]
        return {k: n[k] for k in ("bounds", "text", "value") if k in n}

    async def prop(self, dest, path, iface, name):
        assert name == "ChildCount"
        return len(self.tree[path].get("kids", []))


TREE = {
    "/root": {"role": "application", "name": "kcalc", "kids": ["/f1", "/f2"]},
    "/f1": {"role": "frame", "name": "KCalc", "bits": SHOWN | {1}, "bounds": [0, 0, 500, 600],
            "kids": ["/panel", "/hidden", "/blank", "/broken"]},
    "/f2": {"role": "frame", "name": "Settings", "kids": []},
    "/panel": {"role": "panel", "kids": ["/seven", "/entry"]},
    "/seven": {"role": "push button", "name": "Seven", "bounds": [8, 261, 78, 77],
               "kids": ["/seven-label"]},
    "/seven-label": {"role": "label", "name": "Seven"},
    "/entry": {"role": "text", "bits": SHOWN | {7, 12}, "text": "42", "bounds": [12, 49, 488, 26]},
    "/hidden": {"role": "check box", "name": "Hex", "bits": {8}},
    "/blank": {"role": "label"},
    "/broken": {"role": "label", "broken": True},
}


def win(**over):
    return {"id": "w1", "caption": "KCalc", "app": "kcalc", "pid": 10, **over}


def walk(tree=TREE, **kw):
    w = a11y.Walk(FakeReader(tree), kw.get("max_depth", 25), kw.get("max_nodes", 400),
                  kw.get("include_hidden", False))
    return w, run(w.node(("app", "/f1"), 0, []))


def test_walk_hoists_prunes_and_finds_focus():
    w, [frame] = walk()
    assert frame == {"role": "frame", "name": "KCalc", "states": ["active"],
                     "bounds": [0, 0, 500, 600], "children": [
                         {"role": "push button", "name": "Seven", "bounds": [8, 261, 78, 77]},
                         {"role": "text", "states": ["editable", "focused"], "text": "42",
                          "bounds": [12, 49, 488, 26]}]}
    assert w.focused == ["KCalc", "text"] and w.count == 3 and not w.truncated


def test_walk_include_hidden_and_limits():
    _, [frame] = walk(include_hidden=True)
    assert {"role": "check box", "name": "Hex"} in frame["children"]
    w, [frame] = walk(max_nodes=2)
    assert w.truncated and len(frame["children"]) == 1
    w, [frame] = walk(max_depth=0)
    assert w.truncated and "children" not in frame


def test_state_names_skip_quiet_bits():
    assert a11y.state_names({4, 8, 25, 30, 43}) == ["checked", "read_only"]


@pytest.mark.parametrize("over,path", [({}, "/f1"), ({"caption": "Settings — KCalc"}, "/f2"),
                                       ({"caption": "Something else"}, "/f1")])
def test_find_frame(over, path):
    assert run(a11y.find_frame(FakeReader(TREE), win(**over))) == ("app", path)


def test_find_frame_app_missing():
    with pytest.raises(a11y.A11yError, match="isn't on the accessibility bus"):
        run(a11y.find_frame(FakeReader(TREE), win(pid=99)))


def test_flatten_query_paths():
    _, tree = walk()
    assert a11y.flatten(tree, ["push", "seven"]) == [
        {"role": "push button", "name": "Seven", "bounds": [8, 261, 78, 77], "path": ["KCalc"]}]
    assert [m["role"] for m in a11y.flatten(tree, ["42"])] == ["text"]


@pytest.fixture
def fake_bus(monkeypatch):
    monkeypatch.setattr(policy, "tiers", lambda: {**policy.DEFAULTS, "private": True})

    class Bus:
        def disconnect(self):
            pass

    async def connect():
        return Bus(), Bus(), True

    monkeypatch.setattr(a11y, "_connect", connect)
    monkeypatch.setattr(a11y, "Reader", lambda bus: FakeReader(TREE))


def test_accessibility_tree_full_and_query(fake_bus):
    r = run(a11y.accessibility_tree(win()))
    assert r["tree"]["name"] == "KCalc" and r["nodes"] == 3 and r["focused"] == ["KCalc", "text"]
    assert r["window"] == {"id": "w1", "caption": "KCalc", "app": "kcalc"}
    q = run(a11y.accessibility_tree(win(), query="seven"))
    assert [m["name"] for m in q["matches"]] == ["Seven"] and "tree" not in q


def test_disabled_hint_only_when_app_missing(fake_bus, monkeypatch):
    class Bus:
        def disconnect(self):
            pass

    async def connect():
        return Bus(), Bus(), False

    monkeypatch.setattr(a11y, "_connect", connect)
    assert run(a11y.accessibility_tree(win()))["nodes"] == 3  # GTK-style app: works while off
    with pytest.raises(a11y.A11yError, match="set_accessibility"):
        run(a11y.accessibility_tree(win(pid=99)))


def test_accessibility_tree_needs_private(monkeypatch):
    monkeypatch.setattr(policy, "tiers", lambda: dict(policy.DEFAULTS))
    with pytest.raises(policy.Denied):
        run(a11y.accessibility_tree(win()))


class SessionBus:
    def __init__(self, enabled):
        self.enabled, self.sets = enabled, []

    async def call(self, msg):
        from dbus_next import MessageType, Variant

        class R:
            message_type = MessageType.METHOD_RETURN
            body = []
        if msg.member == "Get":
            R.body = [Variant("b", self.enabled)]
        elif msg.member == "Set":
            self.sets.append(msg.body[2].value)
        return R()

    def disconnect(self):
        pass


@pytest.fixture
def session(monkeypatch, tmp_path):
    bus = SessionBus(False)

    class MB:
        async def connect(self):
            return bus

    monkeypatch.setattr(a11y, "MessageBus", MB)
    monkeypatch.setattr(policy, "tiers", lambda: dict(policy.DEFAULTS))
    monkeypatch.setattr(snapshots, "STORE", tmp_path / "snaps")
    return bus


def test_set_accessibility_dry_run_and_snapshot(session):
    assert run(a11y.set_accessibility(True)) == {"dry_run": True, "enabled": False,
                                                  "would_set": True}
    assert session.sets == []
    r = run(a11y.set_accessibility(True, dry_run=False))
    assert r["enabled"] and r["previous"] is False and session.sets == [True]
    import json
    manifest = json.loads(next(snapshots.STORE.glob("**/manifest.json")).read_text())
    assert manifest["reapply"] == [a11y._set_cmd(False)]


def test_set_accessibility_noop(session):
    r = run(a11y.set_accessibility(False, dry_run=False))
    assert r["note"] == "already set" and session.sets == []


def test_tree_tool_registered():
    from plasma_mcp import server
    names = {t.name for t in run(server.mcp.list_tools())}
    assert {"accessibility_tree", "accessibility_status", "set_accessibility"} <= names
