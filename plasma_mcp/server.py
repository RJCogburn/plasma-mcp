"""MCP entry point (stdio). Register with Claude Code:

    claude mcp add plasma -- uv --directory ~/Desktop/Dev/plasma-mcp run plasma-mcp
"""
from __future__ import annotations

import functools
import inspect
from contextlib import asynccontextmanager

from typing import Literal

from mcp.server.mcpserver import Image, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.shared.exceptions import MCPError
from mcp.types import ToolAnnotations

from . import __version__, events, policy
from .desktop import DESKTOP, GNOME, KDE
from .push import Push
from .gnome import clipboard as gnome_clipboard
from .gnome import gsettings as gnome_settings
from .gnome import shortcuts as gnome_shortcuts
from .gnome import theme as gnome_theme
from .gnome import windows as gnome_windows
from .gnome import displays as gnome_displays
from .gnome import desktops as gnome_desktops
from .gnome import nightlight as gnome_nightlight
from .gnome import inputdevices as gnome_input
from .gnome import wallpaper as gnome_wallpaper
from .gnome import powersettings as gnome_power
from .gnome import fonts as gnome_fonts
from .tools import a11y, audio, autostart, bluetooth, defaults, desktops, displays, network, nightlight
from .tools import fonts as fonts_mod
from .tools import inhibit, powersettings, wallpaper, windowrules
from .tools import inputdevices
from .tools import screenshot as shots
from .tools import (apps, clipboard, media, notifications, panels, power, settings, shortcuts,
                    theme, windows)


@asynccontextmanager
async def _lifespan(_server):
    try:
        yield {}
    finally:
        PUSH.close()
        await events.HUB.close()  # unload the KWin event script, drop D-Bus matches


mcp = MCPServer("plasma", version=__version__, lifespan=_lifespan)
PUSH = Push(mcp)  # plasma://events/<kind> resources + subscription notifications


def tool(*desktops: str, name: str | None = None):
    """Register an MCP tool only on the given desktops (all when none are given). KDE and
    GNOME variants of the same tool share `name`."""
    def deco(fn):
        if not desktops or DESKTOP in desktops:
            mcp.tool(name=name)(_explained(fn))
            _tidy(mcp._tool_manager._tools[name or fn.__name__])
        return fn
    return deco


READ_ONLY = {"current_theme", "check_theme", "theme_guide", "theme_options", "clipboard_history",
             "accessibility_tree", "poll_events", "watch_notifications", "screenshot"}


def is_read_only(name: str) -> bool:
    """Tools that only look (MCP readOnlyHint): clients may run them without asking."""
    return name.startswith(("list_", "get_")) or name.endswith("_status") or name in READ_ONLY


def compact_schema(s):
    """Smaller input schema for the same arguments: no generated titles, and an optional
    argument (default None) is advertised as its plain type instead of anyOf [type, null].
    Arguments are still validated by the SDK's own model, so None stays accepted."""
    if isinstance(s, list):
        return [compact_schema(x) for x in s]
    if not isinstance(s, dict):
        return s
    out = {}
    for k, v in s.items():
        if k == "title":
            continue
        if k in ("properties", "$defs"):
            out[k] = {name: compact_schema(sub) for name, sub in v.items()}
        else:
            out[k] = compact_schema(v)
    alts = out.get("anyOf")
    if alts and len(alts) == 2 and {"type": "null"} in alts and "default" in out and out["default"] is None:
        (keep,) = [a for a in alts if a != {"type": "null"}]
        out.pop("anyOf")
        out.pop("default")
        out = {**keep, **out}
    return out


def _tidy(t) -> None:
    t.description = inspect.cleandoc(t.description or "")
    t.parameters = compact_schema(t.parameters)
    if is_read_only(t.name):
        t.annotations = ToolAnnotations(read_only_hint=True)


def _explained(fn):
    """The SDK hides the text of any exception that isn't a ToolError ("Error executing
    tool X"), but our errors are written for the agent ("no audio device 'x'; see
    list_audio", "tier 'dangerous' is disabled") -> pass them on as ToolErrors."""
    def why(e: Exception) -> ToolError:
        return ToolError(str(e) or type(e).__name__)

    if inspect.iscoroutinefunction(fn):
        @functools.wraps(fn)
        async def wrapper(*a, **kw):
            try:
                return await fn(*a, **kw)
            except (MCPError, ToolError):
                raise
            except Exception as e:
                raise why(e) from e
    else:
        @functools.wraps(fn)
        def wrapper(*a, **kw):
            try:
                return fn(*a, **kw)
            except (MCPError, ToolError):
                raise
            except Exception as e:
                raise why(e) from e
    return wrapper


@tool(KDE)
def get_setting(file: str, group: str, key: str) -> str:
    """Read a KConfig value, e.g. file='kwinrc', group='Windows', key='FocusPolicy'.
    Nested groups use '/', e.g. 'Containments/1/General'."""
    return settings.get_setting(file, group, key)


@tool(KDE)
def set_setting(file: str, group: str, key: str, value: str, dry_run: bool = True) -> str:
    """Write a KConfig value. Defaults to dry_run=True: show the change first, then call
    again with dry_run=False. Every real write is snapshotted; use undo_last to revert."""
    return settings.set_setting(file, group, key, value, dry_run)


@tool()
def undo_last() -> str:
    """Restore the config files from the most recent snapshot."""
    return settings.undo_last()


@tool()
async def media_status() -> list[dict]:
    """List MPRIS media players with playback status and current track."""
    return await media.media_status()


@tool()
async def media_play_pause(player: str) -> str:
    """Toggle play/pause on a player (name as returned by media_status)."""
    return await media.media_play_pause(player)


@tool(KDE)
async def list_windows() -> dict:
    """List normal windows (id, app, caption, desktops, geometry, active/minimized) plus
    the virtual desktops. Use the `id` with focus / move_to_desktop / tile."""
    return await windows.list_windows()


@tool(KDE)
async def focus_window(window_id: str) -> dict:
    """Activate a window (un-minimizes it and switches to its desktop)."""
    return await windows.focus(window_id)


