"""MCP push: plasma://events/<kind> resources and subscription notifications (push.py)."""
import asyncio
import json
import warnings

import pytest
from mcp import Client, types
from mcp.server.subscriptions import ResourceUpdated
from mcp.shared.exceptions import MCPError

from plasma_mcp import events, policy, server

POWER = "plasma://events/power"
pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def hub(monkeypatch):
    """A fresh hub whose subscribe records kinds instead of touching D-Bus."""
    h = events.Hub()
    h.listeners = events.HUB.listeners  # keep push's listener
    started = []

    async def subscribe(kinds):
        for k in kinds:
            policy.require(events.KINDS[k])
        started.extend(kinds)
        h.active.update(kinds)
        return {"subscribed": sorted(h.active), "cursor": h.seq}

    h.subscribe = subscribe
    h.started = started
    monkeypatch.setattr(events, "HUB", h)
    monkeypatch.setattr(policy, "tiers", lambda: dict(policy.DEFAULTS))
    return h


async def test_resources_listed_per_kind():
    uris = {str(r.uri) for r in await server.mcp.list_resources()}
    assert uris == {f"plasma://events/{k}" for k in events.available_kinds()}


async def test_listen_starts_kind_and_pushes_updates(hub):
    async with Client(server.mcp) as client:
        async with client.listen(resource_subscriptions=[POWER]) as sub:
            assert hub.started == ["power"]
            hub.emit("power", "profile_changed", profile="performance")
            hub.emit("power", "profile_changed", profile="balanced")  # coalesced with the first
            event = await asyncio.wait_for(anext(sub), 2)
            assert event == ResourceUpdated(uri=POWER)
            res = await client.read_resource(POWER)
            body = json.loads(res.contents[0].text)
            assert body["subscribed"] is True
            assert [e["profile"] for e in body["events"]] == ["performance", "balanced"]


async def test_listen_refuses_private_kind_without_tier(hub):
    async with Client(server.mcp) as client:
        with pytest.raises(MCPError, match="private"):
            async with client.listen(resource_subscriptions=["plasma://events/clipboard"]):
                pass
    assert hub.started == []


async def test_read_private_kind_needs_tier(hub):
    async with Client(server.mcp) as client:
        with pytest.raises(MCPError):
            await client.read_resource("plasma://events/clipboard")


async def test_legacy_subscribe_notifies(hub):
    got = []

    async def handler(msg):
        if isinstance(msg, types.ResourceUpdatedNotification):
            got.append(str(msg.params.uri))

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # resources/subscribe is deprecated in 2026-07-28
        async with Client(server.mcp, mode="legacy", message_handler=handler) as client:
            await client.subscribe_resource(POWER)
            assert hub.started == ["power"]
            hub.emit("power", "on_battery")
            for _ in range(40):
                if got:
                    break
                await asyncio.sleep(0.05)
            assert got == [POWER]
            with pytest.raises(MCPError, match="unknown resource"):
                await client.subscribe_resource("plasma://events/nope")
            await client.unsubscribe_resource(POWER)
            got.clear()
            hub.emit("power", "on_ac")
            await asyncio.sleep(0.2)
            assert got == []


def test_emit_without_loop_is_harmless():
    h = events.Hub()
    h.listeners = events.HUB.listeners
    h.emit("power", "on_ac")  # no running loop: push skips the notification
