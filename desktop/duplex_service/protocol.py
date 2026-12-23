import base64
import binascii
import ipaddress
import json
import re
import unicodedata
import uuid
from dataclasses import dataclass
from urllib.parse import urlsplit

VERSION = 1
MAX_MESSAGE_BYTES = 64 * 1024
MAX_NAME_LENGTH = 64
CAPABILITIES = ("ping", "status", "text", "link", "transfer", "clipboard", "open", "history", "battery_alert", "notifications", "group", "presence", "relay")
MAX_TEXT_LENGTH = 16_000
MAX_URL_LENGTH = 2048
MAX_FILE_SIZE = 1 << 40
MAX_HISTORY_IDS = 1000
MAX_ICON_LENGTH = 40_000
MAX_IMAGE_SIZE = 20 * 1024 * 1024
IMAGE_MIMES = frozenset({"image/png", "image/jpeg"})
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
REJECT_REASONS = frozenset({"declined", "too_large", "no_space", "expired", "busy"})
RESULT_CODES = frozenset({"bad_hash", "bad_size", "io_error", "cancelled"})
BATTERY_ALERTS = frozenset({"low", "full"})

_SHA256 = re.compile(r"[0-9a-f]{64}")
_ID = re.compile(r"[A-Za-z0-9_-]{43}")
_B64 = re.compile(r"(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?")
_ADDRESS = re.compile(r"(?:\d{1,3}(?:\.\d{1,3}){3}|\[[0-9A-Fa-f:.]+\]):\d{1,5}")
_MIME = re.compile(r"[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*/[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*")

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


def _is_int(value: object, low: int, high: int) -> bool:
    return type(value) is int and low <= value <= high


def _utf8_length(value: str) -> int | None:
    try:
        return len(value.encode())
    except UnicodeEncodeError:
        return None


def valid_file_name(value: object) -> bool:
    if not isinstance(value, str) or value in (".", ".."):
        return False
    size = _utf8_length(value)
    return size is not None and 0 < size <= 255 and not any(c in "/\\" or not c.isprintable() for c in value)


def valid_url(value: object) -> bool:
    if not isinstance(value, str) or not 0 < len(value) <= MAX_URL_LENGTH:
        return False
    if any(c.isspace() or not c.isprintable() for c in value):
        return False
    try:
        parts = urlsplit(value)
    except ValueError:
        return False
    return parts.scheme in ("http", "https") and bool(parts.hostname)


def _check_status(payload: dict) -> bool:
    return (
        payload.keys() - {"alert", "urgent"} == {"battery", "charging"}
        and payload.get("alert", "low") in BATTERY_ALERTS
        and ("urgent" not in payload or ("alert" in payload and isinstance(payload["urgent"], bool)))
        and _is_int(payload["battery"], 0, 100)
        and type(payload["charging"]) is bool
    )


def valid_text(value: object) -> bool:
    return isinstance(value, str) and 0 < len(value) <= MAX_TEXT_LENGTH and _utf8_length(value) is not None


def _route(payload: dict) -> bool:
    """Phone to phone through a computer: "to" from the phone, "from" from the computer, never both."""
    to, sender = payload.get("to"), payload.get("from")
    return (
        not ("to" in payload and "from" in payload)
        and ("to" not in payload or _member_id(to))
        and ("from" not in payload or _member_id(sender))
    )


def _check_text(payload: dict) -> bool:
    return payload.keys() == {"text"} and valid_text(payload["text"])


def _check_text_offer(payload: dict) -> bool:
    return payload.keys() - {"to", "from"} == {"text"} and valid_text(payload["text"]) and _route(payload)


def _open_flag(payload: dict) -> bool:
    return type(payload.get("open", False)) is bool


def _check_link(payload: dict) -> bool:
    return (
        payload.keys() - {"open", "to", "from"} == {"url"} and valid_url(payload["url"]) and _open_flag(payload)
        and _route(payload) and not ("open" in payload and "to" in payload)
    )


