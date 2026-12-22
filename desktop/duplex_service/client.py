import json
import time
from dataclasses import asdict, dataclass

import aiohttp
from yarl import URL

from . import protocol
from .pairing import PairingInfo, b64decode, b64encode
from .server import APPROVAL_TIMEOUT


class ClientError(Exception):
    pass


@dataclass(frozen=True)
class Credential:
    host: str
    port: int
    fingerprint: bytes
    device_id: str
    token: str
    server_name: str

    def to_json(self) -> str:
        data = asdict(self) | {"fingerprint": b64encode(self.fingerprint)}
        return json.dumps(data, indent=2)

    @classmethod
    def from_json(cls, text: str) -> "Credential":
        data = json.loads(text)
        data["fingerprint"] = b64decode(data["fingerprint"])
        return cls(**data)


def _url(host: str, port: int, path: str) -> URL:
    return URL.build(scheme="https", host=host, port=port, path=path)


# aiohttp checks the certificate fingerprint right after the TLS handshake and
# aborts before any request byte is written, so the secret never reaches an
# impostor. This replaces CA validation, which a self-signed peer cannot pass.
def _pin(fingerprint: bytes) -> aiohttp.Fingerprint:
    return aiohttp.Fingerprint(fingerprint)


async def pair(info: PairingInfo, device_name: str) -> Credential:
    timeout = aiohttp.ClientTimeout(total=APPROVAL_TIMEOUT + 30)
    body = {"v": protocol.VERSION, "secret": b64encode(info.secret), "device_name": device_name}
    async with aiohttp.ClientSession(timeout=timeout) as session:
        try:
            async with session.post(
                _url(info.host, info.port, "/v1/pair"), json=body, ssl=_pin(info.fingerprint)
            ) as resp:
                data = await resp.json(content_type=None)
        except aiohttp.ServerFingerprintMismatch:
            raise ClientError("certificado do computador não confere com o código de pareamento") from None
    if resp.status != 200:
        raise ClientError(f"pareamento recusado: {data.get('error')}")
    return Credential(info.host, info.port, info.fingerprint, data["device_id"], data["token"], data["server_name"])


# The computer may push presence or group.sync around the hello; a ping only waits for its answers.
async def _expect(ws, kind: str) -> protocol.Message:
    while True:
        msg = await _receive(ws)
        if msg.type in (kind, "error") or msg.type not in ("presence", "group.sync", "device.status"):
            return msg


async def _receive(ws: aiohttp.ClientWebSocketResponse) -> protocol.Message:
    msg = await ws.receive()
    if msg.type != aiohttp.WSMsgType.TEXT:
        raise ClientError(f"conexão encerrada ({ws.close_code})")
    return protocol.parse(msg.data)


async def ping(cred: Credential, device_name: str) -> tuple[str, float]:
    headers = {"Authorization": f"Bearer {cred.device_id}.{cred.token}"}
    timeout = aiohttp.ClientTimeout(total=15)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        try:
            ws = await session.ws_connect(
                _url(cred.host, cred.port, "/v1/events"), headers=headers, ssl=_pin(cred.fingerprint)
            )
        except aiohttp.ServerFingerprintMismatch:
            raise ClientError("certificado do computador mudou; pareie de novo") from None
        except aiohttp.WSServerHandshakeError as e:
            raise ClientError(f"conexão recusada (HTTP {e.status})") from None
        async with ws:
            await ws.send_str(
                protocol.build("hello", {"name": device_name, "capabilities": list(protocol.CAPABILITIES)})
            )
            hello = await _expect(ws, "hello")
            if hello.type != "hello":
                raise ClientError(f"resposta inesperada: {hello.type}")
            ping_msg = protocol.build("ping", {})
            ping_id = json.loads(ping_msg)["id"]
            started = time.perf_counter()
            await ws.send_str(ping_msg)
            pong = await _expect(ws, "pong")
            elapsed = time.perf_counter() - started
            if pong.type != "pong" or pong.payload["re"] != ping_id:
                raise ClientError(f"resposta inesperada: {pong.type}")
            return hello.payload["name"], elapsed
