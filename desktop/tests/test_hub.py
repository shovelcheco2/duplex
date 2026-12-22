import asyncio
import uuid

import aiohttp
import pytest
from helpers import connected, paired, receive, run, running
from yarl import URL

from duplex_service import protocol
from duplex_service.hub import WS_CLOSE_REPLACED, WS_CLOSE_REVOKED, BatteryAlert, MirroredNotification
from duplex_service.store import DeviceStore


class Events:
    def __init__(self, hub):
        self.items = []
        hub.subscribe(lambda event, data: self.items.append((event, data)))

    def of(self, event):
        return [data for name, data in self.items if name == event]


async def settle():
    for _ in range(20):
        await asyncio.sleep(0.01)


def test_presence_and_status(tmp_path):
    async def scenario():
        async with running(tmp_path) as (server, port):
            cred = await paired(server, port)
            events = Events(server.hub)
            assert not server.hub.is_connected(cred.device_id)
            async with connected(port, cred) as ws:
                await ws.send_str(protocol.build("hello", {"name": "Pixel", "capabilities": []}))
                assert (await receive(ws)).type == "hello"
                await ws.send_str(protocol.build("device.status", {"battery": 42, "charging": True}))
                await ws.send_str(protocol.build("ping", {}))
                await receive(ws)
                assert server.hub.is_connected(cred.device_id)
                device = server.store.get(cred.device_id)
                assert (device.battery, device.charging) == (42, True) and device.status_at
            await settle()
            assert not server.hub.is_connected(cred.device_id)
            assert len(events.of("devices-changed")) >= 3

    run(scenario())


def test_battery_alert_is_announced_only_when_it_changes(tmp_path):
    def status(battery, charging, alert=None, urgent=False):
        payload = {"battery": battery, "charging": charging}
        if alert:
            payload["alert"] = alert
        if urgent:
            payload["urgent"] = True
        return protocol.build("device.status", payload)

    async def scenario():
        async with running(tmp_path) as (server, port):
            cred = await paired(server, port)
            events = Events(server.hub)
            for steps in ([status(30, False), status(15, False, "low"), status(14, False, "low")],
                          [status(14, False, "low"), status(15, True), status(100, True, "full"), status(100, True, "full", urgent=True)]):
                async with connected(port, cred) as ws:
                    await ws.send_str(protocol.build("hello", {"name": "Pixel", "capabilities": []}))
                    assert (await receive(ws)).type == "hello"
                    for step in steps:
                        await ws.send_str(step)
                    await ws.send_str(protocol.build("ping", {}))
                    await receive(ws)
            assert events.of("battery-alert") == [
                BatteryAlert(cred.device_id, "low", 15),
                BatteryAlert(cred.device_id, None, 15),
                BatteryAlert(cred.device_id, "full", 100),
                BatteryAlert(cred.device_id, "full", 100, urgent=True),
            ]

    run(scenario())


def test_notifications_are_relayed_and_dismissed_back(tmp_path):
    key = "3c6e0b8a-7d2f-4e1a-9b5c-8f0a1d2e3c4b"

    async def scenario():
        async with running(tmp_path) as (server, port):
            cred = await paired(server, port)
            events = Events(server.hub)
            async with connected(port, cred) as ws:
                await ws.send_str(protocol.build("hello", {"name": "Pixel", "capabilities": ["notifications"]}))
                assert (await receive(ws)).type == "hello"
                await ws.send_str(protocol.build("notification.posted", {
                    "key": key, "app": "WhatsApp", "title": "Maria", "urgent": False, "actions": ["dismiss", "reply"],
                }))
                await ws.send_str(protocol.build("notification.removed", {"key": key}))
                await ws.send_str(protocol.build("ping", {}))
                await receive(ws)
                await server.hub.dismiss_notification(cred.device_id, key)
                sent = await receive(ws)
                assert (sent.type, sent.payload) == ("notification.removed", {"key": key})
            assert events.of("notification-posted") == [
                MirroredNotification(cred.device_id, key, "WhatsApp", "Maria", None, False, True, replyable=True),
            ]
            assert events.of("notification-removed") == [(cred.device_id, key)]

    run(scenario())


