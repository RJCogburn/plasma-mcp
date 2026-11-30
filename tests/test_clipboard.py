"""Clipboard tools and clipboard events, with Klipper faked out."""
import asyncio

import pytest
from dbus_next import Message, MessageType

from plasma_mcp import events, policy
from plasma_mcp.tools import clipboard


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def klipper(monkeypatch):
    state = {"clip": "hello", "history": ["hello", "older"], "set": []}

    class Bus:
        async def connect(self):
            return self

        def disconnect(self):
            pass

    async def call(bus, member, signature="", body=None):
        if member == "getClipboardContents":
            return [state["clip"]]
        if member == "getClipboardHistoryMenu":
            return [state["history"]]
        if member == "setClipboardContents":
            state["set"].append(body[0])
            state["clip"] = body[0]
            return []
        raise AssertionError(member)
    monkeypatch.setattr(clipboard, "MessageBus", Bus)
    monkeypatch.setattr(clipboard, "call", call)
    return state


def tiers(monkeypatch, **on):
    monkeypatch.setattr(policy, "tiers", lambda: {**policy.DEFAULTS, **on})


def test_reading_needs_private_tier(monkeypatch, klipper):
    tiers(monkeypatch)
    with pytest.raises(policy.Denied):
        run(clipboard.get_clipboard())
    with pytest.raises(policy.Denied):
        run(clipboard.clipboard_history())


def test_get_and_history(monkeypatch, klipper):
    tiers(monkeypatch, private=True)
    assert run(clipboard.get_clipboard()) == {"text": "hello", "length": 5}
    klipper["clip"] = "x" * 50
    assert run(clipboard.get_clipboard(max_chars=10)) == {"text": "x" * 10, "length": 50, "truncated": True}
    h = run(clipboard.clipboard_history(max_items=1))
    assert h == [{"index": 0, "text": "hello", "length": 5}]


def test_set_is_dry_run_by_default(monkeypatch, klipper):
    tiers(monkeypatch)  # write is on by default; private isn't needed to write
    assert "[dry run]" in run(clipboard.set_clipboard("new"))
    assert klipper["set"] == []
    run(clipboard.set_clipboard("new", dry_run=False))
    assert klipper["set"] == ["new"]


def test_set_validation(monkeypatch, klipper):
    tiers(monkeypatch)
    with pytest.raises(ValueError):
        run(clipboard.set_clipboard(""))
    with pytest.raises(ValueError):
        run(clipboard.set_clipboard("x" * (clipboard.MAX_CHARS + 1)))
    tiers(monkeypatch, write=False)
    with pytest.raises(policy.Denied):
        run(clipboard.set_clipboard("x"))


def test_clipboard_event_kind_is_private(monkeypatch):
    tiers(monkeypatch)
    assert events.KINDS["clipboard"] == "private"
    with pytest.raises(policy.Denied):
        run(events.Hub().subscribe(["clipboard"]))


def test_clipboard_events_report_only_real_changes(monkeypatch):
    texts = ["copied", "copied", "second"]

    async def call(bus, member, signature="", body=None):
        return [texts.pop(0)]
    monkeypatch.setattr(clipboard, "call", call)

    async def go():
        h = events.Hub()
        h.active = {"clipboard"}
        h._clip = "before"
        sig = Message(message_type=MessageType.SIGNAL, path=clipboard.PATH, interface=clipboard.IFACE,
                      member="clipboardHistoryUpdated", sender=":1.7")
        for _ in range(3):
            h._on_message(sig)
            await asyncio.sleep(0)
            await asyncio.gather(*h._tasks)
        return list(h.buf)
    evs = run(go())
    assert [(e["type"], e["text"]) for e in evs] == [("clipboard_changed", "copied"),
                                                     ("clipboard_changed", "second")]


def test_server_registers_clipboard_tools():
    from plasma_mcp import server
    names = {t.name for t in asyncio.run(server.mcp.list_tools())}
    assert {"get_clipboard", "clipboard_history", "set_clipboard"} <= names
