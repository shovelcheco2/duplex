import asyncio
import base64
import hashlib
import os
import socket
import ssl
import time
from types import SimpleNamespace

from aiohttp import web

from duplex_service import protocol
from duplex_service.identity import load_or_create
from duplex_service.peers import Link
from duplex_service.service import Service
from helpers import run

LIMIT = 3.0


class SilentClient:
    """Opens a session and then never reads again, like a phone or computer that went to sleep."""

    def __init__(self, port: int, cred: tuple[str, str]):
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        self.sock = context.wrap_socket(socket.create_connection(("127.0.0.1", port), timeout=5))
        self.auth = f"Host: x\r\nAuthorization: Bearer {cred[0]}.{cred[1]}\r\n"

    def open_session(self) -> "SilentClient":
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall((
            f"GET /v1/events HTTP/1.1\r\n{self.auth}Upgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Version: 13\r\nSec-WebSocket-Key: {key}\r\n\r\n"
        ).encode())
        assert b" 101 " in self.sock.recv(4096)
        return self

    def start_upload(self, transfer_id: str, data: bytes, size: int) -> "SilentClient":
        self.sock.sendall(
            f"PUT /v1/transfers/{transfer_id}/content HTTP/1.1\r\n{self.auth}Content-Length: {size}\r\n\r\n".encode() + data
        )
        return self


async def until(what, check):
    for _ in range(200):
        if check():
            return
        await asyncio.sleep(0.02)
    raise AssertionError(what)


async def started(tmp_path) -> Service:
    service = Service(tmp_path / "data", "Desktop", host="127.0.0.1", port=0)
    for key in ("download_dir", "pictures_dir"):
        service.store.set_setting(key, str(tmp_path / key))
    await service.start()
    return service


async def stop_time(service: Service) -> float:
    began = time.monotonic()
    await asyncio.wait_for(service.stop(), 90)
    return time.monotonic() - began


def closed(service: Service) -> bool:
    try:
        service.store.devices()
    except Exception:
        return True
    return False


def test_stop_does_not_wait_for_silent_devices(tmp_path):
    async def scenario():
        service = await started(tmp_path)
        clients = []
        for name in ("Pixel", "Notebook"):
            cred = service.store.add(name)
            clients.append(await asyncio.to_thread(lambda: SilentClient(service.port, cred).open_session()))
        await until("sessões abertas", lambda: sum(v.connected for v in service.hub.devices()) == 2)
        assert await stop_time(service) < LIMIT
        assert closed(service)

    run(scenario())


def test_stop_does_not_wait_for_a_computer_that_stopped_answering(tmp_path):
    async def scenario():
        identity = load_or_create(tmp_path / "other")

        release = asyncio.Event()

        async def events(request):
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            await ws.receive()
            request.transport.pause_reading()
            await release.wait()

        app = web.Application()
        app.router.add_get("/v1/events", events)
        runner = web.AppRunner(app, shutdown_timeout=0)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0, ssl_context=identity.server_ssl_context())
        await site.start()
        port = site._server.sockets[0].getsockname()[1]

        service = await started(tmp_path)
        peers = service.hub.peers
        members = [SimpleNamespace(id=f"computador-{i}", pin=base64.urlsafe_b64encode(identity.fingerprint).decode().rstrip("=")) for i in range(2)]
        peers.group.state = SimpleNamespace(
            profiles={m.id: SimpleNamespace(addresses=[f"127.0.0.1:{port}"]) for m in members}, payload=lambda: {}, valid=lambda _: False,
        )
        for member in members:
            peers.credentials.set(member.id, {"device_id": "x", "token": "y"})
            peers._links[member.id] = Link(peers, member)
        await until("ligações abertas", lambda: all(link.online for link in peers._links.values()))
        await asyncio.sleep(0.2)
        try:
            assert await stop_time(service) < LIMIT
        finally:
            release.set()
            await runner.cleanup()

    run(scenario())


def test_stop_drops_a_stalled_upload_without_leaving_a_partial_file(tmp_path):
    async def scenario():
        service = await started(tmp_path)
        cred = service.store.add("Pixel")
        phone = await asyncio.to_thread(lambda: SilentClient(service.port, cred).open_session())
        data = b"y" * 300_000
        size = len(data) * 2
        offer = protocol.parse(protocol.build("transfer.offer", {
            "transfer_id": "7f0f2c0e-6f0b-4a55-9d0c-0a4f5a3c9b11", "name": "foto.bin", "size": size,
            "sha256": hashlib.sha256(data * 2).hexdigest(), "mime": "application/octet-stream",
        }))
        await service.hub.transfers.on_message(cred[0], offer)
        transfer_id = offer.payload["transfer_id"]
        if service.hub.transfers.get(transfer_id).state == "offered":
            await service.hub.transfers.accept(transfer_id)
        upload = await asyncio.to_thread(
            lambda: SilentClient(service.port, cred).start_upload(transfer_id, data, size))
        folder = tmp_path / "download_dir"
        await until("parte gravada", lambda: list(folder.rglob("*.part")))
        assert await stop_time(service) < LIMIT
        assert [p for p in folder.rglob("*") if p.is_file()] == []

        again = await started(tmp_path)
        assert again.hub.transfers.get(transfer_id).state in ("failed", "cancelled")
        await again.stop()

    run(scenario())


def test_stop_does_not_wait_for_a_device_that_left_data_unread(tmp_path):
    async def scenario():
        service = await started(tmp_path)
        cred = service.store.add("Pixel")
        phone = await asyncio.to_thread(lambda: SilentClient(service.port, cred).open_session())
        ws = service.hub._sessions[cred[0]]

        async def flood():
            while True:
                await ws.send_str("x" * 60_000)

        sending = asyncio.create_task(flood())
        await asyncio.sleep(1)
        assert not sending.done()
        assert await stop_time(service) < LIMIT
        assert closed(service)
        sending.cancel()
        await asyncio.gather(sending, return_exceptions=True)
        phone.sock.close()

    run(scenario())
