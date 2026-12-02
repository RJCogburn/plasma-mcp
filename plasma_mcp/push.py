"""MCP push: one resource per event kind (plasma://events/<kind>) whose subscribers are told
when new events of that kind arrive, so clients don't have to long-poll poll_events.

Clients subscribe either with a subscriptions/listen stream (MCP 2026-07-28) or with
resources/subscribe (earlier protocol versions). Subscribing starts the kind's event source,
exactly like subscribe_events, and needs the same tier. Updates are coalesced: one
notification per kind per event-loop tick, however many events arrived in it.
"""
from __future__ import annotations

import asyncio
import json

from mcp import types
from mcp.server.subscriptions import ListenHandler, ResourceUpdated
from mcp.shared.exceptions import MCPError
from mcp_types.jsonrpc import INVALID_PARAMS

from . import events, policy

PREFIX = "plasma://events/"
RECENT = 50  # events of the kind returned by a read

DESCRIPTIONS = {
    "windows": "window opened / closed / focused",
    "desktops": "virtual desktop switched / added / removed / renamed",
    "media": "MPRIS playback and track changes, players opened / closed",
    "config": "settings changed (KConfig files on KDE, dconf keys on GNOME)",
    "screen": "screen locked / unlocked",
    "notifications": "notifications sent by any app (private tier)",
    "clipboard": "clipboard changed (private tier)",
    "power": "AC, battery, lid, power profile, sleep and shutdown",
    "network": "network state, internet reachability, primary connection, Wi-Fi on/off",
    "bluetooth": "Bluetooth adapter on/off, devices connected / disconnected / paired",
}


def uri(kind: str) -> str:
    return PREFIX + kind


def kind_of(u: str) -> str | None:
    u = str(u)
    k = u.removeprefix(PREFIX)
    return k if u.startswith(PREFIX) and k in events.available_kinds() else None


def read(kind: str) -> str:
    policy.require(events.KINDS[kind])
    evs = [e for e in events.HUB.buf if e["kind"] == kind][-RECENT:]
    return json.dumps({"kind": kind, "subscribed": kind in events.HUB.active,
                       "cursor": events.HUB.seq, "events": evs})


def _conn(ctx):
    return getattr(ctx.session, "_connection", ctx.session)


class Push:
    def __init__(self, server):
        self.bus = server._subscriptions          # MCPServer's subscriptions/listen fan-out
        # uri -> {connection: session} for clients that used resources/subscribe. Keyed by the
        # connection because the SDK hands each request its own ServerSession object.
        self.legacy: dict[str, dict] = {}
        self._pending: set[str] = set()
        self._tasks: set[asyncio.Task] = set()
        events.HUB.listeners.append(self._on_event)
        for kind in sorted(events.available_kinds()):
            server.resource(uri(kind), name=f"{kind}-events", title=f"{kind} events",
                            description=f"Recent {kind} events ({DESCRIPTIONS[kind]}). Subscribe "
                                        "to be notified when new ones arrive.",
                            mime_type="application/json")(self._reader(kind))
        low = server._lowlevel_server
        low.add_request_handler("resources/subscribe", types.SubscribeRequestParams, self._subscribe)
        low.add_request_handler("resources/unsubscribe", types.UnsubscribeRequestParams,
                                self._unsubscribe)
        self._listen = ListenHandler(self.bus)
        low.add_request_handler("subscriptions/listen", types.SubscriptionsListenRequestParams,
                                self._on_listen)

    def close(self) -> None:
        self._listen.close()  # end open listen streams gracefully

    @staticmethod
    def _reader(kind: str):
        def read_kind() -> str:
            return read(kind)
        return read_kind

    async def _start(self, u: str, strict: bool) -> None:
        kind = kind_of(u)
        if kind is None:
            if strict:
                raise MCPError(INVALID_PARAMS, f"unknown resource {u}; available: "
                               f"{[uri(k) for k in sorted(events.available_kinds())]}")
            return  # a listen stream may name other URIs; they're honored and never fire
        try:
            await events.HUB.subscribe([kind])
        except (policy.Denied, ValueError) as e:
            raise MCPError(INVALID_PARAMS, str(e)) from e

    async def _subscribe(self, ctx, params) -> types.EmptyResult:
        await self._start(params.uri, strict=True)
        self.legacy.setdefault(str(params.uri), {})[_conn(ctx)] = ctx.session
        return types.EmptyResult()

    async def _unsubscribe(self, ctx, params) -> types.EmptyResult:
        self.legacy.get(str(params.uri), {}).pop(_conn(ctx), None)
        return types.EmptyResult()

    async def _on_listen(self, ctx, params):
        for u in params.notifications.resource_subscriptions or ():
            await self._start(u, strict=False)
        return await self._listen(ctx, params)

    def _on_event(self, kind: str) -> None:
        u = uri(kind)
        if u in self._pending:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return  # no server running (e.g. unit tests emitting directly)
        self._pending.add(u)
        t = loop.create_task(self._flush(u))
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)

    async def _flush(self, u: str) -> None:
        self._pending.discard(u)
        await self.bus.publish(ResourceUpdated(uri=u))
        for conn, s in list(self.legacy.get(u, {}).items()):
            try:
                await s.send_resource_updated(u)
            except Exception:
                self.legacy[u].pop(conn, None)  # connection gone