@tool(KDE)
async def move_to_desktop(window_id: str, desktop: str) -> dict:
    """Move a window to a virtual desktop, given by name or 1-based number."""
    return await windows.move_to_desktop(window_id, desktop)


@tool(KDE)
async def tile_window(window_id: str, mode: str) -> dict:
    """Tile a window: left, right, top, bottom (quick tile halves), maximize, unmaximize.
    Activates the window first."""
    return await windows.tile(window_id, mode)


@tool(KDE)
def current_theme() -> dict:
    """Current look-and-feel package, color scheme, Plasma style, icons and cursor."""
    return theme.current_theme()


@tool(KDE)
def theme_guide() -> str:
    """KDE Customizer's theme spec format (TOML). Read this before writing a theme spec."""
    return theme.theme_guide()


@tool(KDE)
def check_theme(spec: str) -> str:
    """Validate a KDE Customizer theme spec (.toml path): contrast + missing installed themes."""
    return theme.check_theme(spec)


@tool(KDE)
def apply_theme(spec: str, layout: bool = False, dry_run: bool = True) -> str:
    """Build and apply a KDE Customizer theme spec (.toml path). Defaults to dry_run=True,
    which shows the check result and the exact install script. layout=True also replaces
    panels (needs the 'dangerous' tier). Real applies are snapshotted; undo_last restores
    the previous theme live."""
    return theme.apply_theme(spec, layout, dry_run)


@tool()
async def notify(summary: str, body: str = "", urgency: str = "normal",
                 timeout_ms: int = -1, icon: str = "") -> int:
    """Show a desktop notification; returns its id. urgency: low | normal | critical
    (only critical pops up while Do Not Disturb is on — use it sparingly)."""
    return await notifications.notify(summary, body, urgency=urgency,
                                      timeout_ms=timeout_ms, icon=icon)


@tool()
async def close_notification(notification_id: int) -> str:
    """Close a notification previously returned by notify."""
    return await notifications.close_notification(notification_id)


@tool()
async def notification_status() -> dict:
    """Notification server info and whether Do Not Disturb is on."""
    return await notifications.notification_status()


@tool()
async def watch_notifications(seconds: float = 10.0, max_count: int = 20,
                              app_filter: str | None = None) -> list[dict]:
    """Collect notifications sent by ANY app for up to `seconds` (max 120). Reads private
    content (chat messages etc.), so it needs the 'private' tier in ~/.config/plasma-mcp.toml."""
    return await notifications.watch_notifications(seconds, max_count, app_filter)


@tool()
async def power_status() -> dict:
    """AC vs battery, the lid, laptop batteries and wireless peripherals (mouse, keyboard,
    headset: percentage, state, warning, minutes to empty/full) and the power profile. On KDE
    and GNOME also `inhibitors` (apps currently keeping the machine awake) and
    `our_inhibitions` (from inhibit_sleep)."""
    out = await power.power_status()
    if DESKTOP in (KDE, GNOME):
        out["inhibitors"] = await inhibit.list_inhibitors()
        out["our_inhibitions"] = inhibit.ours()
    return out


@tool(KDE)
def get_power_settings() -> dict:
    """Idle power settings per power profile (ac, battery, low_battery): minutes until the
    screen dims, turns off and the machine suspends (0 = never) and the suspend action; the
    screen lock (auto_lock, lock_minutes of idle, lock_on_resume); the active profile."""
    return powersettings.get_power_settings()


@tool(GNOME, name="get_power_settings")
async def gnome_get_power_settings() -> dict:
    """Idle power settings: minutes until the screen blanks (0 = never) and whether it dims
    first; automatic suspend per power source (ac, battery: minutes, action); the screen lock
    (auto_lock, lock_delay_seconds after the screen blanks)."""
    return await gnome_power.get_power_settings()


@tool(KDE)
def set_power_settings(profile: Literal["ac", "battery", "low_battery"] = "ac",
                       dim_minutes: float | None = None, screen_off_minutes: float | None = None,
                       suspend_minutes: float | None = None,
                       suspend_action: Literal["sleep", "hibernate", "shutdown", "lock"] | None = None,
                       auto_lock: bool | None = None, lock_minutes: int | None = None,
                       lock_on_resume: bool | None = None, dry_run: bool = True) -> dict:
    """Change idle power settings for one power profile: minutes until the screen dims, turns
    off, and the machine suspends (0 = never), what auto-suspend does; and the screen lock
    (auto_lock, lock_minutes of idle, lock_on_resume; shared by all profiles). Only given
    settings change. For a temporary "stay awake", use inhibit_sleep instead. Undoable with
    undo_last. dry_run (default) shows the plan."""
    return powersettings.set_power_settings(profile, dim_minutes, screen_off_minutes, suspend_minutes,
                                            suspend_action, auto_lock, lock_minutes, lock_on_resume,
                                            dry_run)


@tool(GNOME, name="set_power_settings")
async def gnome_set_power_settings(profile: Literal["ac", "battery"] = "ac",
                                   screen_off_minutes: float | None = None, dim: bool | None = None,
                                   suspend_minutes: float | None = None,
                                   suspend_action: Literal["suspend", "hibernate", "shutdown", "logout",
                                                           "interactive"] | None = None,
                                   auto_lock: bool | None = None, lock_delay_seconds: int | None = None,
                                   dry_run: bool = True) -> dict:
    """Change idle power settings: minutes until the screen blanks (0 = never; shared by ac
    and battery), dimming, automatic suspend for `profile` (minutes, 0 = never; action), and
    the screen lock (auto_lock, lock_delay_seconds after blanking). Only given settings
    change. For a temporary "stay awake", use inhibit_sleep instead. Undoable with undo_last.
    dry_run (default) shows the plan."""
    return await gnome_power.set_power_settings(profile, screen_off_minutes, dim, suspend_minutes,
                                                suspend_action, auto_lock, lock_delay_seconds, dry_run)