def _check_offer(payload: dict) -> bool:
    mime = payload.get("mime")
    sha = payload.get("sha256")
    return (
        payload.keys() - {"open"} == {"transfer_id", "name", "size", "sha256", "mime"}
        and _open_flag(payload)
        and is_uuid(payload["transfer_id"])
        and valid_file_name(payload["name"])
        and _is_int(payload["size"], 0, MAX_FILE_SIZE)
        and isinstance(sha, str)
        and _SHA256.fullmatch(sha) is not None
        and isinstance(mime, str)
        and len(mime) <= 127
        and _MIME.fullmatch(mime) is not None
    )


def _check_image(payload: dict) -> bool:
    sha = payload.get("sha256")
    return (
        payload.keys() == {"image_id", "size", "sha256", "mime"}
        and is_uuid(payload["image_id"])
        and _is_int(payload["size"], 1, MAX_IMAGE_SIZE)
        and isinstance(sha, str)
        and _SHA256.fullmatch(sha) is not None
        and isinstance(payload["mime"], str)
        and payload["mime"] in IMAGE_MIMES
    )


def _check_history_delete(payload: dict) -> bool:
    ids = payload.get("ids")
    return (
        payload.keys() == {"ids"}
        and isinstance(ids, list)
        and 0 < len(ids) <= MAX_HISTORY_IDS
        and all(is_uuid(i) for i in ids)
        and len(set(ids)) == len(ids)
    )


def _check_transfer_ref(payload: dict) -> bool:
    return payload.keys() == {"transfer_id"} and is_uuid(payload["transfer_id"])


def _check_reject(payload: dict) -> bool:
    return (
        payload.keys() == {"transfer_id", "reason"}
        and is_uuid(payload["transfer_id"])
        and payload["reason"] in REJECT_REASONS
    )


def _check_result(payload: dict) -> bool:
    keys = payload.keys()
    if not ({"transfer_id", "ok"} <= keys <= {"transfer_id", "ok", "code"}):
        return False
    if not is_uuid(payload["transfer_id"]) or type(payload["ok"]) is not bool:
        return False
    if payload["ok"]:
        return "code" not in keys
    return payload.get("code") in RESULT_CODES


def _member_id(value: object) -> bool:
    return isinstance(value, str) and _ID.fullmatch(value) is not None


def _b64(value: object, limit: int) -> bool:
    return isinstance(value, str) and 0 < len(value) <= limit and _B64.fullmatch(value) is not None


def _timestamp(value: object) -> bool:
    return type(value) is int and 0 <= value < 1 << 53


def _address(value: object) -> bool:
    if not isinstance(value, str) or _ADDRESS.fullmatch(value) is None:
        return False
    host, _, port = value.rpartition(":")
    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False
    return 0 < int(port) < 65536


def _check_member(m: object) -> bool:
    if not isinstance(m, dict):
        return False
    computer = m.get("kind") == "computer"
    return (
        m.keys() == {"id", "kind", "key", "by", "at", "sig"} | ({"pin"} if computer else set())
        and m["kind"] in ("phone", "computer")
        and _member_id(m["id"]) and _member_id(m["by"]) and (not computer or _member_id(m["pin"]))
        and _b64(m["key"], 256) and _b64(m["sig"], 128) and _timestamp(m["at"])
    )


def _check_profile(p: object) -> bool:
    return (
        isinstance(p, dict)
        and p.keys() == {"id", "name", "addresses", "at", "sig"}
        and _member_id(p["id"]) and valid_name(p["name"]) and _timestamp(p["at"]) and _b64(p["sig"], 128)
        and isinstance(p["addresses"], list) and len(p["addresses"]) <= 4
        and len(set(p["addresses"])) == len(p["addresses"]) and all(_address(a) for a in p["addresses"])
    )


