import asyncio
import contextlib

import aiohttp
from yarl import URL

from duplex_service import client, protocol
from duplex_service.group import Group, Signer
from duplex_service.hub import Hub
from duplex_service.peers import Peers
from duplex_service.identity import load_or_create
from duplex_service.pairing import PairingInfo
from duplex_service.server import DuplexServer, bind, start
from duplex_service.store import DeviceStore


class Approver:
    def __init__(self, answer=True):
        self.answer = answer
        self.calls = []

    async def __call__(self, name, address):
        self.calls.append(name)
        return self.answer


@contextlib.asynccontextmanager
async def running(tmp_path, approver=None, label="a", group=False, name="Desktop"):
    identity = load_or_create(tmp_path / label / "identity")
    store = DeviceStore(tmp_path / label / "devices.db")
    # Never let a test write into the real Downloads or Pictures.
    for key in ("download_dir", "pictures_dir"):
        store.set_setting(key, str(tmp_path / label / key))
    store.set_setting("auto_accept", "0")
    shared = Group(tmp_path / label / "group.json", Signer(identity.key_path, identity.fingerprint)) if group else None
    hub = Hub(store, name, shared)
    server = DuplexServer(identity, hub, approver or Approver())
    sock = bind("127.0.0.1", 0)
    port = sock.getsockname()[1]
    if shared is not None:
        hub.addresses = lambda: [f"127.0.0.1:{port}"]
        hub.peers = Peers(
            tmp_path / label, shared, lambda: hub.name, hub._hello, hub.peer_message, hub.peer_connected,
            hub.peer_disconnected,
        )
    runner = await start(server, sock)
    try:
        yield server, port
    finally:
        if hub.peers is not None:
            await hub.peers.close()
        await hub.close_sessions()
        await runner.cleanup()
        store.close()


def info_for(server, port, secret=None):
    window = server.open_pairing()
    return PairingInfo("127.0.0.1", port, server.identity.fingerprint, secret or window.secret, "Desktop")


def run(coro):
    return asyncio.run(coro)


@contextlib.asynccontextmanager
async def connected(port, cred):
    url = URL.build(scheme="https", host="127.0.0.1", port=port, path="/v1/events")
    headers = {"Authorization": f"Bearer {cred.device_id}.{cred.token}"}
    async with aiohttp.ClientSession() as session:
        async with session.ws_connect(url, headers=headers, ssl=aiohttp.Fingerprint(cred.fingerprint)) as ws:
            yield ws


async def receive(ws, timeout=2):
    msg = await asyncio.wait_for(ws.receive(), timeout)
    assert msg.type == aiohttp.WSMsgType.TEXT, msg
    return protocol.parse(msg.data)


async def paired(server, port, name="Pixel"):
    return await client.pair(info_for(server, port), name)
