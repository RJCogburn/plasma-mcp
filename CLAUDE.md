# plasma-mcp

MCP server (Python, `mcp` 2.x MCPServer + `dbus-next`) that gives agents structured control of
KDE Plasma 6 (CachyOS, Plasma 6.8, Wayland) through D-Bus and KConfig — no screen-scraping.

## Safety model (build in from day one)
- Every write snapshots the touched `~/.config/*rc` files first (`snapshots.py`); `undo_last` restores.
- Tiers in `~/.config/plasma-mcp.toml`: read / write / dangerous (`policy.py`). Every tool calls `policy.require`.
- Write tools default to `dry_run=True`.
- No synthetic keyboard/mouse input (ydotool/libei/RemoteDesktop portal) in v1.
- Screenshots only via xdg-desktop-portal (user consents). Never `spectacle` desktop grabs.
- Never change the user's Do Not Disturb setting. Test notifications with urgency='low', app_name filter,
  and only watch notifications you sent yourself (filter by app_filter).

## Status / roadmap
DONE: get_setting, set_setting (+dry run, snapshot), undo_last, media_status, media_play_pause,
list_windows, focus_window, move_to_desktop, tile_window (verified live 2026-11-23 on throwaway windows).
`kwin.run(js)` = one-shot KWin script that `reply(obj)`s JSON back to our unique bus name (see kwin.py);
reuse it for any new KWin feature. Geometry after a tile/maximize updates asynchronously — re-read
with list_windows after ~0.5 s. Test write tools on throwaway windows (Tk/kdialog), never the user's own.
Fixed-size dialogs (kdialog --msgbox) ignore tile/maximize.
Theming (tools/theme.py): current_theme, theme_guide, check_theme, apply_theme — shells out to `kdec`
(KDE Customizer). apply snapshots THEME_FILES (+LAYOUT_FILES with layout=True, which needs the
'dangerous' tier) and records reapply commands (plasma-apply-colorscheme/desktoptheme/cursortheme,
/usr/lib/plasma-changeicons) that undo runs BEFORE copying files back, so the live desktop re-skins.
LESSON: theme values usually live in ~/.config/kdedefaults/* (written by plasma-apply-lookandfeel), not the
user rc files — restoring only user rc files leaves the new theme active. Snapshots include kdedefaults/ and
undo first re-applies the previous LnF package (never with --resetLayout).
Live round trip (Midnight -> undo -> Origin600I Light) VERIFIED 2026-11-23: theme + all files byte-identical.
Live apply tests change the user's desktop — ask first.
Notifications (tools/notifications.py): notify, close_notification, notification_status (DND via the
Inhibited property + plasmanotifyrc [DoNotDisturb] Until), watch_notifications (D-Bus BecomeMonitor on
Notify calls; handler must return True so the monitor connection never replies). watch needs the
'private' tier (off by default). Verified live 2026-11-23.
v1 feature set DONE. RELEASED v0.1.0 on PyPI + GitHub 2026-11-29. Release = bump version in pyproject.toml, server.json, plugin/.claude-plugin/plugin.json AND
__init__.py, push tag vX.Y.Z; .github/workflows/release.yml publishes via PyPI trusted publishing (env `pypi`),
then to the MCP registry as io.github.RJCogburn/plasma-mcp (OIDC; README must keep the mcp-name comment).
Events (events.py, tools subscribe_events / poll_events / unsubscribe_events): background Hub with a
1000-event ring buffer + cursor long-poll. Kinds: windows (persistent KWin script `plasma_mcp_events` calling
back to our bus; unloaded on unsubscribe/server exit via MCPServer lifespan, stale copy unloaded on start),
desktops, media (MPRIS), config (kconfig ConfigChanged), screen, notifications (private tier, monitor conn).
Verified live 2026-11-29 (kdialog window, scratch rc file, own low-urgency notification). Released 0.2.0.
Panels/widgets (tools/panels.py, shell.py, panel_restore.py): plasmashell evaluateScript; args go in as
JSON (`ARGS`), never spliced. Reads = read tier, all writes = dangerous + dry_run + snapshot. LESSONS (verified
live 2026-11-29 on throwaway top panels): widget order = sort by geometry (AppletOrder config lags/gets rewritten;
writing it does NOT reorder live; setting widget geometry doesn't move panel widgets -> no move_widget).
Insert-before = addWidget(plugin, x, y) in layout coords = geometry - first widget's pos + 1; a just-created
panel isn't laid out (all widgets at 0) -> retry. plasmashellrc panel settings flush ~10 s late -> snapshots
also capture live panel settings; undo = stop plasmashell, copy files, start, panel_restore re-applies.
Removing a panel leaves [PlasmaViews][Panel N] in plasmashellrc (normal Plasma behaviour).
Live panel tests: throwaway panel only, back up appletsrc+plasmashellrc first, delete your test snapshots after.
Released 0.3.0 (panels) 2026-11-29. Next candidate: move_widget via restart.
Clipboard (tools/clipboard.py): Klipper D-Bus. get_clipboard/clipboard_history = private tier, set_clipboard =
write + dry_run (no snapshot; old contents stay in Klipper history; Klipper can't delete one history item).
Events kind `clipboard` (private): clipboardHistoryUpdated has no payload -> read text, emit only on change.
Live clipboard tests: never print content; don't overwrite a rich (text/html, image) clipboard without asking
(check `wl-paste --list-types`); restore the original text after. Write + events verified live 2026-11-29. Released 0.4.0.
Shortcuts (tools/shortcuts.py, qtkeys.py, shortcut_restore.py): kglobalaccel D-Bus. allShortcutInfos tuple order is
(action, actionName, component, componentName, context, contextName, keys ai, defaults ai). setForeignShortcutKeys
takes a(ai) = [[[code]], ...] (struct holding an int array). qtkeys.py is GENERATED from Qt via
`/usr/bin/python3 scripts/gen_qtkeys.py` (system python has PyQt6; the venv shadows python3). Undo = reapply cmd
re-sets old keys over D-Bus, then file copy. list/set/undo/invoke verified live 2026-11-29 (unbound kwin
'Decrease Opacity' + Meta+Ctrl+Alt+Shift+F12; launcher open/close confirmed via KWin window diff). Released 0.5.0.
Power (tools/power.py; events kind `power`, read tier): SYSTEM bus (Hub.sysbus + _on_system). UPower EnumerateDevices
(skip line power Type=1), DisplayDevice not tracked; battery_level only on 5% bucket changes. power-profiles-daemon
ActiveProfile via Properties.Set (polkit allows active session). logind PrepareForSleep/Shutdown. device_info uses
`device_type` (not `type`: clashes with Hub.emit's arg). This machine is a desktop: only the G502 mouse battery
(UPower calls it a keyboard). Verified live 2026-11-29: power_status, profile switch + profile_changed events.
AC/lid/level/sleep events are unit-tested only (no laptop; don't suspend the user's machine).  Released 0.6.0.
GNOME backend phase 1 (desktop.py, gnome/*.py; server `tool(*desktops, name=)` registers per desktop: KDE 37
tools, GNOME 20, other 12; PLASMA_MCP_DESKTOP overrides detection; tests/conftest.py pins 'kde'). gsettings
snapshots store no files, only reapply cmds: `gsettings reset` if dconf had no value (path from installed
gschema XML), else `gsettings set` old value. GNOME shortcuts = keybinding schemas (wm/shell/mutter/media-keys,
'as' or 's'), shown as 'Super+Shift+Left'. Events on GNOME: dconf Writer Notify -> config_changed{source,keys};
org.gnome.ScreenSaver ActiveChanged. LESSON: gnome-shell forwards each Notify to a unique name -> parse_notify
only counts calls addressed to org.freedesktop.Notifications.
GNOME TEST VM: ~/VMs/plasma-mcp-gnome (run.sh headless, ssh.sh) = qcow2 overlay on keyforge-gnome's disk
(Fedora 44, GNOME 50; never run both VMs at once). In ssh: export DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus
XDG_CURRENT_DESKTOP=GNOME; venv ~/pmcp; GNOME session id via `loginctl` (seat0) for lock tests; poweroff
needs sudo (pw keyforge) and the qemu process may need SIGTERM after the guest halts.
Verified live 2026-11-29 in the VM: reads, set/undo (dconf identical after), conflicts, DND, events, MCP stdio. Released 0.7.0 (GNOME beta).
GNOME phase 2 (gnome/extension/{extension.js,metadata.json} shipped as package data; uuid
plasma-mcp@rjcogburn.github.io; D-Bus org.plasmamcp.Shell; client gnome/shellext.py; tools gnome/windows.py +
gnome/clipboard.py, same names/shapes as KDE; GNOME now 26 tools; events windows/desktops/clipboard from extension
signals). CLI: `plasma-mcp install-gnome-extension` (copy + enabled-extensions; Wayland needs re-login; in the VM
`sudo systemctl restart gdm` re-logs the autologin session). Privacy: ClipboardChanged carries no text; extension
refuses GetClipboard unless [tiers] private = true. LESSONS: GNOME 49+ maximize()/unmaximize() take no args (JS
warns, doesn't throw) -> pick by Meta.Window.prototype.is_maximized; window-created fires before title/class ->
report on 'shown'; dynamic workspaces renumber when one empties (desktop_switched to the new index is expected).
Verified live 2026-11-30 in the VM (GNOME 50): list/focus/move/tile/maximize, events, clipboard, private refusal.
extensions.gnome.org (EGO) review rules the extension follows: nothing GObject at module scope; disable() undoes
everything (cancellable too); no sync file I/O (policy file read async per clipboard event/read); failing methods
use the *Async form + return_dbus_error (throwing logs a stack trace = log spam); description must declare
clipboard access. Upload = web form only (gnome-extensions has no upload cmd), zip = metadata.json + extension.js
(`gnome-extensions pack` in the VM). Re-test after changes: pack, `gnome-extensions install --force`, restart gdm.

MCP push (push.py): resources plasma://events/<kind> (one per available kind); Hub.listeners -> Push._on_event
coalesces per kind per loop tick -> MCPServer._subscriptions bus (subscriptions/listen, 2026-07-28) + legacy
resources/subscribe sessions. Our own listen handler wraps ListenHandler to start kinds first. LESSONS: the SDK
gives each request a NEW ServerSession -> key legacy subs by ctx.session._connection; the stdio client passes a
minimal env (no XDG_CURRENT_DESKTOP -> desktop 'other') unless env=dict(os.environ); kwriteconfig6 with an
unchanged value emits no ConfigChanged. Verified live 2026-12-01 on KDE over stdio (both protocol styles).

Apps + window actions (tools/apps.py; windows set_minimized/move_resize/close): list_apps parses XDG .desktop
entries (user dir masks system, NoDisplay/Hidden/OnlyShowIn/NotShowIn/TryExec); launch_app only launches
installed ids (KDE `kstart --application`, else `gio launch`, `gtk-launch`), then diffs list_windows for 5 s.
close_window = dangerous + dry_run (polite close). GNOME extension API 2 adds Minimize/MoveResize/CloseWindow;
UnknownMethod -> UPDATE_HINT. Verified live 2026-12-01: KDE (KCalc) and GNOME VM (Calculator).
Claude Code plugin: .claude-plugin/marketplace.json -> ./plugin (plugin.json + .mcp.json `uvx plasma-mcp`);
`claude plugin validate . --strict`. glama.json claims the Glama listing. LESSONS: `pgrep qemu`/`pkill -f X`
match their own shell's command line -> use `pgrep -x qemu-system-x86`; `claude plugin init` writes to
~/.claude/skills (auto-loads!) -> never scaffold there.

Screenshots (tools/screenshot.py; tool `screenshot`, all desktops): portal Screenshot + Request.Response; interactive
= read tier (dialog per shot), non-interactive = private tier (portal remembers a one-time grant: KDE stores it in
the permission store under the *calling app id*, here com.microsoft.VSCode). File moved from ~/Pictures to
~/.cache/plasma-mcp/screenshots (keep 20); Pillow crops/scales (new dependency). Crop = logical window geometry ->
image via bounding box of screens (KDE kwin `workspace.screens`, GNOME Mutter DisplayConfig GetCurrentState);
KWin renders the whole workspace at the max scale, so one ratio works (verified 1x + 1.25x). LESSONS: while a
portal consent dialog is open, xdg-desktop-portal 1.22 answers NOBODY (not even Introspect) and GNOME replies to
the Screenshot call only after consent -> time out the call itself and cap Request.Close at 2 s. Stray
xdg-desktop-portal-kde copies can pile up (killed 21 on 2026-12-01). VM: pre-grant with PermissionStore
SetPermission screenshot true screenshot "" ['yes']; a shell consent dialog survives portal restarts (restart gdm).
Verified live 2026-12-01: KDE full/crop/interactive, GNOME VM full/crop/timeout.

Accessibility (tools/a11y.py; accessibility_tree = private, KDE+GNOME; accessibility_status read; set_accessibility
write + snapshot reapply busctl): AT-SPI bus via org.a11y.Bus GetAddress; app by GetConnectionUnixProcessID == window
pid, frame by caption (longest contained name wins). Qt/KDE/Chromium only register while org.a11y.Status IsEnabled
(KDE default false; GTK always). Wayland: GetExtents coord type 1 (window). Unnamed containers hoisted (Qt panel/
filler, GTK4 generic/group), GTK4 duplicate child labels dropped, hidden (no SHOWING bit) pruned. On GNOME IsEnabled
mirrors gsettings toolkit-accessibility. LESSON: the host's at-spi socket file went stale (bus_0 replaced on
2026-11-29 -> connection refused) -> `systemctl --user restart at-spi-dbus-bus`. Verified live 2026-12-01: KDE
(kcalc, kdialog text) + GNOME VM (Calculator), set/undo on both.

Displays (tools/displays.py KDE kscreen-doctor, gnome/displays.py Mutter DisplayConfig, display_restore.py; list_displays
read, set_display write + dry_run): layout changes need the USER's confirmation: KDE = our critical notification with
Keep/Revert actions (ActionInvoked/NotificationClosed, 20 s, revert unless 'keep'); GNOME = ApplyMonitorsConfig method 2
(persistent) makes the Shell show its own keep/revert dialog; we poll state ~23 s to report kept/reverted. A reverted
change deletes its snapshot. Undo = full previous layout (KDE mode ids, GNOME per-connector dict). kscreen rotation ints
1/2/4/8 = none/left/inverted/right; brightness 0-100 only on SDR+DDC screens. dbus-next needs structs as LISTS (tuples
raise SignatureBodyMismatchError). Verified live 2026-12-01: KDE brightness+undo, 120 Hz timeout-revert and kept+undo
(user clicked); GNOME VM dialog + shell revert (screenshot confirmed the dialog).

Audio (tools/audio.py; list_audio read, set_volume/set_default_audio write + dry_run, all desktops): `pactl -f json list
sinks|sources|sink-inputs|source-outputs` (monitor sources dropped via device.class=monitor). Volume capped 0-100 %;
undo restores RAW per-channel values (percent round-trips lose 1 unit). Streams by id or app name (all matches).
LESSON (fixed 2026-12-01): snapshot subdirs were named time_ns % 10**6, which doesn't sort within a second -> two changes
in one second undid oldest-first. Now one clock read: second dir + ns % 10**9. Live: host volume/mute on an idle
(suspended) sink + undo; default switch + undo only in the GNOME VM with null sinks (`pactl load-module
module-null-sink`) - never switch the user's default device without asking.
Network + Bluetooth (tools/network.py NM D-Bus, tools/bluetooth.py BlueZ D-Bus; all desktops; events kinds network
(network_changed, refresh reads NM's summary, so fast toggles coalesce) + bluetooth (adapter_on/off, device_connected/
disconnected/paired; own system-bus connection per kind via Hub._sysconn)). Saved connections / paired devices only.
Danger tier: taking down the primary (internet) connection, adapter off / disconnect with a connected input-* device.
Undo = nmcli (connection up/down uuid, radio wifi) / busctl. Host: wired enp15s0 primary, NO Wi-Fi hardware, BT hci0
with the user's FC900RBT keyboard (input-keyboard) -> never power off BT / disconnect it. Live net tests: throwaway
dummy connection (`nmcli connection add type dummy ifname pmcp0 con-name pmcp-test autoconnect no ipv4.method manual
ipv4.addresses 10.254.254.1/32 ipv6.method disabled`, delete after). VM: ssh isn't an active polkit session -> NM
writes need a temporary /etc/polkit-1/rules.d rule for user dev (remove after); VM has no bluez. busctl monitor on the
system bus needs root. Verified live 2026-12-02: host dummy connect/disconnect/undo, Wi-Fi radio off/undo + events,
BT discoverable + undo; VM same network set + events, bluez-missing error.
LESSONS: mcp 2.3 hides the text of any non-ToolError exception ("Error executing tool X") -> server.tool() wraps every
tool (_explained) to re-raise as ToolError(str(e)). Hub.emit's kwargs can't be named kind/type (-> device_kind).
snapshots.discard(snap) removes a snapshot + its empty per-second folder (restore and reverted changes use it).
Virtual desktops (tools/desktops.py KWin VirtualDesktopManager D-Bus: props desktops a(iss) (pos, id, name), current
(writable); createDesktop(us)/removeDesktop(s)/setDesktopName(ss). gnome/desktops.py: extension API 3 SwitchWorkspace +
gsettings num-workspaces / workspace-names (JSON list is valid GVariant); add/remove refused while dynamic-workspaces).
Tools list_desktops, switch_desktop (no snapshot, like focus), manage_desktops(action add|remove|rename). KDE undo goes
through desktop_restore.py, which finds desktops by NAME + POSITION: a removed+restored desktop gets a new KWin id, so
id-based undo commands broke older undos (found live). Verified live 2026-12-02: KDE throwaway 'pmcp-test' desktop add/
rename/switch/remove + 3 undos + desktops events; GNOME VM rename/undo, switch, static add/undo, dynamic refusal.
Extension is now API 3 -> needs a new EGO upload (zip metadata.json + extension.js).

Night Light + wallpaper (tools/nightlight.py, gnome/nightlight.py, tools/wallpaper.py, gnome/wallpaper.py,
wallpaper_restore.py). KDE Plasma 6.8 kwinrc [NightColor]: Active, Mode Constant|DarkLight (D-Bus mode 0|1), Night/
DayTemperature; KWin uses KConfigWatcher -> write with `kwriteconfig6 --notify` (an unchanged value emits nothing);
undo = reapply kwriteconfig6 --notify old value or --delete (kreadconfig6 --default sentinel tells absent keys apart).
Schedule lives in knighttimerc (shared with auto light/dark theme switching) -> read-only. Wallpaper via plasmashell
scripting (wallpaperPlugin + currentConfigGroup + writeConfig Image); undo re-applies plugin + config keys by
containment id (no appletsrc copy). GNOME: picture-uri + picture-uri-dark together, packages -> largest image.
Live test on KDE = night light settings with Active=false (invisible); kwinrc byte-identical after undo.
VERIFIED 2026-12-02 GNOME VM: night light on (3006 K), wallpaper set, undo, dconf identical.

Input devices (tools/inputdevices.py, gnome/inputdevices.py, input_restore.py): KWin /org/kde/KWin/InputDevice/eventN,
props writable; setting one applies live AND KWin writes kcminputrc [Libinput][vendor][product][name] itself (it caches
the file: restored files aren't reread, but cached values never get written back). Undo = input_restore (find by
vendor/product/name, set old values; the true half of flat/adaptive and two_finger/edge pairs last) then copy kcminputrc.
Keyboard repeat kcminputrc [Keyboard] KeyRepeat/RepeatDelay/RepeatRate via --notify. Layouts kxkbrc [Layout] Use/
LayoutList/VariantList/DisplayNames + signal `/Layouts org.kde.keyboard.reloadConfig`. LESSON (found live): KWin ignores
a deleted kxkbrc (Use=false keeps the loaded layouts) -> undo first writes the old list explicitly + reloads, then
copies/deletes the file. Layout list = dangerous tier. LIVE TESTS: throwaway uinput devices via
scratchpad-style `/usr/bin/python3` + evdev UInput (dman has /dev/uinput ACL; they never emit events) - never the
user's mouse. VERIFIED 2026-12-02: KDE virtual mouse/touchpad set+undo, repeat delay, us->us,de layouts + switch + undo
(user OK'd); GNOME VM pointer/repeat/layouts + undo, dconf identical.

Polish (2026-12-02): server._tidy runs on every registered tool: inspect.cleandoc descriptions, compact_schema (drops
generated titles, optional `X | None = None` args advertised as plain X; the SDK still validates with its own model,
so null is accepted), readOnlyHint for list_/get_/*_status + READ_ONLY names (keep in sync when adding read tools).
KDE schemas ~8.2k tokens (was ~10.2k). Ruff pinned in pyproject (E4/E7/E9/F, line 120); CI runs it before pytest.

Default apps + autostart (tools/defaults.py, tools/autostart.py, inifile.py = line-preserving ini edits; all desktops;
KDE 73 tools, GNOME 61, other 30). Effective default = first INSTALLED [Default Applications] entry in spec order
({desktop}-mimeapps.list before mimeapps.list, config dirs then data dirs), else `xdg-mime query default`; apps.index
(include_hidden=True) counts NoDisplay handlers. Writes ~/.config/mimeapps.list (+ a ~/.config/{desktop}-mimeapps.list
that names the type), KDE also kdeglobals BrowserApplication / TerminalService+TerminalApplication (reapply via
kwriteconfig6 --notify) and runs kbuildsycoca6 (also an undo `after` cmd). Autostart: only installed apps can be added;
disable = Hidden=true (system entry -> user override copy, dangerous tier); a bare Hidden mask is deleted to re-enable.
Live tests: a fake MIME type (application/x-pmcp-test) + KCalc/Calculator autostart, never the user's real defaults.
VERIFIED 2026-12-03: KDE (xdg-mime followed, mimeapps+kdeglobals byte-identical after undo) + GNOME VM (gio followed).

Power settings + inhibit (tools/powersettings.py, gnome/powersettings.py, tools/inhibit.py; KDE 77 tools, GNOME 65).
KDE powerdevilrc [AC|Battery|LowBattery][Display|SuspendAndShutdown]: absent keys use defaults COMPUTED IN CODE
(powerdevil daemon/powerdevilsettingsdefaults.cpp, mirrored in DIM/OFF/SUSPEND_DEFAULT; AutoSuspendAction default =
Sleep(1) if logind CanSuspend and not a VM, else 0). Action enum 0 none/1 sleep/2 hibernate/8 shutdown/32 lock.
kscreenlockerrc [Daemon] Autolock/Timeout(min)/LockOnResume. Reload = busctl PowerManagement reparseConfiguration +
refreshStatus, /ScreenSaver org.kde.screensaver configure (also snapshot `after` cmds). GNOME: session idle-delay,
plugins.power idle-dim + sleep-inactive-{ac,battery}-{timeout,type}, screensaver lock-enabled/lock-delay.
Inhibit: KDE org.freedesktop.PowerManagement.Inhibit (+ org.freedesktop.ScreenSaver for screen), GNOME SessionManager
Inhibit flags 4|8; held on a module-level bus connection (desktop drops them when it closes), auto-release task.
LESSON: PowerDevil applies a new inhibition after ~5 s; list via PolicyAgent property RequestedInhibitions
(rows [what, app, reason, mode, flags]); ListInhibitions is deprecated. Live tests: low_battery profile on this desktop
(never active) + brief lock timeout change; never change the user's AC timeouts. VERIFIED 2026-12-03: KDE files
byte-identical after undo, inhibit/list/release/expiry; GNOME VM dconf identical, inhibitor listed as sleep+idle.

Window rules (tools/windowrules.py, KDE only; 80 tools): ~/.config/kwinrulesrc [General] Order=id,... (legacy rules=/count=
read as fallback) + one group per rule (schema kwin src/rulesettings.kcfg; modes 1 dont_affect/2 force/3 apply/4 remember/
5 apply_now/6 force_temporarily; match 1 exact/2 substring/3 regex; types=1 normal windows). Force-only props (min/max
size, opacity, acceptfocus, closeable) get mode force. Edited with inifile (KConfig escapes \\ and leading \s), then
`busctl --user --expect-reply=false call org.kde.KWin /KWin org.kde.KWin reconfigure` (no-reply method; also the undo
`after` cmd). match `app` = wmclass vs resourceClass (list_windows `app`). Desktops by name/number -> KWin ids.
Live test: title-matched rule on a `kdialog --title pmcp-rule-test --textinputbox` window, never the user's apps.
VERIFIED 2026-12-03: position/size/keep above/opacity forced, remove + 2 undos byte-identical, rule gone live after undo.

Fonts (tools/fonts.py KDE, gnome/fonts.py; get_fonts/set_fonts; KDE 82 tools, GNOME 67). KDE kdeglobals [General] font/
fixed/smallestReadableFont/toolBarFont/menuFont + [WM] activeFont, QFont::toString (16 fields [+styleName]; defaults from
plasma-workspace kcms/fonts/fontssettings.kcfg: Noto Sans 10/8, Hack 10). Apply like the KCM: kwriteconfig6 --notify, then
`busctl --user emit /KDEPlatformTheme org.kde.KDEPlatformTheme refreshFonts` + /usr/lib/plasma-setup-xwayland (also undo
`after` cmds). Changing family/weight/italic drops the styleName field. Antialias/hinting = fontconfig files the KCM writes
-> read-only on KDE. GNOME: interface font-name/document/monospace, wm titlebar-font (turns off titlebar-uses-system-font),
text-scaling-factor, antialiasing/hinting (+ font-rendering 'manual' on 47+). Families checked via fc-list (difflib hints).
VERIFIED 2026-12-04: KDE small font 8->9 + undo (kdeglobals byte-identical); GNOME VM fonts/scale/hinting + undo, dconf identical.

## Run
    uv sync --extra dev && uvx ruff check plasma_mcp tests scripts && uv run pytest
    claude mcp add plasma -- uv --directory ~/Desktop/Dev/plasma-mcp run plasma-mcp
