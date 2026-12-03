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


async def test_schemas_are_compact_and_reads_are_marked():
    async with Client(server.mcp) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
    props = tools["set_bluetooth"].input_schema["properties"]
    assert props["powered"] == {"type": "boolean"}  # optional: plain type, no anyOf/null/title
    assert props["dry_run"] == {"type": "boolean", "default": True}
    assert "title" not in tools["set_bluetooth"].input_schema
    assert not tools["set_bluetooth"].description.startswith(" ") and "\n    " not in tools["set_bluetooth"].description
    assert tools["list_audio"].annotations.read_only_hint is True
    assert tools["set_volume"].annotations is None


async def test_optional_null_still_accepted():
    async with Client(server.mcp) as client:
        r = await client.call_tool("set_volume", {"volume": 10, "device": None})
    assert r.is_error and "pass either device" in r.content[0].text


def test_compact_schema_keeps_real_unions_and_property_names():
    s = {"title": "X", "properties": {"title": {"title": "Title", "type": "string"},
                                      "v": {"anyOf": [{"type": "integer"}, {"type": "string"}], "title": "V"},
                                      "o": {"anyOf": [{"type": "array", "items": {"type": "string"}}, {"type": "null"}],
                                            "default": None, "title": "O"}}}
    assert server.compact_schema(s) == {"properties": {
        "title": {"type": "string"}, "v": {"anyOf": [{"type": "integer"}, {"type": "string"}]},
        "o": {"type": "array", "items": {"type": "string"}}}}
