import logging
from collections.abc import Callable
from dataclasses import dataclass

from aiohttp import WSMsgType, web

from . import protocol
from .store import Activity, Device, DeviceStore, now

log = logging.getLogger("duplex")

WS_CLOSE_REVOKED = 4401
WS_CLOSE_REPLACED = 4409

Listener = Callable[[str, object], None]


class NotConnected(Exception):
    pass


@dataclass(frozen=True)
class DeviceView:
    device: Device
    connected: bool


class Hub:
    def __init__(self, store: DeviceStore, name: str):
        self.store = store
        self.name = name
        self._sessions: dict[str, web.WebSocketResponse] = {}
        # Offers sent but not yet acknowledged, re-sent when the device says hello again.
        self._outbox: dict[str, dict[str, str]] = {}
        self._listeners: list[Listener] = []

    def subscribe(self, listener: Listener) -> None:
        self._listeners.append(listener)

    def _emit(self, event: str, data: object = None) -> None:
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
        removed = self.store.remove(device_id)
        self._outbox.pop(device_id, None)
        ws = self._sessions.pop(device_id, None)
        if ws is not None:
            await ws.close(code=WS_CLOSE_REVOKED, message=b"revoked")
        if removed:
            log.info("pareamento %s removido", device_id)
            self._emit("devices-changed")
        return removed

    async def attach(self, device: Device, ws: web.WebSocketResponse) -> None:
        previous = self._sessions.get(device.id)
        self._sessions[device.id] = ws
        if previous is not None:
            await previous.close(code=WS_CLOSE_REPLACED, message=b"replaced")
        self.store.touch(device.id)
        log.info("%r conectado", device.name)
        self._emit("devices-changed")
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
                self._emit("devices-changed")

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
            case "ping":
                await ws.send_str(protocol.build("pong", {"re": msg.id}))
            case "ack":
                self._acknowledged(device.id, msg.payload["re"])
            case "device.status":
                self.store.set_status(device.id, msg.payload["battery"], msg.payload["charging"])
                self._emit("devices-changed")
            case "text.offer" | "link.offer":
                kind = msg.type.removesuffix(".offer")
                content = msg.payload["text" if kind == "text" else "url"]
                item = Activity(msg.id, device.id, "in", kind, content, now(), True)
                if self.store.add_activity(item):
                    log.info("%s recebido de %r", kind, device.name)
                    self._emit("activity-added", item)
                await ws.send_str(protocol.build("ack", {"re": msg.id}))
            case _:
                await ws.send_str(protocol.build("error", {"code": "unsupported_type", "re": msg.id}))

    def _acknowledged(self, device_id: str, message_id: str) -> None:
        self._outbox.get(device_id, {}).pop(message_id, None)
        item = self.store.mark_delivered(device_id, message_id)
        if item is not None:
            self._emit("activity-changed", item)

    async def send_text(self, device_id: str, text: str) -> Activity:
        return await self._offer(device_id, "text", text, {"text": text})

    async def send_link(self, device_id: str, url: str) -> Activity:
        return await self._offer(device_id, "link", url, {"url": url})

    async def _offer(self, device_id: str, kind: str, content: str, payload: dict) -> Activity:
        ws = self._sessions.get(device_id)
        if ws is None:
            raise NotConnected(device_id)
        raw = protocol.build(f"{kind}.offer", payload)
        # Running our own validator keeps the desktop from sending what the phone would refuse.
        msg = protocol.parse(raw)
        item = Activity(msg.id, device_id, "out", kind, content, now(), False)
        self.store.add_activity(item)
        self._outbox.setdefault(device_id, {})[msg.id] = raw
        self._emit("activity-added", item)
        await ws.send_str(raw)
        return item
