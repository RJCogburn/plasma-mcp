"""MCP entry point (stdio). Register with Claude Code:

    claude mcp add plasma -- uv --directory ~/Desktop/Dev/plasma-mcp run plasma-mcp
"""
from __future__ import annotations

from contextlib import asynccontextmanager

from mcp.server.mcpserver import MCPServer

from . import __version__, events, policy
from .tools import media, notifications, settings, theme, windows


@asynccontextmanager
async def _lifespan(_server):
    try:
        yield {}
    finally:
        await events.HUB.close()  # unload the KWin event script, drop D-Bus matches


mcp = MCPServer("plasma", version=__version__, lifespan=_lifespan)


@mcp.tool()
def get_setting(file: str, group: str, key: str) -> str:
    """Read a KConfig value, e.g. file='kwinrc', group='Windows', key='FocusPolicy'.
    Nested groups use '/', e.g. 'Containments/1/General'."""
    return settings.get_setting(file, group, key)


@mcp.tool()
def set_setting(file: str, group: str, key: str, value: str, dry_run: bool = True) -> str:
    """Write a KConfig value. Defaults to dry_run=True: show the change first, then call
    again with dry_run=False. Every real write is snapshotted; use undo_last to revert."""
    return settings.set_setting(file, group, key, value, dry_run)


@mcp.tool()
def undo_last() -> str:
    """Restore the config files from the most recent snapshot."""
    return settings.undo_last()


@mcp.tool()
async def media_status() -> list[dict]:
    """List MPRIS media players with playback status and current track."""
    return await media.media_status()


@mcp.tool()
async def media_play_pause(player: str) -> str:
    """Toggle play/pause on a player (name as returned by media_status)."""
    return await media.media_play_pause(player)


@mcp.tool()
async def list_windows() -> dict:
    """List normal windows (id, app, caption, desktops, geometry, active/minimized) plus
    the virtual desktops. Use the `id` with focus / move_to_desktop / tile."""
    return await windows.list_windows()


@mcp.tool()
async def focus_window(window_id: str) -> dict:
    """Activate a window (un-minimizes it and switches to its desktop)."""
    return await windows.focus(window_id)


@mcp.tool()
async def move_to_desktop(window_id: str, desktop: str) -> dict:
    """Move a window to a virtual desktop, given by name or 1-based number."""
    return await windows.move_to_desktop(window_id, desktop)


@mcp.tool()
async def tile_window(window_id: str, mode: str) -> dict:
    """Tile a window: left, right, top, bottom (quick tile halves), maximize, unmaximize.
    Activates the window first."""
    return await windows.tile(window_id, mode)


@mcp.tool()
def current_theme() -> dict:
    """Current look-and-feel package, color scheme, Plasma style, icons and cursor."""
    return theme.current_theme()


@mcp.tool()
def theme_guide() -> str:
    """KDE Customizer's theme spec format (TOML). Read this before writing a theme spec."""
    return theme.theme_guide()


@mcp.tool()
def check_theme(spec: str) -> str:
    """Validate a KDE Customizer theme spec (.toml path): contrast + missing installed themes."""
    return theme.check_theme(spec)


@mcp.tool()
def apply_theme(spec: str, layout: bool = False, dry_run: bool = True) -> str:
    """Build and apply a KDE Customizer theme spec (.toml path). Defaults to dry_run=True,
    which shows the check result and the exact install script. layout=True also replaces
    panels (needs the 'dangerous' tier). Real applies are snapshotted; undo_last restores
    the previous theme live."""
    return theme.apply_theme(spec, layout, dry_run)


@mcp.tool()
async def notify(summary: str, body: str = "", urgency: str = "normal",
                 timeout_ms: int = -1, icon: str = "") -> int:
    """Show a desktop notification; returns its id. urgency: low | normal | critical
    (only critical pops up while Do Not Disturb is on — use it sparingly)."""
    return await notifications.notify(summary, body, urgency=urgency,
                                      timeout_ms=timeout_ms, icon=icon)


@mcp.tool()
async def close_notification(notification_id: int) -> str:
    """Close a notification previously returned by notify."""
    return await notifications.close_notification(notification_id)


@mcp.tool()
async def notification_status() -> dict:
    """Notification server info and whether Do Not Disturb is on."""
    return await notifications.notification_status()


@mcp.tool()
async def watch_notifications(seconds: float = 10.0, max_count: int = 20,
                              app_filter: str | None = None) -> list[dict]:
    """Collect notifications sent by ANY app for up to `seconds` (max 120). Reads private
    content (chat messages etc.), so it needs the 'private' tier in ~/.config/plasma-mcp.toml."""
    return await notifications.watch_notifications(seconds, max_count, app_filter)


@mcp.tool()
async def subscribe_events(kinds: list[str]) -> dict:
    """Start buffering desktop events in the background, then read them with poll_events.
    Kinds: windows (window_opened / window_closed / window_focused), desktops
    (desktop_switched / added / removed / renamed), media (playback / track /
    player_opened / player_closed), config (config_changed: KConfig file + group/key names,
    e.g. the user changed a setting or theme), screen (screen_locked / screen_unlocked),
    notifications (other apps' notifications; needs the 'private' tier).
    Returns the current `cursor`: pass it to poll_events to get only events after now."""
    return await events.HUB.subscribe(kinds)


@mcp.tool()
async def poll_events(cursor: int = 0, wait_seconds: float = 0, max_count: int = 50,
                      kinds: list[str] | None = None) -> dict:
    """Get buffered events with seq > cursor (oldest first) plus the next `cursor` to pass
    back. wait_seconds (max 120) long-polls: return as soon as an event arrives, or empty
    after the wait. `kinds` filters (events of other kinds are skipped, not kept).
    `missed` > 0 means events fell out of the 1000-event buffer between polls."""
    policy.require("read")
    return await events.HUB.poll(cursor, wait_seconds, max_count, kinds,
                                 allowed=events.allowed_kinds())


@mcp.tool()
async def unsubscribe_events(kinds: list[str] | None = None) -> dict:
    """Stop listening for the given event kinds (all when omitted)."""
    return await events.HUB.unsubscribe(kinds)


def main():
    mcp.run()


if __name__ == "__main__":
    main()