def test_reply_waits_for_the_phone_and_reports_why_it_failed(tmp_path):
    key = "3c6e0b8a-7d2f-4e1a-9b5c-8f0a1d2e3c4b"
    other = "6b2f3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d"

    async def answer(ws, kind):
        sent = await receive(ws)
        assert (sent.type, sent.payload) == ("notification.reply", {"key": key, "text": "já vou"})
        payload = {"re": sent.id} | ({"code": "gone"} if kind == "error" else {})
        await ws.send_str(protocol.build(kind, payload))

    async def scenario():
        async with running(tmp_path) as (server, port):
            cred = await paired(server, port)
            hub = server.hub
            assert await hub.reply_notification(cred.device_id, key, "já vou") == "gone"
            async with connected(port, cred) as ws:
                await ws.send_str(protocol.build("hello", {"name": "Pixel", "capabilities": ["notifications"]}))
                await receive(ws)
                for k, actions in ((key, ["reply"]), (other, ["dismiss"])):
                    await ws.send_str(protocol.build("notification.posted", {
                        "key": k, "app": "WhatsApp", "title": "Maria", "urgent": False, "actions": actions,
                    }))
                await ws.send_str(protocol.build("ping", {}))
                await receive(ws)
                assert hub.notification(cred.device_id, key).title == "Maria"
                assert await hub.reply_notification(cred.device_id, other, "já vou") == "gone"
                for kind, result in (("ack", None), ("error", "gone")):
                    reply = asyncio.ensure_future(hub.reply_notification(cred.device_id, key, "já vou"))
                    await answer(ws, kind)
                    assert await reply == result
                pending = asyncio.ensure_future(hub.reply_notification(cred.device_id, key, "já vou"))
                await receive(ws)
            assert await pending == "offline"
            assert hub.notification(cred.device_id, key) is None

    run(scenario())


def test_text_from_phone_is_stored_once_and_acked_each_time(tmp_path):
    async def scenario():
        async with running(tmp_path) as (server, port):
            cred = await paired(server, port)
            events = Events(server.hub)
            offer = protocol.build("text.offer", {"text": "olá\nmundo"})
            msg_id = protocol.parse(offer).id
            async with connected(port, cred) as ws:
                for _ in range(2):
                    await ws.send_str(offer)
                    ack = await receive(ws)
                    assert ack.type == "ack" and ack.payload["re"] == msg_id
            [item] = server.store.activity()
            assert (item.direction, item.kind, item.content) == ("in", "text", "olá\nmundo")
            assert len(events.of("activity-added")) == 1

    run(scenario())


def test_link_to_phone_is_resent_until_acked(tmp_path):
    async def scenario():
        async with running(tmp_path) as (server, port):
            cred = await paired(server, port)
            async with connected(port, cred) as ws:
                await ws.send_str(protocol.build("hello", {"name": "Pixel", "capabilities": []}))
                await receive(ws)
                item = await server.hub.send_link(cred.device_id, "https://example.org/a")
                offer = await receive(ws)
                assert offer.type == "link.offer" and offer.id == item.id
            await settle()
            async with connected(port, cred) as ws:
                await ws.send_str(protocol.build("hello", {"name": "Pixel", "capabilities": []}))
                assert (await receive(ws)).type == "hello"
                again = await receive(ws)
                assert again.id == item.id
                await ws.send_str(protocol.build("ack", {"re": item.id}))
                await ws.send_str(protocol.build("ping", {}))
                await receive(ws)
            assert server.store.activity()[0].delivered
            async with connected(port, cred) as ws:
                await ws.send_str(protocol.build("hello", {"name": "Pixel", "capabilities": []}))
                await receive(ws)
                await ws.send_str(protocol.build("ping", {}))
                assert (await receive(ws)).type == "pong"

    run(scenario())


