import asyncio
import hashlib
import logging
import mimetypes
import os
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import replace
from pathlib import Path

from aiohttp import web

from . import protocol
from .store import DeviceStore, Transfer, now

log = logging.getLogger("duplex")

CHUNK = 256 * 1024
OFFER_TTL = 600.0
START_TTL = 300.0
# An offer to a phone with the screen off waits until it shows up.
OUTGOING_TTL = 24 * 3600.0
FREE_SPACE_MARGIN = 256 * 1024 * 1024
DEFAULT_MAX_SIZE = 16 * 1024**3
PROGRESS_INTERVAL = 0.25

Send = Callable[[str, str], Awaitable[bool]]
Emit = Callable[[str, object], None]


class TransferError(Exception):
    def __init__(self, status: int, code: str):
        super().__init__(code)
        self.status = status
        self.code = code


def _umask() -> int:
    mask = os.umask(0o022)
    os.umask(mask)
    return mask


def visible_name(name: str) -> str:
    # A leading dot would hide the file, and a name like ".bashrc" in Downloads is a trap.
    return name.lstrip(". ") or "arquivo"


def _candidates(name: str):
    name = visible_name(name)
    yield name
    stem, dot, ext = name.rpartition(".")
    if not stem:
        stem, dot, ext = name, "", ""
    for n in range(1, 1000):
        suffix = f" ({n})" + dot + ext
        room = 255 - len(suffix.encode())
        cut = stem.encode()[:room].decode(errors="ignore")
        yield cut + suffix


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


