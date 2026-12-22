import asyncio

import pytest
from gi.repository import Gio, GLib
from helpers import connected, receive
from test_ipc import bus, call, listen, run_glib, wait_signal  # noqa: F401

from duplex_service import client, ipc, protocol, share
from duplex_service.pairing import parse_uri
from duplex_service.service import Service


async def share_call(connection, method, signature=None, *args):
    loop = asyncio.get_running_loop()
    future = loop.create_future()

    def done(conn, result):
        try:
            future.set_result(conn.call_finish(result).unpack())
        except GLib.Error as e:
            future.set_exception(e)

    params = GLib.Variant(f"({signature})", args) if signature else None
    connection.call(
        ipc.BUS_NAME, share.OBJECT_PATH, share.INTERFACE, method, params, None,
        Gio.DBusCallFlags.NONE, 5000, None, done,
    )
    return await future


async def share_error(connection, method, signature, *args):
    with pytest.raises(GLib.Error) as info:
        await share_call(connection, method, signature, *args)
    return Gio.DBusError.get_remote_error(info.value).removeprefix(share.ERROR_PREFIX)


async def prop(connection, name):
    (value,) = await asyncio.to_thread(
        lambda: connection.call_sync(
            ipc.BUS_NAME, share.OBJECT_PATH, "org.freedesktop.DBus.Properties", "Get",
            GLib.Variant("(ss)", (share.INTERFACE, name)), None, Gio.DBusCallFlags.NONE, 5000, None,
        ).unpack()
    )
    return value


def listen_share(connection, queue):
    def on_signal(_conn, _sender, _path, _iface, _name, params):
        queue.put_nowait(params.unpack())

    return connection.signal_subscribe(
        None, share.INTERFACE, "TransferChanged", share.OBJECT_PATH, None, Gio.DBusSignalFlags.NONE, on_signal
    )


async def pair(connection, signals, name):
    (uri,) = await call(connection, "StartPairing")
    pairing = asyncio.create_task(client.pair(parse_uri(uri), name))
    request_id, _, _ = await wait_signal(signals, "PairingRequested")
    await call(connection, "AnswerPairing", "sb", request_id, True)
    return await pairing


def uri(path):
    return Gio.File.new_for_path(str(path)).get_uri()


def test_contract_validates_and_picks_device(tmp_path, bus):  # noqa: F811
    folder = tmp_path / "pasta"
    folder.mkdir()
    good = tmp_path / "ok.txt"
    good.write_text("oi")

    async def scenario():
        service = Service(tmp_path / "data", "Desktop", host="127.0.0.1", port=0)
        await service.start()
        exported = await ipc.export(service, bus)
        signals = asyncio.Queue()
        subscription = listen(bus, signals)
        try:
            assert await prop(bus, "Version") == 1
            assert set(await prop(bus, "Capabilities")) == {"send-files", "send-text", "send-link"}
            assert await share_call(bus, "ListDevices") == ([],)
            assert await share_error(bus, "SendText", "ss", "oi", "") == "NoDevice"

            files = "assa{sv}"
            assert await share_error(bus, "SendFiles", files, [], "", {}) == "InvalidArgument"
            assert await share_error(bus, "SendFiles", files, ["http://example.com/a"], "", {}) == "InvalidArgument"
            assert await share_error(bus, "SendFiles", files, [uri(folder)], "", {}) == "InvalidArgument"
            assert await share_error(bus, "SendFiles", files, [uri(good), uri(tmp_path / "x")], "", {}) == "NotFound"
            assert await share_error(bus, "SendText", "ss", "", "") == "InvalidArgument"
            assert await share_error(bus, "SendText", "ss", "x" * 16001, "") == "InvalidArgument"
            for bad in ("javascript:alert(1)", "file:///etc/passwd", "https://", "https://a b.com"):
                assert await share_error(bus, "SendLink", "ss", bad, "") == "InvalidArgument"

            phone = await pair(bus, signals, "Pixel")
            assert await share_call(bus, "ListDevices") == ([(phone.device_id, "Pixel", False)],)
            assert await share_error(bus, "SendText", "ss", "oi", "") == "NotConnected"
            assert await share_error(bus, "SendText", "ss", "oi", "outro") == "NoDevice"
            assert service.hub.store.activity() == []

            await pair(bus, signals, "Tablet")
            assert await share_error(bus, "SendText", "ss", "oi", "") == "AmbiguousDevice"
            assert await share_error(bus, "SendText", "ss", "oi", phone.device_id) == "NotConnected"
        finally:
            bus.signal_unsubscribe(subscription)
            exported.close()
            await service.stop()

    run_glib(scenario())


def test_files_text_and_link_reach_the_phone(tmp_path, bus):  # noqa: F811
    names = ["teste duplex.txt", "-começa com hífen #1.txt"]
    for n in names:
        (tmp_path / n).write_text("conteúdo de teste\n")

    async def scenario():
        service = Service(tmp_path / "data", "Desktop", host="127.0.0.1", port=0)
        await service.start()
        exported = await ipc.export(service, bus)
        signals = asyncio.Queue()
        changes = asyncio.Queue()
        subscriptions = [listen(bus, signals), listen_share(bus, changes)]
        try:
            phone = await pair(bus, signals, "Pixel")
            async with connected(service.port, phone) as ws:
                while not service.hub.is_connected(phone.device_id):
                    await asyncio.sleep(0.01)

                (ids,) = await share_call(bus, "SendFiles", "assa{sv}", [uri(tmp_path / n) for n in names], "", {})
                assert len(set(ids)) == 2
                offers = [await receive(ws) for _ in names]
                assert [(m.type, m.payload["transfer_id"], m.payload["name"]) for m in offers] == [
                    ("transfer.offer", i, n) for i, n in zip(ids, names)
                ]
                size = len("conteúdo de teste\n".encode())
                assert [await changes.get() for _ in ids] == [(i, "offered", 0, size) for i in ids]

                await ws.send_str(protocol.build("transfer.reject", {"transfer_id": ids[0], "reason": "declined"}))
                assert await asyncio.wait_for(changes.get(), 3) == (ids[0], "rejected", 0, size)

                await share_call(bus, "SendText", "ss", "duas\nlinhas", "")
                assert (await receive(ws)).payload == {"text": "duas\nlinhas"}
                await share_call(bus, "SendLink", "ss", "https://example.com/a?b=c", phone.device_id)
                assert (await receive(ws)).payload == {"url": "https://example.com/a?b=c"}
        finally:
            for s in subscriptions:
                bus.signal_unsubscribe(s)
            exported.close()
            await service.stop()

    run_glib(scenario())


def test_send_expands_folders_without_hidden_files_or_links(tmp_path):
    from duplex_service.__main__ import expand

    folder = tmp_path / "Viagem"
    (folder / "dia 2").mkdir(parents=True)
    (folder / ".cache").mkdir()
    (folder / "a.jpg").write_bytes(b"a")
    (folder / "dia 2" / "b.jpg").write_bytes(b"b")
    (folder / ".oculto").write_bytes(b"x")
    (folder / ".cache" / "c.jpg").write_bytes(b"c")
    (folder / "atalho.jpg").symlink_to(folder / "a.jpg")
    loose = tmp_path / "solto.pdf"
    loose.write_bytes(b"p")
    assert expand([str(folder), str(loose)]) == [folder / "a.jpg", folder / "dia 2" / "b.jpg", loose]
