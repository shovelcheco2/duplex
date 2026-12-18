import asyncio
import contextlib

import aiohttp
import pytest
from yarl import URL

from duplex_service import client, protocol
from duplex_service.identity import load_or_create
from duplex_service.pairing import PairingInfo, b64encode
from duplex_service.server import WS_CLOSE_REVOKED, DuplexServer, bind, start
from duplex_service.store import DeviceStore


class Approver:
    def __init__(self, answer=True):
        self.answer = answer
        self.calls = []

    async def __call__(self, name, address):
        self.calls.append(name)
        return self.answer


@contextlib.asynccontextmanager
async def running(tmp_path, approver=None, label="a"):
    identity = load_or_create(tmp_path / label / "identity")
    store = DeviceStore(tmp_path / label / "devices.db")
    server = DuplexServer(identity, store, approver or Approver(), "Desktop")
    sock = bind("127.0.0.1", 0)
    port = sock.getsockname()[1]
    runner = await start(server, sock)
    try:
        yield server, port
    finally:
        await runner.cleanup()
        store.close()


def info_for(server, port, secret=None):
    window = server.open_pairing()
    return PairingInfo("127.0.0.1", port, server.identity.fingerprint, secret or window.secret, "Desktop")


def run(coro):
    return asyncio.run(coro)


def test_pair_then_ping(tmp_path):
    async def scenario():
        approver = Approver()
        async with running(tmp_path, approver) as (server, port):
            cred = await client.pair(info_for(server, port), "Pixel")
            name, elapsed = await client.ping(cred, "Pixel")
            assert approver.calls == ["Pixel"]
            assert name == "Desktop" and elapsed >= 0
            assert server.store.list()[0].last_seen is not None

    run(scenario())


def test_wrong_certificate_aborts_before_sending_secret(tmp_path):
    async def scenario():
        async with running(tmp_path, label="real") as (real, _):
            async with running(tmp_path, label="impostor") as (impostor, port):
                window = impostor.open_pairing()
                info = PairingInfo("127.0.0.1", port, real.identity.fingerprint, window.secret, "Desktop")
                with pytest.raises(client.ClientError, match="não confere"):
                    await client.pair(info, "Pixel")
                assert window.is_open, "the impostor must never receive the secret"

    run(scenario())


def test_wrong_secret_is_refused(tmp_path):
    async def scenario():
        async with running(tmp_path) as (server, port):
            with pytest.raises(client.ClientError, match="pairing_invalid"):
                await client.pair(info_for(server, port, secret=b"x" * 32), "Pixel")

    run(scenario())


def test_secret_is_single_use(tmp_path):
    async def scenario():
        async with running(tmp_path) as (server, port):
            info = info_for(server, port)
            await client.pair(info, "Pixel")
            with pytest.raises(client.ClientError, match="pairing_closed"):
                await client.pair(info, "Outro")
            assert len(server.store.list()) == 1

    run(scenario())


def test_expired_window_is_refused(tmp_path):
    async def scenario():
        async with running(tmp_path) as (server, port):
            window = server.open_pairing(ttl=0)
            info = PairingInfo("127.0.0.1", port, server.identity.fingerprint, window.secret, "Desktop")
            with pytest.raises(client.ClientError, match="pairing_closed"):
                await client.pair(info, "Pixel")

    run(scenario())


def test_rejected_on_computer_stores_nothing(tmp_path):
    async def scenario():
        async with running(tmp_path, Approver(answer=False)) as (server, port):
            with pytest.raises(client.ClientError, match="rejected"):
                await client.pair(info_for(server, port), "Pixel")
            assert server.store.list() == []

    run(scenario())


async def _events_status(port, fingerprint, headers):
    url = URL.build(scheme="https", host="127.0.0.1", port=port, path="/v1/events")
    async with aiohttp.ClientSession() as session:
        with pytest.raises(aiohttp.WSServerHandshakeError) as info:
            await session.ws_connect(url, headers=headers, ssl=aiohttp.Fingerprint(fingerprint))
    return info.value.status