@tool(KDE, GNOME)
async def inhibit_sleep(minutes: float = 60, reason: str = "agent task", screen: bool = False) -> dict:
    """Keep the machine from sleeping for `minutes` (max 1440), e.g. during a long build or
    download; `screen` also keeps the screen on and unlocked. Shown to the user as held by
    plasma-mcp with `reason`. Ends after `minutes`, with release_inhibit, or when this server
    stops. Changes no settings."""
    return await inhibit.inhibit_sleep(minutes, reason, screen)


@tool(KDE, GNOME)
async def release_inhibit(inhibit_id: int | None = None) -> dict:
    """End an inhibit_sleep early: one by id, or all of ours when no id is given."""
    return await inhibit.release_inhibit(inhibit_id)


@tool()
async def set_power_profile(profile: str, dry_run: bool = True) -> str:
    """Switch the power profile (usually power-saver / balanced / performance; see
    power_status). dry_run=True by default. Not a config file, so not in undo_last: the
    response names the previous profile to set back."""
    return await power.set_power_profile(profile, dry_run)


@tool(KDE)
async def list_shortcuts(search: str | None = None, key: str | None = None,
                         component: str | None = None, assigned_only: bool = False,
                         max_results: int = 200) -> dict:
    """Global shortcuts: component, action ids, friendly names, current and default keys
    (e.g. 'Meta+E'). `search` matches any field, `key` finds what uses a key combination,
    `component` filters by id or name (e.g. 'kwin'), `assigned_only` hides unbound actions."""
    return await shortcuts.list_shortcuts(search, key, component, assigned_only, max_results)


@tool(KDE)
async def set_shortcut(component: str, action: str, keys: list[str],
                       dry_run: bool = True) -> dict:
    """Set an action's global shortcut keys, e.g. keys=['Meta+Shift+T']; keys=[] removes
    them. Ids come from list_shortcuts. Refuses keys another action already uses (free
    those first). Modifiers: Meta (Super/Win), Ctrl, Alt, Shift. dry_run=True by default;
    snapshotted, undo_last restores the previous keys."""
    return await shortcuts.set_shortcut(component, action, keys, dry_run)


@tool(KDE)
async def invoke_shortcut(component: str, action: str, dry_run: bool = True) -> str:
    """Trigger a global shortcut's action directly (no key press is simulated). Some
    actions log out, shut down or close windows without asking, so this needs the
    'dangerous' tier; dry_run=True by default."""
    return await shortcuts.invoke_shortcut(component, action, dry_run)


@tool(KDE)
async def get_clipboard(max_chars: int = 10_000) -> dict:
    """The current clipboard text (text, length, truncated). Clipboards often hold
    passwords and private messages, so this needs the 'private' tier."""
    return await clipboard.get_clipboard(max_chars)


@tool(KDE)
async def clipboard_history(max_items: int = 10, max_chars: int = 2_000) -> list[dict]:
    """Recent clipboard entries, newest first (index 0 is the current clipboard). Needs
    the 'private' tier."""
    return await clipboard.clipboard_history(max_items, max_chars)


@tool(KDE)
async def set_clipboard(text: str, dry_run: bool = True) -> str:
    """Put text on the clipboard so the user can paste it. dry_run=True by default. The
    previous contents stay in clipboard history (not in undo_last)."""
    return await clipboard.set_clipboard(text, dry_run)


@tool(KDE)
async def list_panels() -> dict:
    """Panels (id, screen, location, height, alignment, hiding, length_mode, floating and
    their widgets in on-screen order) and desktops (wallpaper plugin, desktop widgets).
    Widget and container ids feed the other panel tools. `locked` = widgets are locked."""
    return await panels.list_panels()


@tool(KDE)
async def list_widget_types(search: str | None = None) -> list[dict]:
    """Installed widget plugins (e.g. org.kde.plasma.digitalclock), with name/description
    when the widget ships them. `search` filters by substring."""
    return await panels.list_widget_types(search)


@tool(KDE)
async def get_widget_config(widget_id: int, group: str = "General") -> dict:
    """A widget's config values in one group (nested groups use '/'), plus its subgroups.
    Most widgets keep their options in 'General' or 'Appearance'."""
    return await panels.get_widget_config(widget_id, group)


@tool(KDE)
async def add_widget(plugin: str, container_id: int, before_widget_id: int | None = None,
                     dry_run: bool = True) -> dict:
    """Add a widget to a panel or desktop (container_id from list_panels). In a panel it
    goes at the end, or just before `before_widget_id`. Needs the 'dangerous' tier;
    dry_run=True by default. Snapshotted; undo_last restores (restarts plasmashell)."""
    return await panels.add_widget(plugin, container_id, before_widget_id, dry_run)


@tool(KDE)
async def remove_widget(widget_id: int, dry_run: bool = True) -> dict:
    """Remove a widget from its panel or desktop. Needs the 'dangerous' tier; dry_run=True
    by default. Snapshotted; undo_last restores it with its settings."""
    return await panels.remove_widget(widget_id, dry_run)


@tool(KDE)
async def set_panel(panel_id: int, location: str | None = None, height: int | None = None,
                    alignment: str | None = None, hiding: str | None = None,
                    length_mode: str | None = None, floating: bool | None = None,
                    dry_run: bool = True) -> dict:
    """Change a panel: location (top/bottom/left/right), height (16-300 px), alignment
    (left/center/right), hiding (none/autohide/dodgewindows/windowsgobelow), length_mode
    (fill/fit/custom), floating. Only the given ones change. Needs the 'dangerous' tier;
    dry_run=True by default. Snapshotted; undo_last restores."""
    return await panels.set_panel(panel_id, location, height, alignment, hiding,
                                  length_mode, floating, dry_run)


@tool(KDE)
async def add_panel(location: str = "top", screen: int = 0, widgets: list[str] | None = None,
                    dry_run: bool = True) -> dict:
    """Create a panel on a screen (0-based) with the given widget plugins in order. Needs
    the 'dangerous' tier; dry_run=True by default. Snapshotted; undo_last removes it."""
    return await panels.add_panel(location, screen, widgets, dry_run)


