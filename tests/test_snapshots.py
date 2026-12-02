import importlib


def test_snapshot_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    from plasma_mcp import snapshots
    importlib.reload(snapshots)
    (tmp_path / "cfg").mkdir()
    rc = tmp_path / "cfg" / "kwinrc"
    rc.write_text("[Windows]\nFocusPolicy=ClickToFocus\n")
    snapshots.take(["kwinrc", "newrc"], "test")
    rc.write_text("changed")
    (tmp_path / "cfg" / "newrc").write_text("created after snapshot")
    assert set(snapshots.restore(snapshots.latest())) == {"kwinrc", "newrc"}
    assert "ClickToFocus" in rc.read_text()
    assert not (tmp_path / "cfg" / "newrc").exists()
    assert snapshots.latest() is None


def test_restore_runs_reapply_before_files_and_after_last(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    from plasma_mcp import snapshots
    importlib.reload(snapshots)
    (tmp_path / "cfg").mkdir()
    rc, log = tmp_path / "cfg" / "kdeglobals", tmp_path / "log"
    rc.write_text("old")
    snapshots.take(["kdeglobals"], "t",
                   reapply=[["sh", "-c", f"cat {rc} >> {log}; echo >> {log}"]],
                   after=[["sh", "-c", f"cat {rc} >> {log}"], ["false"]])
    rc.write_text("new")
    out = snapshots.restore(snapshots.latest())
    assert log.read_text() == "new\nold"     # reapply saw the pre-restore file, after saw the restored one
    assert "(command failed: false)" in out


def test_latest_is_newest_within_one_second(tmp_path, monkeypatch):
    """Two snapshots in the same second: the newer one's ns % 10**6 is smaller here, which the
    old naming sorted wrong (undo then restored the older change first)."""
    import json

    from plasma_mcp import snapshots
    monkeypatch.setattr(snapshots, "STORE", tmp_path / "snaps")
    ticks = iter([1_700_000_000_000_900_000, 1_700_000_000_001_100_000])
    monkeypatch.setattr(snapshots.time, "time_ns", lambda: next(ticks))
    snapshots.take([], "older")
    snapshots.take([], "newer")
    assert json.loads((snapshots.latest() / "manifest.json").read_text())["reason"] == "newer"


def test_restore_removes_empty_second_folder(tmp_path, monkeypatch):
    from plasma_mcp import snapshots
    monkeypatch.setattr(snapshots, "STORE", tmp_path / "snaps")
    ticks = iter([1_700_000_000_000_000_001, 1_700_000_000_000_000_002])
    monkeypatch.setattr(snapshots.time, "time_ns", lambda: next(ticks))
    a, b = snapshots.take([], "a"), snapshots.take([], "b")
    snapshots.restore(b)
    assert a.parent.is_dir()  # still holds the other one
    snapshots.restore(a)
    assert list(snapshots.STORE.iterdir()) == []
