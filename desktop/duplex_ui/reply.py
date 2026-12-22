from gi.repository import Adw, Gdk, GLib, Gtk, Pango

from .bus import ServiceClient

MAX_REPLY = 2000


class ReplyWindow(Adw.Window):
    """Small window opened by the Reply button of a mirrored notification."""

    def __init__(self, app: Adw.Application, device_id: str, key: str):
        super().__init__(application=app, title="Responder", default_width=420, modal=False)
        self.add_css_class("duplex")
        self.device_id, self.key = device_id, key
        self._sending = False
        self._asked = False

        self.heading = Gtk.Label(xalign=0, wrap=True, css_classes=["heading"])
        self.message = Gtk.Label(xalign=0, wrap=True, selectable=True, css_classes=["dim-label"])
        self.message.set_lines(6)
        self.message.set_ellipsize(Pango.EllipsizeMode.END)
        self.view = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, top_margin=8, bottom_margin=8,
                                 left_margin=8, right_margin=8, sensitive=False)
        self.view.update_property([Gtk.AccessibleProperty.LABEL], ["Resposta"])
        self.view.get_buffer().connect("changed", lambda *_: self._update())
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._key)
        self.view.add_controller(keys)
        self.status = Gtk.Label(xalign=0, wrap=True, visible=False, css_classes=["error"])
        self.send = Gtk.Button(label="Enviar", css_classes=["suggested-action"], sensitive=False)
        self.send.connect("clicked", lambda *_: self._send())
        cancel = Gtk.Button(label="Cancelar")
        cancel.connect("clicked", lambda *_: self.close())

        buttons = Gtk.Box(spacing=8, halign=Gtk.Align.END)
        buttons.append(cancel)
        buttons.append(self.send)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=12, margin_bottom=18,
                      margin_start=18, margin_end=18)
        box.append(self.heading)
        box.append(self.message)
        box.append(Gtk.ScrolledWindow(child=self.view, min_content_height=96, css_classes=["card"]))
        box.append(self.status)
        box.append(buttons)
        toolbar = Adw.ToolbarView(content=box)
        toolbar.add_top_bar(Adw.HeaderBar(show_title=False))
        self.set_content(toolbar)

        escape = Gtk.ShortcutController()
        escape.add_shortcut(Gtk.Shortcut.new(Gtk.ShortcutTrigger.parse_string("Escape"),
                                             Gtk.CallbackAction.new(lambda *_: self.close() or True)))
        self.add_controller(escape)
        self.heading.set_label("Carregando…")
        self.client = ServiceClient(lambda *_: None, self._on_owner)

    def _on_owner(self, running: bool) -> None:
        if self._asked:
            return
        if not running:
            self._fail("O serviço do Duplex não está rodando.")
            return
        self._asked = True
        self.client.call("GetNotification", "ss", self.device_id, self.key, done=self._loaded, failed=self._gone)

    def _loaded(self, result) -> None:
        (item,) = result
        if not item.get("replyable"):
            self._gone("")
            return
        app, title = item["app"], item.get("title")
        self.heading.set_label(f"{app}: {title}" if title else app)
        self.message.set_label(item.get("text", ""))
        self.message.set_visible(bool(item.get("text")))
        self.set_title(f"Responder · {item['device']}" if item.get("device") else "Responder")
        self.view.set_sensitive(True)
        self.view.grab_focus()
        self._update()

    def _gone(self, _message: str) -> None:
        self._fail("Essa notificação não está mais no celular.")

    def _fail(self, message: str) -> None:
        self.heading.set_label("Não dá para responder")
        self.message.set_visible(False)
        self.view.set_sensitive(False)
        self._status(message)
        self._update()

    def _status(self, message: str) -> None:
        self.status.set_label(message)
        self.status.set_visible(bool(message))

    def _text(self) -> str:
        buffer = self.view.get_buffer()
        return buffer.get_text(*buffer.get_bounds(), False).strip()

    def _update(self) -> None:
        text = self._text()
        self.send.set_sensitive(self.view.get_sensitive() and not self._sending and 0 < len(text) <= MAX_REPLY)
        if len(text) > MAX_REPLY:
            self._status(f"A resposta passa de {MAX_REPLY} caracteres.")

    def _key(self, _controller, keyval, _code, state) -> bool:
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter) and not state & Gdk.ModifierType.SHIFT_MASK:
            self._send()
            return True
        return False

    def _send(self) -> None:
        if not self.send.get_sensitive():
            return
        self._sending = True
        self.view.set_sensitive(False)
        self._status("")
        self._update()
        self.send.set_label("Enviando…")
        self.client.call("ReplyNotification", "sss", self.device_id, self.key, self._text(),
                         done=lambda _r: self.close(), failed=self._refused, timeout=30_000)

    def _refused(self, message: str) -> None:
        self._sending = False
        self.send.set_label("Enviar")
        self.view.set_sensitive(True)
        self._status(f"Não foi: {message}.")
        self._update()


def is_reply(args: list[str]) -> bool:
    return len(args) == 3 and args[0] == "--reply" and all(GLib.uuid_string_is_valid(a) for a in args[1:])