@tool(KDE)
async def remove_panel(panel_id: int, dry_run: bool = True) -> dict:
    """Remove a panel and all its widgets. Needs the 'dangerous' tier; dry_run=True by
    default (shows what's on it). Snapshotted; undo_last brings it back."""
    return await panels.remove_panel(panel_id, dry_run)


@tool(KDE)
async def set_widget_config(widget_id: int, group: str, key: str, value: str,
                            dry_run: bool = True) -> dict:
    """Set one widget option, e.g. a digital clock's group='Appearance' key='showSeconds'
    value='Always'. Read the current keys with get_widget_config first. Needs the
    'dangerous' tier; dry_run=True by default. Snapshotted; undo_last restores."""
    return await panels.set_widget_config(widget_id, group, key, value, dry_run)


@tool()
async def subscribe_events(kinds: list[str]) -> dict:
    """Start buffering desktop events in the background, then read them with poll_events.
    Kinds: windows (window_opened / window_closed / window_focused), desktops
    (desktop_switched / added / removed / renamed), media (playback / track /
    player_opened / player_closed), config (config_changed: KConfig file + group/key names,
    e.g. the user changed a setting or theme), screen (screen_locked / screen_unlocked),
    notifications (other apps' notifications; needs the 'private' tier), clipboard
    (clipboard_changed with the new text; needs the 'private' tier), power (on_battery /
    on_ac, battery_level every 5%, battery_state, battery_warning, device_added / removed
    incl. wireless mice and headsets, profile_changed, lid_closed / opened, suspending /
    resumed, shutting_down), network (network_changed: state, internet, primary connection,
    wifi_enabled), bluetooth (adapter_on / adapter_off, device_connected / disconnected,
    device_paired).
    Returns the current `cursor`: pass it to poll_events to get only events after now."""
    return await events.HUB.subscribe(kinds)


@tool()
async def poll_events(cursor: int = 0, wait_seconds: float = 0, max_count: int = 50,
                      kinds: list[str] | None = None) -> dict:
    """Get buffered events with seq > cursor (oldest first) plus the next `cursor` to pass
    back. wait_seconds (max 120) long-polls: return as soon as an event arrives, or empty
    after the wait. `kinds` filters (events of other kinds are skipped, not kept).
    `missed` > 0 means events fell out of the 1000-event buffer between polls."""
    policy.require("read")
    return await events.HUB.poll(cursor, wait_seconds, max_count, kinds,
                                 allowed=events.allowed_kinds())


@tool()
async def unsubscribe_events(kinds: list[str] | None = None) -> dict:
    """Stop listening for the given event kinds (all when omitted)."""
    return await events.HUB.unsubscribe(kinds)


# -- GNOME backend (phase 1: gsettings; windows/clipboard need a Shell extension) ------
@tool(GNOME, name="get_setting")
def gnome_get_setting(schema: str, key: str) -> str:
    """Read a gsettings value as GVariant text, e.g. schema='org.gnome.desktop.interface',
    key='color-scheme'. Relocatable schemas: 'schema:/path/'. Discover keys with
    list_settings."""
    return gnome_settings.get_setting(schema, key)


@tool(GNOME, name="set_setting")
def gnome_set_setting(schema: str, key: str, value: str, dry_run: bool = True) -> str:
    """Write a gsettings value (GVariant text: 'text' or a bare word for strings, true,
    42, ['a', 'b']). dry_run=True by default shows the old value and the allowed range.
    Snapshotted; undo_last restores the old value (or the default)."""
    return gnome_settings.set_setting(schema, key, value, dry_run)


@tool(GNOME)
def list_settings(schema: str | None = None, search: str | None = None) -> dict:
    """Without `schema`: installed gsettings schemas (`search` filters). With `schema`: its
    keys, current values and one-line summaries."""
    return gnome_settings.list_settings(schema, search)


@tool(GNOME, name="current_theme")
def gnome_current_theme() -> dict:
    """Dark/light preference (color_scheme), accent color, GTK, icon and cursor themes."""
    return gnome_theme.current_theme()


@tool(GNOME)
def theme_options() -> dict:
    """Allowed values for set_theme: color schemes, accent colors and installed GTK, icon
    and cursor themes."""
    return gnome_theme.theme_options()


@tool(GNOME)
def set_theme(color_scheme: str | None = None, accent_color: str | None = None,
              gtk_theme: str | None = None, icon_theme: str | None = None,
              cursor_theme: str | None = None, dry_run: bool = True) -> str:
    """Change GNOME's appearance, e.g. color_scheme='prefer-dark', accent_color='teal'.
    Only the given ones change; values are checked against theme_options. dry_run=True by
    default. Snapshotted; undo_last reverts."""
    return gnome_theme.set_theme(color_scheme, accent_color, gtk_theme, icon_theme,
                                 cursor_theme, dry_run)


@tool(GNOME, name="list_shortcuts")
def gnome_list_shortcuts(search: str | None = None, key: str | None = None,
                         component: str | None = None, assigned_only: bool = False,
                         max_results: int = 200) -> dict:
    """Keyboard shortcuts (window manager, Shell, media keys): schema (component), key
    (action), summary and current/default keys like 'Super+Shift+Left'. `key` finds what
    uses a combination; `component` filters by schema."""
    return gnome_shortcuts.list_shortcuts(search, key, component, assigned_only, max_results)


@tool(GNOME, name="set_shortcut")
def gnome_set_shortcut(component: str, action: str, keys: list[str],
                       dry_run: bool = True) -> dict:
    """Set a shortcut's keys, e.g. keys=['Super+Shift+T']; keys=[] disables it. Ids come
    from list_shortcuts. Refuses keys already in use. Modifiers: Super (Meta/Win), Ctrl,
    Alt, Shift. dry_run=True by default; snapshotted, undo_last restores."""
    return gnome_shortcuts.set_shortcut(component, action, keys, dry_run)


@tool(GNOME, name="list_windows")
async def gnome_list_windows() -> dict:
    """List windows (id, app, caption, workspace, geometry, active/minimized/maximized) and
    the workspaces. Use the `id` with focus_window / move_to_desktop / tile_window. Needs
    the plasma-mcp GNOME Shell extension (`plasma-mcp install-gnome-extension`)."""
    return await gnome_windows.list_windows()