@pytest.mark.parametrize(
    "header",
    [None, "Bearer", "Bearer abc.def", "Basic 00000000-0000-4000-8000-000000000000.x"],
)
def test_events_require_credential(tmp_path, header):
    async def scenario():
        async with running(tmp_path) as (server, port):
            headers = {"Authorization": header} if header else {}
            assert await _events_status(port, server.identity.fingerprint, headers) == 401

    run(scenario())


def test_revoked_device_is_refused_and_disconnected(tmp_path):
    async def scenario():
        async with running(tmp_path) as (server, port):
            cred = await client.pair(info_for(server, port), "Pixel")
            url = URL.build(scheme="https", host="127.0.0.1", port=port, path="/v1/events")
            headers = {"Authorization": f"Bearer {cred.device_id}.{cred.token}"}
            async with aiohttp.ClientSession() as session:
                ws = await session.ws_connect(url, headers=headers, ssl=aiohttp.Fingerprint(cred.fingerprint))
                server.store.remove(cred.device_id)
                await ws.send_str(protocol.build("ping", {}))
                msg = await ws.receive()
                assert msg.type == aiohttp.WSMsgType.CLOSE and msg.data == WS_CLOSE_REVOKED
            assert await _events_status(port, cred.fingerprint, headers) == 401

    run(scenario())


def test_invalid_message_gets_error_and_session_survives(tmp_path):
    async def scenario():
        async with running(tmp_path) as (server, port):
            cred = await client.pair(info_for(server, port), "Pixel")
            url = URL.build(scheme="https", host="127.0.0.1", port=port, path="/v1/events")
            headers = {"Authorization": f"Bearer {cred.device_id}.{cred.token}"}
            async with aiohttp.ClientSession() as session:
                async with session.ws_connect(url, headers=headers, ssl=aiohttp.Fingerprint(cred.fingerprint)) as ws:
                    await ws.send_str('{"v":1,"type":"run.command","id":"0b5d8e3a-1f2c-4a6b-8c9d-0e1f2a3b4c5d","payload":{}}')
                    error = protocol.parse((await ws.receive()).data)
                    assert error.type == "error" and error.payload["code"] == "unsupported_type"
                    ping = protocol.build("ping", {})
                    await ws.send_str(ping)
                    assert protocol.parse((await ws.receive()).data).type == "pong"

    run(scenario())


def test_oversized_frame_closes_session(tmp_path):
    async def scenario():
        async with running(tmp_path) as (server, port):
            cred = await client.pair(info_for(server, port), "Pixel")
            url = URL.build(scheme="https", host="127.0.0.1", port=port, path="/v1/events")
            headers = {"Authorization": f"Bearer {cred.device_id}.{cred.token}"}
            async with aiohttp.ClientSession() as session:
                async with session.ws_connect(url, headers=headers, ssl=aiohttp.Fingerprint(cred.fingerprint)) as ws:
                    await ws.send_str("x" * (protocol.MAX_MESSAGE_BYTES + 1))
                    msg = await ws.receive()
                    assert msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED)

    run(scenario())


def test_pair_rejects_malformed_body(tmp_path):
    async def scenario():
        async with running(tmp_path) as (server, port):
            window = server.open_pairing()
            url = URL.build(scheme="https", host="127.0.0.1", port=port, path="/v1/pair")
            pin = aiohttp.Fingerprint(server.identity.fingerprint)
            async with aiohttp.ClientSession() as session:
                for body in ({"v": 1, "secret": b64encode(window.secret)}, {"v": 1, "device_name": "a\nb"}, {"v": True, "secret": b64encode(window.secret), "device_name": "Pixel"}):
                    async with session.post(url, json=body, ssl=pin) as resp:
                        assert resp.status == 400
                async with session.post(url, data=b"x" * 10000, ssl=pin) as resp:
                    assert resp.status in (400, 413)
            assert window.is_open

    run(scenario())
