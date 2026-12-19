import asyncio
import hashlib
import os
import stat
import uuid

import aiohttp
import pytest
from helpers import connected, paired, receive, run, running
from yarl import URL

from duplex_service import protocol
from duplex_service.store import DeviceStore
from duplex_service.transfers import Transfers


def offer_for(data: bytes, name="foto.jpg", transfer_id=None, mime="image/jpeg"):
    payload = {
        "transfer_id": transfer_id or str(uuid.uuid4()),
        "name": name,
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "mime": mime,
    }
    return protocol.build("transfer.offer", payload), payload["transfer_id"]


def content_url(port, transfer_id):
    return URL.build(scheme="https", host="127.0.0.1", port=port, path=f"/v1/transfers/{transfer_id}/content")


def auth(cred):
    return {"Authorization": f"Bearer {cred.device_id}.{cred.token}"}


async def put(port, cred, transfer_id, data, headers=None):
    async with aiohttp.ClientSession() as session:
        async with session.put(
            content_url(port, transfer_id),
            data=data,
            headers=auth(cred) | (headers or {}),
            ssl=aiohttp.Fingerprint(cred.fingerprint),
        ) as resp:
            body = await resp.json() if resp.status != 204 else None
            return resp.status, body


async def get(port, cred, transfer_id):
    async with aiohttp.ClientSession() as session:
        async with session.get(
            content_url(port, transfer_id), headers=auth(cred), ssl=aiohttp.Fingerprint(cred.fingerprint)
        ) as resp:
            return resp.status, await resp.read()


async def offer_and_accept(server, ws, data, name="foto.jpg"):
    raw, transfer_id = offer_for(data, name)
    await ws.send_str(raw)
    assert (await receive(ws)).type == "ack"
    assert server.hub.transfers.get(transfer_id).state == "offered"
    await server.hub.transfers.accept(transfer_id)
    accept = await receive(ws)
    assert accept.type == "transfer.accept" and accept.payload["transfer_id"] == transfer_id
    return transfer_id


def downloads(server, tmp_path):
    target = tmp_path / "Baixados com espaço"
    target.mkdir(exist_ok=True)
    server.hub.set_download_dir(target)
    server.hub.store.set_setting("pictures_dir", str(target))
    return target


def test_upload_lands_with_hash_checked(tmp_path):
    async def scenario():
        async with running(tmp_path) as (server, port):
            target = downloads(server, tmp_path)
            cred = await paired(server, port)
            data = os.urandom(3 * 1024 * 1024 + 7)
            async with connected(port, cred) as ws:
                transfer_id = await offer_and_accept(server, ws, data, "Relatório ação.jpg")
                assert await put(port, cred, transfer_id, data) == (204, None)
            final = target / "Relatório ação.jpg"
            assert final.read_bytes() == data
            assert stat.S_IMODE(final.stat().st_mode) & 0o077 != 0o077
            assert [p.name for p in target.iterdir()] == [final.name]
            item = server.hub.transfers.get(transfer_id)
            assert (item.state, item.path, item.transferred) == ("done", str(final), len(data))
            assert server.store.transfers()[0].state == "done"

    run(scenario())


def test_existing_file_and_symlink_are_never_overwritten(tmp_path):
    async def scenario():
        async with running(tmp_path) as (server, port):
            target = downloads(server, tmp_path)
            outside = tmp_path / "fora.txt"
            outside.write_text("intocado")
            (target / "foto.jpg").symlink_to(outside)
            (target / "foto (1).jpg").write_text("antigo")
            cred = await paired(server, port)
            async with connected(port, cred) as ws:
                transfer_id = await offer_and_accept(server, ws, b"novo")
                assert (await put(port, cred, transfer_id, b"novo"))[0] == 204
            assert outside.read_text() == "intocado"
            assert (target / "foto (1).jpg").read_text() == "antigo"
            assert (target / "foto (2).jpg").read_bytes() == b"novo"

    run(scenario())


