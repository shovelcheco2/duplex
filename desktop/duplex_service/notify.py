import asyncio
import logging
import os
import zlib
from collections.abc import Callable
from pathlib import Path

from gi.repository import Gio, GLib

from .hub import BatteryAlert, Hub, MirroredNotification, is_media
from .store import Activity, Transfer

log = logging.getLogger("duplex")

NAME = "org.freedesktop.Notifications"
PATH = "/org/freedesktop/Notifications"
APP_NAME = "Duplex"
CLOSED_BY_USER = 2
ICON = "io.github.shovelcheco2.Duplex"
PREVIEW = 120
# Files of one share arrive one after another; they become a single notification.
BATCH_MS = 1500
# GNOME keeps a critical banner until it is clicked; urgent ones step down to normal after this.
BANNER_MS = 6000
MAX_ICON_SIDE = 256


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


# gdk-pixbuf now decodes in a bwrap sandbox, which cannot start inside this service's own sandbox.
# Android writes 8-bit RGB or RGBA without interlacing; anything else falls back to the Duplex icon.
def image_data(png: bytes) -> GLib.Variant | None:
    if not png.startswith(b"\x89PNG\r\n\x1a\n"):
        return None
    pos, header, idat = 8, None, bytearray()
    while pos + 8 <= len(png):
        length = int.from_bytes(png[pos:pos + 4])
        kind, body = png[pos + 4:pos + 8], png[pos + 8:pos + 8 + length]
        if len(body) != length:
            return None
        if kind == b"IHDR":
            header = body
        elif kind == b"IDAT":
            idat += body
        elif kind == b"IEND":
            break
        pos += length + 12
    if header is None or len(header) != 13:
        return None
    width, height = int.from_bytes(header[0:4]), int.from_bytes(header[4:8])
    depth, color, interlace = header[8], header[9], header[12]
    channels = {2: 3, 6: 4}.get(color)
    if not (0 < width <= MAX_ICON_SIDE and 0 < height <= MAX_ICON_SIDE) or depth != 8 or not channels or interlace:
        return None
    stride = width * channels
    size = (stride + 1) * height
    inflater = zlib.decompressobj()
    try:
        raw = inflater.decompress(bytes(idat), size)
    except zlib.error:
        return None
    if len(raw) != size:
        return None
    pixels, previous = bytearray(), bytearray(stride)
    for y in range(height):
        kind, row = raw[y * (stride + 1)], bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        if kind > 4:
            return None
        for i in range(stride):
            left = row[i - channels] if i >= channels else 0
            up, corner = previous[i], previous[i - channels] if i >= channels else 0
            if kind == 1:
                row[i] = (row[i] + left) & 0xFF
            elif kind == 2:
                row[i] = (row[i] + up) & 0xFF
            elif kind == 3:
                row[i] = (row[i] + (left + up) // 2) & 0xFF
            elif kind == 4:
                guess = left + up - corner
                pa, pb, pc = abs(guess - left), abs(guess - up), abs(guess - corner)
                row[i] = (row[i] + (left if pa <= pb and pa <= pc else up if pb <= pc else corner)) & 0xFF
        pixels += row
        previous = row
    return GLib.Variant("(iiibiiay)", (width, height, stride, channels == 4, 8, channels, bytes(pixels)))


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
        self._battery: dict[str, int] = {}
        # Mirrored phone notifications: (device, key) -> shown id, or None while Notify is in flight.
        self._mirrored: dict[tuple[str, str], int | None] = {}
        self._dismissable: dict[int, tuple[str, str]] = {}
        # Critical notifications on screen -> timer that replaces them with a normal one.
        self._urgent: dict[int, int] = {}
        source = Gio.SettingsSchemaSource.get_default()
        schema = source.lookup("org.gnome.desktop.notifications", True) if source else None
        self._settings = Gio.Settings.new_full(schema, None, None) if schema else None
        self._subscriptions = [
            connection.signal_subscribe(
                NAME, NAME, signal, PATH, None, Gio.DBusSignalFlags.NONE, handler
            )
            for signal, handler in (("ActionInvoked", self._on_action), ("NotificationClosed", self._on_closed))
        ]
        hub.subscribe(self._on_event)

    def close(self) -> None:
        self.hub.unsubscribe(self._on_event)
        for timer in [*self._timers.values(), *self._urgent.values()]:
            GLib.source_remove(timer)
        self._timers.clear()
        self._urgent.clear()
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
        elif event == "notification-posted" and isinstance(data, MirroredNotification):
            self._mirror(data)
        elif event == "notification-removed" and isinstance(data, tuple):
            self._unmirror(data)
        elif event == "battery-alert" and isinstance(data, BatteryAlert):
            self._battery_alert(data)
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

    def _mirror(self, data: MirroredNotification) -> None:
        ref = (data.device_id, data.key)
        summary = f"{data.app}: {data.title}" if data.title else data.app
        if len(self.hub.store.list()) > 1:
            summary += f" · {self._device_name(data.device_id)}"
        body = data.text or ("" if data.title else "Nova notificação")
        replaces = self._mirrored.get(ref) or 0
        self._mirrored[ref] = replaces or None

        def shown(notification_id: int) -> None:
            if ref not in self._mirrored:
                self._close(notification_id)
                return
            self._mirrored[ref] = notification_id
            if data.dismissable:
                self._dismissable[notification_id] = ref
            else:
                self._dismissable.pop(notification_id, None)

        actions = {"reply": ("Responder", f"reply:{data.device_id}:{data.key}")} if data.replyable else {}
        quiet = self._elsewhere()
        self._show(summary, body, actions, replaces=replaces, on_shown=shown, urgent=data.urgent and not quiet,
                   pixels=image_data(data.icon) if data.icon else None, quiet=quiet)

    def _unmirror(self, ref: tuple[str, str]) -> None:
        notification_id = self._mirrored.pop(ref, None)
        if notification_id is not None:
            # Forget it first, so the close it causes is not sent back to the phone as a dismissal.
            self._dismissable.pop(notification_id, None)
            self._close(notification_id)

    def _close(self, notification_id: int) -> None:
        self.connection.call(NAME, PATH, NAME, "CloseNotification", GLib.Variant("(u)", (notification_id,)),
                             None, Gio.DBusCallFlags.NONE, 5000, None, None)

    def _battery_alert(self, data: BatteryAlert) -> None:
        name = self._device_name(data.device_id)
        if data.alert is None:
            notification_id = self._battery.pop(data.device_id, None)
            if notification_id is not None:
                self._close(notification_id)
            return
        if data.alert == "low":
            summary, body = f"Bateria baixa no {name}", f"{data.battery}%. Conecte o carregador."
        else:
            summary, body = f"{name} carregado", f"{data.battery}%. Já pode tirar da tomada."

        def shown(notification_id: int) -> None:
            self._battery[data.device_id] = notification_id

        quiet = self._elsewhere()
        self._show(summary, body, {}, replaces=self._battery.get(data.device_id, 0), on_shown=shown,
                   urgent=data.urgent and not quiet, quiet=quiet)

    def _show(
        self,
        summary: str,
        body: str,
        actions: dict[str, tuple[str, str]],
        image: str | None = None,
        replaces: int = 0,
        on_shown: Callable[[int], None] | None = None,
        urgent: bool = False,
        pixels: GLib.Variant | None = None,
        quiet: bool = False,
    ) -> None:
        flat = [x for key, (label, _target) in actions.items() for x in (key, label)]
        hints = {"desktop-entry": GLib.Variant("s", ICON)}
        if pixels is not None:
            hints["image-data"] = pixels
        elif image:
            hints["image-path"] = GLib.Variant("s", image)
        # Critical urgency is what GNOME still shows with Do Not Disturb on; without it, normal does.
        critical = urgent and self._do_not_disturb()
        if critical:
            hints["urgency"] = GLib.Variant("y", 2)
        elif quiet:
            # GNOME never shows a banner for low urgency.
            hints["urgency"] = GLib.Variant("y", 0)
        params = GLib.Variant(
            "(susssasa{sv}i)", (APP_NAME, replaces, ICON, summary, _markup_escape(body), flat, hints, -1)
        )

        def done(conn, result):
            try:
                (notification_id,) = conn.call_finish(result).unpack()
            except GLib.Error as e:
                log.debug("notificação recusada: %s", e.message)
                return
            if actions:
                self._actions[notification_id] = {key: target for key, (_label, target) in actions.items()}
            if on_shown is not None:
                on_shown(notification_id)
            timer = self._urgent.pop(notification_id, None)
            if timer is not None:
                GLib.source_remove(timer)
            if critical:
                self._urgent[notification_id] = GLib.timeout_add(BANNER_MS, calm, notification_id)

        # A normal copy takes its place: with Do Not Disturb on it goes to the list without a banner.
        def calm(old_id: int) -> bool:
            self._urgent.pop(old_id, None)

            def moved(new_id: int) -> None:
                if on_shown is not None:
                    on_shown(new_id)
                self._close(old_id)

            self._show(summary, body, actions, image=image, on_shown=moved, pixels=pixels)
            return GLib.SOURCE_REMOVE

        self.connection.call(NAME, PATH, NAME, "Notify", params, GLib.VariantType("(u)"),
                             Gio.DBusCallFlags.NONE, 5000, None, done)

    def _elsewhere(self) -> bool:
        """The banner shows on the computer in use; the others put it straight in the list."""
        return not self.hub.active and self.hub.another_active()

    def _do_not_disturb(self) -> bool:
        return self._settings is not None and not self._settings.get_boolean("show-banners")

    def _on_action(self, _conn, _sender, _path, _iface, _signal, params) -> None:
        notification_id, key = params.unpack()
        # GNOME closes the notification after any button; that close must not dismiss it on the phone.
        self._dismissable.pop(notification_id, None)
        target = self._actions.pop(notification_id, {}).get(key)
        if target:
            self._launch(target)

    def _on_closed(self, _conn, _sender, _path, _iface, _signal, params) -> None:
        notification_id, reason = params.unpack()
        self._actions.pop(notification_id, None)
        timer = self._urgent.pop(notification_id, None)
        if timer is not None:
            GLib.source_remove(timer)
        self._mirrored = {ref: shown for ref, shown in self._mirrored.items() if shown != notification_id}
        ref = self._dismissable.pop(notification_id, None)
        if ref is not None and reason == CLOSED_BY_USER:
            asyncio.ensure_future(self.hub.dismiss_notification(*ref))
        self._battery = {device: shown for device, shown in self._battery.items() if shown != notification_id}

    def _launch(self, target: str) -> None:
        try:
            if target == "app:":
                self._activate_app()
            elif target.startswith("reply:"):
                _, device_id, key = target.split(":")
                app = Gio.DesktopAppInfo.new(ICON + ".desktop")
                if app is not None:
                    self._spawn([app.get_executable(), "--reply", device_id, key])
            elif target.startswith("folder:"):
                method, uris = reveal(target.removeprefix("folder:").split("\n"))
                self.connection.call(
                    "org.freedesktop.FileManager1", "/org/freedesktop/FileManager1", "org.freedesktop.FileManager1",
                    method, GLib.Variant("(ass)", (uris, "")), None, Gio.DBusCallFlags.NONE, 5000, None, None,
                )
            else:
                self._open(target)
        except GLib.Error as e:
            log.warning("não consegui abrir: %s", e.message)

    # Started by the user manager, not as a child: a child would inherit this unit's sandbox
    # (NoNewPrivileges, read-only /), and browsers that need their setuid helper abort.
    def _open(self, uri: str) -> None:
        self._spawn(["gio", "open", "--", uri])

    def _spawn(self, argv: list[str]) -> None:
        # ExitType=cgroup keeps the unit, and the app it started, alive after the first process exits.
        launcher = Gio.Subprocess.new(
            ["systemd-run", "--user", "--collect", "--quiet", "-p", "ExitType=cgroup", "--", *argv],
            Gio.SubprocessFlags.NONE,
        )
        launcher.wait_check_async(None, self._opened)

    def _opened(self, launcher: Gio.Subprocess, result: Gio.AsyncResult) -> None:
        try:
            launcher.wait_check_finish(result)
        except GLib.Error as e:
            log.warning("não consegui abrir: %s", e.message)

    def _activate_app(self) -> None:
        app = Gio.DesktopAppInfo.new(ICON + ".desktop")
        if app is not None:
            app.launch([], None)
