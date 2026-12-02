// SPDX-License-Identifier: MIT
// plasma-mcp bridge: exposes windows, workspaces and the clipboard to the plasma-mcp
// server over D-Bus (org.plasmamcp.Shell on the session bus). GNOME Shell 45+.
//
// Privacy: signals never carry clipboard text (signals reach every listener on the bus),
// and GetClipboard is refused unless [tiers] private = true in ~/.config/plasma-mcp.toml.

import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import St from 'gi://St';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

const BUS_NAME = 'org.plasmamcp.Shell';
const OBJ_PATH = '/org/plasmamcp/Shell';
const API_VERSION = '3';
const IFACE = `
<node>
  <interface name="org.plasmamcp.Shell">
    <method name="GetVersion"><arg type="s" direction="out"/></method>
    <method name="ListWindows"><arg type="s" direction="out"/></method>
    <method name="FocusWindow">
      <arg type="s" name="id" direction="in"/><arg type="s" direction="out"/>
    </method>
    <method name="MoveToWorkspace">
      <arg type="s" name="id" direction="in"/><arg type="i" name="index" direction="in"/>
      <arg type="s" direction="out"/>
    </method>
    <method name="TileWindow">
      <arg type="s" name="id" direction="in"/><arg type="s" name="mode" direction="in"/>
      <arg type="s" direction="out"/>
    </method>
    <method name="MinimizeWindow">
      <arg type="s" name="id" direction="in"/><arg type="b" name="minimized" direction="in"/>
      <arg type="s" direction="out"/>
    </method>
    <method name="MoveResizeWindow">
      <arg type="s" name="id" direction="in"/>
      <arg type="i" name="x" direction="in"/><arg type="i" name="y" direction="in"/>
      <arg type="i" name="width" direction="in"/><arg type="i" name="height" direction="in"/>
      <arg type="s" direction="out"/>
    </method>
    <method name="CloseWindow">
      <arg type="s" name="id" direction="in"/><arg type="s" direction="out"/>
    </method>
    <method name="SwitchWorkspace">
      <arg type="i" name="index" direction="in"/><arg type="s" direction="out"/>
    </method>
    <method name="GetClipboard"><arg type="s" direction="out"/></method>
    <method name="SetClipboard"><arg type="s" name="text" direction="in"/></method>
    <signal name="WindowEvent"><arg type="s"/></signal>
    <signal name="WorkspaceEvent"><arg type="s"/></signal>
    <signal name="ClipboardChanged"/>
  </interface>
</node>`;

const LISTED_TYPES = [Meta.WindowType.NORMAL, Meta.WindowType.DIALOG, Meta.WindowType.MODAL_DIALOG];

function listed(w) {
    return w && LISTED_TYPES.includes(w.get_window_type()) && !w.is_skip_taskbar();
}

function isMaximized(w) {
    if (typeof w.is_maximized === 'function')  // GNOME 49+
        return w.is_maximized();
    return w.maximized_horizontally && w.maximized_vertically;
}

// GNOME 49 dropped the flags argument (and added is_maximized); pick the form by version.
const NEW_MAXIMIZE_API = typeof Meta.Window.prototype.is_maximized === 'function';

function maximize(w) {
    if (NEW_MAXIMIZE_API)
        w.maximize();
    else
        w.maximize(Meta.MaximizeFlags.BOTH);
}

function unmaximize(w) {
    if (NEW_MAXIMIZE_API)
        w.unmaximize();
    else
        w.unmaximize(Meta.MaximizeFlags.BOTH);
}

function info(w) {
    const r = w.get_frame_rect();
    const ws = w.get_workspace();
    return {
        id: String(w.get_id()),
        caption: w.get_title() ?? '',
        app: w.get_wm_class() ?? '',
        pid: w.get_pid(),
        workspace: w.is_on_all_workspaces() || !ws ? null : ws.index(),
        on_all_workspaces: w.is_on_all_workspaces(),
        minimized: w.minimized,
        maximized: isMaximized(w),
        active: global.display.focus_window === w,
        type: w.get_window_type() === Meta.WindowType.NORMAL ? 'normal' : 'dialog',
        geometry: {x: r.x, y: r.y, width: r.width, height: r.height},
    };
}

function findWindow(id) {
    const w = global.get_window_actors().map(a => a.meta_window).find(m => String(m.get_id()) === id);
    if (!w)
        throw new Error(`no window with id ${id}`);
    return w;
}