def test_bad_hash_and_bad_size_leave_nothing(tmp_path):
    async def scenario():
        async with running(tmp_path) as (server, port):
            target = downloads(server, tmp_path)
            cred = await paired(server, port)
            async with connected(port, cred) as ws:
                first = await offer_and_accept(server, ws, b"conteudo")
                assert await put(port, cred, first, b"CONTEUDO") == (422, {"v": 1, "error": "bad_hash"})
                second = await offer_and_accept(server, ws, b"conteudo")
                assert await put(port, cred, second, b"curto") == (400, {"v": 1, "error": "bad_size"})
            assert list(target.iterdir()) == []
            assert server.hub.transfers.get(first).state == "failed"
            assert server.hub.transfers.get(second).state == "accepted"

    run(scenario())


def test_content_route_authorization(tmp_path):
    async def scenario():
        async with running(tmp_path) as (server, port):
            downloads(server, tmp_path)
            cred = await paired(server, port)
            other = await paired(server, port, "Intruso")
            async with connected(port, cred) as ws:
                raw, transfer_id = offer_for(b"x")
                await ws.send_str(raw)
                await receive(ws)
                assert (await put(port, cred, transfer_id, b"x"))[0] == 409
                await server.hub.transfers.accept(transfer_id)
                await receive(ws)
                assert (await put(port, other, transfer_id, b"x"))[0] == 404
                assert (await get(port, cred, transfer_id))[0] == 409
                assert (await put(port, cred, "nao-e-uuid", b"x"))[0] == 404
                async with aiohttp.ClientSession() as session:
                    async with session.put(
                        content_url(port, transfer_id), data=b"x", ssl=aiohttp.Fingerprint(cred.fingerprint)
                    ) as resp:
                        assert resp.status == 401
                assert (await put(port, cred, transfer_id, b"x"))[0] == 204
                assert (await put(port, cred, transfer_id, b"x"))[0] == 409

    run(scenario())


def test_too_large_and_declined_are_rejected(tmp_path):
    async def scenario():
        async with running(tmp_path) as (server, port):
            downloads(server, tmp_path)
            server.hub.transfers.max_size = 10
            cred = await paired(server, port)
            async with connected(port, cred) as ws:
                raw, big = offer_for(b"x" * 11)
                await ws.send_str(raw)
                assert (await receive(ws)).type == "ack"
                reject = await receive(ws)
                assert reject.type == "transfer.reject" and reject.payload == {"transfer_id": big, "reason": "too_large"}

                raw, small = offer_for(b"x")
                await ws.send_str(raw)
                await receive(ws)
                await server.hub.transfers.reject(small)
                reject = await receive(ws)
                assert reject.payload == {"transfer_id": small, "reason": "declined"}
                await ws.send_str(raw)
                assert (await receive(ws)).type == "ack"
                assert (await receive(ws)).payload["reason"] == "declined"
            assert len(server.hub.transfers.list()) == 2

    run(scenario())


def test_repeated_offer_gets_accept_again(tmp_path):
    async def scenario():
        async with running(tmp_path) as (server, port):
            downloads(server, tmp_path)
            cred = await paired(server, port)
            async with connected(port, cred) as ws:
                raw, transfer_id = offer_for(b"abc")
                await ws.send_str(raw)
                await receive(ws)
                await server.hub.transfers.accept(transfer_id)
                await receive(ws)
            async with connected(port, cred) as ws:
                await ws.send_str(raw)
                assert (await receive(ws)).type == "ack"
                assert (await receive(ws)).type == "transfer.accept"
            assert len(server.hub.transfers.list()) == 1

    run(scenario())


