import asyncio
import base64
import json
import logging
import os
from collections.abc import Awaitable, Callable
from pathlib import Path

import aiohttp
from yarl import URL

from . import protocol
from .group import Group, Member
from .images import ClipboardImage

log = logging.getLogger("duplex")

RETRY_MIN = 2.0
RETRY_MAX = 60.0
CHUNK = 1 << 20

# (member id of the other computer, parsed message) for whatever it sends back on our outgoing link.
Inbound = Callable[[str, protocol.Message], Awaitable[None]]


def _url(address: str, path: str, scheme: str = "https") -> URL:
    host, _, port = address.rpartition(":")
    return URL.build(scheme=scheme, host=host.strip("[]"), port=int(port), path=path)


class Credentials:
    """Tokens this computer got from the others of the group; the file is readable only by the user."""

    def __init__(self, path: Path):
        self.path = path
        try:
            self._data: dict[str, dict] = json.loads(path.read_text())
        except (OSError, ValueError):
            self._data = {}

    def get(self, member: str) -> dict | None:
        return self._data.get(member)

    def set(self, member: str, value: dict | None) -> None:
        if value is None:
            self._data.pop(member, None)
        else:
            self._data[member] = value
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(self._data, f)
        os.replace(tmp, self.path)

    def members(self) -> list[str]:
        return list(self._data)


class Link:
    """The outgoing session from this computer to one other computer of the group."""

    def __init__(self, peers: "Peers", member: Member):
        self.peers = peers
        self.member = member
        self.ws: aiohttp.ClientWebSocketResponse | None = None
        self.address: str | None = None
        self._task = asyncio.ensure_future(self._run())

    @property
    def online(self) -> bool:
        return self.ws is not None and not self.ws.closed

    def _ssl(self) -> aiohttp.Fingerprint:
        return aiohttp.Fingerprint(base64.urlsafe_b64decode(self.member.pin + "=" * (-len(self.member.pin) % 4)))

    def _addresses(self) -> list[str]:
        profile = self.peers.group.state.profiles.get(self.member.id)
        return list(profile.addresses) if profile else []

    async def _credential(self, session: aiohttp.ClientSession, address: str) -> dict | None:
        saved = self.peers.credentials.get(self.member.id)
        if saved is not None:
            return saved
        body = self.peers.group.join_request(self.member, self.peers.name())
        async with session.post(_url(address, "/v1/group/join"), json=body, ssl=self._ssl()) as response:
            data = await response.json(content_type=None)
            if response.status != 200:
                log.warning("entrada em outro computador recusada: %s", data.get("error"))
                return None
        saved = {"device_id": data["device_id"], "token": data["token"]}
        self.peers.credentials.set(self.member.id, saved)
        return saved

    async def _run(self) -> None:
        delay = RETRY_MIN
        async with aiohttp.ClientSession() as session:
            self.session = session
            while True:
                for address in self._addresses():
                    try:
                        await self._session(session, address)
                        delay = RETRY_MIN
                    except asyncio.CancelledError:
                        raise
                    except (aiohttp.ClientError, OSError, ValueError, KeyError, TimeoutError) as e:
                        log.debug("sem conexão com outro computador em %s: %s", address, e)
                    except Exception:
                        log.exception("falha na ligação com outro computador")
                await asyncio.sleep(delay)
                delay = min(delay * 2, RETRY_MAX)

    async def _session(self, session: aiohttp.ClientSession, address: str) -> None:
        cred = await self._credential(session, address)
        if cred is None:
            return
        headers = {"Authorization": f"Bearer {cred['device_id']}.{cred['token']}"}
        try:
            ws = await session.ws_connect(
                _url(address, "/v1/events", "wss"), headers=headers, ssl=self._ssl(), heartbeat=30,
                max_msg_size=protocol.MAX_MESSAGE_BYTES,
            )
        except aiohttp.WSServerHandshakeError as e:
            if e.status == 401:
                # The other computer forgot this one; ask again next time.
                self.peers.credentials.set(self.member.id, None)
            raise
        async with ws:
            await ws.send_str(protocol.build("hello", self.peers.hello()))
            # The other computer may not know this one's latest profile yet (it reached the group elsewhere).
            await ws.send_str(protocol.build("group.sync", self.peers.group.state.payload()))
            self.ws, self.address = ws, address
            self.cred = cred
            log.info("conectado ao computador %s", self.member.id[:8])
            try:
                await self.peers.connected(self.member.id)
                async for msg in ws:
                    if msg.type != aiohttp.WSMsgType.TEXT:
                        continue
                    try:
                        parsed = protocol.parse(msg.data)
                    except protocol.ProtocolError:
                        continue
                    await self.peers.inbound(self.member.id, parsed)
            finally:
                self.ws = None
                log.info("desconectado do computador %s (%s)", self.member.id[:8], ws.close_code)
                self.peers.disconnected(self.member.id)

    async def send(self, raw: str) -> bool:
        if not self.online:
            return False
        await self.ws.send_str(raw)
        return True

    async def upload(self, transfer_id: str, path: Path, size: int, report: Callable[[int], None]) -> str | None:
        async def chunks():
            sent = 0
            with open(path, "rb") as f:
                while chunk := await asyncio.to_thread(f.read, CHUNK):
                    sent += len(chunk)
                    report(sent)
                    yield chunk

        return await self._put(f"/v1/transfers/{transfer_id}/content", chunks(), size)

    async def upload_image(self, image: ClipboardImage) -> str | None:
        return await self._put(f"/v1/clipboard/{image.id}", image.data, len(image.data))

    async def _put(self, path: str, data, size: int) -> str | None:
        """None when the other computer confirmed size and hash, else the error code."""
        if not self.online:
            return "io_error"
        headers = {"Authorization": f"Bearer {self.cred['device_id']}.{self.cred['token']}", "Content-Length": str(size)}
        async with self.session.put(_url(self.address, path), data=data, headers=headers, ssl=self._ssl()) as response:
            if response.status == 204:
                return None
            data = await response.json(content_type=None)
            return data.get("error", "io_error")

    async def close(self) -> None:
        self._task.cancel()
        try:
            await self._task
        except (asyncio.CancelledError, Exception):
            pass


class Peers:
    """Keeps one outgoing link to every other computer of the group, following the group as it changes."""

    def __init__(self, root: Path, group: Group, name: Callable[[], str], hello: Callable[[], dict],
                 inbound: Inbound, connected: Callable[[str], Awaitable[None]], disconnected: Callable[[str], None]):
        self.group = group
        self.name = name
        self.hello = hello
        self.inbound = inbound
        self.connected = connected
        self.disconnected = disconnected
        self.credentials = Credentials(root / "peers.json")
        self._links: dict[str, Link] = {}

    def link(self, member: str) -> Link | None:
        return self._links.get(member)

    async def broadcast(self, raw: str) -> None:
        for link in self._links.values():
            await link.send(raw)

    async def update(self) -> None:
        wanted = {m.id: m for m in self.group.computers()} if self.group.id else {}
        for member in list(self._links):
            if member not in wanted:
                await self._links.pop(member).close()
        for member in self.credentials.members():
            if member not in wanted:
                self.credentials.set(member, None)
        for member, record in wanted.items():
            current = self._links.get(member)
            if current is not None and current.member.pin == record.pin:
                continue
            if current is not None:
                await current.close()
            self._links[member] = Link(self, record)

    async def close(self) -> None:
        links = list(self._links.values())
        self._links.clear()
        await asyncio.gather(*(link.close() for link in links))
