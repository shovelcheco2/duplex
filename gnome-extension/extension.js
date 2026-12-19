import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import St from 'gi://St';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

const BUS_NAME = 'io.github.shovelcheco2.Duplex.Service';
const OBJECT_PATH = '/io/github/shovelcheco2/Duplex/Service';
const INTERFACE = 'io.github.shovelcheco2.Duplex1';
const MAX_TEXT = 16000;
const SETTLE_MS = 250;
// Password managers mark secrets with these types; they must never leave the computer.
const SECRET_TYPES = ['x-kde-passwordManagerHint', 'application/x-kde-passwordManagerHint'];
const FILE_TYPES = ['x-special/gnome-copied-files', 'text/uri-list'];

export default class DuplexExtension extends Extension {
    enable() {
        this._clipboard = St.Clipboard.get_default();
        this._bus = Gio.DBus.session;
        this._fromPhone = null;
        this._timeout = 0;
        this._selection = global.display.get_selection();
        this._ownerId = this._selection.connect('owner-changed', (_s, type) => {
            if (type === Meta.SelectionType.SELECTION_CLIPBOARD)
                this._schedule();
        });
        this._signalId = this._bus.signal_subscribe(
            BUS_NAME, INTERFACE, 'ClipboardReceived', OBJECT_PATH, null,
            Gio.DBusSignalFlags.NONE, (_c, _s, _p, _i, _n, params) => this._receive(params.deepUnpack()[0]));
    }

    disable() {
        this._selection.disconnect(this._ownerId);
        this._bus.signal_unsubscribe(this._signalId);
        if (this._timeout)
            GLib.source_remove(this._timeout);
        this._timeout = 0;
        this._selection = null;
        this._clipboard = null;
        this._bus = null;
        this._fromPhone = null;
    }

    _receive(text) {
        this._fromPhone = text;
        this._clipboard.set_text(St.ClipboardType.CLIPBOARD, text);
    }

    _schedule() {
        // Apps often replace the selection several times in a row while copying.
        if (this._timeout)
            GLib.source_remove(this._timeout);
        this._timeout = GLib.timeout_add(GLib.PRIORITY_DEFAULT, SETTLE_MS, () => {
            this._timeout = 0;
            this._readAndSend();
            return GLib.SOURCE_REMOVE;
        });
    }

    _readAndSend() {
        const types = this._clipboard.get_mimetypes(St.ClipboardType.CLIPBOARD);
        if (types.some(t => SECRET_TYPES.includes(t) || FILE_TYPES.includes(t)))
            return;
        if (!types.some(t => t.startsWith('text/plain') || t === 'UTF8_STRING' || t === 'STRING'))
            return;
        this._clipboard.get_text(St.ClipboardType.CLIPBOARD, (_c, text) => {
            if (!this._bus || !text || text.length > MAX_TEXT || !text.trim())
                return;
            if (text === this._fromPhone)
                return;
            this._fromPhone = null;
            this._bus.call(
                BUS_NAME, OBJECT_PATH, INTERFACE, 'SendClipboard', new GLib.Variant('(s)', [text]),
                null, Gio.DBusCallFlags.NO_AUTO_START, 5000, null, (conn, res) => {
                    try {
                        conn.call_finish(res);
                    } catch {
                        // The service is stopped or no phone is paired: nothing to sync.
                    }
                });
        });
    }
}
