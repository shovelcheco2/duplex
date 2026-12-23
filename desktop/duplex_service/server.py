import asyncio
import logging
import socket
from collections.abc import Awaitable, Callable

from aiohttp import web

from . import protocol
from .hub import Hub
from .identity import Identity
from .pairing import PAIRING_TTL, PairingError, PairingWindow
from .store import Device
from .transfers import TransferError

log = logging.getLogger("duplex")

Approver = Callable[[str, str], Awaitable[bool]]

MAX_PAIR_BODY = 4096
# A join carries the phone's copy of the group: up to 32 members, profiles and 64 removals.
MAX_JOIN_BODY = 96 * 1024
APPROVAL_TIMEOUT = 90.0


def _error(status: int, code: str) -> web.Response:
    return web.json_response({"v": protocol.VERSION, "error": code}, status=status)


class DuplexServer:
    def __init__(self, identity: Identity, hub: Hub, approver: Approver):
        self.identity = identity
        self.hub = hub
        self.store = hub.store
        self._approver = approver
        self._pairing: PairingWindow | None = None

    def open_pairing(self, ttl: float = PAIRING_TTL) -> PairingWindow:
        self._pairing = PairingWindow(ttl)
        return self._pairing

    def close_pairing(self) -> None:
        self._pairing = None

    def app(self) -> web.Application:
        app = web.Application(client_max_size=MAX_JOIN_BODY)
        app.router.add_post("/v1/pair", self._pair)
        app.router.add_post("/v1/group/join", self._join)
        app.router.add_get("/v1/events", self._events)
        app.router.add_delete("/v1/device", self._unpair)
        app.router.add_put("/v1/transfers/{item_id}/content", self._upload)
        app.router.add_get("/v1/transfers/{item_id}/content", self._download)
        app.router.add_put("/v1/clipboard/{item_id}", self._upload_image)
        app.router.add_get("/v1/clipboard/{item_id}", self._download_image)
        return app

    async def _pair(self, request: web.Request) -> web.Response:
        window = self._pairing
        if window is None or not window.is_open:
            return _error(403, "pairing_closed")
        if (request.content_length or 0) > MAX_PAIR_BODY:
            return _error(400, "bad_request")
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
            {"v": protocol.VERSION, "device_id": device_id, "token": token, "server_name": self.hub.name}
        )

    async def _join(self, request: web.Request) -> web.Response:
        group = self.hub.group
        try:
            body = await request.json()
        except (ValueError, web.HTTPRequestEntityTooLarge):
            return _error(400, "bad_request")
        if (
            not isinstance(body, dict)
            or not body.keys() - {"state"} == {"v", "group", "member", "at", "sig", "device_name"}
            or type(body["v"]) is not int or body["v"] != protocol.VERSION
            or not protocol.valid_name(body["device_name"])
            or not protocol.check_join(body)
            or ("state" in body and not protocol.check_group_sync(body["state"]))
        ):
            return _error(400, "bad_request")
        if group is None or group.id != body["group"]:
            return _error(403, "not_member")
        if "state" in body and group.receive(body["state"], adopt=False):
            await self.hub.group_updated()
        code = group.check_join(body["member"], body["at"], body["sig"])
        if code is not None:
            log.warning("entrada no grupo recusada (%s) de %s", code, request.remote)
            return _error(403, code)
        device_id = self.store.device_for_member(body["member"])
        if device_id is None:
            device_id, token = self.store.add(body["device_name"])
            self.store.set_member(device_id, body["member"])
        else:
            await self.hub.disconnect(device_id)
            token = self.store.reissue(device_id)
        log.info("%r entrou pelo grupo como %s", body["device_name"], device_id)
        self.hub.emit("devices-changed")
        return web.json_response(
            {"v": protocol.VERSION, "device_id": device_id, "token": token, "server_name": self.hub.name}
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
        await self.hub.attach(device, ws)
        return ws

    async def _unpair(self, request: web.Request) -> web.Response:
        device = self._authenticate(request)
        if device is None:
            return _error(401, "unauthorized")
        await self.hub.revoke(device.id)
        return web.Response(status=204)


    async def _content(self, request: web.Request, handler) -> web.StreamResponse:
        device = self._authenticate(request)
        if device is None:
            return _error(401, "unauthorized")
        item_id = request.match_info["item_id"]
        if not protocol.is_uuid(item_id):
            return _error(404, "not_found")
        try:
            return await handler(device.id, item_id, request)
        except TransferError as e:
            return _error(e.status, e.code)

    async def _upload(self, request: web.Request) -> web.StreamResponse:
        async def handler(device_id, transfer_id, req):
            await self.hub.transfers.receive(device_id, transfer_id, req)
            return web.Response(status=204)

        return await self._content(request, handler)

    async def _download(self, request: web.Request) -> web.StreamResponse:
        return await self._content(request, self.hub.transfers.serve)

    async def _upload_image(self, request: web.Request) -> web.StreamResponse:
        async def handler(device_id, image_id, req):
            await self.hub.receive_image(device_id, image_id, req)
            return web.Response(status=204)

        return await self._content(request, handler)

    async def _download_image(self, request: web.Request) -> web.StreamResponse:
        return await self._content(request, self.hub.serve_image)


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
