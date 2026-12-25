import datetime
from pathlib import Path

from gi.repository import Adw, Gdk, GdkPixbuf, Gio, GLib, Gtk, Pango

from . import files_menu
from .bus import ServiceClient
from .qr import QrCode

STALE_AFTER = datetime.timedelta(minutes=10)

STATE_LABELS = {
    "offered": "Aguardando aceite",
    "accepted": "Aceito",
    "transferring": "Transferindo",
    "done": "Concluído",
    "rejected": "Recusado",
    "cancelled": "Cancelado",
    "failed": "Falhou",
    "expired": "Expirou",
}

FAILURE_LABELS = {
    "bad_hash": "o conteúdo chegou diferente do original",
    "bad_size": "o tamanho não confere",
    "io_error": "erro de leitura ou gravação",
    "no_space": "sem espaço em disco",
    "too_large": "arquivo grande demais",
    "declined": "recusado",
    "interrupted": "o serviço foi reiniciado",
    "expired": "expirou",
    "cancelled": "cancelado",
}


def _parse_time(value: str | None) -> datetime.datetime | None:
    if not value:
        return None
    try:
        return datetime.datetime.fromisoformat(value)
    except ValueError:
        return None


def _home_relative(path: str) -> str:
    home = str(Path.home())
    return "~" + path[len(home):] if path == home or path.startswith(home + "/") else path


def relative_time(value: str | None) -> str:
    moment = _parse_time(value)
    if moment is None:
        return "nunca"
    delta = datetime.datetime.now(datetime.timezone.utc) - moment
    seconds = int(delta.total_seconds())
    if seconds < 60:
        return "agora há pouco"
    if seconds < 3600:
        return f"há {seconds // 60} min"
    if seconds < 86400:
        return f"há {seconds // 3600} h"
    return moment.astimezone().strftime("%d/%m %H:%M")


def _host(url: str) -> str | None:
    try:
        return GLib.Uri.parse(url, GLib.UriFlags.NONE).get_host()
    except GLib.Error:
        return None


def _day_label(moment: datetime.datetime | None) -> str:
    if moment is None:
        return "SEM DATA"
    local = moment.astimezone().date()
    today = datetime.date.today()
    if local == today:
        return "HOJE"
    if local == today - datetime.timedelta(days=1):
        return "ONTEM"
    return local.strftime("%d/%m/%Y")


def human_size(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1000 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}".replace(".", ",")
        value /= 1000
    return f"{size} B"


