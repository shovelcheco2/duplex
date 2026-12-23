import asyncio
import logging
from pathlib import Path

from gi.repository import Gio, GLib

from . import protocol
from .share import Share
from .service import NotListening, Service
from .store import Activity, Transfer

log = logging.getLogger("duplex")

BUS_NAME = "io.github.shovelcheco2.Duplex.Service"
OBJECT_PATH = "/io/github/shovelcheco2/Duplex/Service"
INTERFACE = "io.github.shovelcheco2.Duplex1"
ERROR_PREFIX = "io.github.shovelcheco2.Duplex.Error."

XML = f"""
<node>
  <interface name="{INTERFACE}">
    <method name="GetState"><arg type="a{{sv}}" direction="out"/></method>
    <method name="ListDevices"><arg type="aa{{sv}}" direction="out"/></method>
    <method name="ListActivity"><arg type="aa{{sv}}" direction="out"/></method>
    <method name="ListTransfers"><arg type="aa{{sv}}" direction="out"/></method>
    <method name="StartPairing"><arg type="s" name="uri" direction="out"/></method>
    <method name="CancelPairing"/>
    <method name="AnswerPairing">
      <arg type="s" name="request_id" direction="in"/><arg type="b" name="accept" direction="in"/>
    </method>
    <method name="Revoke"><arg type="s" name="device_id" direction="in"/></method>
    <method name="SendText">
      <arg type="s" name="device_id" direction="in"/><arg type="s" name="text" direction="in"/>
      <arg type="s" name="id" direction="out"/>
    </method>
    <method name="SendLink">
      <arg type="s" name="device_id" direction="in"/><arg type="s" name="url" direction="in"/>
      <arg type="s" name="id" direction="out"/>
    </method>
    <method name="SendFile">
      <arg type="s" name="device_id" direction="in"/><arg type="s" name="path" direction="in"/>
      <arg type="s" name="transfer_id" direction="out"/>
    </method>
    <method name="AcceptTransfer"><arg type="s" name="transfer_id" direction="in"/></method>
    <method name="RejectTransfer"><arg type="s" name="transfer_id" direction="in"/></method>
    <method name="CancelTransfer"><arg type="s" name="transfer_id" direction="in"/></method>
    <method name="ClearHistory"/>
    <method name="DeleteHistory"><arg type="as" name="ids" direction="in"/></method>
    <method name="SetDownloadDir"><arg type="s" name="path" direction="in"/></method>
    <method name="SetPaused"><arg type="b" name="paused" direction="in"/></method>
    <method name="SetPicturesDir"><arg type="s" name="path" direction="in"/></method>
    <method name="SetAutoAccept"><arg type="b" name="enabled" direction="in"/></method>
    <method name="GetNotification">
      <arg type="s" name="device_id" direction="in"/><arg type="s" name="key" direction="in"/>
      <arg type="a{{sv}}" direction="out"/>
    </method>
    <method name="ReplyNotification">
      <arg type="s" name="device_id" direction="in"/><arg type="s" name="key" direction="in"/>
      <arg type="s" name="text" direction="in"/>
    </method>
    <method name="SendClipboard">
      <arg type="s" name="text" direction="in"/><arg type="u" name="devices" direction="out"/>
    </method>
    <method name="WantsClipboardImages"><arg type="b" direction="out"/></method>
    <method name="SendClipboardImage">
      <arg type="s" name="mime" direction="in"/><arg type="ay" name="data" direction="in"/>
      <arg type="b" name="sent" direction="out"/>
    </method>
    <method name="GetClipboardImage">
      <arg type="s" name="mime" direction="out"/><arg type="ay" name="data" direction="out"/>
    </method>
    <method name="SetClipboardImages"><arg type="b" name="enabled" direction="in"/></method>
    <signal name="ClipboardImageReceived"/>
    <signal name="ClipboardReceived"><arg type="s" name="text"/></signal>
    <signal name="FileReceived">
      <arg type="s" name="transfer_id"/><arg type="s" name="name"/><arg type="s" name="path"/><arg type="s" name="mime"/>
    </signal>
    <signal name="Changed"><arg type="s" name="what"/></signal>
    <signal name="PairingRequested">
      <arg type="s" name="request_id"/><arg type="s" name="name"/><arg type="s" name="address"/>
    </signal>
    <signal name="PairingFinished"><arg type="s" name="request_id"/><arg type="b" name="accepted"/></signal>
  </interface>
</node>
"""

_CHANGED = {
    "devices-changed": "devices",
    "activity-added": "activity",
    "activity-changed": "activity",
    "transfer-changed": "transfers",
    "settings-changed": "state",
    "state-changed": "state",
}


_REPLY_FAILURES = {
    "gone": ("Gone", "a notificação não está mais no celular"),
    "offline": ("Offline", "o celular não está conectado"),
    "timeout": ("Timeout", "o celular não respondeu"),
}


class IpcError(Exception):
    def __init__(self, name: str, message: str):
        super().__init__(message)
        self.name = name


