import json
import uuid
from dataclasses import dataclass

VERSION = 1
MAX_MESSAGE_BYTES = 64 * 1024
MAX_NAME_LENGTH = 64
CAPABILITIES = ("ping",)

_ENVELOPE_KEYS = {"v", "type", "id", "payload"}


class ProtocolError(Exception):
    def __init__(self, code: str, message_id: str | None = None):
        super().__init__(code)
        self.code = code
        self.message_id = message_id


@dataclass(frozen=True)
class Message:
    type: str
    id: str
    payload: dict


def is_uuid(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        return str(uuid.UUID(value)) == value
    except ValueError:
        return False


def valid_name(value: object) -> bool:
    return (
        isinstance(value, str)
        and 0 < len(value) <= MAX_NAME_LENGTH
        and value == value.strip()
        and value.isprintable()
    )


def _check_hello(payload: dict) -> bool:
    caps = payload.get("capabilities")
    return (
        payload.keys() == {"name", "capabilities"}
        and valid_name(payload["name"])
        and isinstance(caps, list)
        and len(caps) <= 32
        and all(isinstance(c, str) and 0 < len(c) <= 32 for c in caps)
    )


def _check_reply(payload: dict) -> bool:
    return payload.keys() == {"re"} and is_uuid(payload["re"])


def _check_error(payload: dict) -> bool:
    if not payload.keys() <= {"code", "re"} or "code" not in payload:
        return False
    code = payload["code"]
    if not (isinstance(code, str) and 0 < len(code) <= 64):
        return False
    return "re" not in payload or is_uuid(payload["re"])


_PAYLOAD_CHECKS = {
    "hello": _check_hello,
    "ping": lambda p: p == {},
    "pong": _check_reply,
    "error": _check_error,
}


def parse(raw: str) -> Message:
    if len(raw.encode()) > MAX_MESSAGE_BYTES:
        raise ProtocolError("too_large")
    try:
        obj = json.loads(raw)
    except ValueError:
        raise ProtocolError("bad_message") from None
    if not isinstance(obj, dict) or obj.keys() != _ENVELOPE_KEYS:
        raise ProtocolError("bad_message")
    message_id = obj["id"] if is_uuid(obj["id"]) else None
    if message_id is None:
        raise ProtocolError("bad_message")
    version = obj["v"]
    if type(version) is not int or version != VERSION:
        raise ProtocolError("unsupported_version", message_id)
    kind = obj["type"]
    if not isinstance(kind, str):
        raise ProtocolError("bad_message", message_id)
    check = _PAYLOAD_CHECKS.get(kind)
    if check is None:
        raise ProtocolError("unsupported_type", message_id)
    payload = obj["payload"]
    if not isinstance(payload, dict) or not check(payload):
        raise ProtocolError("bad_payload", message_id)
    return Message(kind, message_id, payload)


def build(kind: str, payload: dict, message_id: str | None = None) -> str:
    return json.dumps(
        {"v": VERSION, "type": kind, "id": message_id or str(uuid.uuid4()), "payload": payload},
        ensure_ascii=False,
        separators=(",", ":"),
    )
