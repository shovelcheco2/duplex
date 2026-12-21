import logging
import os
from pathlib import Path

from gi.repository import Gio, GLib

from .hub import Hub, is_media
from .store import Activity, Transfer

log = logging.getLogger("duplex")

NAME = "org.freedesktop.Notifications"
PATH = "/org/freedesktop/Notifications"
PORTAL = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
APP_NAME = "Duplex"
ICON = "io.github.shovelcheco2.Duplex"
PREVIEW = 120
# Files of one share arrive one after another; they become a single notification.
BATCH_MS = 1500


def _preview(text: str) -> str:
    line = " ".join(text.split())
    return line if len(line) <= PREVIEW else line[: PREVIEW - 1] + "…"


# Received files are untrusted: only types whose default handler is a viewer open by themselves.
def _safe_type(content_type: str) -> bool:
    mime = Gio.content_type_get_mime_type(content_type) or ""
    if mime == "image/svg+xml":
        return False
    return mime.startswith(("image/", "video/", "audio/")) or mime in ("application/pdf", "text/plain")


def safe_to_open(path: str) -> bool:
    file = Path(path)
    try:
        if not file.is_file() or os.access(file, os.X_OK):
            return False
        with file.open("rb") as f:
            head = f.read(4096)
    except OSError:
        return False
    by_name, _ = Gio.content_type_guess(file.name, None)
    by_content, _ = Gio.content_type_guess(None, head)
    return _safe_type(by_name) and _safe_type(by_content)


# Nautilus opens one window per item given to ShowItems, so a batch shows its folder instead.
def reveal(uris: list[str]) -> tuple[str, list[str]]:
    if len(uris) == 1:
        return "ShowItems", uris
    return "ShowFolders", sorted({Gio.File.new_for_uri(u).get_parent().get_uri() for u in uris})


def _markup_escape(text: str) -> str:
    # GNOME Shell renders a subset of markup in the body; untrusted text must not inject it.
    return GLib.markup_escape_text(text, -1)


