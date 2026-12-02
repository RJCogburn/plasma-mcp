"""Tool errors reach the agent with their message (the SDK hides non-ToolError text)."""
import pytest
from mcp import Client

from plasma_mcp import policy, server

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


async def test_value_error_text_reaches_client():
    async with Client(server.mcp) as client:
        r = await client.call_tool("set_volume", {"volume": 10})
    assert r.is_error and "pass either device" in r.content[0].text


async def test_denied_tier_text_reaches_client(monkeypatch):
    monkeypatch.setattr(policy, "tiers", lambda: {**policy.DEFAULTS, "write": False})
    async with Client(server.mcp) as client:
        r = await client.call_tool("set_network", {"wifi": True})
    assert r.is_error and "tier 'write' is disabled" in r.content[0].text


async def test_wrapped_tools_keep_their_schema():
    async with Client(server.mcp) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
    props = tools["set_bluetooth"].input_schema["properties"]
    assert {"powered", "discoverable", "connect", "disconnect", "adapter", "dry_run"} <= set(props)
    assert "PAIRED" in tools["set_bluetooth"].description