def test_send_waits_for_the_phone_and_checks_content(tmp_path):
    async def scenario():
        async with running(tmp_path) as (server, port):
            cred = await paired(server, port)
            with pytest.raises(KeyError):
                await server.hub.send_text("00000000-0000-4000-8000-000000000000", "oi")
            queued = await server.hub.send_text(cred.device_id, "oi")
            assert await server.hub.send_clipboard("copiado antes") == 1
            async with connected(port, cred) as ws:
                await ws.send_str(protocol.build("hello", {"name": "Pixel", "capabilities": []}))
                got = [await receive(ws) for _ in range(3)]
                assert [m.type for m in got] == ["hello", "text.offer", "clipboard.set"]
                assert got[1].id == queued.id and got[2].payload == {"text": "copiado antes"}
                await ws.send_str(protocol.build("ack", {"re": queued.id}))
                await settle()
            async with connected(port, cred) as ws:
                await ws.send_str(protocol.build("hello", {"name": "Pixel", "capabilities": []}))
                assert (await receive(ws)).type == "hello"
                with pytest.raises(asyncio.TimeoutError):
                    await asyncio.wait_for(ws.receive(), 0.3)
            async with connected(port, cred):
                await settle()
                with pytest.raises(protocol.ProtocolError):
                    await server.hub.send_link(cred.device_id, "javascript:alert(1)")
                with pytest.raises(protocol.ProtocolError):
                    await server.hub.send_text(cred.device_id, "")
            assert [a.content for a in server.store.activity()] == ["oi"]

    run(scenario())


def test_new_connection_replaces_old(tmp_path):
    async def scenario():
        async with running(tmp_path) as (server, port):
            cred = await paired(server, port)
            async with connected(port, cred) as first:
                await settle()
                async with connected(port, cred) as second:
                    msg = await asyncio.wait_for(first.receive(), 2)
                    assert msg.type == aiohttp.WSMsgType.CLOSE and msg.data == WS_CLOSE_REPLACED
                    await second.send_str(protocol.build("ping", {}))
                    assert (await receive(second)).type == "pong"
                    assert server.hub.is_connected(cred.device_id)

    run(scenario())


def test_hub_revoke_closes_session(tmp_path):
    async def scenario():
        async with running(tmp_path) as (server, port):
            cred = await paired(server, port)
            async with connected(port, cred) as ws:
                await settle()
                assert await server.hub.revoke(cred.device_id)
                msg = await asyncio.wait_for(ws.receive(), 2)
                assert msg.type == aiohttp.WSMsgType.CLOSE and msg.data == WS_CLOSE_REVOKED
            assert server.store.list() == []

    run(scenario())


def test_phone_unpairs_itself(tmp_path):
    async def scenario():
        async with running(tmp_path) as (server, port):
            cred = await paired(server, port)
            other = await paired(server, port, "Tablet")
            url = URL.build(scheme="https", host="127.0.0.1", port=port, path="/v1/device")
            pin = aiohttp.Fingerprint(cred.fingerprint)
            async with aiohttp.ClientSession() as session:
                async with session.delete(url, ssl=pin) as resp:
                    assert resp.status == 401
                headers = {"Authorization": f"Bearer {cred.device_id}.{cred.token}"}
                async with session.delete(url, headers=headers, ssl=pin) as resp:
                    assert resp.status == 204
                async with session.delete(url, headers=headers, ssl=pin) as resp:
                    assert resp.status == 401
            assert [d.id for d in server.store.list()] == [other.device_id]

    run(scenario())


def test_store_migrates_e0_database(tmp_path):
    import sqlite3

    path = tmp_path / "devices.db"
    db = sqlite3.connect(path)
    db.execute(
        "CREATE TABLE devices (id TEXT PRIMARY KEY, name TEXT NOT NULL, token_hash BLOB NOT NULL,"
        "paired_at TEXT NOT NULL, last_seen TEXT)"
    )
    db.execute("INSERT INTO devices VALUES ('d', 'Pixel', x'00', '2026-12-18T00:00:00+00:00', NULL)")
    db.commit()
    db.close()
    store = DeviceStore(path)
    [device] = store.list()
    assert device.name == "Pixel" and device.battery is None
    store.close()
    assert DeviceStore(path).list() == [device]


def test_revoke_deletes_history(tmp_path):
    async def scenario():
        async with running(tmp_path) as (server, port):
            cred = await paired(server, port)
            async with connected(port, cred) as ws:
                await ws.send_str(protocol.build("text.offer", {"text": "segredo"}))
                await receive(ws)
            await server.hub.revoke(cred.device_id)
            assert server.store.activity() == []

    run(scenario())


