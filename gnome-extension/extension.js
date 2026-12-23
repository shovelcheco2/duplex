import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import St from 'gi://St';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

const BUS_NAME = 'io.github.shovelcheco2.Duplex.Service';
const OBJECT_PATH = '/io/github/shovelcheco2/Duplex/Service';
const INTERFACE = 'io.github.shovelcheco2.Duplex1';
const MAX_TEXT = 16000;
const MAX_IMAGE = 20 * 1024 * 1024;
const IMAGE_TYPES = ['image/png', 'image/jpeg'];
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
        this._imageSignalId = this._bus.signal_subscribe(
            BUS_NAME, INTERFACE, 'ClipboardImageReceived', OBJECT_PATH, null,
            Gio.DBusSignalFlags.NONE, () => this._receiveImage());
    }

    disable() {
        this._selection.disconnect(this._ownerId);
        this._bus.signal_unsubscribe(this._signalId);
        this._bus.signal_unsubscribe(this._imageSignalId);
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

    _receiveImage() {
        this._call('GetClipboardImage', null, reply => {
            this._fromPhone = null;
            this._clipboard.set_content(
                St.ClipboardType.CLIPBOARD, reply.get_child_value(0).get_string()[0],
                reply.get_child_value(1).get_data_as_bytes());
        });
    }

    _call(method, params, done = null) {
        this._bus.call(
            BUS_NAME, OBJECT_PATH, INTERFACE, method, params,
            null, Gio.DBusCallFlags.NO_AUTO_START, 5000, null, (conn, res) => {
                let reply;
                try {
                    reply = conn.call_finish(res);
                } catch {
                    // The service is stopped or no phone is paired: nothing to sync.
                    return;
                }
                if (this._bus)
                    done?.(reply);
            });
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
        // Spreadsheets and documents offer a picture of the text too; the text is what gets pasted.
        if (!types.some(t => t.startsWith('text/plain') || t === 'UTF8_STRING' || t === 'STRING')) {
            const mime = IMAGE_TYPES.find(t => types.includes(t));
            if (mime)
                this._sendImage(mime);
            return;
        }
        this._clipboard.get_text(St.ClipboardType.CLIPBOARD, (_c, text) => {
            if (!this._bus || !text || text.length > MAX_TEXT || !text.trim())
                return;
            if (text === this._fromPhone)
                return;
            this._fromPhone = null;
            this._call('SendClipboard', new GLib.Variant('(s)', [text]));
        });
    }

    _sendImage(mime) {
        this._call('WantsClipboardImages', null, reply => {
            if (!reply.get_child_value(0).get_boolean())
                return;
            this._clipboard.get_content(St.ClipboardType.CLIPBOARD, mime, (_c, bytes) => {
                const size = bytes?.get_size() ?? 0;
                if (!this._bus || size === 0 || size > MAX_IMAGE)
                    return;
                this._fromPhone = null;
                this._call('SendClipboardImage', GLib.Variant.new_tuple([
                    new GLib.Variant('s', mime),
                    GLib.Variant.new_from_bytes(new GLib.VariantType('ay'), bytes, true),
                ]));
            });
        });
    }
}