def _check_removal(r: object) -> bool:
    return (
        isinstance(r, dict) and r.keys() == {"id", "by", "at", "sig"}
        and _member_id(r["id"]) and _member_id(r["by"]) and _timestamp(r["at"]) and _b64(r["sig"], 128)
    )


def check_group_sync(payload: object) -> bool:
    return (
        isinstance(payload, dict)
        and payload.keys() == {"group", "members", "profiles", "removals"}
        and _member_id(payload["group"])
        and isinstance(payload["members"], list) and len(payload["members"]) <= 32
        and isinstance(payload["profiles"], list) and len(payload["profiles"]) <= 32
        and isinstance(payload["removals"], list) and len(payload["removals"]) <= 64
        and all(_check_member(m) for m in payload["members"])
        and all(_check_profile(p) for p in payload["profiles"])
        and all(_check_removal(r) for r in payload["removals"])
    )


def check_join(body: dict) -> bool:
    return (
        _member_id(body.get("group")) and _member_id(body.get("member"))
        and _timestamp(body.get("at")) and _b64(body.get("sig"), 128)
    )


def _check_hello(payload: dict) -> bool:
    caps = payload.get("capabilities")
    return (
        payload.keys() - {"key", "group"} == {"name", "capabilities"}
        and ("key" not in payload or _b64(payload["key"], 256))
        and ("group" not in payload or _member_id(payload["group"]))
        and valid_name(payload["name"])
        and isinstance(caps, list)
        and len(caps) <= 32
        and all(isinstance(c, str) and 0 < len(c) <= 32 for c in caps)
    )


# Looser than valid_name: app names and titles carry emoji joined by format characters.
def _line(value: object, limit: int) -> bool:
    return (
        isinstance(value, str)
        and 0 < len(value) <= limit
        and _utf8_length(value) is not None
        and not any(unicodedata.category(c) in ("Cc", "Zl", "Zp") for c in value)
    )


def _png(value: object) -> bool:
    if not isinstance(value, str) or not 0 < len(value) <= MAX_ICON_LENGTH:
        return False
    try:
        return base64.b64decode(value, validate=True).startswith(PNG_SIGNATURE)
    except binascii.Error:
        return False


def _body(value: object, limit: int) -> bool:
    return isinstance(value, str) and 0 < len(value) <= limit and _utf8_length(value) is not None


def _check_notification(payload: dict) -> bool:
    actions = payload.get("actions")
    return (
        payload.keys() - {"title", "text", "icon"} == {"key", "app", "urgent", "actions"}
        and ("icon" not in payload or _png(payload["icon"]))
        and is_uuid(payload["key"])
        and _line(payload["app"], 100)
        and ("title" not in payload or _line(payload["title"], 200))
        and ("text" not in payload or _body(payload["text"], 2000))
        and type(payload["urgent"]) is bool
        and isinstance(actions, list)
        and len(actions) <= 8
        and all(isinstance(a, str) and 0 < len(a) <= 32 for a in actions)
        and len(set(actions)) == len(actions)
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
    "ack": _check_reply,
    "error": _check_error,
    "device.status": _check_status,
    "text.offer": _check_text_offer,
    "link.offer": _check_link,
    "clipboard.set": _check_text,
    "clipboard.image": _check_image,
    "transfer.offer": _check_offer,
    "history.delete": _check_history_delete,
    "transfer.accept": _check_transfer_ref,
    "transfer.reject": _check_reject,
    "transfer.cancel": _check_transfer_ref,
    "transfer.result": _check_result,
    "notification.posted": _check_notification,
    "notification.removed": lambda p: p.keys() == {"key"} and is_uuid(p["key"]),
    "group.sync": check_group_sync,
    "presence": lambda p: p.keys() == {"active"} and isinstance(p["active"], bool),
    "notification.reply": lambda p: p.keys() == {"key", "text"} and is_uuid(p["key"]) and _body(p["text"], 2000),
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
