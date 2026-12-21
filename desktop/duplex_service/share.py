import asyncio
import logging
import os
import stat
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from gi.repository import Gio, GLib

from . import protocol
from .hub import Hub
from .store import Transfer

log = logging.getLogger("duplex")

OBJECT_PATH = "/io/github/shovelcheco2/Duplex/Share"
INTERFACE = "io.github.shovelcheco2.Duplex.Share1"
ERROR_PREFIX = "io.github.shovelcheco2.Duplex.Error."
VERSION = 1
CAPABILITIES = ["send-files", "send-text", "send-link"]

XML = f"""
<node>
  <interface name="{INTERFACE}">
    <property name="Version" type="u" access="read"/>
    <property name="Capabilities" type="as" access="read"/>
    <method name="ListDevices"><arg name="devices" type="a(ssb)" direction="out"/></method>
    <method name="SendFiles">
      <arg name="uris" type="as" direction="in"/>
      <arg name="device" type="s" direction="in"/>
      <arg name="options" type="a{{sv}}" direction="in"/>
      <arg name="transfer_ids" type="as" direction="out"/>
    </method>
    <method name="SendText">
      <arg name="text" type="s" direction="in"/><arg name="device" type="s" direction="in"/>
    </method>
    <method name="SendLink">
      <arg name="url" type="s" direction="in"/><arg name="device" type="s" direction="in"/>
    </method>
    <signal name="TransferChanged">
      <arg name="transfer_id" type="s"/><arg name="state" type="s"/>
      <arg name="sent" type="t"/><arg name="total" type="t"/>
    </signal>
  </interface>
</node>
"""

# The contract has no "expired": for the caller an offer nobody answered just failed.
_STATES = {
    "offered": "offered",
    "accepted": "accepted",
    "rejected": "rejected",
    "transferring": "progress",
    "done": "done",
    "failed": "failed",
    "expired": "failed",
    "cancelled": "cancelled",
}


class ShareError(Exception):
    def __init__(self, name: str, message: str):
        super().__init__(message)
        self.name = name


def _local_file(uri: str) -> tuple[Path, int]:
    try:
        parts = urlsplit(uri)
    except ValueError:
        raise ShareError("InvalidArgument", "URI inválida") from None
    if parts.scheme != "file" or parts.netloc not in ("", "localhost"):
        raise ShareError("InvalidArgument", "só URIs file:// locais")
    path = Gio.File.new_for_uri(uri).get_path()
    if path is None:
        raise ShareError("InvalidArgument", "URI inválida")
    try:
        st = os.stat(path)
    except FileNotFoundError:
        raise ShareError("NotFound", "arquivo não encontrado") from None
    except OSError as e:
        raise ShareError("InvalidArgument", e.strerror or "arquivo inacessível") from None
    if not stat.S_ISREG(st.st_mode) or not os.access(path, os.R_OK):
        raise ShareError("InvalidArgument", "não é um arquivo legível")
    return Path(path), st.st_size


class Share:
    """Stable surface for other apps, kept apart from the window's interface so that one can change freely."""

    def __init__(self, hub: Hub, connection: Gio.DBusConnection):
        self.hub = hub
        self.connection = connection
        self._tasks: set[asyncio.Task] = set()
        node = Gio.DBusNodeInfo.new_for_xml(XML)
        self._registration = connection.register_object_with_closures2(
            OBJECT_PATH, node.interfaces[0], self._on_call, self._on_get, None
        )
        hub.subscribe(self._on_event)

    def close(self) -> None:
        self.hub.unsubscribe(self._on_event)
        self.connection.unregister_object(self._registration)
        for task in self._tasks:
            task.cancel()

    def _on_get(self, _conn, _sender, _path, _iface, prop):
        if prop == "Version":
            return GLib.Variant("u", VERSION)
        if prop == "Capabilities":
            return GLib.Variant("as", CAPABILITIES)
        return None

    def _on_event(self, event: str, data: object) -> None:
        if event == "transfer-changed" and isinstance(data, Transfer) and data.direction == "out":
            self._changed(data.id, _STATES.get(data.state, data.state), data.transferred, data.size)

    def _changed(self, transfer_id: str, state: str, sent: int, total: int) -> None:
        self.connection.emit_signal(
            None, OBJECT_PATH, INTERFACE, "TransferChanged", GLib.Variant("(sstt)", (transfer_id, state, sent, total))
        )

    def _spawn(self, coro) -> None:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _on_call(self, _conn, _sender, _path, _iface, method, params, invocation) -> None:
        handler = getattr(self, f"_m_{method}", None)
        if handler is None:
            invocation.return_dbus_error("org.freedesktop.DBus.Error.UnknownMethod", method)
            return
        self._spawn(self._run(handler, params.unpack(), invocation))

    async def _run(self, handler, args, invocation) -> None:
        try:
            invocation.return_value(await handler(*args))
        except ShareError as e:
            invocation.return_dbus_error(ERROR_PREFIX + e.name, str(e))
        except Exception:
            log.exception("falha em chamada D-Bus de outro app")
            invocation.return_dbus_error(ERROR_PREFIX + "Failed", "erro interno")

    def _pick(self, device: str) -> str:
        views = self.hub.devices()
        if not views:
            raise ShareError("NoDevice", "nenhum aparelho pareado")
        if not device:
            if len(views) > 1:
                raise ShareError("AmbiguousDevice", "escolha um aparelho")
            view = views[0]
        else:
            view = next((v for v in views if v.device.id == device), None)
            if view is None:
                raise ShareError("NoDevice", "aparelho desconhecido")
        if not view.connected:
            raise ShareError("NotConnected", "aparelho fora da rede")
        return view.device.id

    async def _m_ListDevices(self):
        rows = [(v.device.id, v.device.name, v.connected) for v in self.hub.devices()]
        return GLib.Variant("(a(ssb))", (rows,))

    async def _m_SendFiles(self, uris, device, _options):
        if not uris:
            raise ShareError("InvalidArgument", "nenhum arquivo")
        files = [_local_file(uri) for uri in uris]
        device_id = self._pick(device)
        ids = [str(uuid.uuid4()) for _ in files]
        # Hashing a large file takes longer than the caller's timeout, so the offers go out after the reply.
        self._spawn(self._offer_files(device_id, list(zip(ids, files))))
        return GLib.Variant("(as)", (ids,))

    async def _offer_files(self, device_id: str, items: list[tuple[str, tuple[Path, int]]]) -> None:
        for transfer_id, (path, size) in items:
            try:
                await self.hub.send_file(device_id, path, transfer_id)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.warning("não deu para oferecer %s", transfer_id, exc_info=True)
                self._changed(transfer_id, "failed", 0, size)

    async def _m_SendText(self, text, device):
        if not protocol.valid_text(text):
            raise ShareError("InvalidArgument", "texto vazio ou longo demais")
        await self.hub.send_text(self._pick(device), text)

    async def _m_SendLink(self, url, device):
        if not protocol.valid_url(url):
            raise ShareError("InvalidArgument", "link inválido")
        await self.hub.send_link(self._pick(device), url)
