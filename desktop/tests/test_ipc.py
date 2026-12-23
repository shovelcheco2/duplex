import asyncio

import pytest
from gi.events import GLibEventLoop
from gi.repository import Gio, GLib
from helpers import connected, receive

from duplex_service import client, ipc, protocol
from duplex_service.pairing import parse_uri
from duplex_service.service import Service


@pytest.fixture(scope="module")
def bus():
    test_bus = Gio.TestDBus.new(Gio.TestDBusFlags.NONE)
    test_bus.up()
    connection = Gio.DBusConnection.new_for_address_sync(
        test_bus.get_bus_address(),
        Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
        None,
        None,
    )
    yield connection
    connection.close_sync(None)
    test_bus.down()


def run_glib(coro):
    with asyncio.Runner(loop_factory=lambda: GLibEventLoop(GLib.MainContext.default())) as runner:
        return runner.run(coro)


async def call(connection, method, signature=None, *args):
    loop = asyncio.get_running_loop()
    future = loop.create_future()

    def done(conn, result):
        try:
            future.set_result(conn.call_finish(result).unpack())
        except GLib.Error as e:
            future.set_exception(e)

    params = GLib.Variant(f"({signature})", args) if signature else None
    connection.call(
        ipc.BUS_NAME, ipc.OBJECT_PATH, ipc.INTERFACE, method, params, None,
        Gio.DBusCallFlags.NONE, 5000, None, done,
    )
    return await future


def listen(connection, queue):
    def on_signal(_conn, _sender, _path, _iface, name, params):
        queue.put_nowait((name, params.unpack()))

    return connection.signal_subscribe(
        None, ipc.INTERFACE, None, ipc.OBJECT_PATH, None, Gio.DBusSignalFlags.NONE, on_signal
    )


async def wait_signal(queue, name):
    while True:
        got, args = await asyncio.wait_for(queue.get(), 3)
        if got == name:
            return args


def test_pairing_and_text_through_dbus(tmp_path, bus):
    async def scenario():
        service = Service(tmp_path, "Desktop", host="127.0.0.1", port=0)
        await service.start()
        exported = await ipc.export(service, bus)
        signals = asyncio.Queue()
        subscription = listen(bus, signals)
        try:
            (state,) = await call(bus, "GetState")
            assert state["listening"] and state["host"] == "127.0.0.1"

            (uri,) = await call(bus, "StartPairing")
            pairing = asyncio.create_task(client.pair(parse_uri(uri), "Pixel"))
            request_id, name, _address = await wait_signal(signals, "PairingRequested")
            assert name == "Pixel"
            await call(bus, "AnswerPairing", "sb", request_id, True)
            assert await wait_signal(signals, "PairingFinished") == (request_id, True)
            cred = await pairing

            (devices,) = await call(bus, "ListDevices")
            assert [(d["id"], d["connected"]) for d in devices] == [(cred.device_id, False)]

            async with connected(service.port, cred) as ws:
                while not service.hub.is_connected(cred.device_id):
                    await asyncio.sleep(0.01)
                (activity_id,) = await call(bus, "SendText", "ss", cred.device_id, "olá")
                msg = await receive(ws)
                assert (msg.type, msg.id, msg.payload) == ("text.offer", activity_id, {"text": "olá"})
                assert await call(bus, "SendClipboard", "s", "copiado") == (1,)
                assert (await receive(ws)).payload == {"text": "copiado"}
                await ws.send_str(protocol.build("clipboard.set", {"text": "do celular"}))
                assert await wait_signal(signals, "ClipboardReceived") == ("do celular",)

                await ws.send_str(protocol.build("hello", {"name": "Pixel", "capabilities": ["clipboard_image"]}))
                while (await receive(ws)).type != "hello":
                    pass
                assert await call(bus, "WantsClipboardImages") == (True,)
                png = protocol.PNG_SIGNATURE + b"imagem"
                assert await call(bus, "SendClipboardImage", "say", "image/png", png) == (True,)
                while (offer := await receive(ws)).type != "clipboard.image":
                    pass
                assert offer.payload["size"] == len(png)
                await service.hub._place_image(png)
                await wait_signal(signals, "ClipboardImageReceived")
                mime, data = await call(bus, "GetClipboardImage")
                assert (mime, bytes(data)) == ("image/png", png)

            with pytest.raises(GLib.Error, match="NotFound"):
                await call(bus, "SendText", "ss", "00000000-0000-4000-8000-000000000000", "ninguém")
            with pytest.raises(GLib.Error, match="NotFound"):
                await call(bus, "AcceptTransfer", "s", "00000000-0000-4000-8000-000000000000")

            await call(bus, "Revoke", "s", cred.device_id)
            assert await call(bus, "ListDevices") == ([],)
        finally:
            bus.signal_unsubscribe(subscription)
            exported.close()
            await service.stop()

    run_glib(scenario())


def test_rejecting_pairing_stores_nothing(tmp_path, bus):
    async def scenario():
        service = Service(tmp_path, "Desktop", host="127.0.0.1", port=0)
        await service.start()
        exported = await ipc.export(service, bus)
        signals = asyncio.Queue()
        subscription = listen(bus, signals)
        try:
            (uri,) = await call(bus, "StartPairing")
            pairing = asyncio.create_task(client.pair(parse_uri(uri), "Pixel"))
            request_id, _, _ = await wait_signal(signals, "PairingRequested")
            await call(bus, "AnswerPairing", "sb", request_id, False)
            with pytest.raises(client.ClientError, match="rejected"):
                await pairing
            assert await call(bus, "ListDevices") == ([],)
        finally:
            bus.signal_unsubscribe(subscription)
            exported.close()
            await service.stop()

    run_glib(scenario())


def test_paused_service_stops_listening(tmp_path, bus):
    async def scenario():
        service = Service(tmp_path, "Desktop", host="127.0.0.1", port=0)
        await service.start()
        exported = await ipc.export(service, bus)
        try:
            await call(bus, "SetPaused", "b", True)
            (state,) = await call(bus, "GetState")
            assert state["paused"] and not state["listening"]
            with pytest.raises(GLib.Error, match="NotListening"):
                await call(bus, "StartPairing")
            await call(bus, "SetPaused", "b", False)
            (state,) = await call(bus, "GetState")
            assert state["listening"]
        finally:
            exported.close()
            await service.stop()

    run_glib(scenario())