@tool(GNOME, name="focus_window")
async def gnome_focus_window(window_id: str) -> dict:
    """Activate a window (switches to its workspace and un-minimizes it)."""
    return await gnome_windows.focus(window_id)


@tool(GNOME, name="move_to_desktop")
async def gnome_move_to_desktop(window_id: str, desktop: str) -> dict:
    """Move a window to a workspace, by name or 1-based number."""
    return await gnome_windows.move_to_desktop(window_id, desktop)


@tool(GNOME, name="tile_window")
async def gnome_tile_window(window_id: str, mode: str) -> dict:
    """Tile a window: left, right, top, bottom (halves of its monitor's work area),
    maximize, unmaximize. Fixed-size dialogs may ignore it."""
    return await gnome_windows.tile(window_id, mode)


def _windows():
    return gnome_windows if DESKTOP == GNOME else windows


@tool(KDE, GNOME)
async def minimize_window(window_id: str, minimized: bool = True) -> dict:
    """Minimize a window, or restore it with minimized=false (focus_window also restores)."""
    return await _windows().set_minimized(window_id, minimized)


@tool(KDE, GNOME)
async def move_resize_window(window_id: str, x: int, y: int, width: int, height: int) -> dict:
    """Move and resize a window to the given frame geometry in screen pixels (unmaximizes it
    first). Read monitor-relative positions from other windows' geometry in list_windows. The
    window manager may clamp to the app's size limits; re-read with list_windows after ~0.5 s."""
    return await _windows().move_resize(window_id, x, y, width, height)


@tool(KDE, GNOME)
async def close_window(window_id: str, dry_run: bool = True) -> dict:
    """Close a window like its close button does (apps with unsaved work can still ask to
    save; nothing is killed). Not undoable. Needs the 'dangerous' tier. dry_run (default)
    only shows which window would close."""
    policy.require("dangerous")
    w = _windows()
    if dry_run:
        return {"dry_run": True, "would_close": await w.describe(window_id)}
    return {"closed": await w.close(window_id)}


@tool(KDE)
async def list_window_rules() -> dict:
    """KWin window rules: id, description, enabled, what they match (app = the `app` field of
    list_windows, and/or title; exact / substring / regex) and what they set, each property
    with its mode."""
    return await windowrules.list_window_rules()


@tool(KDE)
async def add_window_rule(description: str, properties: dict, app: str | None = None,
                          title: str | None = None,
                          app_match: Literal["exact", "substring", "regex"] = "exact",
                          title_match: Literal["exact", "substring", "regex"] = "substring",
                          mode: Literal["apply", "force", "remember", "apply_now", "force_temporarily",
                                        "dont_affect"] | None = None,
                          dry_run: bool = True) -> dict:
    """Add a KWin window rule for normal windows matching `app` (list_windows' `app`, e.g.
    "firefox") and/or `title`. `properties` maps names to values: desktop (name or number, or
    a list), screen (0-based), position [x, y], size [w, h], min_size, max_size, keep_above,
    keep_below, fullscreen, maximize_horizontal, maximize_vertical, minimized, no_border,
    skip_taskbar, skip_pager, skip_switcher, exclude_from_capture (true/false),
    opacity_active, opacity_inactive (0-100), accept_focus, closeable. `mode` (default apply,
    or force for size limits, opacity, focus and closeable): apply = when the window opens,
    force = always, remember, apply_now = to open windows once, force_temporarily. Undoable
    with undo_last. dry_run (default) shows the rule."""
    return await windowrules.add_window_rule(description, properties, app, title, app_match,
                                             title_match, mode, dry_run)


@tool(KDE)
async def remove_window_rule(rule_id: str, dry_run: bool = True) -> dict:
    """Delete a KWin window rule by id (from list_window_rules). Undoable with undo_last.
    dry_run (default) shows the rule that would go."""
    return await windowrules.remove_window_rule(rule_id, dry_run)


@tool()
def list_apps(query: str | None = None) -> dict:
    """Installed applications (desktop entries shown in the app menu): id, name, generic
    name, comment, categories. `query` filters by words in any of those (e.g. "text editor")."""
    return apps.list_apps(query)


@tool()
async def launch_app(app_id: str, dry_run: bool = True) -> dict:
    """Start an installed application by its desktop id from list_apps (e.g.
    "org.kde.kate.desktop"; the .desktop suffix is optional). Only installed apps can be
    launched, never arbitrary commands. Not undoable: close it with close_window. On KDE and
    GNOME waits up to 5 s and returns the app's new windows (ids for the window tools).
    dry_run (default) only shows what would be launched."""
    lister = _windows().list_windows if DESKTOP in (KDE, GNOME) else None
    return await apps.launch_app(app_id, dry_run=dry_run, list_windows=lister)


@tool()
def list_default_apps(target: str | None = None) -> dict:
    """Default applications. No target: one row per category (browser, email, file_manager,
    text_editor, image_viewer, pdf_viewer, video_player, music_player; terminal on KDE) with
    the app and its MIME types (`differs` lists types that open elsewhere). With a category or
    a MIME type ("text/markdown", "x-scheme-handler/https"): the default plus installed apps
    that can open it (candidates for set_default_app)."""
    return defaults.list_default_apps(target)


@tool()
def set_default_app(target: str, app_id: str, dry_run: bool = True) -> dict:
    """Make an installed app (desktop id, e.g. "org.kde.okular.desktop") the default for a
    category from list_default_apps (all of its MIME types) or for one MIME type. Writes
    ~/.config/mimeapps.list (on KDE also kdeglobals for browser/terminal). Undoable with
    undo_last. dry_run (default) only shows the change."""
    return defaults.set_default_app(target, app_id, dry_run)


@tool()
def list_autostart(include_system: bool = True) -> dict:
    """Programs started at login: id, name, enabled, source (user / system / user override
    of a system entry), command; `not_on_this_desktop` marks entries for other desktops."""
    return autostart.list_autostart(include_system)


