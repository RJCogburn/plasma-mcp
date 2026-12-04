# plasma-mcp

<!-- mcp-name: io.github.RJCogburn/plasma-mcp -->

An [MCP](https://modelcontextprotocol.io) server that lets AI agents (Claude Code, Codex,
Cursor and other MCP clients) see and control a **KDE Plasma 6** desktop. It works through
KDE's own interfaces (D-Bus, KWin scripting and KConfig) instead of screenshots and
simulated clicks.

Every write can be previewed and undone. Ask your agent to "tile my editor next to the
browser", "switch to a dark theme", "turn on Night Light and slow my mouse down" or "tell me
when the build notification arrives".

**GNOME (beta):** the same server also runs on GNOME. It detects the desktop at startup
and offers the tools that desktop supports. See [GNOME](#gnome).

Questions, ideas or something to show? Join the
[Discussions](https://github.com/RJCogburn/plasma-mcp/discussions). Bugs go in
[Issues](https://github.com/RJCogburn/plasma-mcp/issues).

## Contents

- [Requirements](#requirements)
- [Install](#install)
- [Tools](#tools)
- [GNOME](#gnome)
- [Permissions](#permissions)
- [Undo and snapshots](#undo-and-snapshots)
- [How it works](#how-it-works)
- [Limitations](#limitations)
- [Development](#development)

## Requirements

- KDE Plasma 6 (tested on Plasma 6.8, Wayland, CachyOS)
- Python 3.12+ and [uv](https://docs.astral.sh/uv/)
- `kreadconfig6` / `kwriteconfig6` and the `plasma-apply-*` tools, which ship with Plasma
- Optional: [KDE Customizer](https://github.com/RJCogburn/kde-customizer) (`kdec` on your
  `PATH`), required only for the theme tools

## Install

### As a Claude Code plugin

In Claude Code (needs [uv](https://docs.astral.sh/uv/); the plugin runs `uvx plasma-mcp`):

```text
/plugin marketplace add RJCogburn/plasma-mcp
/plugin install plasma-mcp@plasma-mcp
```

If you registered the server by hand before, remove that entry (`claude mcp remove plasma`)
so it doesn't run twice.

### From a release

Install the MCP server as a user tool:

```sh
uv tool install plasma-mcp
```

The executable will be available as `plasma-mcp`.

Register it with Claude Code:

```sh
claude mcp add --scope user plasma -- plasma-mcp
```

For another MCP client, configure it to run `plasma-mcp` over stdio.

### From source

```sh
git clone https://github.com/RJCogburn/plasma-mcp.git
cd plasma-mcp
uv sync
```

Register it with Claude Code for all your projects:

```sh
claude mcp add --scope user plasma -- uv --directory /path/to/plasma-mcp run plasma-mcp
```

Start a new Claude Code session; the tools appear as `mcp__plasma__*`.

For other MCP clients, run the stdio command `uv --directory /path/to/plasma-mcp run plasma-mcp`.

### Theme tools (optional)

Either install method needs KDE Customizer for the theme tools:

```sh
uv tool install git+https://github.com/RJCogburn/kde-customizer
```

### Upgrading

```sh
uv tool upgrade plasma-mcp
```

## Tools

The tier column refers to the permission tiers described [below](#permissions).

[Settings](#settings) · [Windows](#windows) · [Virtual desktops](#virtual-desktops) · [Input devices](#input-devices) · [Night Light and wallpaper](#night-light-and-wallpaper) · [Fonts](#fonts) · [Apps](#apps) · [Screenshots](#screenshots) · [Displays](#displays) · [Accessibility tree](#accessibility-tree) · [Theming (needs KDE Customizer)](#theming-needs-kde-customizer) · [Notifications](#notifications) · [Media](#media) · [Audio](#audio) · [Network](#network) · [Bluetooth](#bluetooth) · [Power](#power) · [Global shortcuts](#global-shortcuts) · [Clipboard](#clipboard) · [Panels and widgets](#panels-and-widgets) · [Events](#events)

### Settings

| Tool | Tier | What it does |
|---|---|---|
| `get_setting` | read | Read a KConfig value, e.g. `kwinrc` / `Windows` / `FocusPolicy`. Nested groups use `/`. |
| `set_setting` | write | Write a KConfig value. **Dry run by default.** |
| `undo_last` | write | Restore the most recent snapshot (settings or theme). |

### Windows

| Tool | Tier | What it does |
|---|---|---|
| `list_windows` | read | Each window's id, app, title, desktops, geometry and active/minimized state, plus the virtual desktops. |
| `focus_window` | write | Activate a window. It un-minimizes it and switches to its desktop. |
| `move_to_desktop` | write | Move a window to a virtual desktop, by name or 1-based number. |
| `tile_window` | write | Tile it to the `left` / `right` / `top` / `bottom` half, `maximize` or `unmaximize`. |
| `minimize_window` | write | Minimize a window, or restore it with `minimized=false`. |
| `move_resize_window` | write | Move and resize a window to an exact frame geometry (unmaximizes it first). |
| `close_window` | **dangerous** | Close a window like its close button does; apps can still ask to save unsaved work. Not undoable. **Dry run by default.** |
| `list_window_rules` | read | KDE: KWin window rules, what they match and what they set. |
| `add_window_rule` | write | KDE: a rule for windows of an `app` (as `list_windows` shows it) and/or a `title` (exact, substring or regex): desktop, screen, position, size, min/max size, keep above/below, fullscreen, maximize, minimized, no border, skip taskbar/pager/switcher, opacity, accept focus, closeable, exclude from screen capture. Each applies when the window opens (default), always (`force`), once to open windows (`apply_now`) and so on. **Dry run by default.** |
| `remove_window_rule` | write | KDE: delete a rule by id. **Dry run by default.** |

Window rules are what System Settings → Window Management → Window Rules edits, so
rules you add show up there and the other way round. Changes apply straight away and
`undo_last` reverts them.

### Virtual desktops

| Tool | Tier | What it does |
|---|---|---|
| `list_desktops` | read | Desktops in order: number, name, which is current, how many windows each holds. |
| `switch_desktop` | write | Switch to a desktop by name or 1-based number. Returns the previous one. |
| `manage_desktops` | write | `add` a desktop at the end (optional `name`), `remove` one, or `rename` one. **Dry run by default.** |

Removing a desktop moves its windows to a neighbouring one. Undo brings a removed desktop
back with its name and position, but not the windows. KDE: KWin's
`VirtualDesktopManager`. GNOME: switching needs the extension; `add` / `remove` need
dynamic workspaces off (`org.gnome.mutter dynamic-workspaces`), and GNOME only removes the
last workspace.

### Input devices

| Tool | Tier | What it does |
|---|---|---|
| `list_input_devices` | read | Mice, touchpads and keyboards with their settings, key repeat, and the keyboard layouts (current one marked). |
| `set_pointer` | write | Mouse or touchpad: `speed` (-1 to 1), `acceleration` (`flat` / `adaptive`), `natural_scroll`, `left_handed`, `scroll_speed` (KDE), `middle_click_emulation`, `tap_to_click`, `disable_while_typing`, `scroll_method` (`two_finger` / `edge`). Settings the device doesn't support are refused. **Dry run by default**; undoable. |
| `set_keyboard` | write | Key repeat on/off, `repeat_delay_ms`, `repeat_rate` (repeats per second). **Dry run by default**; undoable. |
| `set_keyboard_layouts` | **dangerous** | Replace the layout list, e.g. `["us", "de(nodeadkeys)"]` (first = default). Unknown codes are refused with suggestions. **Dry run by default**; undoable. |
| `switch_keyboard_layout` | write | KDE: switch to one of the configured layouts. |

KDE sets each device on its own (`device` = id or name from `list_input_devices`) through
KWin, which saves it to `kcminputrc`. Undo finds the device by vendor, product and name, so
it still works after a reboot renumbers the devices. GNOME applies pointer settings per
class (`device` = `mouse` or `touchpad`) and keeps input methods such as IBus when you
replace the layouts.

### Night Light and wallpaper

| Tool | Tier | What it does |
|---|---|---|
| `night_light_status` | read | Night Light on/off, whether it is tinting the screen now, temperatures in kelvin, mode and schedule. |
| `set_night_light` | write | Turn Night Light on or off and change its mode/schedule and temperature. Only the settings you pass change. **Dry run by default**; undoable. |
| `list_wallpapers` | read | Installed wallpapers from the `wallpapers/` and `backgrounds/` data folders: images, KDE wallpaper packages, GNOME slideshows. `query` filters. |
| `get_wallpaper` | read | The current wallpaper (KDE: per screen, with fill mode). |
| `set_wallpaper` | write | Set an image file, a KDE wallpaper package or an installed wallpaper's name; optional `fill` (`crop`, `fit`, `stretch`, `center`, `tile`). KDE: all screens or one `screen`. **Dry run by default**; undoable. |

KDE: `set_night_light` takes `mode` `constant` (always warm) or `schedule` (sunset to
sunrise from Plasma's Night Time settings, which also drive automatic light/dark theme
switching and stay as they are), `temperature` and `day_temperature` (1000-6500 K). GNOME:
`schedule` `automatic` (sunset to sunrise) or `manual` with `from_hour` / `to_hour`
(e.g. `20.5` = 20:30), and `temperature`. On GNOME `set_wallpaper` sets the light- and
dark-style background together, uses a wallpaper package's largest image, and also offers
`fill="span"`.

### Fonts

| Tool | Tier | What it does |
|---|---|---|
| `get_fonts` | read | System fonts by role: family, size in points (KDE also weight and italic), plus text rendering settings. |
| `set_fonts` | write | Change fonts by role. A font is `"Inter 10"`, a family alone, a size alone, or an object; parts you leave out keep their value, and the family must be installed (typos get suggestions). **Dry run by default**; undoable. |

KDE roles: `general`, `fixed`, `small`, `toolbar`, `menu`, `window_title`; objects take
`family`, `size`, `weight` (100-900) and `italic`. Running KDE apps pick up the change at
once; antialiasing and hinting are shown but not changed. GNOME roles: `general`,
`document`, `fixed`, `window_title` (a style goes in the family, e.g. `"Inter Bold 11"`);
`set_fonts` also takes `text_scale` (0.5-3.0, enlarges all text), `antialiasing` and
`hinting` (these switch font rendering to manual, or GNOME ignores them).

### Apps

| Tool | Tier | What it does |
|---|---|---|
| `list_apps` | read | Installed applications from the app menu (desktop entries): id, name, description, categories. `query` filters, e.g. `"text editor"`. |
| `launch_app` | write | Start an installed app by its desktop id. Only installed apps, never arbitrary commands. Returns the app's new windows so the window tools can act on them. **Dry run by default.** |

| `list_default_apps` | read | Default apps per category (browser, email, file manager, text editor, image/PDF viewer, video/music player; terminal on KDE), or for one category or MIME type with the installed apps that can open it. |
| `set_default_app` | write | Make an installed app the default for a category (all its MIME types) or one MIME type, e.g. `"x-scheme-handler/https"`. Writes `~/.config/mimeapps.list` (on KDE also the browser/terminal in `kdeglobals`). **Dry run by default.** |
| `list_autostart` | read | Programs started at login: user entries, system entries and user overrides of them, enabled or not. |
| `set_autostart` | write / **dangerous** | Switch an autostart entry on or off, or start an installed app at login. Never arbitrary commands. Switching off a system entry (usually a session service) needs `dangerous`. **Dry run by default.** |

Apps work on every desktop (KDE launches through `kstart`, others through `gio launch`).
Default apps and autostart follow the XDG specs, so they work on every desktop too;
autostart changes take effect at the next login.

### Screenshots

| Tool | Tier | What it does |
|---|---|---|
| `screenshot` | read (`interactive=false`: **private**) | Capture the screen through xdg-desktop-portal and return it as an image. `window_id` crops to one window. |

Screenshots only go through the desktop's screenshot portal, never a direct compositor
grab, so you stay in control:

- `interactive=true` opens the portal's dialog for every shot; you pick the area and
  confirm. Needs only the `read` tier.
- `interactive=false` (the default) captures the whole desktop without a dialog, but only
  after you have allowed screenshots once in the portal's permission prompt (KDE remembers
  it per app; on GNOME it's under Settings → Apps → Screenshots). It also needs the
  `private` tier, because it sees every window on screen.
- `window_id` (KDE and GNOME) crops to that window's frame. Focus the window first, or
  other windows may cover it.

The agent gets a copy scaled to `max_size` pixels on the longest edge (default 1568, PNG or
JPEG). The full-resolution file stays in `~/.cache/plasma-mcp/screenshots/` (the newest 20
are kept) and its path is in the result.

### Displays

| Tool | Tier | What it does |
|---|---|---|
| `list_displays` | read | Connected monitors: mode (e.g. `3840x2160@60`), refresh rate, scale, rotation, position and logical size, primary, available modes; on KDE also brightness and HDR. |
| `set_display` | write | Change a monitor's mode, scale, rotation, position, enabled state, primary, or brightness (KDE). **Dry run by default**; undoable. |

A wrong mode can leave a screen black, and the agent can't see that, so layout changes ask
**you** to confirm:

- **KDE**: a notification asks "Keep these display settings?" with Keep and Revert
  buttons. Unless you click Keep within 20 s, the previous layout comes back.
- **GNOME**: GNOME Shell shows its own "Keep these display settings?" dialog and reverts
  after 20 s.

`set_display` waits for the answer and returns `confirmation`: `kept`, `reverted` or
`timeout`. Brightness changes don't ask. `undo_last` restores the whole previous layout
(on GNOME the Shell asks you to keep the restored one too). `set_display` refuses to turn
off the last enabled display.

### Accessibility tree

| Tool | Tier | What it does |
|---|---|---|
| `accessibility_tree` | **private** | A window's UI elements: role, name, notable states (focused, checked, selected…), text, value and bounds relative to the window. `query` returns only matching elements, each with its path. KDE and GNOME. |
| `accessibility_status` | read | Whether accessibility is on, and which apps are on the accessibility bus. |
| `set_accessibility` | write | Turn accessibility on or off. **Dry run by default**; undoable. |

This reads the same accessibility data (AT-SPI) that screen readers use, so an agent can see
which buttons, fields and menus a window has without a screenshot. It is read-only: nothing
is clicked or typed. Unnamed layout containers are left out to keep the tree small, and
`focused` gives the path to the focused element.

Qt and KDE apps (and Chromium-based browsers) only expose their UI while accessibility is
on, which it usually isn't on KDE. Turn it on with `set_accessibility(enabled=true)`; running
apps join within a second. GTK apps are always available. Reading the tree needs the
`private` tier because it includes what's in text fields.

### Theming (needs KDE Customizer)

| Tool | Tier | What it does |
|---|---|---|
| `current_theme` | read | The global theme, color scheme, Plasma style, icons and cursor in use. |
| `theme_guide` | read | The theme spec format. Agents read this before writing a theme. |
| `check_theme` | read | Validate a `.toml` theme spec (contrast, missing installed themes). |
| `apply_theme` | write | Build and apply a spec. **Dry run by default.** It shows the exact install script. `layout=true` also replaces panels and needs the `dangerous` tier. |

### Notifications

| Tool | Tier | What it does |
|---|---|---|
| `notify` | write | Show a notification (`low` / `normal` / `critical`). Returns its id. |
| `close_notification` | write | Close a notification by id. |
| `notification_status` | read | Server info and whether Do Not Disturb is on. |
| `watch_notifications` | **private** | Collect notifications from *any* app for up to 120 s. |

### Media

| Tool | Tier | What it does |
|---|---|---|
| `media_status` | read | MPRIS players with playback status and the current track. |
| `media_play_pause` | write | Toggle play/pause on a player. |

### Audio

| Tool | Tier | What it does |
|---|---|---|
| `list_audio` | read | Outputs (speakers, headphones, HDMI) and inputs (microphones) with volume, mute and the default, plus the apps playing or recording. |
| `set_volume` | write | Volume (0–100 %) and/or mute for a device (`default-output`, `default-input`, a name or part of its description) or an app's stream (its id or app name). **Dry run by default.** |
| `set_default_audio` | write | Make a device the default output or input. **Dry run by default.** |

Works on every desktop with PipeWire (or PulseAudio) through `pactl`. Volume never goes
above 100 %. Undo restores the exact previous per-channel levels, mute state or default.

### Network

| Tool | Tier | What it does |
|---|---|---|
| `network_status` | read | Online state, internet reachability, the primary connection, devices (ethernet, Wi-Fi) with their connection and IPv4 address, Wi-Fi on/off, saved connections. |
| `list_wifi` | read | Wi-Fi networks in range: SSID, signal, band, security, saved or connected. `rescan=true` scans first. |
| `set_network` | write (taking down the internet connection: **dangerous**) | One of: Wi-Fi on/off, bring up a *saved* connection (name or SSID), take a connection down (name or interface). **Dry run by default.** |

NetworkManager over the system bus, on every desktop. Only saved connections can be
connected: no passwords pass through the agent, so new networks are set up in the system's
network settings. Anything that would take down the connection carrying the internet
route (which the agent itself may be using) needs the `dangerous` tier. Undo runs the
reverse `nmcli` command.

### Bluetooth

| Tool | Tier | What it does |
|---|---|---|
| `bluetooth_status` | read | Adapters (powered, discoverable) and paired devices (kind, connected, battery). `include_unpaired=true` adds nearby devices seen but never paired. |
| `set_bluetooth` | write (cutting off a keyboard, mouse or controller: **dangerous**) | One of: adapter power on/off, discoverable on/off, connect or disconnect a *paired* device (name or address). **Dry run by default.** |

BlueZ over the system bus, on every desktop. Pairing isn't offered (it needs a PIN or
confirmation; use the system's Bluetooth settings). Turning the adapter off or
disconnecting a device while a Bluetooth keyboard, mouse or game controller is connected
needs the `dangerous` tier: it may be the only way the user can type. Undo runs the
reverse `busctl` call.

### Power

| Tool | Tier | What it does |
|---|---|---|
| `power_status` | read | AC or battery, the lid, laptop batteries, wireless peripherals (mouse, keyboard, headset) and the power profile. |
| `set_power_profile` | write | Switch between `power-saver`, `balanced` and `performance`. **Dry run by default.** The response names the previous profile (it isn't a config file, so `undo_last` doesn't cover it). |
| `get_power_settings` | read | Idle settings: minutes until the screen dims, turns off and the machine suspends (per power profile on KDE: `ac`, `battery`, `low_battery`; per power source on GNOME), the suspend action, and the screen lock. |
| `set_power_settings` | write | Change any of those; `0` minutes = never. Only the given settings change, and the desktop picks them up straight away. **Dry run by default.** |
| `inhibit_sleep` | write | Keep the machine awake for a while (e.g. a long build or download), optionally with the screen on too. Shown as held by plasma-mcp with your reason; ends after `minutes`, with `release_inhibit`, or when the server stops. Changes no settings. |
| `release_inhibit` | write | End one inhibition early, or all of plasma-mcp's. |

On KDE and GNOME, `power_status` also lists which apps are keeping the machine awake.

### Global shortcuts

| Tool | Tier | What it does |
|---|---|---|
| `list_shortcuts` | read | Every global shortcut with current and default keys. Search by text, by key (`key="Meta+E"` answers "what uses Meta+E?") or by component. |
| `set_shortcut` | write | Set or remove (`keys=[]`) an action's keys. Refuses keys another action already uses. **Dry run by default.** |
| `invoke_shortcut` | **dangerous** | Trigger an action directly, without simulating a key press. **Dry run by default.** |

Keys use the names System Settings shows, such as `Meta+Ctrl+A`, `Meta+Shift+Left` or
`Volume Up`. `Super` and `Win` are accepted for `Meta`. `invoke_shortcut` is in the
`dangerous` tier because some actions log out, shut down or close windows without asking.

### Clipboard

| Tool | Tier | What it does |
|---|---|---|
| `get_clipboard` | **private** | The current clipboard text. |
| `clipboard_history` | **private** | Recent clipboard entries, newest first. |
| `set_clipboard` | write | Put text on the clipboard. **Dry run by default.** The previous contents stay in clipboard history. |

Clipboards often hold passwords and private messages, so reading needs the `private` tier.
Password managers mark secrets so Klipper never records them; plasma-mcp never sees those.

### Panels and widgets

| Tool | Tier | What it does |
|---|---|---|
| `list_panels` | read | Panels (screen, location, height, alignment, hiding, length mode, floating) with their widgets in on-screen order, plus the desktops and their widgets. |
| `list_widget_types` | read | Installed widget plugins, e.g. `org.kde.plasma.digitalclock`. `search` filters. |
| `get_widget_config` | read | A widget's options in one config group (e.g. `Appearance`). |
| `add_widget` | **dangerous** | Add a widget to a panel (at the end or before another widget) or to a desktop. **Dry run by default.** |
| `remove_widget` | **dangerous** | Remove a widget. **Dry run by default.** |
| `set_panel` | **dangerous** | Change a panel's location, height, alignment, hiding, length mode or floating. **Dry run by default.** |
| `add_panel` | **dangerous** | Create a panel on a screen with a list of widgets. **Dry run by default.** |
| `remove_panel` | **dangerous** | Remove a panel and its widgets. **Dry run by default.** |
| `set_widget_config` | **dangerous** | Set one widget option, e.g. a clock's `showSeconds`. **Dry run by default.** |

Panel changes are in the `dangerous` tier because undoing them restarts plasmashell (your
panels disappear for a second or two). They are still snapshotted and undoable.

### Events

| Tool | Tier | What it does |
|---|---|---|
| `subscribe_events` | read (`notifications`: **private**) | Start buffering events of the given kinds in the background. Returns a `cursor`. |
| `poll_events` | read | Events after `cursor`, oldest first, plus the next `cursor`. `wait_seconds` (up to 120) waits for the first event. |
| `unsubscribe_events` | read | Stop listening (all kinds when none are given). |

| Kind | Events |
|---|---|
| `windows` | `window_opened`, `window_closed`, `window_focused` (with the window's id, app, title, geometry) |
| `desktops` | `desktop_switched`, `desktop_added`, `desktop_removed`, `desktop_renamed` |
| `media` | `playback` (Playing / Paused / Stopped), `track`, `player_opened`, `player_closed` |
| `config` | `config_changed`: which KConfig file, groups and keys changed (names only, no values) |
| `screen` | `screen_locked`, `screen_unlocked` |
| `notifications` | `notification` from any app (app, summary, body, urgency). Needs the `private` tier. |
| `clipboard` | `clipboard_changed` with the new text (first 2000 characters). Needs the `private` tier. |
| `power` | `on_battery`, `on_ac`, `battery_level` (every 5%), `battery_state`, `battery_warning`, `device_added`, `device_removed`, `profile_changed`, `lid_closed`, `lid_opened`, `suspending`, `resumed`, `shutting_down` |
| `network` | `network_changed` with what `changed` and the new `state`, `internet` reachability, `primary` connection and `wifi_enabled` |
| `bluetooth` | `adapter_on`, `adapter_off`, `adapter_removed`, `device_connected`, `device_disconnected`, `device_paired` (name, address, device kind) |

An agent subscribes once and then polls in a loop, for example: "subscribe to windows and
media, then tell me when a new window opens". Events are kept until they're read, so
nothing is lost between calls. The buffer holds the last 1000, and `poll_events` reports
`missed` if older ones were dropped.

#### Push: event resources

For clients that support MCP resource subscriptions, each kind is also a resource,
`plasma://events/<kind>` (for example `plasma://events/windows`). Subscribing to one starts
that kind, like `subscribe_events`, and needs the same tier. The client is then notified
whenever new events of that kind arrive, with no polling. Reading the resource returns the
last 50 events of the kind plus the current `cursor`, which also works with `poll_events`.

Both subscription styles are supported: `subscriptions/listen` streams (MCP 2026-07-28) and
`resources/subscribe` (earlier protocol versions). A burst of events produces one
notification, not one per event.

## GNOME

On GNOME (detected from `XDG_CURRENT_DESKTOP`), plasma-mcp offers 67 tools. Media,
notifications (Do Not Disturb = GNOME's notification banners off), power (with idle settings and
sleep inhibition), apps (with default apps and autostart), screenshots,
the accessibility tree, displays (no brightness), audio, network, Bluetooth, events and
`undo_last` work as on KDE. These tools have GNOME versions:

| Tool | Tier | What it does |
|---|---|---|
| `get_setting` | read | Read a gsettings value, e.g. `org.gnome.desktop.interface` / `color-scheme`. |
| `list_settings` | read | List schemas, or one schema's keys with values and summaries. |
| `set_setting` | write | Write a gsettings value. **Dry run by default**; shows the allowed range. |
| `current_theme` | read | Dark/light preference, accent color, GTK, icon and cursor themes. |
| `theme_options` | read | The allowed accent colors and color schemes, and the installed themes. |
| `set_theme` | write | Change any of those. **Dry run by default.** |
| `list_shortcuts` | read | Window manager, Shell and media-key shortcuts, e.g. `Super+Shift+Left`. |
| `set_shortcut` | write | Set or disable a shortcut; refuses keys already in use. **Dry run by default.** |
| `list_windows` | read | Windows and workspaces, in the same shape as on KDE. Needs the extension. |
| `focus_window` | write | Activate a window (switches workspace, un-minimizes). Needs the extension. |
| `move_to_desktop` | write | Move a window to a workspace by name or number. Needs the extension. |
| `tile_window` | write | `left` / `right` / `top` / `bottom` half, `maximize`, `unmaximize`. Needs the extension. |
| `minimize_window`, `move_resize_window`, `close_window` | write / **dangerous** | As on KDE. Need the extension. |
| `list_desktops`, `switch_desktop`, `manage_desktops` | read / write | Workspaces (see [Virtual desktops](#virtual-desktops)). Listing and switching need the extension (version 3 for switching); names and count are gsettings. |
| `night_light_status`, `set_night_light` | read / write | Night Light through gsettings (see [Night Light and wallpaper](#night-light-and-wallpaper)). |
| `get_wallpaper`, `set_wallpaper` | read / write | `org.gnome.desktop.background`; one background for all screens. |
| `get_fonts`, `set_fonts` | read / write | `org.gnome.desktop.interface` fonts, text scale, antialiasing and hinting, and the window title font (see [Fonts](#fonts)). |
| `list_input_devices`, `set_pointer`, `set_keyboard`, `set_keyboard_layouts` | read / write / **dangerous** | `org.gnome.desktop.peripherals.*` and `input-sources` (see [Input devices](#input-devices)). |
| `get_power_settings`, `set_power_settings` | read / write | Screen blank (`screen_off_minutes`, shared by AC and battery), `dim` on/off, automatic suspend per power source, and the lock (`auto_lock`, `lock_delay_seconds` after the screen blanks). |
| `get_clipboard` | **private** | The clipboard text. Needs the extension. |
| `set_clipboard` | write | Put text on the clipboard. **Dry run by default.** Needs the extension. |

Event kinds on GNOME: `media`, `power`, `notifications`, `screen` (lock/unlock),
`config` (`config_changed` lists the changed dconf keys), and with the extension
`windows`, `desktops` (workspace switches) and `clipboard`.

### The GNOME Shell extension

GNOME's Wayland session has no public API for windows or the clipboard, so those tools
use a small bundled GNOME Shell extension (GNOME 45 to 50). Install it once:

```sh
plasma-mcp install-gnome-extension     # then log out and back in
plasma-mcp uninstall-gnome-extension   # to remove it
```

It exposes `org.plasmamcp.Shell` on your session bus. Clipboard text is never sent in a
broadcast signal, and the extension itself refuses clipboard reads unless
`private = true` is set in `~/.config/plasma-mcp.toml`, so turning on the extension
doesn't hand your clipboard to every program on the bus. Like other session-bus services,
it trusts programs running as your user (sandboxed Flatpak apps can't reach it).

Undo works the same way: `undo_last` puts each changed key back, or resets it to its
default if it was never set, so dconf ends up exactly as it was.

Not on GNOME: clipboard history (GNOME keeps none), invoking shortcuts, and
panels/widgets (no GNOME equivalent). On other desktops, the desktop-independent tools
(media, notifications, power, apps, events) are available.

Tested on Fedora 44 with GNOME 50.

## Permissions

Tools are grouped into tiers. You choose which tiers are enabled in
`~/.config/plasma-mcp.toml`:

```toml
[tiers]
read = true        # default: on  (includes screenshots you approve in a dialog)
write = true       # default: on  (settings, themes, windows, desktops, clipboard, apps, displays,
                   #               audio, network, Bluetooth, Night Light, wallpaper, fonts, mouse and
                   #               keyboard settings, window rules, default apps, autostart, idle power
                   #               settings, keeping the machine awake)
dangerous = false  # default: off (panels and widgets, invoking shortcuts, closing windows,
                   #               switching off a system autostart entry,
                   #               dropping the internet connection or a Bluetooth keyboard/mouse,
                   #               replacing the keyboard layouts)
private = false    # default: off (other apps' notifications, the clipboard, dialog-free
                   #               screenshots, the accessibility tree)
```

When a tool's tier is off, the call fails with an error that names the tier and this file.

## Undo and snapshots

Every real write first copies the config files it can touch to
`~/.local/state/plasma-mcp/snapshots/`. `undo_last` restores the newest snapshot and
deletes it, so repeated calls step further back.

Restoring files alone doesn't change a desktop that's already running, so theme snapshots
also record what was active: global theme, color scheme, Plasma style, cursor and icons.
On undo, plasma-mcp re-applies those first, then copies the files back. A theme change and
its undo leave your config byte-for-byte as it was. This was verified on a live desktop.

Two KDE details matter here:

- A global theme's values live in `~/.config/kdedefaults/`, not in the files you would
  expect. Snapshots include that folder.
- plasmashell keeps the panel layout in memory, writes it back when it exits, and writes
  panel settings (height, alignment, ...) to disk about 10 seconds after a change. So
  layout undo (panel tools and `apply_theme(layout=true)`) stops plasmashell, copies the
  files back, starts it again, then re-applies each panel's settings as they were live
  when the snapshot was taken. Verified live: a panel removed seconds after being
  changed comes back exactly as it was.

## How it works

- **Settings**: `kreadconfig6` / `kwriteconfig6`.
- **Windows**: a KWin script can't return a value to whoever loaded it. So for each call,
  plasma-mcp exports a small D-Bus object, loads a one-shot script that calls back to it
  with JSON (`callDBus`), then unloads the script. See `plasma_mcp/kwin.py`; new KWin
  features can reuse `kwin.run(js)`.
- **Theming**: shells out to KDE Customizer's `kdec` (`check`, `apply`, `ai-guide`) rather
  than importing it, so the theme format and its install script stay in one place.
- **Notifications**: `org.freedesktop.Notifications`. Watching uses a D-Bus monitor
  connection (`BecomeMonitor`) that only matches `Notify` calls.
- **Media**: MPRIS over the session bus.
- **Audio**: `pactl` (PipeWire's PulseAudio interface) with JSON output (`-f json`).
- **Network**: NetworkManager (`org.freedesktop.NetworkManager`) on the system bus:
  `ActivateConnection` / `DeactivateConnection`, the `WirelessEnabled` property, and the
  saved connections' `GetSettings` (never their secrets).
- **Bluetooth**: BlueZ (`org.bluez`) on the system bus: `GetManagedObjects` for adapters and
  devices, `Device1.Connect` / `Disconnect`, the adapter's `Powered` / `Discoverable`.
- **Power**: on the system bus. UPower for AC, lid and batteries (including wireless
  peripherals), power-profiles-daemon for the profile, and logind's `PrepareForSleep` /
  `PrepareForShutdown` for suspend, resume and shutdown events.
- **Global shortcuts**: kglobalaccel (`org.kde.kglobalaccel`). Keys travel as Qt key
  codes; `plasma_mcp/qtkeys.py` maps them to names and is generated from Qt itself
  (`scripts/gen_qtkeys.py`). kglobalaccel keeps shortcuts in memory, so undo sets the old
  keys back over D-Bus before restoring `kglobalshortcutsrc`.
- **Clipboard**: Klipper (`org.kde.klipper`, part of plasmashell). Clipboard events listen
  for `clipboardHistoryUpdated` and report only when the text actually changed.
- **Panels and widgets**: plasmashell's desktop scripting API
  (`org.kde.PlasmaShell.evaluateScript`). Tool arguments are passed to the script as a JSON
  value, never spliced into its code. See `plasma_mcp/shell.py`. Wallpapers use the same
  API (the calls `plasma-apply-wallpaperimage` makes); undo re-applies each desktop's
  previous wallpaper plugin and settings instead of copying the applets file back.
- **Input devices**: KWin's `org.kde.KWin.InputDevice` objects (one per device). Setting a
  property applies it live and KWin saves it itself. Key repeat is kcminputrc `[Keyboard]`,
  layouts are kxkbrc `[Layout]` plus the `org.kde.keyboard reloadConfig` signal, and
  switching uses `org.kde.KeyboardLayouts`.
- **Night Light**: KWin's `org.kde.KWin.NightLight` D-Bus object for live state and kwinrc
  `[NightColor]` for settings, written with `kwriteconfig6 --notify` (KWin watches the
  file). GNOME: `org.gnome.settings-daemon.plugins.color` and
  `org.gnome.SettingsDaemon.Color`.
- **Fonts**: kdeglobals `[General]` font keys and `[WM] activeFont` (QFont strings), written
  with `kwriteconfig6 --notify`, then the `org.kde.KDEPlatformTheme refreshFonts` signal and
  `plasma-setup-xwayland`, as System Settings does. GNOME: `org.gnome.desktop.interface`
  and `org.gnome.desktop.wm.preferences titlebar-font`. Installed families come from `fc-list`.
- **Screenshots**: `org.freedesktop.portal.Screenshot`. The image comes back as a file
  URI in the request's `Response` signal; Pillow crops and scales it. Window crops map
  KWin's (or Mutter's) logical window geometry onto the image, which spans all screens.
- **Displays**: `kscreen-doctor` on KDE (`-j` to read, `output.<name>.<setting>` to apply,
  atomically) and `org.gnome.Mutter.DisplayConfig` (`GetCurrentState` /
  `ApplyMonitorsConfig`, persistent) on GNOME. Undo re-applies the complete previous
  layout through `plasma_mcp/display_restore.py`.
- **Accessibility tree**: the AT-SPI bus (address from `org.a11y.Bus.GetAddress`). A
  window is matched to its accessible frame by process id (KWin or the Shell extension),
  then by title. Each element's details are read in parallel with a per-call timeout, so a
  hung app can't stall the server.
- **Events**: one shared D-Bus connection with signal matches for desktops, screen lock,
  KConfig changes and MPRIS, plus a monitor connection for notifications. Window events
  come from a long-running KWin script (`plasma_mcp_events`) that calls back over D-Bus.
  Nothing listens until something subscribes, and everything (including the KWin script)
  is removed on unsubscribe or when the server exits.

## Limitations

- **Plasma 6, or GNOME with a smaller tool set.** The KWin scripting API changed between
  Plasma versions, so Plasma 5 isn't supported. On GNOME, see [GNOME](#gnome) for what's
  missing.
- **No synthetic keyboard or mouse input.** On Wayland that needs ydotool, libei or the
  RemoteDesktop portal, and it is out of scope for now. The accessibility tree is read-only
  for the same reason.
- **Apps that don't support accessibility show little or nothing** in
  `accessibility_tree` (Tk, many games, some Electron apps).
- **An unanswered screenshot dialog blocks the portal.** While a portal consent dialog is
  open, xdg-desktop-portal answers no other app. `screenshot` gives up after 120 s and
  closes its request; if the portal stays stuck, run
  `systemctl --user restart xdg-desktop-portal`.
- **Window crops on mixed-scale screens** are verified on KDE (1× and 1.25× side by side)
  but not yet on GNOME.
- **Window geometry updates asynchronously.** After `tile_window`, call `list_windows`
  again about half a second later to see the new size.
- **Fixed-size dialogs** ignore tile and maximize.
- **Widgets can't be moved within a panel yet.** plasmashell's scripting API can insert a
  new widget at a position but not reorder existing ones while it runs. Remove and re-add
  instead (the widget's settings are lost).
- **`get_widget_config` shows only options that have been set.** Defaults aren't stored, so
  a fresh widget's group can look empty.
- **Shortcuts are single key combinations.** KDE allows multi-chord sequences (e.g.
  `Ctrl+X, Ctrl+S`); `set_shortcut` sets one combination per key and `list_shortcuts`
  shows the first chord.
- **Clipboard is text only.** Images and rich formatting aren't read, and `set_clipboard`
  puts plain text. Clearing the clipboard or its history isn't supported (it can't be
  undone).
- **Pushed events depend on the client.** The `plasma://events/<kind>` resources notify
  subscribers, but many MCP clients don't subscribe to resources or show the updates to the
  agent yet. `poll_events` (with `wait_seconds` to block until something happens) works
  everywhere. KWin reports `window_focused` for a new window just before `window_opened`.
- **No new networks or pairing.** `set_network` only brings up saved connections and
  `set_bluetooth` only connects paired devices; passwords, PINs and pairing stay in the
  system settings.
- **Night Light's schedule is read-only on KDE.** Plasma's sunset/sunrise times also drive
  automatic light/dark theme switching, so plasma-mcp leaves them to System Settings.
- **No layout switching on GNOME.** `set_keyboard_layouts` works there, but switching the
  active layout needs GNOME Shell and isn't offered yet.
- **Do Not Disturb.** While it is on, only `critical` notifications pop up. plasma-mcp never
  changes your Do Not Disturb setting.

## Development

```sh
uv sync --extra dev
uvx ruff check plasma_mcp tests scripts
uv run pytest
```

- Project notes and conventions for coding agents: `CLAUDE.md`.
- Every new tool must call `policy.require(<tier>)`, and every config write must go
  through `snapshots.take` before changing anything.
- Test write tools on throwaway windows (a Tk or `kdialog` window you open yourself),
  never on the user's own windows. Test pointer settings on a throwaway uinput device,
  never the user's mouse.
- Read-only tools get MCP's `readOnlyHint` from their name (`list_*`, `get_*`, `*_status`)
  or from `READ_ONLY` in `server.py`; add new read tools there if their name doesn't say so.

## License

MIT, see [LICENSE](LICENSE).
