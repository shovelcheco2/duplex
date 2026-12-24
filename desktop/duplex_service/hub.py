import asyncio
import base64
import hashlib
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from aiohttp import ClientError, WSMsgType, web

from . import protocol
from .group import Group, member_id
from .images import ClipboardImage, as_png, clipboard_image
from .peers import Peers
from .store import Activity, Device, DeviceStore, Transfer, now
from .transfers import CHUNK, TransferError, Transfers

log = logging.getLogger("duplex")

REPLY_TIMEOUT = 15
RELAY_TIMEOUT = 15
WS_CLOSE_REVOKED = 4401
WS_CLOSE_REPLACED = 4409
WS_CLOSE_GOING_AWAY = 1001

Listener = Callable[[str, object], None]


CLIPBOARD_TTL = 600.0
IMAGE_REPLY_TIMEOUT = 15
IMAGE_UPLOAD_TTL = 60.0


@dataclass(frozen=True)
class BatteryAlert:
    device_id: str
    alert: str | None
    battery: int
    urgent: bool = False


@dataclass(frozen=True)
class MirroredNotification:
    device_id: str
    key: str
    app: str
    title: str | None
    text: str | None
    urgent: bool
    dismissable: bool
    icon: bytes | None = None
    replyable: bool = False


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
    def __init__(self, store: DeviceStore, name: str, group: Group | None = None):
        self.store = store
        self.name = name
        self.group = group
        # This computer's own addresses, for its group profile; set by the service.
        self.addresses: Callable[[], list[str]] = list
        # Group key each connected device announced in its hello.
        self._keys: dict[str, str] = {}
        # Outgoing links to the other computers of the group; set by the service.
        self.peers: Peers | None = None
        self._tasks: set[asyncio.Task] = set()
        # Whether someone is using this computer, and what the other computers said about themselves.
        self.active = True
        self._presence: dict[str, bool] = {}
        self._sessions: dict[str, web.WebSocketResponse] = {}
        # Offers sent but not yet acknowledged, re-sent when the device says hello again.
        self._outbox: dict[str, dict[str, str]] = {}
        # Only the latest copy matters; a phone that shows up later gets it if it is still fresh.
        self._clipboard: tuple[str | ClipboardImage, float] | None = None
        self._clipboard_sent: set[str] = set()
        # Phones that asked for copied images, remembered while their screen is off.
        self._image_phones: set[str] = set()
        # Image offers from other computers, by device, waiting for the upload.
        self._incoming_images: dict[str, tuple[dict, float]] = {}
        # The last image put on this computer's clipboard. The Shell extension hands it back as if it
        # had been copied here; the hash keeps it from going around the group.
        self.placed_image: ClipboardImage | None = None
        self._placed_sha: str | None = None
        self._capabilities: dict[str, frozenset[str]] = {}
        # Last battery alert per device, kept across reconnects so the same state is not announced twice.
        self._battery_alerts: dict[str, tuple[str | None, bool]] = {}
        # history.delete id -> (device, item ids); the ids leave the persistent queue on ack.
        self._history_sent: dict[str, tuple[str, list[str]]] = {}
        # Mirrored notifications still shown, by (device, key); memory only, gone on disconnect.
        self._notifications: dict[tuple[str, str], MirroredNotification] = {}
        # notification.reply id -> (device, future with None on ack or the error code).
        self._replies: dict[str, tuple[str, asyncio.Future[str | None]]] = {}
        self._listeners: list[Listener] = []
        self.transfers = Transfers(store, self._deliver, self._transfer_event, self.target_dir, self.auto_accept)
        self.transfers.uploader = self.upload_for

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

    def clipboard_images(self) -> bool:
        """Copied images between the computers of the group; each phone has its own switch."""
        return self.store.setting("clipboard_images") == "1"

    def set_clipboard_images(self, enabled: bool) -> None:
        self.store.set_setting("clipboard_images", "1" if enabled else "0")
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
        return [DeviceView(d, self.is_connected(d.id)) for d in self.store.list()]

    def is_connected(self, device_id: str) -> bool:
        link = self._link(device_id)
        return link.online if link is not None else device_id in self._sessions

    def computer_member(self, device_id: str) -> str | None:
        """The group member id when this pairing is another computer of the group."""
        member = self.store.members().get(device_id)
        record = self.group.state.members.get(member) if member and self.group is not None else None
        return member if record is not None and record.kind == "computer" else None

    def _link(self, device_id: str):
        member = self.computer_member(device_id)
        return self.peers.link(member) if member and self.peers is not None else None

    async def revoke(self, device_id: str, spread: bool = False) -> bool:
        """With spread, the device also leaves the group, so every member forgets it."""
        member = self.store.members().get(device_id)
        self.transfers.forget_device(device_id)
        removed = self.store.remove(device_id)
        self._outbox.pop(device_id, None)
        self._battery_alerts.pop(device_id, None)
        self._image_phones.discard(device_id)
        self._incoming_images.pop(device_id, None)
        self._forget_notifications(device_id)
        ws = self._sessions.pop(device_id, None)
        if ws is not None:
            await ws.close(code=WS_CLOSE_REVOKED, message=b"revoked")
        if removed:
            log.info("pareamento %s removido", device_id)
            self.emit("devices-changed")
        if spread and member and self.group is not None and self.group.remove(member):
            await self._group_changed()
        return removed

    async def delete_history(self, ids: list[str]) -> None:
        deleted = self.store.delete_history(ids)
        for device_id, gone in deleted.items():
            for item_id in gone:
                # Deleting an offer the phone has not acknowledged yet also stops it from being sent.
                self._outbox.get(device_id, {}).pop(item_id, None)
            self.store.queue_history_delete(device_id, gone)
        self._forget(ids)
        for device_id in deleted:
            await self._send_history_deletes(device_id)

    async def clear_history(self) -> None:
        await self.delete_history(self.store.history_ids())

    def _forget(self, ids: list[str]) -> None:
        self.transfers.forget(ids)
        self.emit("activity-changed")
        self.emit("transfer-changed")

    async def _send_history_deletes(self, device_id: str) -> None:
        if "history" not in self._capabilities.get(device_id, ()):
            return
        pending = self.store.pending_history_deletes(device_id)
        for start in range(0, len(pending), protocol.MAX_HISTORY_IDS):
            ids = pending[start:start + protocol.MAX_HISTORY_IDS]
            raw = protocol.build("history.delete", {"ids": ids})
            self._history_sent[protocol.parse(raw).id] = (device_id, ids)
            await self._deliver(device_id, raw)

    async def close_sessions(self) -> None:
        """Ends every session, so stopping the server does not wait for devices to hang up."""
        await asyncio.gather(*(
            ws.close(code=WS_CLOSE_GOING_AWAY, message=b"shutdown") for ws in list(self._sessions.values())
        ))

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
                self._capabilities.pop(device.id, None)
                self._keys.pop(device.id, None)
                if self._presence.pop(device.id, None) is not None:
                    self.emit("presence-changed")
                self._forget_notifications(device.id)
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
                self._capabilities[device.id] = frozenset(msg.payload["capabilities"])
                if "clipboard_image" in msg.payload["capabilities"]:
                    self._image_phones.add(device.id)
                else:
                    self._image_phones.discard(device.id)
                await self._group_hello(device, msg.payload)
                await ws.send_str(protocol.build("hello", self._hello()))
                if self._in_group(device.id):
                    await ws.send_str(protocol.build("group.sync", self.group.state.payload()))
                await self._flush(device.id)
            case "presence":
                if self.computer_member(device.id) is not None:
                    self._presence[device.id] = msg.payload["active"]
                    self.emit("presence-changed")
            case "group.sync":
                # Only from a paired device, so a computer without a group may take this one's.
                if self.group is not None and self.group.receive(msg.payload, adopt=True):
                    await self._group_changed()
            case "history.delete":
                # Only this phone's own items: one paired phone cannot clear another's history.
                if self.store.delete_history(msg.payload["ids"], device.id):
                    self._forget(msg.payload["ids"])
                await ws.send_str(protocol.build("ack", {"re": msg.id}))
            case "ping":
                await ws.send_str(protocol.build("pong", {"re": msg.id}))
            case "ack":
                self._acknowledged(device.id, msg.payload["re"])
            case "error":
                self._answered(device.id, msg.payload.get("re"), msg.payload["code"])
            case "device.status":
                self.store.set_status(device.id, msg.payload["battery"], msg.payload["charging"])
                self.emit("devices-changed")
                alert = msg.payload.get("alert"), msg.payload.get("urgent", False)
                if self._battery_alerts.get(device.id, (None, False)) != alert:
                    self._battery_alerts[device.id] = alert
                    self.emit("battery-alert", BatteryAlert(device.id, alert[0], msg.payload["battery"], alert[1]))
            case "text.offer" | "link.offer" if "to" in msg.payload:
                # Not awaited: the session keeps reading while the other phone answers.
                self._spawn(self._relay(device, ws, msg))
            case "text.offer" | "link.offer":
                kind = msg.type.removesuffix(".offer")
                content = msg.payload["text" if kind == "text" else "url"]
                item = Activity(msg.id, device.id, "in", kind, content, now(), True)
                if self.store.add_activity(item):
                    log.info("%s recebido de %r", kind, device.name)
                    self.emit("activity-added", item)
                    self._placed_sha = None
                    # Sharing a text or link to the computer is meant to be pasted there.
                    self.emit("clipboard-received", content)
                    if msg.payload.get("open"):
                        self.emit("open-link", content)
                await ws.send_str(protocol.build("ack", {"re": msg.id}))
            case "notification.posted":
                p = msg.payload
                item = MirroredNotification(
                    device.id, p["key"], p["app"], p.get("title"), p.get("text"), p["urgent"], "dismiss" in p["actions"],
                    base64.b64decode(p["icon"]) if "icon" in p else None, "reply" in p["actions"],
                )
                self._notifications[(device.id, item.key)] = item
                self.emit("notification-posted", item)
            case "notification.removed":
                self._notifications.pop((device.id, msg.payload["key"]), None)
                self.emit("notification-removed", (device.id, msg.payload["key"]))
            case "clipboard.set":
                await ws.send_str(protocol.build("ack", {"re": msg.id}))
                log.info("área de transferência recebida de %r", device.name)
                self._placed_sha = None
                self.emit("clipboard-received", msg.payload["text"])
            case "clipboard.image":
                if self.computer_member(device.id) is None or not self.clipboard_images():
                    await ws.send_str(protocol.build("error", {"code": "disabled", "re": msg.id}))
                    return
                self._incoming_images[device.id] = (msg.payload, time.monotonic())
                await ws.send_str(protocol.build("ack", {"re": msg.id}))
            case "transfer.offer":
                await ws.send_str(protocol.build("ack", {"re": msg.id}))
                await self.transfers.on_message(device.id, msg)
            case "transfer.accept" | "transfer.reject" | "transfer.cancel" | "transfer.result":
                await self.transfers.on_message(device.id, msg)
            case _:
                await ws.send_str(protocol.build("error", {"code": "unsupported_type", "re": msg.id}))

    def _hello(self) -> dict:
        caps = [c for c in protocol.CAPABILITIES if c != "group" or self.group is not None]
        payload = {"name": self.name, "capabilities": caps}
        if self.group is not None:
            payload["key"] = self.group.signer.key
            if self.group.id:
                payload["group"] = self.group.id
        return payload

    def _in_group(self, device_id: str) -> bool:
        return self.group is not None and self.group.id is not None and "group" in self._capabilities.get(device_id, ())

    async def _group_hello(self, device: Device, payload: dict) -> None:
        key = payload.get("key")
        if self.group is None or key is None or "group" not in payload.get("capabilities", ()):
            return
        self._keys[device.id] = key
        theirs = payload.get("group")
        if self.group.id is None and theirs is None:
            self.group.found(self.name, self.addresses())
            log.info("grupo criado")
        mid = member_id(base64.b64decode(key))
        if self.group.id is not None and theirs == self.group.id and self.group.state.valid(mid):
            # Already a member, phone or computer: only link this pairing to it.
            self.store.set_member(device.id, mid)
            return
        if self.group.id is not None and theirs is None:
            # Paired here and without a group, so trusted: admitted (again, if it had been removed).
            # One that claims this group without a valid admission is not let back in this way.
            before = self.group.state.payload()
            member = self.group.admit("phone", key, None)
            if member is not None:
                self.store.set_member(device.id, member.id)
                if self.group.state.payload() != before:
                    await self._group_changed(skip=device.id)
        # A device from a group while this computer has none sends a group.sync that admits it.

    async def _group_changed(self, skip: str | None = None) -> None:
        """Applies the group after it changed and passes it on to every connected member."""
        group = self.group
        if group.id is None and group.state.group is not None:
            # This computer was removed: pairings that came from the group go with it.
            log.info("este computador saiu do grupo")
            gone = list(self.store.members())
            group.leave()
            for device_id in gone:
                await self.revoke(device_id)
            if self.peers is not None:
                await self.peers.update()
            self.emit("group-changed")
            return
        # A computer that just joined has no profile yet; the others need its addresses to reach it.
        group.set_profile(self.name, self.addresses())
        for device_id, member in self.store.members().items():
            if not group.state.valid(member):
                await self.revoke(device_id)
        for device_id, key in self._keys.items():
            mid = member_id(base64.b64decode(key))
            if group.state.valid(mid) and self.store.members().get(device_id) != mid:
                self.store.set_member(device_id, mid)
        raw = protocol.build("group.sync", group.state.payload())
        for device_id, ws in list(self._sessions.items()):
            if device_id != skip and self._in_group(device_id):
                await ws.send_str(raw)
        if self.peers is not None:
            await self.peers.update()
            await self.peers.broadcast(raw)
        self.emit("group-changed")

    async def peer_message(self, member: str, msg: protocol.Message) -> None:
        """What another computer answers on this computer's outgoing link to it."""
        device_id = self.store.device_for_member(member)
        if device_id is None:
            return
        match msg.type:
            case "ack":
                self._acknowledged(device_id, msg.payload["re"])
            case "error":
                self._answered(device_id, msg.payload.get("re"), msg.payload["code"])
            case "transfer.accept" | "transfer.reject" | "transfer.cancel":
                await self.transfers.on_message(device_id, msg)
            case "group.sync":
                if self.group is not None and self.group.receive(msg.payload, adopt=False):
                    await self._group_changed()

    async def peer_connected(self, member: str) -> None:
        device_id = self.store.device_for_member(member)
        if device_id is not None:
            await self._flush(device_id)
        self.emit("devices-changed")

    def peer_disconnected(self, _member: str) -> None:
        self.emit("devices-changed")

    def upload_for(self, device_id: str):
        """How to push an accepted transfer to another computer; None for phones, which download."""
        link = self._link(device_id)
        return link.upload if link is not None else None

    async def group_updated(self) -> None:
        await self._group_changed()

    async def update_profile(self) -> None:
        """Name or addresses changed; the other members learn the new ones."""
        if self.group is not None and self.group.set_profile(self.name, self.addresses()):
            await self._group_changed()

    def _answered(self, device_id: str, message_id: str | None, code: str | None) -> bool:
        pending = self._replies.get(message_id) if message_id else None
        if pending is None or pending[0] != device_id:
            return False
        del self._replies[message_id]
        if not pending[1].done():
            pending[1].set_result(code)
        return True

    def _forget_notifications(self, device_id: str) -> None:
        self._notifications = {ref: n for ref, n in self._notifications.items() if ref[0] != device_id}
        for message_id, (owner, future) in list(self._replies.items()):
            if owner == device_id:
                del self._replies[message_id]
                if not future.done():
                    future.set_result("offline")

    def notification(self, device_id: str, key: str) -> MirroredNotification | None:
        return self._notifications.get((device_id, key))

    async def reply_notification(self, device_id: str, key: str, text: str) -> str | None:
        """None once the phone handed the reply to the app, otherwise why not."""
        item = self._notifications.get((device_id, key))
        if item is None or not item.replyable:
            return "gone"
        raw = protocol.build("notification.reply", {"key": key, "text": text})
        msg = protocol.parse(raw)
        future = asyncio.get_running_loop().create_future()
        self._replies[msg.id] = (device_id, future)
        try:
            if not await self._deliver(device_id, raw):
                return "offline"
            return await asyncio.wait_for(future, REPLY_TIMEOUT)
        except TimeoutError:
            return "timeout"
        finally:
            self._replies.pop(msg.id, None)

    def _acknowledged(self, device_id: str, message_id: str) -> None:
        if self._answered(device_id, message_id, None):
            return
        sent = self._history_sent.pop(message_id, None)
        if sent is not None and sent[0] == device_id:
            self.store.drop_history_deletes(device_id, sent[1])
            return
        self._outbox.get(device_id, {}).pop(message_id, None)
        item = self.store.mark_delivered(device_id, message_id)
        if item is not None:
            self.emit("activity-changed", item)

    async def dismiss_notification(self, device_id: str, key: str) -> None:
        self._notifications.pop((device_id, key), None)
        if "notifications" in self._capabilities.get(device_id, ()):
            await self._deliver(device_id, protocol.build("notification.removed", {"key": key}))

    async def send_text(self, device_id: str, text: str) -> Activity:
        return await self._offer(device_id, "text", text, {"text": text})

    async def send_link(self, device_id: str, url: str) -> Activity:
        return await self._offer(device_id, "link", url, {"url": url})

    async def send_clipboard(self, text: str) -> int:
        """Returns how many paired phones will get it, now or when they connect."""
        protocol.parse(protocol.build("clipboard.set", {"text": text}))
        self._placed_sha = None
        self._clipboard = (text, time.monotonic())
        self._clipboard_sent = set()
        for device_id in list(self._sessions):
            await self._deliver_clipboard(device_id)
        return len(self.store.list())

    async def _deliver_clipboard(self, device_id: str) -> None:
        if self._clipboard is None or device_id in self._clipboard_sent:
            return
        content, at = self._clipboard
        if time.monotonic() - at > CLIPBOARD_TTL:
            self._clipboard = None
            return
        if isinstance(content, ClipboardImage):
            if self.computer_member(device_id) is not None:
                if self.clipboard_images():
                    # Not awaited: the answer arrives through the same link that called this.
                    self._clipboard_sent.add(device_id)
                    self._spawn(self._push_image(device_id, content))
            elif "clipboard_image" in self._capabilities.get(device_id, ()):
                # Counts as sent only once the phone has downloaded it.
                await self._deliver(device_id, content.offer())
        elif await self._deliver(device_id, protocol.build("clipboard.set", {"text": content})):
            self._clipboard_sent.add(device_id)

    def _spawn(self, coro) -> None:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def wants_images(self) -> bool:
        """Whether copying an image here would send it anywhere."""
        ids = {d.id for d in self.store.list()}
        return bool(self._image_phones & ids) or (
            self.clipboard_images() and any(self.computer_member(i) is not None for i in ids)
        )

    async def send_clipboard_image(self, mime: str, data: bytes) -> bool:
        """False when nobody wants it, or it is the image that has just arrived from another device."""
        image = clipboard_image(mime, data)
        if image.sha256 == self._placed_sha or not self.wants_images():
            return False
        self._placed_sha = None
        held = (image, time.monotonic())
        self._clipboard = held
        self._clipboard_sent = set()

        def release():
            if self._clipboard is held:
                self._clipboard = None

        asyncio.get_running_loop().call_later(CLIPBOARD_TTL, release)
        for device in self.store.list():
            await self._deliver_clipboard(device.id)
        return True

    async def _push_image(self, device_id: str, image: ClipboardImage) -> None:
        code = "offline"
        link = self._link(device_id)
        raw = image.offer()
        message_id = protocol.parse(raw).id
        future = asyncio.get_running_loop().create_future()
        self._replies[message_id] = (device_id, future)
        try:
            if link is not None and await link.send(raw):
                code = await asyncio.wait_for(future, IMAGE_REPLY_TIMEOUT) or await link.upload_image(image)
        except (TimeoutError, OSError, ClientError) as e:
            log.warning("falha ao mandar a imagem copiada: %s", e)
        finally:
            self._replies.pop(message_id, None)
        if code is not None and self._clipboard is not None and self._clipboard[0] is image:
            self._clipboard_sent.discard(device_id)

    async def serve_image(self, device_id: str, image_id: str, request: web.Request) -> web.StreamResponse:
        held = self._clipboard
        if (
            held is None or not isinstance(held[0], ClipboardImage) or held[0].id != image_id
            or device_id not in self._image_phones
        ):
            raise TransferError(404, "not_found")
        image = held[0]
        response = web.StreamResponse(headers={"Content-Type": image.mime})
        response.content_length = len(image.data)
        await response.prepare(request)
        for start in range(0, len(image.data), CHUNK):
            await response.write(image.data[start:start + CHUNK])
        await response.write_eof()
        if self._clipboard is held:
            self._clipboard_sent.add(device_id)
        return response

    async def receive_image(self, device_id: str, image_id: str, request: web.Request) -> None:
        offer, at = self._incoming_images.get(device_id, ({}, 0.0))
        if offer.get("image_id") != image_id or time.monotonic() - at > IMAGE_UPLOAD_TTL:
            raise TransferError(404, "not_found")
        del self._incoming_images[device_id]
        if request.content_length != offer["size"]:
            raise TransferError(400, "bad_size")
        data = bytearray()
        while chunk := await request.content.read(CHUNK):
            data += chunk
            if len(data) > offer["size"]:
                raise TransferError(400, "bad_size")
        if hashlib.sha256(data).hexdigest() != offer["sha256"]:
            raise TransferError(422, "bad_hash")
        log.info("imagem copiada recebida (%s bytes)", len(data))
        await self._place_image(bytes(data))

    async def _place_image(self, data: bytes) -> None:
        png = await as_png(data)
        if png is None:
            return
        sha = hashlib.sha256(png).hexdigest()
        self.placed_image = ClipboardImage("", "image/png", png, sha)
        self._placed_sha = sha
        self.emit("clipboard-image-received")

    def _transfer_event(self, event: str, data: object = None) -> None:
        self.emit(event, data)
        # What a phone shares is meant to be pasted, when that phone has copied images turned on.
        if (
            event == "file-received" and isinstance(data, Transfer) and data.device_id in self._image_phones
            and data.mime.startswith("image/") and data.size <= protocol.MAX_IMAGE_SIZE and data.path
        ):
            self._spawn(self._place_file(Path(data.path)))

    async def _place_file(self, path: Path) -> None:
        try:
            await self._place_image(await asyncio.to_thread(path.read_bytes))
        except OSError as e:
            log.warning("imagem recebida não pôde ser lida: %s", e)

    async def send_file(self, device_id: str, path: Path, transfer_id: str | None = None) -> Transfer:
        self._require_paired(device_id)
        return await self.transfers.offer_file(device_id, path, self._queue, transfer_id)

    def _require_paired(self, device_id: str) -> None:
        if not self.store.exists(device_id):
            raise KeyError(device_id)

    async def _relay(self, device: Device, ws: web.WebSocketResponse, msg: protocol.Message) -> None:
        """Passes a phone's offer to another phone of the group connected here; answers once that one did."""
        sender = self.store.members().get(device.id)
        target = self.store.device_for_member(msg.payload["to"])
        record = self.group.state.members.get(msg.payload["to"]) if self.group is not None else None
        code = "offline"
        if (
            sender is not None and target is not None and target in self._sessions and record is not None
            and record.kind == "phone" and self.group.state.valid(record.id)
            and "relay" in self._capabilities.get(target, ())
        ):
            payload = {k: v for k, v in msg.payload.items() if k != "to"} | {"from": sender}
            raw = protocol.build(msg.type, payload)
            relayed = protocol.parse(raw)
            future = asyncio.get_running_loop().create_future()
            self._replies[relayed.id] = (target, future)
            try:
                if await self._deliver(target, raw):
                    code = await asyncio.wait_for(future, RELAY_TIMEOUT)
            except TimeoutError:
                code = "offline"
            finally:
                self._replies.pop(relayed.id, None)
        if ws.closed:
            return
        if code is None:
            await ws.send_str(protocol.build("ack", {"re": msg.id}))
        else:
            await ws.send_str(protocol.build("error", {"code": code, "re": msg.id}))

    def another_active(self) -> bool:
        """Another computer of the group says someone is using it."""
        return any(self._presence.get(d) for d in self._sessions)

    async def set_active(self, active: bool) -> None:
        if active == self.active:
            return
        self.active = active
        for device_id in list(self.store.members()) + list(self._sessions):
            await self._send_presence(device_id)

    async def _send_presence(self, device_id: str) -> None:
        if self.computer_member(device_id) is not None or "presence" in self._capabilities.get(device_id, ()):
            await self._deliver(device_id, protocol.build("presence", {"active": self.active}))

    async def _flush(self, device_id: str) -> None:
        await self._send_presence(device_id)
        for pending in list(self._outbox.get(device_id, {}).values()):
            await self._deliver(device_id, pending)
        await self._send_history_deletes(device_id)
        await self._deliver_clipboard(device_id)

    async def _deliver(self, device_id: str, raw: str) -> bool:
        if self.computer_member(device_id) is not None:
            # Another computer receives on its own server, through this computer's outgoing link.
            link = self._link(device_id)
            return link is not None and await link.send(raw)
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
