import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from aiohttp import WSMsgType, web

from . import protocol
from .store import Activity, Device, DeviceStore, Transfer, now
from .transfers import Transfers

log = logging.getLogger("duplex")

WS_CLOSE_REVOKED = 4401
WS_CLOSE_REPLACED = 4409
WS_CLOSE_GOING_AWAY = 1001

Listener = Callable[[str, object], None]


CLIPBOARD_TTL = 600.0


@dataclass(frozen=True)
class DeviceView:
    device: Device
    connected: bool


def _special_dir(name: str, fallback: str) -> Path:
    try:
        from gi.repository import GLib

        found = GLib.get_user_special_dir(getattr(GLib.UserDirectory, name))
    except ImportError:
        found = None
    return Path(found) if found else Path.home() / fallback


def default_download_dir() -> Path:
    return _special_dir("DIRECTORY_DOWNLOAD", "Downloads")


def default_pictures_dir() -> Path:
    return _special_dir("DIRECTORY_PICTURES", "Pictures") / "Duplex"


def is_media(mime: str) -> bool:
    return mime.startswith(("image/", "video/"))


class Hub:
    def __init__(self, store: DeviceStore, name: str):
        self.store = store
        self.name = name
        self._sessions: dict[str, web.WebSocketResponse] = {}
        # Offers sent but not yet acknowledged, re-sent when the device says hello again.
        self._outbox: dict[str, dict[str, str]] = {}
        # Only the latest copy matters; a phone that shows up later gets it if it is still fresh.
        self._clipboard: tuple[str, float] | None = None
        self._clipboard_sent: set[str] = set()
        self._listeners: list[Listener] = []
        self.transfers = Transfers(store, self._deliver, self.emit, self.target_dir, self.auto_accept)

    def download_dir(self) -> Path:
        configured = self.store.setting("download_dir")
        return Path(configured) if configured else default_download_dir()

    def pictures_dir(self) -> Path:
        configured = self.store.setting("pictures_dir")
        return Path(configured) if configured else default_pictures_dir()

    def target_dir(self, mime: str) -> Path:
        return self.pictures_dir() if is_media(mime) else self.download_dir()

    def auto_accept(self) -> bool:
        return self.store.setting("auto_accept") != "0"

    def set_auto_accept(self, enabled: bool) -> None:
        self.store.set_setting("auto_accept", "1" if enabled else "0")
        self.emit("settings-changed")

    def set_pictures_dir(self, path: Path) -> None:
        if not path.is_absolute():
            raise NotADirectoryError(str(path))
        self.store.set_setting("pictures_dir", str(path))
        self.emit("settings-changed")

    def set_download_dir(self, path: Path) -> None:
        if not path.is_absolute() or not path.is_dir():
            raise NotADirectoryError(str(path))
        self.store.set_setting("download_dir", str(path))
        self.emit("settings-changed")

    def subscribe(self, listener: Listener) -> None:
        self._listeners.append(listener)

    def unsubscribe(self, listener: Listener) -> None:
        self._listeners.remove(listener)

    def emit(self, event: str, data: object = None) -> None:
        for listener in self._listeners:
            try:
                listener(event, data)
            except Exception:
                log.exception("falha num ouvinte de %s", event)

    def devices(self) -> list[DeviceView]:
        return [DeviceView(d, d.id in self._sessions) for d in self.store.list()]

    def is_connected(self, device_id: str) -> bool:
        return device_id in self._sessions

    async def revoke(self, device_id: str) -> bool:
        self.transfers.forget_device(device_id)
        removed = self.store.remove(device_id)
        self._outbox.pop(device_id, None)
        ws = self._sessions.pop(device_id, None)
        if ws is not None:
            await ws.close(code=WS_CLOSE_REVOKED, message=b"revoked")
        if removed:
            log.info("pareamento %s removido", device_id)
            self.emit("devices-changed")
        return removed

    def clear_history(self) -> None:
        self.store.clear_activity()
        self.transfers.clear_finished()
        self.emit("activity-changed")
        self.emit("transfer-changed")

    async def disconnect(self, device_id: str) -> None:
        ws = self._sessions.get(device_id)
        if ws is not None:
            await ws.close(code=WS_CLOSE_GOING_AWAY, message=b"paused")

    async def attach(self, device: Device, ws: web.WebSocketResponse) -> None:
        previous = self._sessions.get(device.id)
        self._sessions[device.id] = ws
        if previous is not None:
            await previous.close(code=WS_CLOSE_REPLACED, message=b"replaced")
        self.store.touch(device.id)
        log.info("%r conectado", device.name)
        self.emit("devices-changed")
        try:
            async for msg in ws:
                # Revocation from another process only shows up in the database.
                if not self.store.exists(device.id):
                    await ws.close(code=WS_CLOSE_REVOKED, message=b"revoked")
                    break
                if msg.type == WSMsgType.TEXT:
                    await self._handle(device, ws, msg.data)
                elif msg.type == WSMsgType.BINARY:
                    await ws.send_str(protocol.build("error", {"code": "bad_message"}))
        finally:
            log.info("%r desconectado", device.name)
            if self._sessions.get(device.id) is ws:
                del self._sessions[device.id]
                self.store.touch(device.id)
                self.emit("devices-changed")

    async def _handle(self, device: Device, ws: web.WebSocketResponse, raw: str) -> None:
        try:
            msg = protocol.parse(raw)
        except protocol.ProtocolError as e:
            payload = {"code": e.code} | ({"re": e.message_id} if e.message_id else {})
            await ws.send_str(protocol.build("error", payload))
            return
        match msg.type:
            case "hello":
                await ws.send_str(
                    protocol.build("hello", {"name": self.name, "capabilities": list(protocol.CAPABILITIES)})
                )
                for pending in list(self._outbox.get(device.id, {}).values()):
                    await ws.send_str(pending)
                await self._deliver_clipboard(device.id)
            case "ping":
                await ws.send_str(protocol.build("pong", {"re": msg.id}))
            case "ack":
                self._acknowledged(device.id, msg.payload["re"])
            case "device.status":
                self.store.set_status(device.id, msg.payload["battery"], msg.payload["charging"])
                self.emit("devices-changed")
            case "text.offer" | "link.offer":
                kind = msg.type.removesuffix(".offer")
                content = msg.payload["text" if kind == "text" else "url"]
                item = Activity(msg.id, device.id, "in", kind, content, now(), True)
                if self.store.add_activity(item):
                    log.info("%s recebido de %r", kind, device.name)
                    self.emit("activity-added", item)
                    # Sharing a text or link to the computer is meant to be pasted there.
                    self.emit("clipboard-received", content)
                    if msg.payload.get("open"):
                        self.emit("open-link", content)
                await ws.send_str(protocol.build("ack", {"re": msg.id}))
            case "clipboard.set":
                await ws.send_str(protocol.build("ack", {"re": msg.id}))
                log.info("área de transferência recebida de %r", device.name)
                self.emit("clipboard-received", msg.payload["text"])
            case "transfer.offer":
                await ws.send_str(protocol.build("ack", {"re": msg.id}))
                await self.transfers.on_message(device.id, msg)
            case "transfer.accept" | "transfer.reject" | "transfer.cancel" | "transfer.result":
                await self.transfers.on_message(device.id, msg)
            case _:
                await ws.send_str(protocol.build("error", {"code": "unsupported_type", "re": msg.id}))

    def _acknowledged(self, device_id: str, message_id: str) -> None:
        self._outbox.get(device_id, {}).pop(message_id, None)
        item = self.store.mark_delivered(device_id, message_id)
        if item is not None:
            self.emit("activity-changed", item)

    async def send_text(self, device_id: str, text: str) -> Activity:
        return await self._offer(device_id, "text", text, {"text": text})

    async def send_link(self, device_id: str, url: str) -> Activity:
        return await self._offer(device_id, "link", url, {"url": url})

    async def send_clipboard(self, text: str) -> int:
        """Returns how many paired phones will get it, now or when they connect."""
        protocol.parse(protocol.build("clipboard.set", {"text": text}))
        self._clipboard = (text, time.monotonic())
        self._clipboard_sent = set()
        for device_id in list(self._sessions):
            await self._deliver_clipboard(device_id)
        return len(self.store.list())

    async def _deliver_clipboard(self, device_id: str) -> None:
        if self._clipboard is None or device_id in self._clipboard_sent:
            return
        text, at = self._clipboard
        if time.monotonic() - at > CLIPBOARD_TTL:
            self._clipboard = None
            return
        if await self._deliver(device_id, protocol.build("clipboard.set", {"text": text})):
            self._clipboard_sent.add(device_id)

    async def send_file(self, device_id: str, path: Path, transfer_id: str | None = None) -> Transfer:
        self._require_paired(device_id)
        return await self.transfers.offer_file(device_id, path, self._queue, transfer_id)

    def _require_paired(self, device_id: str) -> None:
        if not self.store.exists(device_id):
            raise KeyError(device_id)

    async def _deliver(self, device_id: str, raw: str) -> bool:
        ws = self._sessions.get(device_id)
        if ws is None:
            return False
        await ws.send_str(raw)
        return True

    async def _queue(self, device_id: str, raw: str) -> None:
        self._outbox.setdefault(device_id, {})[protocol.parse(raw).id] = raw
        await self._deliver(device_id, raw)

    async def _offer(self, device_id: str, kind: str, content: str, payload: dict) -> Activity:
        self._require_paired(device_id)
        raw = protocol.build(f"{kind}.offer", payload)
        # Running our own validator keeps the desktop from sending what the phone would refuse.
        msg = protocol.parse(raw)
        item = Activity(msg.id, device_id, "out", kind, content, now(), False)
        self.store.add_activity(item)
        self.emit("activity-added", item)
        await self._queue(device_id, raw)
        return item