def test_cancel_during_upload_removes_partial_file(tmp_path):
    async def scenario():
        async with running(tmp_path) as (server, port):
            target = downloads(server, tmp_path)
            cred = await paired(server, port)
            data = b"y" * (4 * 1024 * 1024)
            async with connected(port, cred) as ws:
                transfer_id = await offer_and_accept(server, ws, data)
                started = asyncio.Event()

                async def slow():
                    yield data[:1024 * 1024]
                    started.set()
                    await asyncio.sleep(30)
                    yield data[1024 * 1024:]

                upload = asyncio.create_task(
                    put(port, cred, transfer_id, slow(), {"Content-Length": str(len(data))})
                )
                await started.wait()
                for _ in range(50):
                    if server.hub.transfers.get(transfer_id).state == "transferring":
                        break
                    await asyncio.sleep(0.02)
                await server.hub.transfers.cancel(transfer_id)
                cancel = await receive(ws)
                assert cancel.type == "transfer.cancel"
                upload.cancel()
                with pytest.raises((asyncio.CancelledError, aiohttp.ClientError)):
                    await upload
                for _ in range(50):
                    if not list(target.iterdir()):
                        break
                    await asyncio.sleep(0.02)
            assert list(target.iterdir()) == []
            assert server.hub.transfers.get(transfer_id).state == "cancelled"

    run(scenario())


def test_unanswered_offer_expires(tmp_path):
    async def scenario():
        async with running(tmp_path) as (server, port):
            downloads(server, tmp_path)
            server.hub.transfers.offer_ttl = 0.05
            cred = await paired(server, port)
            async with connected(port, cred) as ws:
                raw, transfer_id = offer_for(b"x")
                await ws.send_str(raw)
                await receive(ws)
                reject = await receive(ws)
                assert reject.payload == {"transfer_id": transfer_id, "reason": "expired"}
            assert server.hub.transfers.get(transfer_id).state == "expired"

    run(scenario())


def test_download_to_phone(tmp_path):
    async def scenario():
        async with running(tmp_path) as (server, port):
            source = tmp_path / "planilha.ods"
            data = os.urandom(700_000)
            source.write_bytes(data)
            cred = await paired(server, port)
            async with connected(port, cred) as ws:
                await ws.send_str(protocol.build("hello", {"name": "Pixel", "capabilities": []}))
                await receive(ws)
                item = await server.hub.send_file(cred.device_id, source)
                offer = await receive(ws)
                assert offer.type == "transfer.offer"
                assert offer.payload["name"] == "planilha.ods" and offer.payload["size"] == len(data)
                assert offer.payload["sha256"] == hashlib.sha256(data).hexdigest()
                await ws.send_str(protocol.build("ack", {"re": offer.id}))
                assert (await get(port, cred, item.id))[0] == 409
                await ws.send_str(protocol.build("transfer.accept", {"transfer_id": item.id}))
                await ws.send_str(protocol.build("ping", {}))
                await receive(ws)
                status, body = await get(port, cred, item.id)
                assert status == 200 and body == data
                await ws.send_str(protocol.build("transfer.result", {"transfer_id": item.id, "ok": True}))
                await ws.send_str(protocol.build("ping", {}))
                await receive(ws)
            assert server.hub.transfers.get(item.id).state == "done"

    run(scenario())


def test_download_cancelled_returns_gone(tmp_path):
    async def scenario():
        async with running(tmp_path) as (server, port):
            source = tmp_path / "a.txt"
            source.write_text("a")
            cred = await paired(server, port)
            async with connected(port, cred) as ws:
                await ws.send_str(protocol.build("hello", {"name": "Pixel", "capabilities": []}))
                await receive(ws)
                item = await server.hub.send_file(cred.device_id, source)
                await receive(ws)
                await ws.send_str(protocol.build("transfer.accept", {"transfer_id": item.id}))
                await ws.send_str(protocol.build("ping", {}))
                await receive(ws)
                await server.hub.transfers.cancel(item.id)
                assert (await receive(ws)).type == "transfer.cancel"
                assert (await get(port, cred, item.id))[0] == 410

    run(scenario())


