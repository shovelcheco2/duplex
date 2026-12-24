import asyncio
import fcntl
import ipaddress
import logging
import socket
import struct
import uuid
from pathlib import Path

from aiohttp import web

from .group import Group, Signer
from .hub import Hub
from .peers import Peers
from .identity import load_or_create
from .pairing import PairingInfo, PairingWindow, build_uri
from .server import DuplexServer, bind
from .store import DeviceStore

log = logging.getLogger("duplex")

DEFAULT_PORT = 41730
CLOSE_TIMEOUT = 1.0
# aiohttp applies it twice: waiting for a request to finish and again after cancelling it.
HANDLER_TIMEOUT = 0.5
NETWORK_CHECK_INTERVAL = 5.0


def lan_address() -> str | None:
    # Connecting a UDP socket sends nothing; it only asks the kernel which
    # local address the default route would use.
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))
        except OSError:
            return None
        return s.getsockname()[0]


TAILSCALE_INTERFACE = b"tailscale0"
SIOCGIFADDR = 0x8915


def tailscale_address() -> str | None:
    """The IPv4 address of the Tailscale interface, if it is up."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            packed = fcntl.ioctl(s.fileno(), SIOCGIFADDR, struct.pack("256s", TAILSCALE_INTERFACE))
        except OSError:
            return None
    return socket.inet_ntoa(packed[20:24])


class NotListening(Exception):
    pass


class Service:
    def __init__(self, root: Path, name: str, host: str | None = None, port: int = DEFAULT_PORT):
        if host is not None and ipaddress.ip_address(host).is_unspecified:
            raise ValueError("escolha o IP de uma interface, não 0.0.0.0 ou ::")
        self.identity = load_or_create(root / "identity")
        self.store = DeviceStore(root / "devices.db")
        self.group = Group(root / "group.json", Signer(self.identity.key_path, self.identity.fingerprint))
        self.hub = Hub(self.store, name, self.group)
        self.hub.addresses = self.addresses
        self.hub.peers = Peers(
            root, self.group, lambda: self.hub.name, self.hub._hello,
            self.hub.peer_message, self.hub.peer_connected, self.hub.peer_disconnected,
        )
        self.server = DuplexServer(self.identity, self.hub, self._approve)
        self._fixed_host = host
        self._wanted_port = port
        self.host: str | None = None
        self.port: int | None = None
        self.paused = self.store.setting("paused") == "1"
        self._runner: web.AppRunner | None = None
        self._site: web.SockSite | None = None
        # Second listener on the Tailscale address, for devices away from the local network.
        self.tail_host: str | None = None
        self._tail_site: web.SockSite | None = None
        self._monitor: asyncio.Task | None = None
        self._requests: dict[str, asyncio.Future] = {}
        self._window: PairingWindow | None = None

    @property
    def name(self) -> str:
        return self.hub.name

    def _emit(self, event: str, data: object = None) -> None:
        self.hub.emit(event, data)

    async def start(self) -> None:
        self._runner = web.AppRunner(self.server.app(), access_log=None, shutdown_timeout=HANDLER_TIMEOUT)
        await self._runner.setup()
        await self._apply_network()
        await self.hub.peers.update()
        self._monitor = asyncio.create_task(self._watch_network())

    async def stop(self) -> None:
        if self._monitor is not None:
            self._monitor.cancel()
        try:
            # Any of these can wait on a device that is asleep or gone, and logout waits for this service.
            async with asyncio.timeout(CLOSE_TIMEOUT):
                await asyncio.gather(self.hub.transfers.close(), self.hub.peers.close(), self.hub.close_sessions())
        except TimeoutError:
            log.info("encerrando sem esperar quem não respondeu")
        except Exception:
            log.exception("falha ao encerrar as conexões")
        try:
            await self._close_site()
            if self._runner is not None:
                await self._runner.cleanup()
        finally:
            self.store.close()

    async def _watch_network(self) -> None:
        while True:
            await asyncio.sleep(NETWORK_CHECK_INTERVAL)
            try:
                await self._apply_network()
            except Exception:
                log.exception("falha ao atualizar a rede")

    def addresses(self) -> list[str]:
        if self.port is None:
            return []
        return [f"{host}:{self.port}" for host in (self.host, self.tail_host) if host]

    async def _close_site(self) -> None:
        if self._site is not None:
            await self._site.stop()
            self._site = None
        self.host = self.port = None
        await self._close_tail()

    async def _close_tail(self) -> None:
        if self._tail_site is not None:
            await self._tail_site.stop()
            self._tail_site = None
        self.tail_host = None

    async def _apply_tailscale(self) -> bool:
        wanted = None if self.paused or self.port is None or self._fixed_host else tailscale_address()
        if wanted == self.host:
            wanted = None
        if wanted == self.tail_host:
            return False
        await self._close_tail()
        if wanted is not None:
            try:
                sock = bind(wanted, self.port)
            except OSError as e:
                log.error("não consegui escutar no Tailscale %s:%s (%s)", wanted, self.port, e)
                return False
            self._tail_site = web.SockSite(self._runner, sock, ssl_context=self.identity.server_ssl_context())
            await self._tail_site.start()
            self.tail_host = wanted
            log.info("ouvindo também no Tailscale em %s:%s", wanted, self.port)
        return True

    async def _apply_network(self) -> None:
        wanted = None if self.paused else (self._fixed_host or lan_address())
        if wanted == self.host and (wanted is None or self._site is not None):
            if await self._apply_tailscale():
                await self.hub.update_profile()
                self._emit("state-changed")
            return
        await self._close_site()
        self.cancel_pairing()
        if wanted is not None:
            try:
                sock = bind(wanted, self._wanted_port)
            except OSError as e:
                log.error("não consegui escutar em %s:%s (%s)", wanted, self._wanted_port, e)
                self._emit("state-changed")
                return
            self._site = web.SockSite(self._runner, sock, ssl_context=self.identity.server_ssl_context())
            await self._site.start()
            self.host, self.port = wanted, sock.getsockname()[1]
            log.info("ouvindo em %s:%s", self.host, self.port)
            await self._apply_tailscale()
        else:
            log.info("sem rede local" if not self.paused else "serviço pausado")
        await self.hub.update_profile()
        self._emit("state-changed")

    async def set_paused(self, paused: bool) -> None:
        self.paused = paused
        self.store.set_setting("paused", "1" if paused else "0")
        if paused:
            for view in self.hub.devices():
                if view.connected:
                    await self.hub.disconnect(view.device.id)
        await self._apply_network()

    def start_pairing(self) -> str:
        if self.host is None:
            raise NotListening()
        self._window = self.server.open_pairing()
        self._emit("state-changed")
        return build_uri(PairingInfo(self.host, self.port, self.identity.fingerprint, self._window.secret, self.name))

    def cancel_pairing(self) -> None:
        self.server.close_pairing()
        self._window = None
        for future in self._requests.values():
            if not future.done():
                future.set_result(False)
        self._emit("state-changed")

    @property
    def pairing_remaining(self) -> float:
        window = self._window
        if window is None or not window.is_open:
            return 0.0
        return window.remaining

    async def _approve(self, name: str, address: str) -> bool:
        request_id = str(uuid.uuid4())
        future = asyncio.get_running_loop().create_future()
        self._requests[request_id] = future
        self._window = None
        self._emit("pairing-requested", (request_id, name, address))
        accepted = False
        try:
            accepted = await future
        finally:
            self._requests.pop(request_id, None)
            self._emit("pairing-finished", (request_id, accepted))
        return accepted

    def answer_pairing(self, request_id: str, accept: bool) -> None:
        future = self._requests.get(request_id)
        if future is None or future.done():
            raise KeyError(request_id)
        future.set_result(accept)
