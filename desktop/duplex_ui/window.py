import datetime
from pathlib import Path

from gi.repository import Adw, Gio, GLib, Gtk, Pango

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


def human_size(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1000 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}".replace(".", ",")
        value /= 1000
    return f"{size} B"


class Window(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application):
        super().__init__(application=app, title="Duplex", default_width=520, default_height=720)
        self.set_size_request(360, 480)
        self.state: dict = {}
        self.devices: list[dict] = []
        self.activity: list[dict] = []
        self.transfers: list[dict] = []
        self._pairing_dialog: Adw.Dialog | None = None
        self._pairing_request: str | None = None
        self._confirm_dialog: Adw.AlertDialog | None = None

        self.toasts = Adw.ToastOverlay()
        self.set_content(self.toasts)
        self.nav = Adw.NavigationView()
        self.toasts.set_child(self.nav)
        self.nav.add(self._build_main_page())

        self.client = ServiceClient(self._on_signal, self._on_owner)
        self._install_actions()
        GLib.timeout_add_seconds(30, self._tick)

    def _build_main_page(self) -> Adw.NavigationPage:
        header = Adw.HeaderBar()
        menu = Gio.Menu()
        menu.append("Preferências", "win.preferences")
        menu.append("Limpar histórico", "win.clear-history")
        menu.append("Sobre o Duplex", "app.about")
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu, tooltip_text="Menu principal"))
        self.pair_button = Gtk.Button(icon_name="list-add-symbolic", tooltip_text="Parear celular")
        self.pair_button.set_action_name("win.pair")
        header.pack_start(self.pair_button)

        self.banner = Adw.Banner()
        self.banner.connect("button-clicked", self._on_banner)

        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.stack.add_named(
            Adw.StatusPage(icon_name="content-loading-symbolic", title="Conectando ao serviço…"), "loading"
        )
        start = Gtk.Button(label="Iniciar serviço", halign=Gtk.Align.CENTER, css_classes=["pill", "suggested-action"])
        start.connect("clicked", self._start_service)
        self.stack.add_named(
            Adw.StatusPage(
                icon_name="network-offline-symbolic",
                title="O serviço do Duplex não está rodando",
                description="Ele cuida da conexão com o celular, mesmo com esta janela fechada.",
                child=start,
            ),
            "stopped",
        )
        pair = Gtk.Button(label="Parear celular", halign=Gtk.Align.CENTER, css_classes=["pill", "suggested-action"])
        pair.set_action_name("win.pair")
        self.stack.add_named(
            Adw.StatusPage(
                icon_name="phone-symbolic",
                title="Nenhum celular pareado",
                description="Instale o Duplex no Android, deixe os dois na mesma rede Wi-Fi e escaneie o código.",
                child=pair,
            ),
            "empty",
        )

        self.content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24)
        self.content.set_margin_top(24)
        self.content.set_margin_bottom(24)
        self.content.set_margin_start(12)
        self.content.set_margin_end(12)
        clamp = Adw.Clamp(maximum_size=640, child=self.content)
        self.stack.add_named(Gtk.ScrolledWindow(child=clamp, hscrollbar_policy=Gtk.PolicyType.NEVER), "main")

        self.device_group = Adw.PreferencesGroup()
        self.actions_group = Adw.PreferencesGroup(title="Enviar para o celular")
        for icon, title, action in (
            ("document-send-symbolic", "Enviar arquivo", "win.send-file"),
            ("edit-paste-symbolic", "Enviar texto", "win.send-text"),
            ("web-browser-symbolic", "Enviar link", "win.send-link"),
        ):
            row = Adw.ButtonRow(title=title, start_icon_name=icon)
            row.set_action_name(action)
            self.actions_group.add(row)
        self.actions_hint = Gtk.Label(
            label="O celular recebe quando a tela acender.",
            css_classes=["dim-label", "caption"], wrap=True, xalign=0,
        )
        self.transfers_group = Adw.PreferencesGroup(title="Transferências")
        self.activity_group = Adw.PreferencesGroup(title="Atividade")
        for child in (self.device_group, self.actions_group, self.actions_hint, self.transfers_group, self.activity_group):
            self.content.append(child)
        self._device_rows: list[Gtk.Widget] = []
        self._transfer_rows: list[Gtk.Widget] = []
        self._activity_rows: list[Gtk.Widget] = []

        view = Adw.ToolbarView(content=self.stack)
        view.add_top_bar(header)
        view.add_top_bar(self.banner)
        return Adw.NavigationPage(title="Duplex", child=view)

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
        group = self.device_group
        for row in self._device_rows:
            group.remove(row)
        self._device_rows = []
        for device in self.devices:
            row = Adw.ActionRow(title=GLib.markup_escape_text(device["name"]))
            row.set_subtitle(self._device_subtitle(device))
            row.add_prefix(Gtk.Image(icon_name="phone-symbolic", pixel_size=32))
            if "battery" in device:
                row.add_suffix(self._battery_label(device))
            remove = Gtk.Button(
                icon_name="user-trash-symbolic", tooltip_text="Desparear", valign=Gtk.Align.CENTER,
                css_classes=["flat"],
            )
            remove.connect("clicked", lambda _b, d=device: self._confirm_revoke(d))
            row.add_suffix(remove)
            group.add(row)
            self._device_rows.append(row)
        connected = any(d["connected"] for d in self.devices)
        self.actions_group.set_sensitive(bool(self.devices))
        self.actions_hint.set_visible(bool(self.devices) and not connected)

    def _device_subtitle(self, device: dict) -> str:
        if device["connected"]:
            return "Conectado"
        return f"Desconectado · visto {relative_time(device.get('last_seen'))}"

    def _battery_label(self, device: dict) -> Gtk.Widget:
        level = device["battery"]
        charging = device.get("charging", False)
        read_at = _parse_time(device.get("status_at"))
        stale = read_at is None or datetime.datetime.now(datetime.timezone.utc) - read_at > STALE_AFTER
        step = min(100, round(level / 10) * 10)
        icon = f"battery-level-{step}-charging-symbolic" if charging else f"battery-level-{step}-symbolic"
        box = Gtk.Box(spacing=4, valign=Gtk.Align.CENTER)
        if stale or not device["connected"]:
            box.add_css_class("dim-label")
        box.append(Gtk.Image(icon_name=icon, accessible_role=Gtk.AccessibleRole.PRESENTATION))
        box.append(Gtk.Label(label=f"{level}%", css_classes=["numeric"]))
        state = "carregando" if charging else "bateria"
        box.set_tooltip_text(f"{level}%, {state}, lido {relative_time(device.get('status_at'))}")
        return box

    def _render_activity(self) -> None:
        for row in self._activity_rows:
            self.activity_group.remove(row)
        self._activity_rows = []
        self.activity_group.set_visible(bool(self.activity))
        for item in self.activity[:30]:
            incoming = item["direction"] == "in"
            content = item["content"]
            preview = content if len(content) <= 200 else content[:200] + "…"
            row = Adw.ActionRow(title=GLib.markup_escape_text(preview.replace("\n", " ")))
            row.set_title_lines(2)
            status = "Recebido" if incoming else ("Entregue" if item["delivered"] else "Enviando")
            row.set_subtitle(f"{status} · {relative_time(item['at'])}")
            icon = "web-browser-symbolic" if item["kind"] == "link" else "edit-paste-symbolic"
            row.add_prefix(Gtk.Image(icon_name=icon))
            copy = Gtk.Button(icon_name="edit-copy-symbolic", tooltip_text="Copiar", valign=Gtk.Align.CENTER, css_classes=["flat"])
            copy.connect("clicked", lambda _b, c=content: self._copy(c))
            row.add_suffix(copy)
            if item["kind"] == "link":
                open_button = Gtk.Button(
                    icon_name="adw-external-link-symbolic", tooltip_text="Abrir no navegador",
                    valign=Gtk.Align.CENTER, css_classes=["flat"],
                )
                open_button.connect("clicked", lambda _b, c=content: self._open_link(c))
                row.add_suffix(open_button)
            self.activity_group.add(row)
            self._activity_rows.append(row)

    def _render_transfers(self) -> None:
        for row in self._transfer_rows:
            self.transfers_group.remove(row)
        self._transfer_rows = []
        self.transfers_group.set_visible(bool(self.transfers))
        for item in self.transfers[:30]:
            self._transfer_rows.append(self._transfer_row(item))
            self.transfers_group.add(self._transfer_rows[-1])

    def _transfer_row(self, item: dict) -> Gtk.Widget:
        incoming = item["direction"] == "in"
        state = item["state"]
        row = Adw.ActionRow(title=GLib.markup_escape_text(item["name"]))
        row.set_title_lines(1)
        details = [("Recebendo" if incoming else "Enviando") if state == "transferring" else STATE_LABELS.get(state, state)]
        if state == "transferring" and item["size"]:
            details.append(f"{human_size(item['transferred'])} de {human_size(item['size'])}")
        else:
            details.append(human_size(item["size"]))
        if state in ("failed", "rejected") and item.get("code") in FAILURE_LABELS:
            details.append(FAILURE_LABELS[item["code"]])
        row.set_subtitle(" · ".join(details))
        row.add_prefix(Gtk.Image(icon_name="folder-download-symbolic" if incoming else "document-send-symbolic"))

        if state == "transferring" and item["size"]:
            bar = Gtk.ProgressBar(fraction=item["transferred"] / item["size"], valign=Gtk.Align.CENTER, width_request=80)
            row.add_suffix(bar)
        if incoming and state == "offered":
            accept = Gtk.Button(label="Aceitar", valign=Gtk.Align.CENTER, css_classes=["suggested-action"])
            accept.connect("clicked", lambda _b: self._call("AcceptTransfer", "s", item["id"]))
            reject = Gtk.Button(label="Recusar", valign=Gtk.Align.CENTER)
            reject.connect("clicked", lambda _b: self._call("RejectTransfer", "s", item["id"]))
            row.add_suffix(reject)
            row.add_suffix(accept)
        elif state in ("offered", "accepted", "transferring"):
            cancel = Gtk.Button(icon_name="process-stop-symbolic", tooltip_text="Cancelar", valign=Gtk.Align.CENTER, css_classes=["flat"])
            cancel.connect("clicked", lambda _b: self._call("CancelTransfer", "s", item["id"]))
            row.add_suffix(cancel)
        elif incoming and state == "done" and item.get("path"):
            folder = Gtk.Button(icon_name="folder-open-symbolic", tooltip_text="Mostrar na pasta", valign=Gtk.Align.CENTER, css_classes=["flat"])
            folder.connect("clicked", lambda _b: self._show_in_folder(item["path"]))
            row.add_suffix(folder)
        return row


    def _copy(self, text: str) -> None:
        self.get_clipboard().set(text)
        self.toast("Copiado")

    def _open_link(self, url: str) -> None:
        Gtk.UriLauncher(uri=url).launch(self, None, None)

    def _show_in_folder(self, path: str) -> None:
        Gtk.FileLauncher(file=Gio.File.new_for_path(path)).open_containing_folder(self, None, None)

    def _target_device(self) -> dict | None:
        if not self.devices:
            self.toast("Nenhum celular pareado")
            return None
        return next((d for d in self.devices if d["connected"]), self.devices[0])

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
            body="Apaga a lista de textos, links e transferências concluídas. Os arquivos recebidos continuam na pasta.",
        )
        dialog.add_response("cancel", "Cancelar")
        dialog.add_response("clear", "Limpar")
        dialog.set_response_appearance("clear", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.connect("response", lambda _d, r: r == "clear" and self._call("ClearHistory"))
        dialog.present(self)

    def _confirm_revoke(self, device: dict) -> None:
        dialog = Adw.AlertDialog(
            heading=f"Desparear {device['name']}?",
            body="O celular deixa de se conectar a este computador. Para voltar, será preciso parear de novo.",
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
        frame = Gtk.Box(halign=Gtk.Align.CENTER, css_classes=["card"])
        qr = QrCode(uri)
        qr.set_margin_top(12)
        qr.set_margin_bottom(12)
        qr.set_margin_start(12)
        qr.set_margin_end(12)
        frame.append(qr)
        box.append(frame)
        self._pairing_status = Gtk.Label(css_classes=["dim-label", "numeric"])
        box.append(self._pairing_status)
        copy = Gtk.Button(label="Copiar código", halign=Gtk.Align.CENTER, css_classes=["pill"])
        copy.connect("clicked", lambda _b: self._copy(uri))
        box.append(copy)
        host = f"{self.state.get('host')}:{self.state.get('port')}"
        address = Gtk.Label(label=f"Endereço {host}", css_classes=["dim-label", "caption"], selectable=True)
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
        prefs.present(self)