class Transfers:
    def __init__(
        self, store: DeviceStore, send: Send, emit: Emit,
        target_dir: Callable[[str], Path], auto_accept: Callable[[], bool] = lambda: False,
    ):
        self.store = store
        self._send = send
        self._emit = emit
        self._target_dir = target_dir
        self._auto_accept = auto_accept
        self.max_size = DEFAULT_MAX_SIZE
        self.offer_ttl = OFFER_TTL
        self.start_ttl = START_TTL
        self._items: dict[str, Transfer] = {}
        self._sources: dict[str, Path] = {}
        self._timers: dict[str, asyncio.TimerHandle] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        # Device id -> upload function, for devices that take a PUT instead of downloading (other computers).
        self.uploader: Callable[[str], Callable | None] | None = None
        self._mode = 0o666 & ~_umask()
        for item in store.transfers():
            if not item.finished:
                # Sources, timers and open requests do not survive a restart.
                item = replace(item, state="failed", code="interrupted")
                store.save_transfer(item)
            self._items[item.id] = item

    def list(self) -> list[Transfer]:
        return sorted(self._items.values(), key=lambda t: t.at, reverse=True)

    def get(self, transfer_id: str) -> Transfer | None:
        return self._items.get(transfer_id)

    def _set(self, item: Transfer, persist: bool = True) -> Transfer:
        self._items[item.id] = item
        if persist:
            self.store.save_transfer(item)
        if item.finished:
            self._cancel_timer(item.id)
            self._sources.pop(item.id, None)
        self._emit("transfer-changed", item)
        return item

    def _update(self, transfer_id: str, persist: bool = True, **changes) -> Transfer:
        return self._set(replace(self._items[transfer_id], **changes), persist)

    def _cancel_timer(self, transfer_id: str) -> None:
        timer = self._timers.pop(transfer_id, None)
        if timer is not None:
            timer.cancel()

    def _expire_after(self, transfer_id: str, delay: float, reject: bool) -> None:
        self._cancel_timer(transfer_id)

        def expire():
            self._timers.pop(transfer_id, None)
            item = self._items.get(transfer_id)
            if item is None or item.finished or item.state == "transferring":
                return
            log.info("transferência %s expirou", transfer_id)
            self._update(transfer_id, state="expired", code="expired")
            if reject and item.direction == "in":
                asyncio.ensure_future(
                    self._send(item.device_id, protocol.build("transfer.reject", {"transfer_id": transfer_id, "reason": "expired"}))
                )

        self._timers[transfer_id] = asyncio.get_running_loop().call_later(delay, expire)

    def forget_device(self, device_id: str) -> None:
        for item in list(self._items.values()):
            if item.device_id != device_id:
                continue
            self._abort(item.id)
            self._cancel_timer(item.id)
            self._sources.pop(item.id, None)
            del self._items[item.id]

    def forget(self, ids: list[str]) -> None:
        """Drops already deleted rows from memory."""
        for transfer_id in ids:
            self._items.pop(transfer_id, None)

    def _abort(self, transfer_id: str) -> None:
        task = self._tasks.pop(transfer_id, None)
        if task is not None and task is not asyncio.current_task():
            task.cancel()


    async def on_message(self, device_id: str, msg: protocol.Message) -> None:
        transfer_id = msg.payload["transfer_id"]
        item = self._items.get(transfer_id)
        if msg.type == "transfer.offer":
            await self._on_offer(device_id, msg, item)
            return
        if item is None or item.device_id != device_id or item.finished:
            return
        match msg.type:
            case "transfer.accept" if item.direction == "out" and item.state == "offered":
                self._update(transfer_id, state="accepted")
                upload = self.uploader(device_id) if self.uploader else None
                if upload is None:
                    self._expire_after(transfer_id, self.start_ttl, reject=False)
                else:
                    self._tasks[transfer_id] = asyncio.ensure_future(self._push(item, upload))
            case "transfer.reject" if item.direction == "out" and item.state == "offered":
                self._update(transfer_id, state="rejected", code=msg.payload["reason"])
            case "transfer.cancel":
                self._abort(transfer_id)
                self._update(transfer_id, state="cancelled", code="cancelled")
            case "transfer.result" if item.direction == "out" and item.state in ("accepted", "transferring"):
                if msg.payload["ok"]:
                    self._update(transfer_id, state="done", transferred=item.size)
                else:
                    self._update(transfer_id, state="failed", code=msg.payload["code"])

    async def _on_offer(self, device_id: str, msg: protocol.Message, item: Transfer | None) -> None:
        p = msg.payload
        if item is not None:
            # A repeated offer after reconnecting gets the decision again instead of a new transfer.
            if item.device_id == device_id and item.state == "accepted":
                await self._send(device_id, protocol.build("transfer.accept", {"transfer_id": item.id}))
            elif item.device_id == device_id and item.state == "rejected":
                reason = item.code or "declined"
                await self._send(device_id, protocol.build("transfer.reject", {"transfer_id": item.id, "reason": reason}))
            return
        item = Transfer(p["transfer_id"], device_id, "in", p["name"], p["size"], p["sha256"], p["mime"], "offered", now(),
                        open=p.get("open", False))
        log.info("oferta de arquivo de %s bytes", item.size)
        self._set(item)
        reason = self._refusal(item)
        if reason is not None:
            await self.reject(item.id, reason)
        elif self._auto_accept():
            await self.accept(item.id)
        else:
            self._expire_after(item.id, self.offer_ttl, reject=True)

    def _refusal(self, item: Transfer) -> str | None:
        size = item.size
        if size > self.max_size:
            return "too_large"
        try:
            target = self._target_dir(item.mime)
            target.mkdir(parents=True, exist_ok=True)
            st = os.statvfs(target)
        except OSError:
            return "no_space"
        if st.f_bavail * st.f_frsize < size + FREE_SPACE_MARGIN:
            return "no_space"
        return None


    async def accept(self, transfer_id: str) -> Transfer:
        item = self._require(transfer_id, "in", "offered")
        reason = self._refusal(item)
        if reason is not None:
            return await self.reject(transfer_id, reason)
        item = self._update(transfer_id, state="accepted")
        self._expire_after(transfer_id, self.start_ttl, reject=False)
        await self._send(item.device_id, protocol.build("transfer.accept", {"transfer_id": transfer_id}))
        return item

    async def reject(self, transfer_id: str, reason: str = "declined") -> Transfer:
        item = self._require(transfer_id, "in", "offered")
        item = self._update(transfer_id, state="rejected", code=reason)
        await self._send(item.device_id, protocol.build("transfer.reject", {"transfer_id": transfer_id, "reason": reason}))
        return item

    async def close(self) -> None:
        """Interrupts what is moving and waits for each partial file to be removed."""
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def cancel(self, transfer_id: str) -> Transfer:
        item = self._items.get(transfer_id)
        if item is None or item.finished:
            raise KeyError(transfer_id)
        self._abort(transfer_id)
        item = self._update(transfer_id, state="cancelled", code="cancelled")
        await self._send(item.device_id, protocol.build("transfer.cancel", {"transfer_id": transfer_id}))
        return item

    def _require(self, transfer_id: str, direction: str, state: str) -> Transfer:
        item = self._items.get(transfer_id)
        if item is None or item.direction != direction or item.state != state:
            raise KeyError(transfer_id)
        return item

    async def offer_file(
        self, device_id: str, path: Path, offer: Callable[[str, str], Awaitable[None]], transfer_id: str | None = None
    ) -> Transfer:
        path = Path(path)
        st = await asyncio.to_thread(path.stat)
        if not path.is_file():
            raise IsADirectoryError(str(path))
        sha = await asyncio.to_thread(file_sha256, path)
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        transfer_id = transfer_id or str(uuid.uuid4())
        payload = {"transfer_id": transfer_id, "name": path.name, "size": st.st_size, "sha256": sha, "mime": mime}
        raw = protocol.build("transfer.offer", payload)
        protocol.parse(raw)
        item = Transfer(transfer_id, device_id, "out", path.name, st.st_size, sha, mime, "offered", now(), path=str(path))
        self._sources[transfer_id] = path
        self._set(item)
        self._expire_after(transfer_id, OUTGOING_TTL, reject=False)
        await offer(device_id, raw)
        return item


    def _for_content(self, device_id: str, transfer_id: str, direction: str) -> Transfer:
        item = self._items.get(transfer_id)
        if item is None or item.device_id != device_id:
            raise TransferError(404, "not_found")
        if item.state in ("cancelled", "expired"):
            raise TransferError(410, "cancelled")
        # The accept travels on the WebSocket and the GET on its own connection, so the GET can win
        # the race; coming from the device the offer was made to, it is an acceptance by itself.
        if direction == "out" and item.direction == "out" and item.state == "offered":
            item = self._update(transfer_id, state="accepted")
        if item.direction != direction or item.state != "accepted":
            raise TransferError(409, "bad_state")
        return item

    def _progress(self, item: Transfer) -> Callable[[int], None]:
        last = 0.0

        def report(transferred: int) -> None:
            nonlocal last
            clock = time.monotonic()
            if clock - last >= PROGRESS_INTERVAL:
                last = clock
                self._update(item.id, persist=False, transferred=transferred)

        return report

    async def receive(self, device_id: str, transfer_id: str, request: web.Request) -> Transfer:
        item = self._for_content(device_id, transfer_id, "in")
        if request.content_length != item.size:
            raise TransferError(400, "bad_size")
        self._cancel_timer(transfer_id)
        self._tasks[transfer_id] = asyncio.current_task()
        self._update(transfer_id, state="transferring")
        directory = self._target_dir(item.mime)
        part = f".duplex-{transfer_id}.part"
        dir_fd = -1
        out = None
        finished = False
        try:
            directory.mkdir(parents=True, exist_ok=True)
            dir_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
            out = os.fdopen(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dir_fd), "wb")
            digest = hashlib.sha256()
            received = 0
            report = self._progress(item)
            while chunk := await request.content.read(CHUNK):
                received += len(chunk)
                if received > item.size:
                    raise TransferError(400, "bad_size")
                digest.update(chunk)
                out.write(chunk)
                report(received)
            if received != item.size:
                raise TransferError(400, "bad_size")
            if digest.hexdigest() != item.sha256:
                raise TransferError(422, "bad_hash")
            out.flush()
            await asyncio.to_thread(os.fsync, out.fileno())
            os.fchmod(out.fileno(), self._mode)
            out.close()
            final = self._place(dir_fd, part, item.name)
            finished = True
            log.info("arquivo recebido (%s bytes)", item.size)
            done = self._update(transfer_id, state="done", transferred=item.size, path=str(directory / final))
            self._emit("file-received", done)
            return done
        except TransferError as e:
            self._fail(transfer_id, e.code)
            raise
        except OSError as e:
            code = "no_space" if e.errno == 28 else "io_error"
            self._fail(transfer_id, code)
            raise TransferError(507 if code == "no_space" else 500, code) from e
        except asyncio.CancelledError:
            self._fail(transfer_id, "cancelled")
            raise
        finally:
            self._tasks.pop(transfer_id, None)
            if out is not None:
                out.close()
            if dir_fd >= 0:
                if not finished:
                    try:
                        os.unlink(part, dir_fd=dir_fd)
                    except FileNotFoundError:
                        pass
                os.close(dir_fd)

    async def _push(self, item: Transfer, upload) -> None:
        """Between computers the side with the file uploads it, so the offer's sender does the PUT."""
        source = self._sources.get(item.id)
        self._update(item.id, state="transferring")
        try:
            code = "cancelled" if source is None else await upload(item.id, source, item.size, self._progress(item))
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("falha ao enviar %s para outro computador: %s", item.id, e)
            code = "io_error"
        finally:
            self._tasks.pop(item.id, None)
        if self._items[item.id].finished:
            return
        if code is None:
            self._update(item.id, state="done", transferred=item.size)
        else:
            self._fail(item.id, code)

    def _fail(self, transfer_id: str, code: str) -> None:
        item = self._items.get(transfer_id)
        if item is None or item.finished:
            return
        state = "cancelled" if code == "cancelled" else "failed"
        self._update(transfer_id, state=state, code=code)

    @staticmethod
    def _place(dir_fd: int, part: str, name: str) -> str:
        # Reserving the final name with O_EXCL first means an existing file is never replaced.
        for candidate in _candidates(name):
            try:
                os.close(os.open(candidate, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dir_fd))
            except FileExistsError:
                continue
            os.replace(part, candidate, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
            return candidate
        raise TransferError(500, "io_error")

    async def serve(self, device_id: str, transfer_id: str, request: web.Request) -> web.StreamResponse:
        item = self._for_content(device_id, transfer_id, "out")
        source = self._sources.get(transfer_id)
        if source is None:
            raise TransferError(410, "cancelled")
        try:
            f = open(source, "rb")
        except OSError as e:
            self._fail(transfer_id, "io_error")
            raise TransferError(410, "cancelled") from e
        self._cancel_timer(transfer_id)
        self._tasks[transfer_id] = asyncio.current_task()
        self._update(transfer_id, state="transferring")
        response = web.StreamResponse(headers={"Content-Type": "application/octet-stream"})
        response.content_length = item.size
        sent = 0
        report = self._progress(item)
        try:
            await response.prepare(request)
            while sent < item.size and (chunk := await asyncio.to_thread(f.read, min(CHUNK, item.size - sent))):
                await response.write(chunk)
                sent += len(chunk)
                report(sent)
            await response.write_eof()
            if sent != item.size:
                self._fail(transfer_id, "bad_size")
            elif not self._items[transfer_id].finished:
                # Stays "transferring" until the phone confirms the hash with transfer.result.
                self._update(transfer_id, persist=False, transferred=sent)
        except (ConnectionError, asyncio.CancelledError):
            self._fail(transfer_id, "io_error")
            raise
        finally:
            f.close()
            self._tasks.pop(transfer_id, None)
        return response
