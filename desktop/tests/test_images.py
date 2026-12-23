import asyncio
import hashlib
import os
import subprocess
import sys
from pathlib import Path

import aiohttp
import pytest
from yarl import URL

from duplex_service import protocol
from duplex_service.group import Member, now_ms
from helpers import connected, paired, receive, run, running
from test_group import Phone
from test_peers import phone_joins, until

PNG = protocol.PNG_SIGNATURE + b"x" * 700_000


async def link_up(a, port_a, b, port_b):
    phone = Phone()
    state = await phone_joins(a, port_a, phone)
    group_id = a.hub.group.id
    cred = await paired(b, port_b)
    async with connected(port_b, cred) as ws:
        await ws.send_str(protocol.build("hello", {"name": "Pixel", "capabilities": ["group"], "key": phone.public, "group": group_id}))
        await receive(ws)
        signer = b.hub.group.signer
        draft = Member(signer.id, "computer", signer.key, signer.pin, phone.id, now_ms(), "")
        admission = Member(**{**draft.__dict__, "sig": phone.sign(draft.text(group_id))})
        await ws.send_str(protocol.build("group.sync", state | {"members": state["members"] + [admission.to_dict()]}))
        await receive(ws)
    await until("computadores ligados", lambda: all(
        any(v.connected and s.hub.computer_member(v.device.id) for v in s.hub.devices()) for s in (a, b)
    ))


def test_image_goes_between_computers_only_with_both_switches_and_never_comes_back(tmp_path):
    async def scenario():
        async with running(tmp_path, label="a", group=True, name="Casa") as (a, port_a), \
                running(tmp_path, label="b", group=True, name="Notebook") as (b, port_b):
            await link_up(a, port_a, b, port_b)
            assert not a.hub.wants_images()
            assert not await a.hub.send_clipboard_image("image/png", PNG)

            a.hub.set_clipboard_images(True)
            assert await a.hub.send_clipboard_image("image/png", PNG)
            await until("recusa do outro computador", lambda: not a.hub._tasks)
            assert b.hub.placed_image is None

            b.hub.set_clipboard_images(True)
            assert await a.hub.send_clipboard_image("image/png", PNG)
            await until("imagem no outro computador", lambda: b.hub.placed_image is not None)
            assert b.hub.placed_image.data == PNG
            # The Shell extension over there sees a new image on the clipboard and offers it.
            assert not await b.hub.send_clipboard_image("image/png", PNG)
            # Copying something else and then that image again is a copy made there.
            await b.hub.send_clipboard("outra coisa")
            assert await b.hub.send_clipboard_image("image/png", PNG)
            await until("imagem de volta por escolha", lambda: a.hub.placed_image is not None)
            assert a.store.transfers() == [] and b.store.transfers() == []

    run(scenario())


async def fetch(port, cred, image_id):
    url = URL.build(scheme="https", host="127.0.0.1", port=port, path=f"/v1/clipboard/{image_id}")
    headers = {"Authorization": f"Bearer {cred.device_id}.{cred.token}"}
    async with aiohttp.ClientSession() as session:
        async with session.get(url, headers=headers, ssl=aiohttp.Fingerprint(cred.fingerprint)) as response:
            return response.status, await response.read()


def hello(*caps):
    return protocol.build("hello", {"name": "Pixel", "capabilities": list(caps)})


def test_phone_downloads_the_image_only_if_it_asked_for_images(tmp_path):
    async def scenario():
        async with running(tmp_path) as (server, port):
            asked, other = await paired(server, port), await paired(server, port, "Outro")
            async with connected(port, other) as ws:
                await ws.send_str(hello("clipboard"))
                await receive(ws)
                assert not server.hub.wants_images()
            async with connected(port, asked) as ws:
                await ws.send_str(hello("clipboard_image"))
                await receive(ws)
            # Copied with the screen off: waits for the phone, and again until it has been downloaded.
            assert await server.hub.send_clipboard_image("image/png", PNG)
            for _ in range(2):
                async with connected(port, asked) as ws:
                    await ws.send_str(hello("clipboard_image"))
                    await receive(ws)
                    offer = await receive(ws)
            assert offer.type == "clipboard.image"
            assert offer.payload["sha256"] == hashlib.sha256(PNG).hexdigest()
            image_id = offer.payload["image_id"]
            assert (await fetch(port, other, image_id))[0] == 404
            assert await fetch(port, asked, image_id) == (200, PNG)
            async with connected(port, asked) as ws:
                await ws.send_str(hello("clipboard_image"))
                await receive(ws)
                with pytest.raises(asyncio.TimeoutError):
                    await asyncio.wait_for(ws.receive(), 0.3)
                # Turning the switch off on the phone says hello again without the capability.
                await ws.send_str(hello("clipboard"))
                await receive(ws)
                assert not server.hub.wants_images()

    run(scenario())


def test_a_phone_cannot_push_an_image_message(tmp_path):
    async def scenario():
        async with running(tmp_path) as (server, port):
            server.hub.set_clipboard_images(True)
            cred = await paired(server, port)
            async with connected(port, cred) as ws:
                payload = {"image_id": "c1f0a7de-3b52-4c68-9d1e-5a7b8c9d0e1f", "size": 3, "sha256": "ab" * 32, "mime": "image/png"}
                await ws.send_str(protocol.build("clipboard.image", payload))
                assert (await receive(ws)).payload["code"] == "disabled"

    run(scenario())


def test_only_real_images_are_accepted(tmp_path):
    async def scenario():
        async with running(tmp_path) as (server, _port):
            for mime, data in (
                ("image/png", b"texto"), ("image/svg+xml", b"<svg/>"), ("image/jpeg", PNG),
                ("image/png", protocol.PNG_SIGNATURE + b"x" * protocol.MAX_IMAGE_SIZE),
            ):
                with pytest.raises(protocol.ProtocolError):
                    await server.hub.send_clipboard_image(mime, data)

    run(scenario())


CONVERSION = """
import asyncio, gi
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf
from duplex_service.images import as_png
pixbuf = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 40, 30)
pixbuf.fill(0x336699FF)
_ok, jpeg = pixbuf.save_to_bufferv("jpeg", [], [])
assert asyncio.run(as_png(bytes(jpeg))).startswith(b"\\x89PNG")
assert asyncio.run(as_png(b"\\xff\\xd8\\xff" + b"lixo" * 50)) is None
"""


def test_jpeg_becomes_png_for_pasting_and_garbage_is_dropped():
    # GdkPixbuf's decoder opens the session bus, and Gio.TestDBus in other tests waits 30 s for that to go away.
    env = os.environ | {"PYTHONPATH": str(Path(__file__).parents[1])}
    result = subprocess.run([sys.executable, "-c", CONVERSION], env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