@tool()
def set_autostart(entry_id: str, enabled: bool, dry_run: bool = True) -> dict:
    """Switch a login autostart entry (id from list_autostart) on or off, or start an
    installed app at login (desktop id from list_apps, enabled=true). Never arbitrary
    commands. Switching off a system entry needs the 'dangerous' tier (they are usually
    session services). Takes effect at next login; undoable with undo_last. dry_run
    (default) only shows the change."""
    return autostart.set_autostart(entry_id, enabled, dry_run)


@tool()
async def screenshot(window_id: str | None = None, interactive: bool = False, max_size: int = 1568,
                     format: Literal["png", "jpeg"] = "png") -> list[Image | dict]:
    """Take a screenshot through xdg-desktop-portal and return it as an image (scaled so the
    longest edge is at most max_size; the full-resolution file path is in the result).
    interactive=true opens the portal's dialog so the user picks and approves each shot (read
    tier). interactive=false captures the whole desktop without a dialog once the user has
    granted the portal permission; it needs the 'private' tier. window_id (KDE, GNOME; with
    interactive=false) crops to that window, which should be active so nothing covers it."""
    kde_gnome = DESKTOP in (KDE, GNOME)
    data, info = await shots.screenshot(
        window_id, interactive, max_size, format,
        list_windows=_windows().list_windows if kde_gnome else None,
        screens=_windows().screens if kde_gnome else None)
    return [Image(data=data, format=format), info]


@tool()
async def accessibility_status() -> dict:
    """Whether accessibility is on (Qt/KDE apps only expose their UI while it is) and which
    apps are on the accessibility bus."""
    return await a11y.status()


@tool()
async def set_accessibility(enabled: bool, dry_run: bool = True) -> dict:
    """Turn the desktop's accessibility support on or off (org.a11y.Status IsEnabled), which
    accessibility_tree needs for Qt/KDE apps. Undoable with undo_last. dry_run (default)
    only shows the current state."""
    return await a11y.set_accessibility(enabled, dry_run)


@tool(KDE, GNOME)
async def accessibility_tree(window_id: str, query: str | None = None, max_nodes: int = 400,
                             include_hidden: bool = False) -> dict:
    """Read a window's UI structure through the accessibility bus (AT-SPI): each element's
    role, name, notable states (focused, checked, selected, ...), text, value and bounds
    relative to the window. Read-only: nothing is clicked. Unnamed layout containers are
    left out; `focused` is the path to the focused element. `query` returns only the
    elements whose role, name or text contain all its words, each with its path. Needs the
    'private' tier (it reads app content) and accessibility on (set_accessibility)."""
    policy.require("private")
    listing = await _windows().list_windows()
    win = next((w for w in listing["windows"] if w["id"] == str(window_id)), None)
    if win is None:
        raise ValueError(f"no window with id {window_id}")
    return await a11y.accessibility_tree(win, query, max_nodes=max_nodes,
                                         include_hidden=include_hidden)


def _desktops():
    return gnome_desktops if DESKTOP == GNOME else desktops


@tool(KDE, GNOME)
async def list_desktops() -> dict:
    """Virtual desktops (GNOME: workspaces) in order: number, name, which is current, and how
    many windows each holds."""
    return await _desktops().list_desktops()


@tool(KDE, GNOME)
async def switch_desktop(desktop: str) -> dict:
    """Switch to a virtual desktop, by name or 1-based number. Returns the previous one."""
    return await _desktops().switch_desktop(desktop)


@tool(KDE, GNOME)
async def manage_desktops(action: Literal["add", "remove", "rename"], desktop: str | None = None,
                          name: str | None = None, dry_run: bool = True) -> dict:
    """Add a desktop at the end (`name` optional), remove one, or rename one (`desktop`: name
    or 1-based number; `name`: the new name). Removing moves its windows to a neighbouring
    desktop. Undoable (undo of a removal brings the desktop back, not the windows). On GNOME,
    add/remove need dynamic workspaces off and only the last workspace can be removed.
    dry_run (default) only shows the plan."""
    return await _desktops().manage_desktops(action, desktop, name, dry_run)


@tool(KDE, GNOME)
async def night_light_status() -> dict:
    """Night Light (warmer colours at night): enabled, whether it is tinting the screen now,
    colour temperatures in kelvin and the schedule (KDE: mode constant or schedule, next
    transition; GNOME: automatic sunset-to-sunrise or manual hours)."""
    if DESKTOP == GNOME:
        return await gnome_nightlight.night_light_status()
    return await nightlight.night_light_status()


@tool(KDE)
async def set_night_light(enabled: bool | None = None,
                          mode: Literal["constant", "schedule"] | None = None,
                          temperature: int | None = None, day_temperature: int | None = None,
                          dry_run: bool = True) -> dict:
    """Change Night Light: turn it on/off, mode 'constant' (always warm) or 'schedule' (warm
    from sunset to sunrise, using the system's Night Time schedule), night `temperature` and
    `day_temperature` in kelvin (1000-6500, lower = warmer; 4500 is the default night value).
    Only the given settings change. Undoable with undo_last. dry_run (default) shows the plan."""
    return await nightlight.set_night_light(enabled, mode, temperature, day_temperature, dry_run)


@tool(GNOME, name="set_night_light")
async def gnome_set_night_light(enabled: bool | None = None,
                                schedule: Literal["automatic", "manual"] | None = None,
                                from_hour: float | None = None, to_hour: float | None = None,
                                temperature: int | None = None, dry_run: bool = True) -> dict:
    """Change Night Light: turn it on/off, schedule 'automatic' (sunset to sunrise) or
    'manual' (from_hour to to_hour, hours of the day such as 20.5 = 20:30), `temperature` in
    kelvin (lower = warmer; GNOME's default is 2700). Only the given settings change.
    Undoable with undo_last. dry_run (default) shows the plan."""
    return await gnome_nightlight.set_night_light(enabled, schedule, from_hour, to_hour,
                                                  temperature, dry_run)