def test_phone_reports_bad_hash(tmp_path):
    async def scenario():
        async with running(tmp_path) as (server, port):
            source = tmp_path / "a.txt"
            source.write_text("a")
            cred = await paired(server, port)
            async with connected(port, cred) as ws:
                item = await server.hub.send_file(cred.device_id, source)
                await receive(ws)
                await ws.send_str(protocol.build("transfer.accept", {"transfer_id": item.id}))
                await ws.send_str(protocol.build("ping", {}))
                await receive(ws)
                await get(port, cred, item.id)
                await ws.send_str(
                    protocol.build("transfer.result", {"transfer_id": item.id, "ok": False, "code": "bad_hash"})
                )
                await ws.send_str(protocol.build("ping", {}))
                await receive(ws)
            assert (server.hub.transfers.get(item.id).state, server.hub.transfers.get(item.id).code) == ("failed", "bad_hash")

    run(scenario())


def test_unfinished_transfers_fail_after_restart(tmp_path):
    async def scenario():
        async with running(tmp_path) as (server, port):
            downloads(server, tmp_path)
            cred = await paired(server, port)
            async with connected(port, cred) as ws:
                raw, transfer_id = offer_for(b"x")
                await ws.send_str(raw)
                await receive(ws)
        return transfer_id

    transfer_id = run(scenario())
    store = DeviceStore(tmp_path / "a" / "devices.db")

    async def noop(*_):
        return True

    transfers = Transfers(store, noop, lambda *_: None, lambda _mime: tmp_path)
    assert (transfers.get(transfer_id).state, transfers.get(transfer_id).code) == ("failed", "interrupted")


def test_revoke_forgets_transfers(tmp_path):
    async def scenario():
        async with running(tmp_path) as (server, port):
            downloads(server, tmp_path)
            cred = await paired(server, port)
            async with connected(port, cred) as ws:
                raw, _ = offer_for(b"x")
                await ws.send_str(raw)
                await receive(ws)
            await server.hub.revoke(cred.device_id)
            assert server.hub.transfers.list() == [] and server.store.transfers() == []

    run(scenario())


@pytest.mark.parametrize(("offered", "stored"), [(".bashrc", "bashrc"), (" . oculto.txt", "oculto.txt"), ("...", "arquivo")])
def test_received_names_are_never_hidden(offered, stored):
    from duplex_service.transfers import visible_name

    assert visible_name(offered) == stored


def test_hidden_name_is_stored_visible(tmp_path):
    async def scenario():
        async with running(tmp_path) as (server, port):
            target = downloads(server, tmp_path)
            cred = await paired(server, port)
            async with connected(port, cred) as ws:
                transfer_id = await offer_and_accept(server, ws, b"alias rm=x\n", name=".bashrc")
                assert (await put(port, cred, transfer_id, b"alias rm=x\n"))[0] == 204
            assert sorted(p.name for p in target.iterdir()) == ["bashrc"]

    run(scenario())


def test_auto_accept_sends_pictures_to_their_own_folder(tmp_path):
    async def scenario():
        async with running(tmp_path) as (server, port):
            files = downloads(server, tmp_path)
            pictures = tmp_path / "Imagens" / "Duplex"
            server.hub.store.set_setting("pictures_dir", str(pictures))
            server.hub.set_auto_accept(True)
            cred = await paired(server, port)
            received = []
            server.hub.subscribe(lambda event, data: received.append(data) if event == "file-received" else None)
            async with connected(port, cred) as ws:
                for data, name, mime in ((b"\xff\xd8foto", "foto.jpg", "image/jpeg"), (b"%PDF-1", "nota.pdf", "application/pdf")):
                    raw, transfer_id = offer_for(data, name, mime=mime)
                    await ws.send_str(raw)
                    assert (await receive(ws)).type == "ack"
                    accept = await receive(ws)
                    assert accept.type == "transfer.accept" and accept.payload["transfer_id"] == transfer_id
                    assert (await put(port, cred, transfer_id, data))[0] == 204
            assert [p.name for p in pictures.iterdir()] == ["foto.jpg"]
            assert [p.name for p in files.iterdir()] == ["nota.pdf"]
            assert [t.name for t in received] == ["foto.jpg", "nota.pdf"]

    run(scenario())
