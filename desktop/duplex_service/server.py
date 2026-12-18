import asyncio
import logging
import socket
from collections.abc import Awaitable, Callable

from aiohttp import WSCloseCode, WSMsgType, web

from . import protocol
from .identity import Identity
from .pairing import PAIRING_TTL, PairingError, PairingWindow
from .store import Device, DeviceStore

log = logging.getLogger("duplex")

Approver = Callable[[str, str], Awaitable[bool]]

MAX_PAIR_BODY = 4096
APPROVAL_TIMEOUT = 90.0
WS_CLOSE_REVOKED = 4401


def _error(status: int, code: str) -> web.Response:
    return web.json_response({"v": protocol.VERSION, "error": code}, status=status)


class DuplexServer:
    def __init__(self, identity: Identity, store: DeviceStore, approver: Approver, name: str):
        self.identity = identity
        self.store = store
        self.name = name
        self._approver = approver
        self._pairing: PairingWindow | None = None

    def open_pairing(self, ttl: float = PAIRING_TTL) -> PairingWindow:
        self._pairing = PairingWindow(ttl)
        return self._pairing

    def app(self) -> web.Application:
        app = web.Application(client_max_size=MAX_PAIR_BODY)
        app.router.add_post("/v1/pair", self._pair)
        app.router.add_get("/v1/events", self._events)
        return app

    async def _pair(self, request: web.Request) -> web.Response:
        window = self._pairing
        if window is None or not window.is_open:
            return _error(403, "pairing_closed")
        try:
            body = await request.json()
        except (ValueError, web.HTTPRequestEntityTooLarge):
            return _error(400, "bad_request")
        if (
            not isinstance(body, dict)
            or type(body.get("v")) is not int
            or body["v"] != protocol.VERSION
            or not protocol.valid_name(body.get("device_name"))
        ):
            return _error(400, "bad_request")
        try:
            window.claim(body.get("secret"))
        except PairingError as e:
            log.warning("pareamento recusado (%s) de %s", e.code, request.remote)
            return _error(403, e.code)
        self._pairing = None

        name = body["device_name"]
        log.info("pedido de pareamento de %r (%s)", name, request.remote)
        try:
            approved = await asyncio.wait_for(self._approver(name, request.remote or "?"), APPROVAL_TIMEOUT)
        except TimeoutError:
            approved = False
        if not approved:
            return _error(403, "rejected")
        device_id, token = self.store.add(name)
        log.info("dispositivo %r pareado como %s", name, device_id)
        return web.json_response(
            {"v": protocol.VERSION, "device_id": device_id, "token": token, "server_name": self.name}
        )

    def _authenticate(self, request: web.Request) -> Device | None:
        scheme, _, credential = request.headers.get("Authorization", "").partition(" ")
        device_id, _, token = credential.partition(".")
        if scheme != "Bearer" or not protocol.is_uuid(device_id) or not token:
            return None
        return self.store.authenticate(device_id, token)

    async def _events(self, request: web.Request) -> web.StreamResponse:
        device = self._authenticate(request)
        if device is None:
            return _error(401, "unauthorized")
        ws = web.WebSocketResponse(max_msg_size=protocol.MAX_MESSAGE_BYTES, heartbeat=30)
        await ws.prepare(request)
        self.store.touch(device.id)
        log.info("%r conectado", device.name)
        async for msg in ws:
            # Revocation may happen from another process (the CLI), so it is
            # re-checked per message instead of relying on in-memory state.
            if not self.store.exists(device.id):
                await ws.close(code=WS_CLOSE_REVOKED, message=b"revoked")
                break
            if msg.type == WSMsgType.TEXT:
                await self._handle(ws, msg.data)
            elif msg.type == WSMsgType.BINARY:
                await ws.send_str(protocol.build("error", {"code": "bad_message"}))
        log.info("%r desconectado", device.name)
        return ws

    async def _handle(self, ws: web.WebSocketResponse, raw: str) -> None:
        try:
            msg = protocol.parse(raw)
        except protocol.ProtocolError as e:
            payload = {"code": e.code} | ({"re": e.message_id} if e.message_id else {})
            await ws.send_str(protocol.build("error", payload))
            return
        if msg.type == "hello":
            await ws.send_str(
                protocol.build("hello", {"name": self.name, "capabilities": list(protocol.CAPABILITIES)})
            )
        elif msg.type == "ping":
            await ws.send_str(protocol.build("pong", {"re": msg.id}))


async def start(server: DuplexServer, sock: socket.socket) -> web.AppRunner:
    runner = web.AppRunner(server.app(), access_log=None)
    await runner.setup()
    await web.SockSite(runner, sock, ssl_context=server.identity.server_ssl_context()).start()
    return runner


def bind(host: str, port: int) -> socket.socket:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((host, port))
    sock.listen()
    sock.setblocking(False)
    return sock