@tool(KDE)
def get_fonts() -> dict:
    """System fonts by role (general, fixed, small, toolbar, menu, window_title): family, size
    in points, weight (400 regular, 700 bold), italic; `default: true` when unset. Also the
    font rendering settings (antialiasing, hinting, subpixel, forced DPI), read-only."""
    return fonts_mod.get_fonts()


@tool(KDE)
def set_fonts(fonts: dict[str, str | float | dict], dry_run: bool = True) -> dict:
    """Change system fonts. `fonts` maps roles (general, fixed, small, toolbar, menu,
    window_title) to a font: 'Inter 10' (family + size), 'Inter' or 11 (change only one), or
    {family, size, weight 100-900, italic}. Unnamed parts keep their current value; families
    must be installed. Running KDE apps update at once. Undoable with undo_last. dry_run
    (default) shows the plan."""
    return fonts_mod.set_fonts(fonts, dry_run)


@tool(GNOME, name="get_fonts")
def gnome_get_fonts() -> dict:
    """System fonts by role (general, document, fixed, window_title): family (may include a
    style such as 'Bold') and size in points; plus text_scale, antialiasing, hinting and the
    rendering mode (automatic or manual)."""
    return gnome_fonts.get_fonts()


@tool(GNOME, name="set_fonts")
def gnome_set_fonts(fonts: dict[str, str | float | dict] | None = None, text_scale: float | None = None,
                    antialiasing: Literal["none", "grayscale", "rgba"] | None = None,
                    hinting: Literal["none", "slight", "medium", "full"] | None = None,
                    dry_run: bool = True) -> dict:
    """Change system fonts and text rendering. `fonts` maps roles (general, document, fixed,
    window_title) to 'Family [Style] Size' (e.g. 'Inter 11', 'Inter Bold 11'), a family alone,
    a size alone, or {family, size}. text_scale 0.5-3.0 enlarges all text (1.0 normal).
    antialiasing/hinting also switch font rendering to manual. Undoable with undo_last.
    dry_run (default) shows the plan."""
    return gnome_fonts.set_fonts(fonts, text_scale, antialiasing, hinting, dry_run)


@tool()
def list_wallpapers(query: str | None = None, limit: int = 100) -> dict:
    """Installed wallpapers (the wallpapers/ and backgrounds/ data folders): name, path and
    kind (image, KDE wallpaper package, GNOME slideshow XML). `query` filters by words in the
    name or path. Pass a name or path to set_wallpaper."""
    return wallpaper.list_wallpapers(query, limit)


@tool(KDE, GNOME)
async def get_wallpaper() -> dict:
    """The current desktop wallpaper: KDE per screen (plugin, image path, fill); GNOME the
    light- and dark-style images, fill and background colour."""
    if DESKTOP == GNOME:
        return await gnome_wallpaper.get_wallpaper()
    return await wallpaper.get_wallpaper()


@tool(KDE, GNOME)
async def set_wallpaper(image: str, screen: int | None = None,
                        fill: Literal["crop", "fit", "stretch", "center", "tile", "span"] | None = None,
                        dry_run: bool = True) -> dict:
    """Set the desktop wallpaper to an image file, a KDE wallpaper package folder, or an
    installed wallpaper's name from list_wallpapers. KDE: all screens, or one `screen` (index
    from get_wallpaper). GNOME: one background for all screens (light and dark style); 'span'
    is GNOME only. `fill` keeps the current one when left out. Undoable with undo_last.
    dry_run (default) shows the plan and the current wallpaper."""
    if DESKTOP == GNOME:
        return await gnome_wallpaper.set_wallpaper(image, screen, fill, dry_run)
    if fill == "span":
        raise ValueError("fill 'span' is GNOME only; KDE sets each screen on its own")
    return await wallpaper.set_wallpaper(image, screen, fill, dry_run)


def _input():
    return gnome_input if DESKTOP == GNOME else inputdevices


@tool(KDE, GNOME)
async def list_input_devices() -> dict:
    """Mice, touchpads and keyboards with their settings: pointer speed (-1..1), acceleration
    (flat/adaptive), natural scroll, left-handed, scroll speed, tap-to-click, ...; keyboard
    repeat (delay in ms, rate per second) and layouts. KDE lists settings per device (id
    for set_pointer); GNOME per class (mouse, touchpad)."""
    return await _input().list_input_devices()


@tool(KDE, GNOME)
async def set_pointer(device: str, speed: float | None = None,
                      acceleration: Literal["flat", "adaptive"] | None = None,
                      natural_scroll: bool | None = None, left_handed: bool | None = None,
                      scroll_speed: float | None = None, middle_click_emulation: bool | None = None,
                      tap_to_click: bool | None = None, disable_while_typing: bool | None = None,
                      scroll_method: Literal["two_finger", "edge"] | None = None,
                      dry_run: bool = True) -> dict:
    """Change mouse or touchpad settings. `device`: KDE an id or name from list_input_devices,
    GNOME 'mouse' or 'touchpad'. speed -1 (slowest) to 1 (fastest), scroll_speed a
    multiplier (KDE only). Only the given settings change; ones the device doesn't support
    are refused. Undoable with undo_last. dry_run (default) shows the plan."""
    return await _input().set_pointer(device, speed, acceleration, natural_scroll, left_handed,
                                      scroll_speed, middle_click_emulation, tap_to_click,
                                      disable_while_typing, scroll_method, dry_run)


@tool(KDE, GNOME)
async def set_keyboard(repeat: bool | None = None, repeat_delay_ms: int | None = None,
                       repeat_rate: float | None = None, dry_run: bool = True) -> dict:
    """Keyboard key repeat: on/off, delay before repeating (ms, 100-5000) and rate (repeats
    per second). Undoable with undo_last. dry_run (default) shows the plan."""
    return await _input().set_keyboard(repeat, repeat_delay_ms, repeat_rate, dry_run)


@tool(KDE, GNOME)
async def set_keyboard_layouts(layouts: list[str], dry_run: bool = True) -> dict:
    """Replace the keyboard layout list (first = default), XKB codes with optional variant:
    ["us", "de(nodeadkeys)"]. Unknown codes are refused with suggestions. Needs the
    'dangerous' tier (a wrong list makes typing hard for the user). Undoable with undo_last.
    dry_run (default) shows the current and new list."""
    return await _input().set_keyboard_layouts(layouts, dry_run)


