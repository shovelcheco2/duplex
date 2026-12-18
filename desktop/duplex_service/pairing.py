import base64
import binascii
import hmac
import ipaddress
import secrets
import time
from dataclasses import dataclass
from urllib.parse import parse_qs, urlencode, urlsplit

from .protocol import VERSION, valid_name

PAIRING_TTL = 120.0
MAX_FAILURES = 5
SECRET_BYTES = 32


def b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def b64decode(text: str) -> bytes:
    if not isinstance(text, str) or not text.isascii():
        raise ValueError("not base64url")
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except binascii.Error as e:
        raise ValueError("not base64url") from e


class PairingError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class PairingWindow:
    def __init__(self, ttl: float = PAIRING_TTL, clock=time.monotonic):
        self.secret = secrets.token_bytes(SECRET_BYTES)
        self._clock = clock
        self._expires = clock() + ttl
        self._failures = 0
        self._used = False

    @property
    def remaining(self) -> float:
        return max(0.0, self._expires - self._clock())

    @property
    def is_open(self) -> bool:
        return not self._used and self._failures < MAX_FAILURES and self._clock() < self._expires

    def claim(self, presented: object) -> None:
        if not self.is_open:
            raise PairingError("pairing_closed")
        try:
            candidate = b64decode(presented)
        except ValueError:
            candidate = b""
        if not hmac.compare_digest(candidate, self.secret):
            self._failures += 1
            raise PairingError("pairing_invalid")
        self._used = True


@dataclass(frozen=True)
class PairingInfo:
    host: str
    port: int
    fingerprint: bytes
    secret: bytes
    name: str


def build_uri(info: PairingInfo) -> str:
    query = urlencode(
        {
            "v": VERSION,
            "host": info.host,
            "port": info.port,
            "fp": b64encode(info.fingerprint),
            "s": b64encode(info.secret),
            "name": info.name,
        }
    )
    return f"duplex://pair?{query}"


def parse_uri(uri: str) -> PairingInfo:
    parts = urlsplit(uri)
    if parts.scheme != "duplex" or parts.netloc != "pair":
        raise ValueError("não é um código de pareamento do Duplex")
    fields = {k: v[0] for k, v in parse_qs(parts.query, strict_parsing=True).items() if len(v) == 1}
    if fields.get("v") != str(VERSION):
        raise ValueError("versão de pareamento não suportada")
    host = str(ipaddress.ip_address(fields.get("host", "")))
    port = int(fields.get("port", ""))
    if not 0 < port < 65536:
        raise ValueError("porta inválida")
    fingerprint = b64decode(fields.get("fp", ""))
    secret = b64decode(fields.get("s", ""))
    if len(fingerprint) != 32 or len(secret) != SECRET_BYTES:
        raise ValueError("código de pareamento corrompido")
    name = fields.get("name", "")
    if not valid_name(name):
        raise ValueError("nome inválido")
    return PairingInfo(host, port, fingerprint, secret, name)