def _variant(value) -> GLib.Variant:
    if isinstance(value, bool):
        return GLib.Variant("b", value)
    if isinstance(value, int):
        return GLib.Variant("x", value)
    return GLib.Variant("s", str(value))


def as_dict(**values) -> dict[str, GLib.Variant]:
    return {k: _variant(v) for k, v in values.items() if v is not None}


def _activity(item: Activity) -> dict:
    return as_dict(
        id=item.id, device_id=item.device_id, direction=item.direction, kind=item.kind,
        content=item.content, at=item.at, delivered=item.delivered,
    )


def _transfer(item: Transfer) -> dict:
    return as_dict(
        id=item.id, device_id=item.device_id, direction=item.direction, name=item.name, size=item.size,
        transferred=item.transferred, state=item.state, mime=item.mime, at=item.at, path=item.path, code=item.code,
    )


class Ipc:
    def __init__(self, service: Service, connection: Gio.DBusConnection):
        self.service = service
        self.hub = service.hub
        self.connection = connection
        self._tasks: set[asyncio.Task] = set()
        self._owner = 0
        node = Gio.DBusNodeInfo.new_for_xml(XML)
        self._registration = connection.register_object_with_closures2(
            OBJECT_PATH, node.interfaces[0], self._on_call, None, None
        )
        self.hub.subscribe(self._on_event)
        self.share = Share(self.hub, connection)

    def close(self) -> None:
        self.share.close()
        if self._owner:
            Gio.bus_unown_name(self._owner)
            self._owner = 0
        self.hub.unsubscribe(self._on_event)
        self.connection.unregister_object(self._registration)

    def _signal(self, name: str, signature: str, *args) -> None:
        self.connection.emit_signal(None, OBJECT_PATH, INTERFACE, name, GLib.Variant(f"({signature})", args))

    def _on_event(self, event: str, data) -> None:
        if event == "pairing-requested":
            self._signal("PairingRequested", "sss", *data)
        elif event == "pairing-finished":
            self._signal("PairingFinished", "sb", *data)
            self._signal("Changed", "s", "devices")
        elif event == "clipboard-received":
            self._signal("ClipboardReceived", "s", data)
        elif event == "clipboard-image-received":
            self._signal("ClipboardImageReceived", "")
        elif event == "file-received":
            self._signal("FileReceived", "ssss", data.id, data.name, data.path or "", data.mime)
        elif event == "group-changed":
            self._signal("Changed", "s", "state")
            self._signal("Changed", "s", "devices")
        elif event in _CHANGED:
            self._signal("Changed", "s", _CHANGED[event])

    def _on_call(self, _conn, _sender, _path, _iface, method, params, invocation) -> None:
        handler = getattr(self, f"_m_{method}", None)
        if handler is None:
            invocation.return_dbus_error("org.freedesktop.DBus.Error.UnknownMethod", method)
            return
        if method == "SendClipboardImage":
            # unpack() would turn the bytes into a list of integers.
            args = (params.get_child_value(0).get_string(), params.get_child_value(1).get_data_as_bytes().get_data() or b"")
        else:
            args = params.unpack()
        task = asyncio.ensure_future(self._run(handler, args, invocation))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _run(self, handler, args, invocation) -> None:
        try:
            result = await handler(*args)
            invocation.return_value(result)
        except IpcError as e:
            invocation.return_dbus_error(ERROR_PREFIX + e.name, str(e))
        except NotListening:
            invocation.return_dbus_error(ERROR_PREFIX + "NotListening", "o serviço não está na rede local")
        except KeyError:
            invocation.return_dbus_error(ERROR_PREFIX + "NotFound", "item não encontrado ou em outro estado")
        except protocol.ProtocolError:
            invocation.return_dbus_error(ERROR_PREFIX + "Invalid", "conteúdo inválido")
        except OSError as e:
            invocation.return_dbus_error(ERROR_PREFIX + "Io", e.strerror or str(e))
        except Exception:
            log.exception("falha em chamada D-Bus")
            invocation.return_dbus_error(ERROR_PREFIX + "Failed", "erro interno")

    async def _m_GetState(self):
        s = self.service
        return GLib.Variant("(a{sv})", (as_dict(
            name=s.name, host=s.host, port=s.port, paused=s.paused,
            listening=s.host is not None, pairing_remaining=int(s.pairing_remaining),
            download_dir=str(self.hub.download_dir()), pictures_dir=str(self.hub.pictures_dir()),
            auto_accept=self.hub.auto_accept(), clipboard_images=self.hub.clipboard_images(), fingerprint=s.identity.fingerprint.hex(),
            group=bool(self.hub.group and self.hub.group.id), tailscale=s.tail_host,
        ),))

    async def _m_ListDevices(self):
        rows = []
        for view in self.hub.devices():
            d = view.device
            rows.append(as_dict(
                id=d.id, name=d.name, connected=view.connected, paired_at=d.paired_at, last_seen=d.last_seen,
                kind="computer" if self.hub.computer_member(d.id) else "phone",
                battery=d.battery, charging=d.charging, status_at=d.status_at,
            ))
        return GLib.Variant("(aa{sv})", (rows,))

    async def _m_ListActivity(self):
        return GLib.Variant("(aa{sv})", ([_activity(a) for a in self.hub.store.activity()],))

    async def _m_ListTransfers(self):
        return GLib.Variant("(aa{sv})", ([_transfer(t) for t in self.hub.transfers.list()],))

    async def _m_StartPairing(self):
        return GLib.Variant("(s)", (self.service.start_pairing(),))

    async def _m_CancelPairing(self):
        self.service.cancel_pairing()

    async def _m_AnswerPairing(self, request_id, accept):
        self.service.answer_pairing(request_id, accept)

    async def _m_Revoke(self, device_id):
        if not await self.hub.revoke(device_id, spread=True):
            raise KeyError(device_id)

    async def _m_SendText(self, device_id, text):
        return GLib.Variant("(s)", ((await self.hub.send_text(device_id, text)).id,))

    async def _m_SendLink(self, device_id, url):
        return GLib.Variant("(s)", ((await self.hub.send_link(device_id, url)).id,))

    async def _m_SendFile(self, device_id, path):
        if not Path(path).is_absolute():
            raise IpcError("Invalid", "o caminho precisa ser absoluto")
        return GLib.Variant("(s)", ((await self.hub.send_file(device_id, Path(path))).id,))

    async def _m_AcceptTransfer(self, transfer_id):
        await self.hub.transfers.accept(transfer_id)

    async def _m_RejectTransfer(self, transfer_id):
        await self.hub.transfers.reject(transfer_id)

    async def _m_CancelTransfer(self, transfer_id):
        await self.hub.transfers.cancel(transfer_id)

    async def _m_ClearHistory(self):
        await self.hub.clear_history()

    async def _m_DeleteHistory(self, ids):
        await self.hub.delete_history(list(ids))

    async def _m_SetDownloadDir(self, path):
        self.hub.set_download_dir(Path(path))

    async def _m_SetPicturesDir(self, path):
        self.hub.set_pictures_dir(Path(path))

    async def _m_SetAutoAccept(self, enabled):
        self.hub.set_auto_accept(enabled)

    async def _m_SendClipboard(self, text):
        return GLib.Variant("(u)", (await self.hub.send_clipboard(text),))

    async def _m_WantsClipboardImages(self):
        return GLib.Variant("(b)", (self.hub.wants_images(),))

    async def _m_SendClipboardImage(self, mime, data):
        return GLib.Variant("(b)", (await self.hub.send_clipboard_image(mime, data),))

    async def _m_GetClipboardImage(self):
        image = self.hub.placed_image
        if image is None:
            raise KeyError("image")
        # Only the Shell extension asks for it, once; no reason to keep megabytes around.
        self.hub.placed_image = None
        data = GLib.Variant.new_from_bytes(GLib.VariantType("ay"), GLib.Bytes.new(image.data), True)
        return GLib.Variant.new_tuple(GLib.Variant("s", image.mime), data)

    async def _m_SetClipboardImages(self, enabled):
        self.hub.set_clipboard_images(enabled)

    async def _m_GetNotification(self, device_id, key):
        item = self.hub.notification(device_id, key)
        if item is None:
            raise KeyError(key)
        device = self.hub.store.get(device_id)
        return GLib.Variant("(a{sv})", (as_dict(
            device=device.name if device else None, app=item.app, title=item.title, text=item.text,
            replyable=item.replyable,
        ),))

    async def _m_ReplyNotification(self, device_id, key, text):
        failure = await self.hub.reply_notification(device_id, key, text)
        if failure is not None:
            raise IpcError(*_REPLY_FAILURES.get(failure, ("Refused", "o app não aceitou a resposta")))

    async def _m_SetPaused(self, paused):
        await self.service.set_paused(paused)


async def export(service: Service, connection: Gio.DBusConnection | None = None) -> Ipc:
    connection = connection or await _session_bus()
    ipc = Ipc(service, connection)
    loop = asyncio.get_running_loop()
    owned = loop.create_future()

    def acquired(*_):
        if not owned.done():
            owned.set_result(True)

    def lost(*_):
        if not owned.done():
            owned.set_result(False)
        else:
            log.error("perdi o nome %s no barramento", BUS_NAME)

    ipc._owner = Gio.bus_own_name_on_connection(
        connection, BUS_NAME, Gio.BusNameOwnerFlags.DO_NOT_QUEUE, acquired, lost
    )
    if not await owned:
        ipc.close()
        raise IpcError("AlreadyRunning", "o Duplex já está rodando nesta sessão")
    return ipc


async def _session_bus() -> Gio.DBusConnection:
    loop = asyncio.get_running_loop()
    future = loop.create_future()

    def done(_source, result):
        try:
            future.set_result(Gio.bus_get_finish(result))
        except GLib.Error as e:
            future.set_exception(e)

    Gio.bus_get(Gio.BusType.SESSION, None, done)
    return await future