class Window(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application):
        super().__init__(application=app, title="Duplex", default_width=560, default_height=760)
        self.set_size_request(380, 520)
        self.add_css_class("duplex")
        self.state: dict = {}
        self.devices: list[dict] = []
        self.activity: list[dict] = []
        self.transfers: list[dict] = []
        self._pairing_dialog: Adw.Dialog | None = None
        self._pairing_request: str | None = None
        self._confirm_dialog: Adw.AlertDialog | None = None
        self._thumbs: dict[str, Gdk.Texture] = {}

        self.toasts = Adw.ToastOverlay()
        self.set_content(self.toasts)
        self.nav = Adw.NavigationView()
        self.toasts.set_child(self.nav)
        self.nav.add(self._build_main_page())

        self.client = ServiceClient(self._on_signal, self._on_owner)
        self._install_actions()
        GLib.timeout_add_seconds(30, self._tick)

    def _build_main_page(self) -> Adw.NavigationPage:
        header = Adw.HeaderBar(show_title=False)
        header.pack_start(Gtk.Label(label="DUPLEX", css_classes=["wordmark"], margin_start=6))
        menu = Gio.Menu()
        menu.append("Limpar histórico", "win.clear-history")
        menu.append("Sobre o Duplex", "app.about")
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu, tooltip_text="Menu principal", css_classes=["ghost"]))
        prefs = Gtk.Button(icon_name="emblem-system-symbolic", tooltip_text="Preferências", css_classes=["ghost"])
        prefs.set_action_name("win.preferences")
        header.pack_end(prefs)
        self.pair_button = Gtk.Button(label="Parear", css_classes=["console"], valign=Gtk.Align.CENTER)
        self.pair_button.set_action_name("win.pair")
        header.pack_end(self.pair_button)

        self.banner = Adw.Banner()
        self.banner.connect("button-clicked", self._on_banner)

        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.stack.add_named(self._hero("Conectando ao serviço…", "", None), "loading")
        start = Gtk.Button(label="Iniciar serviço", css_classes=["console", "primary"], halign=Gtk.Align.START)
        start.connect("clicked", self._start_service)
        self.stack.add_named(self._hero(
            "O serviço não está rodando",
            "Ele mantém a conexão com o celular, mesmo com esta janela fechada.", start), "stopped")
        pair = Gtk.Button(label="Parear celular", css_classes=["console", "primary"], halign=Gtk.Align.START)
        pair.set_action_name("win.pair")
        self.stack.add_named(self._hero(
            "Nenhum celular pareado",
            "Instale o Duplex no Android, deixe os dois na mesma rede e escaneie o código.", pair), "empty")

        self.content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16, margin_top=16, margin_bottom=20, margin_start=16, margin_end=16)
        clamp = Adw.Clamp(maximum_size=720, child=self.content)
        self.stack.add_named(Gtk.ScrolledWindow(child=clamp, hscrollbar_policy=Gtk.PolicyType.NEVER), "main")

        self.device_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.content.append(self.device_box)

        # Only shown with more than one phone; otherwise everything goes to the only one.
        self.target_row = Gtk.Box(spacing=10)
        self.target_row.append(Gtk.Label(label="ENVIAR PARA", css_classes=["panel-title"]))
        self.target_names = Gtk.StringList()
        self.target_picker = Gtk.DropDown(model=self.target_names, css_classes=["console"], hexpand=True)
        self.target_picker.connect("notify::selected", self._on_target_picked)
        self.target_row.append(self.target_picker)
        self.target_row.set_visible(False)
        self.content.append(self.target_row)
        self.target_id: str | None = None

        send = Gtk.Box(spacing=8, homogeneous=True)
        for icon, label, action in (
            ("document-send-symbolic", "Arquivo", "win.send-file"),
            ("text-x-generic-symbolic", "Texto", "win.send-text"),
            ("duplex-link-symbolic", "Link", "win.send-link"),
        ):
            button = Gtk.Button(css_classes=["console"], tooltip_text=f"Enviar {label.lower()} ao celular")
            inner = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER)
            inner.append(Gtk.Image(icon_name=icon))
            inner.append(Gtk.Label(label=label))
            button.set_child(inner)
            button.set_action_name(action)
            send.append(button)
        self.actions_group = send
        self.content.append(send)
        self.actions_hint = Gtk.Label(label="O celular recebe quando a tela acender.", css_classes=["muted", "caption"], xalign=0)
        self.actions_hint.set_visible(False)
        self.content.append(self.actions_hint)

        log = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, css_classes=["panel"])
        head = Gtk.Box(margin_start=14, margin_end=14, margin_top=12, margin_bottom=10)
        head.append(Gtk.Label(label="REGISTRO", css_classes=["panel-title"], hexpand=True, xalign=0))
        self.log_count = Gtk.Label(css_classes=["panel-title"])
        head.append(self.log_count)
        log.append(head)
        log.append(Gtk.Box(css_classes=["seam"]))
        self.log_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        log.append(self.log_list)
        self.log_empty = Gtk.Label(
            label="Nada passou por aqui ainda. Compartilhe algo no celular ou use o clique direito no Arquivos.",
            css_classes=["muted"], wrap=True, xalign=0, margin_start=14, margin_end=14, margin_top=16, margin_bottom=18,
        )
        log.append(self.log_empty)
        self.content.append(log)

        view = Adw.ToolbarView(content=self.stack)
        view.add_top_bar(header)
        view.add_top_bar(self.banner)
        return Adw.NavigationPage(title="Duplex", child=view, css_classes=["main-page"])

    def _hero(self, title: str, body: str, action: Gtk.Widget | None) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, valign=Gtk.Align.CENTER, margin_start=32, margin_end=32)
        box.append(Gtk.Label(label=title, css_classes=["hero-title"], xalign=0, wrap=True))
        if body:
            box.append(Gtk.Label(label=body, css_classes=["hero-body"], xalign=0, wrap=True, max_width_chars=44))
        if action is not None:
            action.set_margin_top(8)
            box.append(action)
        return box

    def _install_actions(self) -> None:
        for name, handler in (
            ("pair", self._start_pairing),
            ("send-file", self._send_file),
            ("send-text", lambda: self._send_prompt("text")),
            ("send-link", lambda: self._send_prompt("link")),
            ("preferences", self._show_preferences),
            ("clear-history", self._clear_history),
        ):
            action = Gio.SimpleAction(name=name)
            action.connect("activate", lambda _a, _p, h=handler: h())
            self.add_action(action)

    def toast(self, message: str) -> None:
        self.toasts.add_toast(Adw.Toast(title=GLib.markup_escape_text(message), timeout=4))

    def _call(self, method, signature=None, *args, done=None, **kwargs):
        self.client.call(method, signature, *args, done=done, failed=self.toast, **kwargs)


    def _on_owner(self, running: bool) -> None:
        if running:
            self.refresh()
        else:
            self.stack.set_visible_child_name("stopped")
            self.banner.set_revealed(False)
            self.pair_button.set_sensitive(False)

    def _start_service(self, _button) -> None:
        self.stack.set_visible_child_name("loading")
        self.client.start_service(failed=lambda msg: (self.toast(f"Não consegui iniciar: {msg}"), self._on_owner(False)))

    def refresh(self, what: str = "all") -> None:
        if what in ("all", "state"):
            self._call("GetState", done=self._got_state)
        if what in ("all", "devices"):
            self._call("ListDevices", done=self._got_devices)
        if what in ("all", "activity"):
            self._call("ListActivity", done=self._got_activity)
        if what in ("all", "transfers"):
            self._call("ListTransfers", done=self._got_transfers)

    def _on_signal(self, name: str, args: tuple) -> None:
        if name == "Changed":
            self.refresh(args[0])
        elif name == "PairingRequested":
            self._confirm_pairing(*args)
        elif name == "PairingFinished":
            self._pairing_finished(*args)

    def _got_state(self, result) -> None:
        self.state = result[0]
        self.pair_button.set_sensitive(self.state.get("listening", False))
        if self.state.get("paused"):
            self.banner.set_title("O Duplex está pausado. O celular não consegue se conectar.")
            self.banner.set_button_label("Retomar")
            self.banner.set_revealed(True)
        elif not self.state.get("listening"):
            self.banner.set_title("Sem rede local. Conecte o computador a uma rede Wi-Fi ou cabeada.")
            self.banner.set_button_label(None)
            self.banner.set_revealed(True)
        else:
            self.banner.set_revealed(False)

    def _on_banner(self, _banner) -> None:
        self._call("SetPaused", "b", False)

    def _got_devices(self, result) -> None:
        self.devices = result[0]
        self._render_devices()

    def _got_activity(self, result) -> None:
        self.activity = result[0]
        self._render_activity()

    def _got_transfers(self, result) -> None:
        self.transfers = result[0]
        self._render_transfers()

    def _tick(self) -> bool:
        self._render_devices()
        return True

    def _render_devices(self) -> None:
        if not self.client.running:
            return
        if not self.devices:
            self.stack.set_visible_child_name("empty")
            return
        self.stack.set_visible_child_name("main")
        child = self.device_box.get_first_child()
        while child is not None:
            following = child.get_next_sibling()
            self.device_box.remove(child)
            child = following
        for device in self.devices:
            self.device_box.append(self._device_panel(device))
        self._render_target()
        target = self._target_device(quiet=True)
        self.actions_hint.set_visible(target is not None and not target["connected"])

    def _device_panel(self, device: dict) -> Gtk.Widget:
        connected = device["connected"]
        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, css_classes=["panel"])
        head = Gtk.Box(margin_start=14, margin_end=14, margin_top=12, margin_bottom=10)
        title = "COMPUTADOR" if device.get("kind") == "computer" else "CONEXÃO"
        head.append(Gtk.Label(label=title, css_classes=["panel-title"], hexpand=True, xalign=0))
        panel.append(head)
        panel.append(Gtk.Box(css_classes=["seam"]))

        body = Gtk.Box(spacing=16, margin_start=16, margin_end=16, margin_top=16, margin_bottom=16)
        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, hexpand=True)
        name = Gtk.Label(label=device["name"], css_classes=["device-name"], xalign=0, ellipsize=Pango.EllipsizeMode.END)
        left.append(name)
        state = Gtk.Box(spacing=8)
        tone = "ok" if connected else "off"
        state.append(Gtk.Box(css_classes=["dot", tone], valign=Gtk.Align.CENTER))
        word = "conectado" if connected else f"fora · visto {relative_time(device.get('last_seen'))}"
        state.append(Gtk.Label(label=word, css_classes=["state-word", "ok" if connected else "muted"]))
        left.append(state)
        body.append(left)
        if device.get("battery") is not None:
            body.append(self._battery(device))
        panel.append(body)

        route = Gtk.Box(spacing=10, margin_start=16, margin_end=16, margin_bottom=14)
        route.append(Gtk.Label(label=self.state.get("name") or GLib.get_host_name(), css_classes=["endpoint"]))
        route.append(Gtk.Box(css_classes=["link-line"] + (["ok"] if connected else []), hexpand=True, valign=Gtk.Align.CENTER))
        route.append(Gtk.Label(label=f"{self.state.get('host') or '—'}:{self.state.get('port') or ''}".rstrip(":"), css_classes=["endpoint"]))
        panel.append(route)
        if self.state.get("tailscale"):
            away = Gtk.Label(
                label=f"fora de casa pelo Tailscale: {self.state['tailscale']}", css_classes=["muted", "caption"],
                xalign=0, margin_start=16, margin_bottom=12,
            )
            panel.append(away)
        return panel

    def _battery(self, device: dict) -> Gtk.Widget:
        level = int(device["battery"])
        charging = device.get("charging", False)
        read_at = _parse_time(device.get("status_at"))
        stale = read_at is None or datetime.datetime.now(datetime.timezone.utc) - read_at > STALE_AFTER
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, valign=Gtk.Align.CENTER, width_request=96)
        top = Gtk.Box(spacing=6, halign=Gtk.Align.END)
        if charging:
            top.append(Gtk.Image(icon_name="duplex-charging-symbolic", css_classes=["ok"], tooltip_text="Carregando"))
        figure = Gtk.Label(label=f"{level}%", css_classes=["battery-figure"] + (["muted"] if stale or not device["connected"] else []))
        top.append(figure)
        box.append(top)
        bar = Gtk.LevelBar(min_value=0, max_value=100, value=level, css_classes=["battery"])
        bar.remove_offset_value("low")
        bar.remove_offset_value("high")
        bar.remove_offset_value("full")
        if charging:
            bar.add_css_class("charging")
        elif level <= 15:
            bar.add_css_class("low")
        box.append(bar)
        box.set_tooltip_text(f"{level}%, {'carregando' if charging else 'bateria'}, lido {relative_time(device.get('status_at'))}")
        return box

    def _render_activity(self) -> None:
        self._render_log()

    def _render_transfers(self) -> None:
        self._render_log()

    def _render_log(self) -> None:
        child = self.log_list.get_first_child()
        while child is not None:
            following = child.get_next_sibling()
            self.log_list.remove(child)
            child = following
        entries = [("text", a, a["at"]) for a in self.activity] + [("file", t, t["at"]) for t in self.transfers]
        entries.sort(key=lambda e: e[2] or "", reverse=True)
        entries = entries[:60]
        self.log_empty.set_visible(not entries)
        self.log_count.set_label(f"{len(entries)}" if entries else "")
        day = None
        for kind, item, at in entries:
            moment = _parse_time(at)
            label = _day_label(moment)
            if label != day:
                day = label
                if self.log_list.get_first_child() is not None:
                    self.log_list.append(Gtk.Box(css_classes=["seam"]))
                self.log_list.append(Gtk.Label(label=label, css_classes=["log-day"], xalign=0))
            self.log_list.append(self._file_row(item) if kind == "file" else self._text_row(item))

    def _log_row(self, moment_iso: str, incoming: bool, lead: Gtk.Widget, title: str, detail: str,
                 detail_class: str, size: str, actions: list[Gtk.Widget], extra: Gtk.Widget | None = None) -> Gtk.Widget:
        row = Gtk.Box(spacing=12, css_classes=["log-row"])
        moment = _parse_time(moment_iso)
        row.append(Gtk.Label(label=moment.astimezone().strftime("%H:%M") if moment else "--:--", css_classes=["log-time"], width_chars=5, xalign=0))
        arrow = Gtk.Image(icon_name="duplex-incoming-symbolic" if incoming else "duplex-outgoing-symbolic", css_classes=["move" if incoming else "muted"])
        arrow.set_tooltip_text("Recebido do celular" if incoming else "Enviado ao celular")
        row.append(arrow)
        row.append(lead)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True, valign=Gtk.Align.CENTER)
        text.append(Gtk.Label(label=title, css_classes=["log-title"], xalign=0, ellipsize=Pango.EllipsizeMode.MIDDLE))
        text.append(Gtk.Label(label=detail, css_classes=["log-detail", detail_class], xalign=0, ellipsize=Pango.EllipsizeMode.END))
        if extra is not None:
            text.append(extra)
        row.append(text)
        if size:
            row.append(Gtk.Label(label=size, css_classes=["log-size"], valign=Gtk.Align.CENTER, width_chars=8, xalign=1))
        tools = Gtk.Box(spacing=4, halign=Gtk.Align.END, valign=Gtk.Align.CENTER, width_request=64)
        for action in actions:
            tools.append(action)
        row.append(tools)
        return row

    def _ghost(self, icon: str, tooltip: str, handler) -> Gtk.Button:
        button = Gtk.Button(icon_name=icon, tooltip_text=tooltip, css_classes=["ghost"])
        button.connect("clicked", lambda _b: handler())
        return button

    def _delete_button(self, item_id: str, what: str) -> Gtk.Button:
        return self._ghost("user-trash-symbolic", "Excluir do histórico", lambda: self._confirm_delete(item_id, what))

    def _confirm_delete(self, item_id: str, what: str) -> None:
        dialog = Adw.AlertDialog(
            heading="Excluir do histórico?",
            body=f"Remove {what} do histórico aqui e no celular. Arquivos recebidos continuam na pasta.",
        )
        dialog.add_response("cancel", "Cancelar")
        dialog.add_response("delete", "Excluir")
        dialog.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.connect("response", lambda _d, r: r == "delete" and self._call("DeleteHistory", "as", [item_id]))
        dialog.present(self)

    def _kind_icon(self, icon: str) -> Gtk.Widget:
        box = Gtk.CenterBox(css_classes=["kind-icon"], valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER)
        box.set_center_widget(Gtk.Image(icon_name=icon))
        return box

    def _thumbnail(self, path: str) -> Gtk.Widget | None:
        if path not in self._thumbs:
            try:
                pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(path, 144, 144, True)
            except GLib.Error:
                return None
            side = min(pixbuf.get_width(), pixbuf.get_height())
            square = pixbuf.new_subpixbuf((pixbuf.get_width() - side) // 2, (pixbuf.get_height() - side) // 2, side, side)
            self._thumbs[path] = Gdk.Texture.new_for_pixbuf(square)
        image = Gtk.Image(paintable=self._thumbs[path], pixel_size=36, css_classes=["thumb"], valign=Gtk.Align.CENTER)
        image.set_overflow(Gtk.Overflow.HIDDEN)
        return image

    def _text_row(self, item: dict) -> Gtk.Widget:
        incoming = item["direction"] == "in"
        content = item["content"]
        is_link = item["kind"] == "link"
        if is_link:
            host = GLib.Uri.peek_scheme(content) and _host(content)
            title, detail = host or content, content
        else:
            flat = " ".join(content.split())
            title = flat if len(flat) <= 120 else flat[:120] + "…"
            detail = "Texto"
        if incoming:
            status, tone = ("Recebido · na área de transferência", "")
        elif item["delivered"]:
            status, tone = ("Entregue", "")
        else:
            status, tone = ("Esperando o celular", "wait")
        actions = [self._ghost("edit-copy-symbolic", "Copiar", lambda c=content: self._copy(c))]
        if is_link:
            actions.append(self._ghost("adw-external-link-symbolic", "Abrir no navegador", lambda c=content: self._open_link(c)))
        actions.append(self._delete_button(item["id"], "este link" if is_link else "este texto"))
        detail_line = f"{detail} · {status}" if is_link else status
        return self._log_row(item["at"], incoming, self._kind_icon("duplex-link-symbolic" if is_link else "text-x-generic-symbolic"),
                             title, detail_line, tone, "", actions)

    def _file_row(self, item: dict) -> Gtk.Widget:
        incoming = item["direction"] == "in"
        state = item["state"]
        path = item.get("path") or ""
        mime = item.get("mime", "")
        lead = None
        if incoming and state == "done" and mime.startswith("image/") and path and Path(path).exists():
            lead = self._thumbnail(path)
        if lead is None:
            icon = "image-x-generic-symbolic" if mime.startswith("image/") else "video-x-generic-symbolic" if mime.startswith("video/") else "x-office-document-symbolic"
            lead = self._kind_icon(icon)

        tone = ""
        if state == "transferring":
            detail = f"{'Recebendo' if incoming else 'Enviando'} · {human_size(item['transferred'])} de {human_size(item['size'])}"
            tone = "move"
        elif state == "done":
            detail = _home_relative(str(Path(path).parent)) if incoming and path else "Entregue"
        elif state == "offered":
            detail = "Aguardando seu aceite" if incoming else "Esperando o celular"
            tone = "wait"
        elif state in ("failed", "rejected"):
            detail = f"Falhou · {FAILURE_LABELS.get(item.get('code'), 'erro')}" if state == "failed" else "Recusado no celular"
            tone = "bad"
        else:
            detail = STATE_LABELS.get(state, state)
        extra = None
        if state == "transferring" and item["size"]:
            extra = Gtk.ProgressBar(fraction=item["transferred"] / item["size"], css_classes=["transfer"], margin_top=4)

        actions = []
        if incoming and state == "offered":
            accept = Gtk.Button(label="Aceitar", css_classes=["console", "primary"])
            accept.connect("clicked", lambda _b: self._call("AcceptTransfer", "s", item["id"]))
            actions += [self._ghost("window-close-symbolic", "Recusar", lambda: self._call("RejectTransfer", "s", item["id"])), accept]
        elif state in ("offered", "accepted", "transferring"):
            actions.append(self._ghost("process-stop-symbolic", "Cancelar", lambda: self._call("CancelTransfer", "s", item["id"])))
        elif incoming and state == "done" and path:
            actions.append(self._ghost("adw-external-link-symbolic", "Abrir", lambda: self._open_file(path)))
            actions.append(self._ghost("folder-open-symbolic", "Mostrar na pasta", lambda: self._show_in_folder(path)))
        if state not in ("offered", "accepted", "transferring"):
            actions.append(self._delete_button(item["id"], "este arquivo"))
        return self._log_row(item["at"], incoming, lead, item["name"], detail, tone, human_size(item["size"]), actions, extra)

    def _open_file(self, path: str) -> None:
        Gtk.FileLauncher(file=Gio.File.new_for_path(path)).launch(self, None, None)

    def _copy(self, text: str) -> None:
        self.get_clipboard().set(text)
        self.toast("Copiado")

    def _open_link(self, url: str) -> None:
        Gtk.UriLauncher(uri=url).launch(self, None, None)

    def _show_in_folder(self, path: str) -> None:
        Gtk.FileLauncher(file=Gio.File.new_for_path(path)).open_containing_folder(self, None, None)

    def _target_device(self, quiet: bool = False) -> dict | None:
        if not self.devices:
            if not quiet:
                self.toast("Nenhum celular pareado")
            return None
        chosen = next((d for d in self.devices if d["id"] == self.target_id), None)
        return chosen or next((d for d in self.devices if d["connected"]), self.devices[0])

    def _render_target(self) -> None:
        names = [d["name"] for d in self.devices]
        self.target_row.set_visible(len(names) > 1)
        if [self.target_names.get_string(i) for i in range(self.target_names.get_n_items())] != names:
            self._rendering_target = True
            self.target_names.splice(0, self.target_names.get_n_items(), names)
            self._rendering_target = False
        target = self._target_device(quiet=True)
        index = self.devices.index(target) if target else Gtk.INVALID_LIST_POSITION
        if self.target_picker.get_selected() != index:
            self._rendering_target = True
            self.target_picker.set_selected(index)
            self._rendering_target = False

    def _on_target_picked(self, picker, _param) -> None:
        if getattr(self, "_rendering_target", False):
            return
        index = picker.get_selected()
        if 0 <= index < len(self.devices):
            self.target_id = self.devices[index]["id"]
            target = self.devices[index]
            self.actions_hint.set_visible(not target["connected"])

    def _send_file(self) -> None:
        device = self._target_device()
        if device is None:
            return
        dialog = Gtk.FileDialog(title="Enviar para o celular")

        def chosen(dlg, result):
            try:
                files = dlg.open_multiple_finish(result)
            except GLib.Error:
                return
            for i in range(files.get_n_items()):
                path = files.get_item(i).get_path()
                if path is None:
                    self.toast("Só é possível enviar arquivos locais")
                    continue
                self._call("SendFile", "ss", device["id"], path, timeout=600_000)

        dialog.open_multiple(self, None, chosen)

    def _send_prompt(self, kind: str) -> None:
        device = self._target_device()
        if device is None:
            return
        dialog = Adw.AlertDialog(heading="Enviar texto" if kind == "text" else "Enviar link")
        dialog.add_response("cancel", "Cancelar")
        dialog.add_response("send", "Enviar")
        dialog.set_response_appearance("send", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("send")
        dialog.set_close_response("cancel")
        if kind == "text":
            view = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, top_margin=8, bottom_margin=8, left_margin=8, right_margin=8)
            view.update_property([Gtk.AccessibleProperty.LABEL], ["Texto a enviar"])
            frame = Gtk.ScrolledWindow(child=view, min_content_height=120, css_classes=["card"])
            dialog.set_extra_child(frame)
            clipboard = self.get_clipboard()

            def pasted(cb, result):
                try:
                    text = cb.read_text_finish(result)
                except GLib.Error:
                    return
                if text and not view.get_buffer().get_char_count():
                    view.get_buffer().set_text(text)
                    view.get_buffer().select_range(*view.get_buffer().get_bounds())

            clipboard.read_text_async(None, pasted)

            focus = view

            def value():
                buffer = view.get_buffer()
                return buffer.get_text(*buffer.get_bounds(), False)
        else:
            entry = Gtk.Entry(placeholder_text="https://", input_purpose=Gtk.InputPurpose.URL, activates_default=True)
            entry.update_property([Gtk.AccessibleProperty.LABEL], ["Endereço"])
            dialog.set_extra_child(entry)

            focus = entry

            def value():
                return entry.get_text().strip()

        def respond(_dialog, response):
            if response != "send":
                return
            content = value()
            if not content:
                return
            method = "SendText" if kind == "text" else "SendLink"
            self._call(method, "ss", device["id"], content, done=lambda _r: self.toast("Enviado"))

        dialog.connect("response", respond)
        dialog.present(self)
        dialog.set_focus(focus)

    def _clear_history(self) -> None:
        dialog = Adw.AlertDialog(
            heading="Limpar histórico?",
            body="Apaga textos, links e transferências concluídas daqui e do celular. Os arquivos recebidos continuam na pasta.",
        )
        dialog.add_response("cancel", "Cancelar")
        dialog.add_response("clear", "Limpar")
        dialog.set_response_appearance("clear", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.connect("response", lambda _d, r: r == "clear" and self._call("ClearHistory"))
        dialog.present(self)

    def _confirm_revoke(self, device: dict) -> None:
        dialog = Adw.AlertDialog(
            heading=f"Desparear {device['name']}?",
            body=(
                "Ele sai do grupo: deixa de se conectar a este e aos outros aparelhos. "
                "Para voltar, será preciso parear de novo."
            ) if self.state.get("group") else "O celular deixa de se conectar a este computador. Para voltar, será preciso parear de novo.",
        )
        dialog.add_response("cancel", "Cancelar")
        dialog.add_response("revoke", "Desparear")
        dialog.set_response_appearance("revoke", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.connect("response", lambda _d, r: r == "revoke" and self._call("Revoke", "s", device["id"]))
        dialog.present(self)


    def _start_pairing(self) -> None:
        self._call("StartPairing", done=lambda r: self._show_pairing(r[0]))

    def _show_pairing(self, uri: str) -> None:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18, margin_top=12, margin_bottom=24, margin_start=24, margin_end=24)
        box.append(Gtk.Label(
            label="No celular, abra o Duplex e toque em Escanear código. Os dois precisam estar na mesma rede.",
            wrap=True, justify=Gtk.Justification.CENTER, max_width_chars=36,
        ))
        frame = Gtk.Box(halign=Gtk.Align.CENTER, css_classes=["qr-frame"])
        frame.append(QrCode(uri))
        box.append(frame)
        self._pairing_status = Gtk.Label(css_classes=["muted", "mono"])
        box.append(self._pairing_status)
        copy = Gtk.Button(label="Copiar código", halign=Gtk.Align.CENTER, css_classes=["console"])
        copy.connect("clicked", lambda _b: self._copy(uri))
        box.append(copy)
        host = f"{self.state.get('host')}:{self.state.get('port')}"
        address = Gtk.Label(label=host, css_classes=["muted", "mono", "caption"], selectable=True)
        address.set_ellipsize(Pango.EllipsizeMode.END)
        box.append(address)

        view = Adw.ToolbarView(content=box)
        view.add_top_bar(Adw.HeaderBar())
        dialog = Adw.Dialog(title="Parear celular", child=view, content_width=380)
        dialog.connect("closed", self._pairing_closed)
        self._pairing_dialog = dialog
        self._pairing_deadline = GLib.get_monotonic_time() + int(self.state.get("pairing_remaining", 120) or 120) * 1_000_000
        self._update_countdown()
        GLib.timeout_add_seconds(1, self._update_countdown)
        dialog.present(self)

    def _update_countdown(self) -> bool:
        if self._pairing_dialog is None or self._pairing_request is not None:
            return False
        left = max(0, (self._pairing_deadline - GLib.get_monotonic_time()) // 1_000_000)
        if left == 0:
            self._pairing_status.set_label("O código expirou. Feche e abra de novo para gerar outro.")
            return False
        self._pairing_status.set_label(f"Válido por {left // 60}:{left % 60:02d}")
        return True

    def _pairing_closed(self, _dialog) -> None:
        if self._pairing_dialog is not None and self._pairing_request is None:
            self._call("CancelPairing")
        self._pairing_dialog = None

    def _confirm_pairing(self, request_id: str, name: str, address: str) -> None:
        self._pairing_request = request_id
        if self._pairing_dialog is not None:
            self._pairing_dialog.force_close()
            self._pairing_dialog = None
        dialog = Adw.AlertDialog(
            heading=f"Parear com {name}?",
            body=f"Um aparelho em {address} usou o código de pareamento. Aceite só se for o seu celular.",
        )
        dialog.add_response("reject", "Recusar")
        dialog.add_response("accept", "Parear")
        dialog.set_response_appearance("accept", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_close_response("reject")

        def respond(_d, response):
            self._call("AnswerPairing", "sb", request_id, response == "accept")

        dialog.connect("response", respond)
        self._confirm_dialog = dialog
        self.present()
        dialog.present(self)

    def _pairing_finished(self, request_id: str, accepted: bool) -> None:
        if request_id != self._pairing_request:
            return
        self._pairing_request = None
        if self._confirm_dialog is not None:
            self._confirm_dialog.force_close()
            self._confirm_dialog = None
        self.toast("Celular pareado" if accepted else "Pareamento recusado")


    def _folder_row(self, title: str, key: str, method: str) -> Adw.ActionRow:
        row = Adw.ActionRow(title=title, subtitle=GLib.markup_escape_text(_home_relative(self.state.get(key, ""))))
        choose = Gtk.Button(label="Escolher…", valign=Gtk.Align.CENTER)
        row.add_suffix(choose)
        row.set_activatable_widget(choose)

        def chosen(dlg, result):
            try:
                path = dlg.select_folder_finish(result).get_path()
            except GLib.Error:
                return
            self._call(method, "s", path, done=lambda _r: row.set_subtitle(GLib.markup_escape_text(_home_relative(path))))

        def pick(_b):
            dialog = Gtk.FileDialog(title=title)
            current = self.state.get(key)
            if current and Path(current).is_dir():
                dialog.set_initial_folder(Gio.File.new_for_path(current))
            dialog.select_folder(self, None, chosen)

        choose.connect("clicked", pick)
        return row

    def _files_menu_row(self, prefs: Adw.PreferencesDialog) -> Adw.ActionRow:
        row = Adw.ActionRow(
            title="Enviar para no clique direito",
            subtitle="Mostra seus aparelhos no menu do Arquivos. Instala o pacote python3-nautilus e pede a senha do computador.",
        )
        button = Gtk.Button(label="Instalar", valign=Gtk.Align.CENTER)
        row.add_suffix(button)
        row.set_activatable_widget(button)

        def done():
            button.set_label("Instalado")
            toast = Adw.Toast(title="Instalado. Falta fechar as janelas do Arquivos", button_label="Fechar agora", timeout=0)
            toast.connect("button-clicked", lambda _t: files_menu.close_files())
            prefs.add_toast(toast)

        def failed(message):
            button.set_label("Instalar")
            button.set_sensitive(True)
            prefs.add_toast(Adw.Toast(title=GLib.markup_escape_text(message), timeout=6))

        def install(_button):
            button.set_label("Instalando…")
            button.set_sensitive(False)
            files_menu.install(done, failed)

        button.connect("clicked", install)
        return row

    def _show_preferences(self) -> None:
        prefs = Adw.PreferencesDialog()
        page = Adw.PreferencesPage()
        prefs.add(page)

        group = Adw.PreferencesGroup(title="Recebimento")
        auto = Adw.SwitchRow(
            title="Receber arquivos sem perguntar",
            subtitle="Salva o que vem do celular pareado sem esperar o aceite",
        )
        auto.set_active(self.state.get("auto_accept", True))
        auto.connect("notify::active", lambda row, _p: self._call("SetAutoAccept", "b", row.get_active()))
        group.add(auto)
        group.add(self._folder_row("Fotos e vídeos", "pictures_dir", "SetPicturesDir"))
        group.add(self._folder_row("Outros arquivos", "download_dir", "SetDownloadDir"))
        page.add(group)

        group = Adw.PreferencesGroup(title="Área de transferência")
        images = Adw.SwitchRow(
            title="Imagens copiadas entre os computadores",
            subtitle="Uma captura de tela ou imagem copiada em um pode ser colada no outro. Ligue nos dois. "
                     "Para o celular, a chave fica nos Ajustes do app.",
        )
        images.set_active(self.state.get("clipboard_images", False))
        images.connect("notify::active", lambda row, _p: self._call("SetClipboardImages", "b", row.get_active()))
        group.add(images)
        page.add(group)

        if not files_menu.available() and files_menu.can_install():
            group = Adw.PreferencesGroup(title="Arquivos")
            group.add(self._files_menu_row(prefs))
            page.add(group)

        group = Adw.PreferencesGroup(title="Serviço")
        pause = Adw.SwitchRow(title="Pausar", subtitle="Desconecta o celular e para de escutar na rede")
        pause.set_active(self.state.get("paused", False))
        pause.connect("notify::active", lambda row, _p: self._call("SetPaused", "b", row.get_active()))
        group.add(pause)
        if self.state.get("fingerprint"):
            fp = self.state["fingerprint"]
            pretty = " ".join(fp[i:i + 4] for i in range(0, 32, 4))
            identity = Adw.ActionRow(title="Identidade deste computador", subtitle=pretty, subtitle_selectable=True)
            identity.add_css_class("property")
            group.add(identity)
        page.add(group)

        for device in self.devices:
            group = Adw.PreferencesGroup(title=device["name"])
            remove = Gtk.Button(label="Desparear", css_classes=["console", "danger"], halign=Gtk.Align.START)
            remove.connect("clicked", lambda _b, d=device: (prefs.close(), self._confirm_revoke(d)))
            hint = Gtk.Label(
                label="O celular deixa de se conectar a este computador até ser pareado de novo.",
                css_classes=["muted", "caption"], wrap=True, xalign=0, margin_bottom=8,
            )
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            box.append(hint)
            box.append(remove)
            group.add(box)
            page.add(group)
        prefs.present(self)