function tile(w, mode) {
    if (mode === 'maximize') {
        maximize(w);
    } else if (mode === 'unmaximize') {
        unmaximize(w);
    } else {
        const a = w.get_work_area_current_monitor();
        const halves = {
            left: [a.x, a.y, a.width / 2, a.height],
            right: [a.x + a.width / 2, a.y, a.width / 2, a.height],
            top: [a.x, a.y, a.width, a.height / 2],
            bottom: [a.x, a.y + a.height / 2, a.width, a.height / 2],
        };
        if (!(mode in halves))
            throw new Error(`mode must be one of left, right, top, bottom, maximize, unmaximize`);
        if (isMaximized(w))
            unmaximize(w);
        if (w.minimized)
            w.unminimize();
        const [x, y, width, height] = halves[mode].map(Math.floor);
        w.move_resize_frame(true, x, y, width, height);
    }
    return info(w);
}

function reply(invocation, fn) {
    try {
        invocation.return_value(new GLib.Variant('(s)', [JSON.stringify(fn())]));
    } catch (e) {
        invocation.return_dbus_error('org.plasmamcp.Shell.Error', e.message);
    }
}

function privateTierIn(text) {
    // Mirrors plasma-mcp's policy file: [tiers] private = true
    const tiers = text.split(/^\s*\[/m).find(s => s.startsWith('tiers]'));
    return !!tiers && /^\s*private\s*=\s*true\b/m.test(tiers);
}

// Reads the policy file asynchronously (it can change at any time, so it isn't cached)
// and calls back with whether the private tier is on. Missing or unreadable means off.
function checkPrivateTier(cancellable, callback) {
    const file = Gio.File.new_for_path(
        GLib.build_filenamev([GLib.get_user_config_dir(), 'plasma-mcp.toml']));
    file.load_contents_async(cancellable, (f, res) => {
        let enabled = false;
        try {
            const [, bytes] = f.load_contents_finish(res);
            enabled = privateTierIn(new TextDecoder().decode(bytes));
        } catch (e) {
            if (e.matches(Gio.IOErrorEnum, Gio.IOErrorEnum.CANCELLED))
                return;
        }
        callback(enabled);
    });
}

class Bridge {
    constructor() {
        this._handlers = [];  // [object, id]
        this._windowHandlers = new Map();  // MetaWindow -> [ids]
    }

    start() {
        this._cancellable = new Gio.Cancellable();
        this._dbus = Gio.DBusExportedObject.wrapJSObject(IFACE, this);
        this._dbus.export(Gio.DBus.session, OBJ_PATH);
        this._nameId = Gio.bus_own_name_on_connection(Gio.DBus.session, BUS_NAME,
            Gio.BusNameOwnerFlags.NONE, null, null);

        const display = global.display;
        this._connect(display, 'window-created', (_d, w) => this._track(w, true));
        this._connect(display, 'notify::focus-window', () => {
            const w = display.focus_window;
            if (listed(w))
                this._windowEvent('window_focused', w);
        });
        this._connect(global.workspace_manager, 'active-workspace-changed', () =>
            this._emit('WorkspaceEvent', {type: 'desktop_switched',
                index: global.workspace_manager.get_active_workspace_index()}));
        this._connect(display.get_selection(), 'owner-changed', (_s, type) => {
            if (type !== Meta.SelectionType.SELECTION_CLIPBOARD)
                return;
            checkPrivateTier(this._cancellable, enabled => {
                if (enabled)
                    this._dbus?.emit_signal('ClipboardChanged', null);
            });
        });
        for (const a of global.get_window_actors())
            this._track(a.meta_window, false);
    }

    stop() {
        this._cancellable?.cancel();
        this._cancellable = null;
        for (const [obj, id] of this._handlers)
            obj.disconnect(id);
        this._handlers = [];
        for (const [w, ids] of this._windowHandlers)
            ids.forEach(id => w.disconnect(id));
        this._windowHandlers.clear();
        if (this._nameId)
            Gio.bus_unown_name(this._nameId);
        this._nameId = 0;
        this._dbus?.unexport();
        this._dbus = null;
    }

    _connect(obj, signal, fn) {
        this._handlers.push([obj, obj.connect(signal, fn)]);
    }

    _track(w, isNew) {
        if (this._windowHandlers.has(w))
            return;
        const ids = [w.connect('unmanaged', () => {
            if (listed(w))
                this._windowEvent('window_closed', w);
            (this._windowHandlers.get(w) ?? []).forEach(id => w.disconnect(id));
            this._windowHandlers.delete(w);
        })];
        if (isNew) {
            // Title and class aren't set yet at window-created; report once it's shown.
            const shown = w.connect('shown', () => {
                w.disconnect(shown);
                const rest = (this._windowHandlers.get(w) ?? []).filter(id => id !== shown);
                this._windowHandlers.set(w, rest);
                if (listed(w))
                    this._windowEvent('window_opened', w);
            });
            ids.push(shown);
        }
        this._windowHandlers.set(w, ids);
    }

    _windowEvent(type, w) {
        this._emit('WindowEvent', {type, window: info(w)});
    }

    _emit(signal, obj) {
        this._dbus?.emit_signal(signal, new GLib.Variant('(s)', [JSON.stringify(obj)]));
    }

    // -- D-Bus methods -------------------------------------------------------------
    GetVersion() {
        return API_VERSION;
    }

    ListWindows() {
        const wm = global.workspace_manager;
        const windows = global.get_window_actors().map(a => a.meta_window).filter(listed).map(info);
        return JSON.stringify({windows, workspaces: wm.get_n_workspaces(),
            current_workspace: wm.get_active_workspace_index()});
    }

    // Methods that can fail are the Async form so expected errors (unknown window, bad
    // workspace) go back to the caller as D-Bus errors without a stack trace in the log.
    FocusWindowAsync([id], invocation) {
        reply(invocation, () => {
            const w = findWindow(id);
            Main.activateWindow(w);  // switches workspace and un-minimizes
            return info(w);
        });
    }

    MoveToWorkspaceAsync([id, index], invocation) {
        reply(invocation, () => {
            const w = findWindow(id);
            const n = global.workspace_manager.get_n_workspaces();
            if (index < 0 || index >= n)
                throw new Error(`no workspace ${index + 1} (there are ${n})`);
            w.change_workspace_by_index(index, false);
            return info(w);
        });
    }

    SwitchWorkspaceAsync([index], invocation) {
        reply(invocation, () => {
            const wm = global.workspace_manager;
            const n = wm.get_n_workspaces();
            if (index < 0 || index >= n)
                throw new Error(`no workspace ${index + 1} (there are ${n})`);
            wm.get_workspace_by_index(index).activate(global.get_current_time());
            return {current_workspace: index, workspaces: n};
        });
    }

    TileWindowAsync([id, mode], invocation) {
        reply(invocation, () => tile(findWindow(id), mode));
    }

    MinimizeWindowAsync([id, minimized], invocation) {
        reply(invocation, () => {
            const w = findWindow(id);
            if (minimized)
                w.minimize();
            else
                w.unminimize();
            return info(w);
        });
    }

    MoveResizeWindowAsync([id, x, y, width, height], invocation) {
        reply(invocation, () => {
            const w = findWindow(id);
            if (!w.allows_move() || !w.allows_resize())
                throw new Error("window can't be moved or resized");
            if (isMaximized(w))
                unmaximize(w);
            if (w.minimized)
                w.unminimize();
            w.move_resize_frame(true, x, y, width, height);
            return info(w);
        });
    }

    // Like the window's close button: apps with unsaved work can still ask to save.
    CloseWindowAsync([id], invocation) {
        reply(invocation, () => {
            const w = findWindow(id);
            if (!w.can_close())
                throw new Error("window can't be closed");
            const before = info(w);
            w.delete(global.get_current_time());
            return before;
        });
    }

    GetClipboardAsync(_params, invocation) {
        checkPrivateTier(this._cancellable, enabled => {
            if (!enabled) {
                invocation.return_dbus_error('org.plasmamcp.Shell.Denied',
                    'clipboard reads need [tiers] private = true in ~/.config/plasma-mcp.toml');
                return;
            }
            St.Clipboard.get_default().get_text(St.ClipboardType.CLIPBOARD, (_c, text) =>
                invocation.return_value(new GLib.Variant('(s)', [text ?? ''])));
        });
    }

    SetClipboard(text) {
        St.Clipboard.get_default().set_text(St.ClipboardType.CLIPBOARD, text);
    }
}

export default class PlasmaMcpBridge extends Extension {
    enable() {
        this._bridge = new Bridge();
        this._bridge.start();
    }

    disable() {
        this._bridge?.stop();
        this._bridge = null;
    }
}
