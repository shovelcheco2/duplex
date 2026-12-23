import asyncio
import hashlib
import logging
import uuid
from dataclasses import dataclass

from . import protocol

log = logging.getLogger("duplex")

SIGNATURES = {"image/png": protocol.PNG_SIGNATURE, "image/jpeg": b"\xff\xd8\xff"}
MAX_PIXELS = 50_000_000
MAX_PLACED = 64 * 1024 * 1024


@dataclass(frozen=True)
class ClipboardImage:
    id: str
    mime: str
    data: bytes
    sha256: str

    def offer(self) -> str:
        return protocol.build("clipboard.image", {
            "image_id": self.id, "size": len(self.data), "sha256": self.sha256, "mime": self.mime,
        })


def clipboard_image(mime: str, data: bytes) -> ClipboardImage:
    signature = SIGNATURES.get(mime)
    if signature is None or not data.startswith(signature) or len(data) > protocol.MAX_IMAGE_SIZE:
        raise protocol.ProtocolError("bad_payload")
    return ClipboardImage(str(uuid.uuid4()), mime, data, hashlib.sha256(data).hexdigest())


def _to_png(data: bytes) -> bytes | None:
    import gi

    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf, GLib

    too_big = False

    def prepared(loader, width, height):
        nonlocal too_big
        if width * height > MAX_PIXELS:
            too_big = True
            loader.set_size(1, 1)

    loader = GdkPixbuf.PixbufLoader()
    loader.connect("size-prepared", prepared)
    try:
        loader.write(data)
        loader.close()
        if too_big:
            return None
        ok, png = loader.get_pixbuf().apply_embedded_orientation().save_to_bufferv("png", ["compression"], ["1"])
    except GLib.Error as e:
        log.warning("imagem recebida não pôde ser lida: %s", e.message)
        return None
    return bytes(png) if ok and len(png) <= MAX_PLACED else None


async def as_png(data: bytes) -> bytes | None:
    """Many apps, browsers among them, only paste PNG."""
    if data.startswith(protocol.PNG_SIGNATURE):
        return data
    return await asyncio.to_thread(_to_png, data)