class Notifier:
    def __init__(self, hub: Hub, connection: Gio.DBusConnection):
        self.hub = hub
        self.connection = connection
        self._actions: dict[int, dict[str, str]] = {}
        self._batches: dict[str, list[Transfer]] = {}
        self._timers: dict[str, int] = {}
        self._subscriptions = [
            connection.signal_subscribe(
                NAME, NAME, signal, PATH, None, Gio.DBusSignalFlags.NONE, handler
            )
            for signal, handler in (("ActionInvoked", self._on_action), ("NotificationClosed", self._on_closed))
        ]
        hub.subscribe(self._on_event)

    def close(self) -> None:
        self.hub.unsubscribe(self._on_event)
        for timer in self._timers.values():
            GLib.source_remove(timer)
        self._timers.clear()
        for subscription in self._subscriptions:
            self.connection.signal_unsubscribe(subscription)

    def _device_name(self, device_id: str) -> str:
        device = self.hub.store.get(device_id)
        return device.name if device else "Celular"

    def _on_event(self, event: str, data) -> None:
        if event == "activity-added" and isinstance(data, Activity) and data.direction == "in":
            source = self._device_name(data.device_id)
            if data.kind == "link":
                self._show(f"Link de {source}", data.content, {"open": ("Abrir", data.content)})
            else:
                self._show(f"Texto de {source}", _preview(data.content), {})
        elif event == "open-link" and isinstance(data, str):
            self._launch(data)
        elif event == "file-received" and isinstance(data, Transfer) and data.path:
            self._batch(data)
        elif event == "transfer-changed" and isinstance(data, Transfer) and data.direction == "in":
            if data.state == "offered":
                self._show(
                    f"{self._device_name(data.device_id)} quer enviar um arquivo",
                    f"{data.name}\nAceite na janela do Duplex.",
                    {"default": ("Abrir o Duplex", "app:")},
                )
            elif data.state == "failed":
                self._show("Falha ao receber arquivo", data.name, {})

    def _batch(self, item: Transfer) -> None:
        self._batches.setdefault(item.device_id, []).append(item)
        if item.device_id in self._timers:
            GLib.source_remove(self._timers[item.device_id])
        self._timers[item.device_id] = GLib.timeout_add(BATCH_MS, self._flush, item.device_id)

    def _flush(self, device_id: str) -> bool:
        self._timers.pop(device_id, None)
        items = self._batches.pop(device_id, [])
        if len(items) == 1:
            self._file(items[0])
            if items[0].open and safe_to_open(items[0].path):
                self._launch(Path(items[0].path).as_uri())
        elif items:
            self._files(items)
            if all(i.open for i in items):
                self._launch("folder:" + "\n".join(Path(i.path).as_uri() for i in items))
        return GLib.SOURCE_REMOVE

    def _files(self, items: list[Transfer]) -> None:
        uris = [Path(i.path).as_uri() for i in items]
        if all(i.mime.startswith("image/") for i in items):
            title = f"{len(items)} fotos recebidas"
        elif all(is_media(i.mime) for i in items):
            title = f"{len(items)} fotos e vídeos recebidos"
        else:
            title = f"{len(items)} arquivos recebidos"
        folders = sorted({str(Path(i.path).parent) for i in items})
        where = folders[0].replace(str(Path.home()), "~", 1) if len(folders) == 1 else "pastas diferentes"
        first_image = next((u for u, i in zip(uris, items) if i.mime.startswith("image/")), None)
        show = "folder:" + "\n".join(uris)
        self._show(
            title,
            f"De {self._device_name(items[0].device_id)}, em {where}",
            {"default": ("Mostrar na pasta", show), "folder": ("Mostrar na pasta", show)},
            image=first_image,
        )

    def _file(self, item: Transfer) -> None:
        uri = Path(item.path).as_uri()
        title = "Foto recebida" if item.mime.startswith("image/") else "Vídeo recebido" if is_media(item.mime) else "Arquivo recebido"
        self._show(
            title,
            f"{item.name}\nDe {self._device_name(item.device_id)}",
            {"default": ("Abrir", uri), "open": ("Abrir", uri), "folder": ("Mostrar na pasta", "folder:" + uri)},
            image=uri if item.mime.startswith("image/") else None,
        )

    def _show(self, summary: str, body: str, actions: dict[str, tuple[str, str]], image: str | None = None) -> None:
        flat = [x for key, (label, _target) in actions.items() for x in (key, label)]
        hints = {"desktop-entry": GLib.Variant("s", ICON)}
        if image:
            hints["image-path"] = GLib.Variant("s", image)
        params = GLib.Variant(
            "(susssasa{sv}i)", (APP_NAME, 0, ICON, summary, _markup_escape(body), flat, hints, -1)
        )

        def done(conn, result):
            try:
                (notification_id,) = conn.call_finish(result).unpack()
            except GLib.Error as e:
                log.debug("notificação recusada: %s", e.message)
                return
            if actions:
                self._actions[notification_id] = {key: target for key, (_label, target) in actions.items()}

        self.connection.call(NAME, PATH, NAME, "Notify", params, GLib.VariantType("(u)"),
                             Gio.DBusCallFlags.NONE, 5000, None, done)

    def _on_action(self, _conn, _sender, _path, _iface, _signal, params) -> None:
        notification_id, key = params.unpack()
        target = self._actions.pop(notification_id, {}).get(key)
        if target:
            self._launch(target)

    def _on_closed(self, _conn, _sender, _path, _iface, _signal, params) -> None:
        self._actions.pop(params.unpack()[0], None)

    def _launch(self, target: str) -> None:
        try:
            if target == "app:":
                self._activate_app()
            elif target.startswith("folder:"):
                method, uris = reveal(target.removeprefix("folder:").split("\n"))
                self.connection.call(
                    "org.freedesktop.FileManager1", "/org/freedesktop/FileManager1", "org.freedesktop.FileManager1",
                    method, GLib.Variant("(ass)", (uris, "")), None, Gio.DBusCallFlags.NONE, 5000, None, None,
                )
            elif target.startswith("file:"):
                self._portal_open_file(Gio.File.new_for_uri(target).get_path())
            else:
                self._portal_call("OpenURI", GLib.Variant("(ssa{sv})", ("", target, {})), None)
        except (GLib.Error, OSError) as e:
            log.warning("não consegui abrir: %s", e)

    # The portal starts the handler outside this unit: a child of the service would inherit its
    # sandbox (NoNewPrivileges, read-only /), and browsers that need their setuid helper abort.
    def _portal_open_file(self, path: str) -> None:
        fd = os.open(path, os.O_PATH | os.O_CLOEXEC | os.O_NOFOLLOW)
        fds = Gio.UnixFDList.new()
        try:
            index = fds.append(fd)
        finally:
            os.close(fd)
        self._portal_call("OpenFile", GLib.Variant("(sha{sv})", ("", index, {})), fds)

    def _portal_call(self, method: str, params: GLib.Variant, fds: Gio.UnixFDList | None) -> None:
        def done(conn, result):
            try:
                conn.call_with_unix_fd_list_finish(result)
            except GLib.Error as e:
                log.warning("não consegui abrir: %s", e.message)

        self.connection.call_with_unix_fd_list(
            PORTAL, PORTAL_PATH, "org.freedesktop.portal.OpenURI", method, params, None,
            Gio.DBusCallFlags.NONE, 5000, fds, None, done,
        )

    def _activate_app(self) -> None:
        app = Gio.DesktopAppInfo.new(ICON + ".desktop")
        if app is not None:
            app.launch([], None)