def test_clipboard_goes_both_ways_without_history(tmp_path):
    async def scenario():
        async with running(tmp_path) as (server, port):
            cred = await paired(server, port)
            events = Events(server.hub)
            async with connected(port, cred) as ws:
                await ws.send_str(protocol.build("hello", {"name": "Pixel", "capabilities": []}))
                assert (await receive(ws)).type == "hello"
                incoming = protocol.build("clipboard.set", {"text": "do celular"})
                await ws.send_str(incoming)
                assert (await receive(ws)).payload["re"] == protocol.parse(incoming).id
                assert events.of("clipboard-received") == ["do celular"]
                assert await server.hub.send_clipboard("do computador") == 1
                out = await receive(ws)
                assert out.type == "clipboard.set" and out.payload == {"text": "do computador"}
            assert server.store.activity() == [] and events.of("activity-added") == []
            assert await server.hub.send_clipboard("fica guardado") == 1

    run(scenario())


def test_link_opens_only_when_asked_and_only_once(tmp_path):
    async def scenario():
        async with running(tmp_path) as (server, port):
            cred = await paired(server, port)
            events = Events(server.hub)
            asked = protocol.build("link.offer", {"url": "https://exemplo.com/a", "open": True})
            plain = protocol.build("link.offer", {"url": "https://exemplo.com/b"})
            async with connected(port, cred) as ws:
                for raw in (asked, asked, plain):
                    await ws.send_str(raw)
                    assert (await receive(ws)).type == "ack"
            assert events.of("open-link") == ["https://exemplo.com/a"]

    run(scenario())


HELLO = protocol.build("hello", {"name": "Pixel", "capabilities": ["history"]})


async def text_from(ws, text):
    raw = protocol.build("text.offer", {"text": text})
    await ws.send_str(raw)
    assert (await receive(ws)).type == "ack"
    return protocol.parse(raw).id


def test_history_delete_from_phone_only_touches_that_phone(tmp_path):
    async def scenario():
        async with running(tmp_path) as (server, port):
            pixel = await paired(server, port, "Pixel")
            other = await paired(server, port, "Outro")
            async with connected(port, other) as ws:
                kept = await text_from(ws, "do outro")
            async with connected(port, pixel) as ws:
                mine = await text_from(ws, "meu")
                request = protocol.build("history.delete", {"ids": [mine, kept, str(uuid.uuid4())]})
                await ws.send_str(request)
                ack = await receive(ws)
                assert ack.type == "ack" and ack.payload["re"] == protocol.parse(request).id
            assert [a.id for a in server.hub.store.activity()] == [kept]

    run(scenario())


def test_history_delete_reaches_offline_phone_after_restart(tmp_path):
    async def scenario():
        async with running(tmp_path) as (server, port):
            cred = await paired(server, port)
            async with connected(port, cred) as ws:
                first = await text_from(ws, "um")
                second = await text_from(ws, "dois")
            await server.hub.clear_history()
            assert server.hub.store.activity() == []
        async with running(tmp_path) as (server, port):
            async with connected(port, cred) as ws:
                await ws.send_str(protocol.build("hello", {"name": "Pixel", "capabilities": []}))
                assert (await receive(ws)).type == "hello"
                with pytest.raises(asyncio.TimeoutError):
                    await receive(ws, timeout=0.2)
            async with connected(port, cred) as ws:
                await ws.send_str(HELLO)
                assert (await receive(ws)).type == "hello"
                request = await receive(ws)
                assert request.type == "history.delete" and sorted(request.payload["ids"]) == sorted([first, second])
                await ws.send_str(protocol.build("ack", {"re": request.id}))
                await settle()
            assert server.hub.store.pending_history_deletes(cred.device_id) == []

    run(scenario())


def test_deleting_unsent_offer_stops_it(tmp_path):
    async def scenario():
        async with running(tmp_path) as (server, port):
            cred = await paired(server, port)
            item = await server.hub.send_text(cred.device_id, "não chegou")
            await server.hub.delete_history([item.id])
            async with connected(port, cred) as ws:
                await ws.send_str(HELLO)
                assert (await receive(ws)).type == "hello"
                request = await receive(ws)
                assert request.type == "history.delete" and request.payload["ids"] == [item.id]

    run(scenario())