@tool(KDE)
async def switch_keyboard_layout(layout: str) -> dict:
    """Switch the active keyboard layout to one of the configured ones (code such as "de",
    its name, or 1-based number). Returns the previous one."""
    return await inputdevices.switch_keyboard_layout(layout)


def _displays():
    return gnome_displays if DESKTOP == GNOME else displays


@tool(KDE, GNOME)
async def list_displays() -> dict:
    """Connected monitors: name, enabled, primary, current mode (e.g. "3840x2160@60"),
    refresh rate, scale, rotation, logical geometry (the coordinates windows use), available
    modes, and on KDE brightness (0-100, SDR screens with DDC/CI) and HDR."""
    return await _displays().list_displays()


@tool(KDE, GNOME)
async def set_display(name: str, mode: str | None = None, scale: float | None = None,
                      rotation: Literal["normal", "left", "right", "inverted"] | None = None,
                      position: list[int] | None = None, enabled: bool | None = None,
                      primary: bool | None = None, brightness: int | None = None,
                      dry_run: bool = True) -> dict:
    """Change one monitor: mode ("1920x1080@60", "1920x1080" = highest refresh, or
    "preferred"), scale, rotation, position [x, y] in logical pixels, enabled, primary, or
    brightness 0-100 (KDE only). Layout changes ask the user on screen to keep them and
    revert after 20 s otherwise; the call waits for the answer (`confirmation`: kept,
    reverted or timeout). Undoable with undo_last. dry_run (default) only shows the change."""
    return await _displays().set_display(name, mode, scale, rotation, position, enabled, primary,
                                         brightness, dry_run)


@tool()
async def list_audio() -> dict:
    """Audio outputs (speakers, headphones, HDMI) and inputs (microphones) with volume (%),
    mute and which is the default, plus the apps currently playing or recording."""
    return await audio.list_audio()


@tool()
async def set_volume(device: str | None = None, stream: str | None = None,
                     volume: int | None = None, muted: bool | None = None,
                     dry_run: bool = True) -> dict:
    """Set volume (0-100 %) and/or mute for a device ("default-output", "default-input", a
    device name, or part of its description from list_audio) or for an app's playing stream
    (`stream`: its id or app name, e.g. "Firefox"). Undoable. dry_run (default) only shows
    the current level."""
    return await audio.set_volume(device, stream, volume, muted, dry_run)


@tool()
async def set_default_audio(device: str, dry_run: bool = True) -> dict:
    """Make a device (name or part of its description) the default output or input. Apps
    following the default move to it. Undoable. dry_run (default) only shows the change."""
    return await audio.set_default(device, dry_run)


@tool()
async def network_status() -> dict:
    """Network state: internet reachability, the primary connection, devices (ethernet, Wi-Fi)
    with their connection and IPv4 address, Wi-Fi on/off, and the saved connections."""
    return await network.network_status()


@tool()
async def list_wifi(rescan: bool = False) -> dict:
    """Wi-Fi networks in range (SSID, signal %, band, security, whether saved/connected).
    rescan=True asks for a fresh scan first (takes ~4 s)."""
    return await network.list_wifi(rescan)


@tool()
async def set_network(wifi: bool | None = None, connect: str | None = None,
                      disconnect: str | None = None, dry_run: bool = True) -> dict:
    """Exactly one of: turn Wi-Fi on/off (`wifi`), bring up a SAVED connection (`connect`:
    its name or Wi-Fi SSID; new networks/passwords are set up in the system settings), or
    take one down (`disconnect`: a connection or interface name). Taking down the internet
    connection needs the 'dangerous' tier. Undoable. dry_run (default) only shows the plan."""
    return await network.set_network(wifi, connect, disconnect, dry_run)


@tool()
async def bluetooth_status(include_unpaired: bool = False) -> dict:
    """Bluetooth adapters (powered, discoverable) and paired devices (kind, connected,
    battery %). include_unpaired also lists nearby devices seen but never paired."""
    return await bluetooth.bluetooth_status(include_unpaired)


@tool()
async def set_bluetooth(powered: bool | None = None, discoverable: bool | None = None,
                        connect: str | None = None, disconnect: str | None = None,
                        adapter: str | None = None, dry_run: bool = True) -> dict:
    """Exactly one of: adapter `powered` on/off, `discoverable` on/off, `connect` or
    `disconnect` a PAIRED device (name or address; pairing is done in the system settings).
    Cutting off a connected keyboard/mouse/controller needs the 'dangerous' tier. Undoable.
    dry_run (default) only shows the plan."""
    return await bluetooth.set_bluetooth(powered, discoverable, connect, disconnect, adapter, dry_run)


@tool(GNOME, name="get_clipboard")
async def gnome_get_clipboard(max_chars: int = 10_000) -> dict:
    """The current clipboard text. Needs the 'private' tier (the extension checks it too)."""
    return await gnome_clipboard.get_clipboard(max_chars)


@tool(GNOME, name="set_clipboard")
async def gnome_set_clipboard(text: str, dry_run: bool = True) -> str:
    """Put text on the clipboard. dry_run=True by default. GNOME keeps no clipboard
    history, so the previous contents are replaced for good."""
    return await gnome_clipboard.set_clipboard(text, dry_run)


def main():
    import sys
    cmd = sys.argv[1] if len(sys.argv) > 1 else None
    if cmd in ("install-gnome-extension", "uninstall-gnome-extension"):
        from .gnome import install
        print(install.install() if cmd.startswith("install") else install.uninstall())
        return
    if cmd in ("-h", "--help"):
        print("usage: plasma-mcp                        run the MCP server (stdio)\n"
              "       plasma-mcp install-gnome-extension   install the GNOME Shell bridge\n"
              "       plasma-mcp uninstall-gnome-extension remove it")
        return
    mcp.run()


if __name__ == "__main__":
    main()
