import asyncio
import base64
import dataclasses
import time
import zlib

import pytest
from gi.repository import GLib

from duplex_service import notify
from duplex_service.store import Transfer


class FakeHub:
    active = True

    @staticmethod
    def another_active():
        return False

    class store:
        phones: list = []

        @staticmethod
        def get(device_id):
            return next((d for d in FakeHub.store.phones if d.id == device_id), None)

        @staticmethod
        def list():
            return FakeHub.store.phones

    def subscribe(self, _listener):
        pass

    def unsubscribe(self, _listener):
        pass


class FakeConnection:
    def signal_subscribe(self, *_args):
        return 1

    def signal_unsubscribe(self, _id):
        pass


def received(name, mime, folder="/tmp/x"):
    return Transfer(name, "dev", "in", name, 1, "0" * 64, mime, "done", 0.0, path=f"{folder}/{name}")


def collect(monkeypatch, items):
    shown = []
    notifier = notify.Notifier(FakeHub(), FakeConnection())
    monkeypatch.setattr(notifier, "_show", lambda summary, body, actions, image=None: shown.append((summary, body, actions, image)))
    monkeypatch.setattr(notify, "BATCH_MS", 20)
    for item in items:
        notifier._on_event("file-received", item)
    context = GLib.MainContext.default()
    deadline = time.monotonic() + 2
    while not shown and time.monotonic() < deadline:
        context.iteration(True)
    notifier.close()
    return shown


def test_several_photos_become_one_notification(monkeypatch):
    shown = collect(monkeypatch, [received(f"f{i}.jpg", "image/jpeg") for i in range(3)])
    assert len(shown) == 1
    summary, body, actions, image = shown[0]
    assert summary == "3 fotos recebidas" and "/tmp/x" in body
    assert actions["folder"][1] == "folder:" + "\n".join(f"file:///tmp/x/f{i}.jpg" for i in range(3))
    assert image == "file:///tmp/x/f0.jpg"


def test_single_file_keeps_its_own_notification(monkeypatch):
    shown = collect(monkeypatch, [received("nota.pdf", "application/pdf")])
    assert [s[0] for s in shown] == ["Arquivo recebido"]


def opened(monkeypatch, items):
    launched = []
    notifier = notify.Notifier(FakeHub(), FakeConnection())
    monkeypatch.setattr(notifier, "_show", lambda *a, **k: None)
    monkeypatch.setattr(notifier, "_launch", launched.append)
    monkeypatch.setattr(notify, "BATCH_MS", 20)
    for item in items:
        notifier._on_event("file-received", item)
    done = []
    GLib.timeout_add(100, lambda: done.append(True))
    context = GLib.MainContext.default()
    while not done:
        context.iteration(True)
    notifier.close()
    return launched


def written(tmp_path, name, data, open_=True):
    (tmp_path / name).write_bytes(data)
    return dataclasses.replace(received(name, "application/octet-stream", folder=str(tmp_path)), open=open_)


PNG = b"\x89PNG\r\n\x1a\n" + bytes(32)


def test_asked_photo_opens(monkeypatch, tmp_path):
    assert opened(monkeypatch, [written(tmp_path, "f.png", PNG)]) == [(tmp_path / "f.png").as_uri()]


def test_not_asked_does_not_open(monkeypatch, tmp_path):
    assert opened(monkeypatch, [written(tmp_path, "f.png", PNG, open_=False)]) == []


@pytest.mark.parametrize("name, data", [
    ("run.sh", b"#!/bin/sh\necho oi\n"),
    ("nota.txt", b"#!/bin/sh\necho oi\n"),
    ("app.desktop", b"[Desktop Entry]\nExec=true\n"),
    ("f.png", b"#!/bin/sh\necho oi\n"),
    ("f.svg", b'<svg xmlns="http://www.w3.org/2000/svg"/>'),
])
def test_unsafe_file_does_not_open(monkeypatch, tmp_path, name, data):
    assert opened(monkeypatch, [written(tmp_path, name, data)]) == []


def test_executable_does_not_open(monkeypatch, tmp_path):
    item = written(tmp_path, "f.png", PNG)
    (tmp_path / "f.png").chmod(0o755)
    assert opened(monkeypatch, [item]) == []


def test_several_asked_files_open_the_folder(monkeypatch, tmp_path):
    items = [written(tmp_path, f"f{i}.png", PNG) for i in range(2)]
    uris = "\n".join((tmp_path / f"f{i}.png").as_uri() for i in range(2))
    assert opened(monkeypatch, items) == ["folder:" + uris]


def test_reveal_selects_a_single_file():
    assert notify.reveal(["file:///tmp/x/a.jpg"]) == ("ShowItems", ["file:///tmp/x/a.jpg"])


def test_reveal_opens_each_folder_of_a_batch_once():
    uris = ["file:///tmp/x/a.jpg", "file:///tmp/x/b.jpg", "file:///tmp/y/c.pdf"]
    assert notify.reveal(uris) == ("ShowFolders", ["file:///tmp/x", "file:///tmp/y"])


def test_open_runs_outside_the_service_unit(monkeypatch):
    started = []

    class FakeSubprocess:
        def wait_check_async(self, *_):
            pass

    monkeypatch.setattr(notify.Gio.Subprocess, "new", lambda argv, _flags: started.append(argv) or FakeSubprocess())
    notify.Notifier.__new__(notify.Notifier)._launch("https://example.com/")
    assert started == [["systemd-run", "--user", "--collect", "--quiet", "-p", "ExitType=cgroup",
                        "--", "gio", "open", "--", "https://example.com/"]]


def test_battery_alert_replaces_and_then_withdraws_its_notification(monkeypatch):
    from duplex_service.hub import BatteryAlert

    calls = []

    class Connection(FakeConnection):
        def call(self, _name, _path, _iface, method, params, *_args):
            calls.append((method, params.unpack()))

    notifier = notify.Notifier(FakeHub(), Connection())
    shown = []

    def show(summary, body, actions, image=None, replaces=0, on_shown=None, urgent=False, quiet=False):
        shown.append((summary, body, replaces, urgent))
        on_shown(7)

    monkeypatch.setattr(notifier, "_show", show)
    notifier._on_event("battery-alert", BatteryAlert("dev", "low", 15, urgent=True))
    notifier._on_event("battery-alert", BatteryAlert("dev", "full", 100))
    notifier._on_event("battery-alert", BatteryAlert("dev", None, 99))
    notifier._on_event("battery-alert", BatteryAlert("dev", None, 98))
    assert shown == [
        ("Bateria baixa no Celular", "15%. Conecte o carregador.", 0, True),
        ("Celular carregado", "100%. Já pode tirar da tomada.", 7, False),
    ]
    assert calls == [("CloseNotification", (7,))]
    notifier.close()


class MirrorSetup:
    def __init__(self, monkeypatch):
        from duplex_service import hub

        self.hub_module = hub
        self.closed = []
        self.shown = []
        self.dismissed = []
        setup = self

        class Connection(FakeConnection):
            def call(self, _name, _path, _iface, method, params, *_args):
                setup.closed.append(params.unpack()[0])

        class Hub(FakeHub):
            async def dismiss_notification(self, device_id, key):
                setup.dismissed.append((device_id, key))

        self.notifier = notify.Notifier(Hub(), Connection())
        self.next_id = 40

        def show(summary, body, actions, image=None, replaces=0, on_shown=None, urgent=False, pixels=None, quiet=False):
            self.quiet = quiet
            self.shown.append((summary, body, replaces, urgent))
            self.actions = actions
            on_shown(replaces or self.allocate())

        monkeypatch.setattr(self.notifier, "_show", show)

    def allocate(self):
        self.next_id += 1
        return self.next_id

    def post(self, key, title="Maria", text="oi", urgent=False, dismissable=True, replyable=False):
        item = self.hub_module.MirroredNotification(
            "dev", key, "WhatsApp", title, text, urgent, dismissable, replyable=replyable,
        )
        self.notifier._on_event("notification-posted", item)

    def user_closes(self, notification_id, reason=notify.CLOSED_BY_USER):
        self.notifier._on_closed(None, None, None, None, None, GLib.Variant("(uu)", (notification_id, reason)))




def test_mirrored_notification_updates_in_place_and_hides_content(monkeypatch):
    setup = MirrorSetup(monkeypatch)
    setup.post("k1")
    setup.post("k1", text="oi de novo", urgent=True)
    setup.post("k2", title=None, text=None)
    assert setup.shown == [
        ("WhatsApp: Maria", "oi", 0, False),
        ("WhatsApp: Maria", "oi de novo", 41, True),
        ("WhatsApp", "Nova notificação", 0, False),
    ]


def test_removed_on_phone_closes_without_echo(monkeypatch):
    setup = MirrorSetup(monkeypatch)
    setup.post("k1")
    setup.notifier._on_event("notification-removed", ("dev", "k1"))
    assert setup.closed == [41]

    async def closed_by_us():
        setup.user_closes(41, reason=3)
        await asyncio.sleep(0)

    asyncio.run(closed_by_us())
    assert setup.dismissed == []


def test_user_closing_dismisses_on_phone_only_when_interactive(monkeypatch):
    setup = MirrorSetup(monkeypatch)
    setup.post("k1")
    setup.post("k2", dismissable=False)

    async def close_both():
        setup.user_closes(41)
        setup.user_closes(42)
        await asyncio.sleep(0)

    asyncio.run(close_both())
    assert setup.dismissed == [("dev", "k1")]


PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")


def encode_png(width, height, channels, pixels, filters):
    stride = width * channels
    raw, previous = bytearray(), bytes(stride)
    for y in range(height):
        row, kind = pixels[y * stride:(y + 1) * stride], filters[y % len(filters)]
        out = bytearray()
        for i, value in enumerate(row):
            left = row[i - channels] if i >= channels else 0
            up, corner = previous[i], previous[i - channels] if i >= channels else 0
            guess = left + up - corner
            pa, pb, pc = abs(guess - left), abs(guess - up), abs(guess - corner)
            predictor = [0, left, up, (left + up) // 2,
                         left if pa <= pb and pa <= pc else up if pb <= pc else corner, 0, 0, 0][kind]
            out.append((value - predictor) & 0xFF)
        raw += bytes([kind]) + out
        previous = row

    def chunk(kind, body):
        return len(body).to_bytes(4) + kind + body + zlib.crc32(kind + body).to_bytes(4)

    header = width.to_bytes(4) + height.to_bytes(4) + bytes([8, {3: 2, 4: 6}[channels], 0, 0, 0])
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(bytes(raw))) + chunk(b"IEND", b"")


@pytest.mark.parametrize("channels", [3, 4])
def test_icon_decodes_every_png_filter(channels):
    width, height = 7, 10
    pixels = bytes((x * 37 + y * 11 + c * 101) % 256 for y in range(height) for x in range(width) for c in range(channels))
    png = encode_png(width, height, channels, pixels, [0, 1, 2, 3, 4])
    assert notify.image_data(png).unpack() == (width, height, width * channels, channels == 4, 8, channels, list(pixels))
    assert notify.image_data(PNG).unpack()[:2] == (1, 1)


def test_icon_is_refused_when_large_truncated_or_unsupported():
    big = encode_png(300, 1, 4, bytes(1200), [0])
    assert notify.image_data(big) is None
    lying = PNG[:16] + (10_000).to_bytes(4) + PNG[20:]
    assert notify.image_data(lying) is None
    assert notify.image_data(PNG[:40]) is None
    assert notify.image_data(b"\x89PNG\r\n\x1a\n") is None
    assert notify.image_data(encode_png(2, 2, 4, bytes(16), [7])) is None


class NotifyConnection(FakeConnection):
    def __init__(self):
        self.calls = []

    def call(self, _name, _path, _iface, method, params, _reply, _flags, _timeout, _cancel, callback):
        self.calls.append((method, params.unpack()))
        if method == "Notify":
            callback(self, len(self.calls))

    def call_finish(self, result):
        return GLib.Variant("(u)", (result,))


def wait_for(condition, seconds=2.0):
    context = GLib.MainContext.default()
    deadline = time.monotonic() + seconds
    while not condition() and time.monotonic() < deadline:
        context.iteration(False)
        time.sleep(0.005)


@pytest.mark.parametrize("do_not_disturb", [True, False])
def test_urgent_banner_steps_down_to_normal(monkeypatch, do_not_disturb):
    connection = NotifyConnection()
    notifier = notify.Notifier(FakeHub(), connection)
    monkeypatch.setattr(notify, "BANNER_MS", 20)
    monkeypatch.setattr(notifier, "_do_not_disturb", lambda: do_not_disturb)
    shown = []
    notifier._show("A", "b", {}, urgent=True, on_shown=shown.append, pixels=notify.image_data(PNG))
    wait_for(lambda: len(connection.calls) >= 3)
    notifier.close()
    hints = [args[6] for method, args in connection.calls if method == "Notify"]
    assert all("image-data" in h for h in hints)
    if do_not_disturb:
        assert [h.get("urgency") for h in hints] == [2, None]
        assert connection.calls[2] == ("CloseNotification", (1,))
        assert shown == [1, 2]
    else:
        assert [h.get("urgency") for h in hints] == [None] and shown == [1]


def test_closing_an_urgent_banner_cancels_the_step_down(monkeypatch):
    connection = NotifyConnection()
    notifier = notify.Notifier(FakeHub(), connection)
    monkeypatch.setattr(notify, "BANNER_MS", 20)
    monkeypatch.setattr(notifier, "_do_not_disturb", lambda: True)
    notifier._show("A", "b", {}, urgent=True)
    notifier._on_closed(None, None, None, None, None, GLib.Variant("(uu)", (1, notify.CLOSED_BY_USER)))
    wait_for(lambda: False, seconds=0.1)
    notifier.close()
    assert [method for method, _ in connection.calls] == ["Notify"]


def test_reply_button_opens_the_reply_window_without_dismissing(monkeypatch):
    setup = MirrorSetup(monkeypatch)
    spawned = []
    monkeypatch.setattr(setup.notifier, "_spawn", spawned.append)
    monkeypatch.setattr(notify.Gio.DesktopAppInfo, "new", lambda _id: type("App", (), {"get_executable": lambda _s: "duplex"})())
    setup.post("k1", replyable=True)
    assert setup.actions == {"reply": ("Responder", "reply:dev:k1")}
    setup.notifier._actions[41] = {"reply": "reply:dev:k1"}
    setup.notifier._on_action(None, None, None, None, None, GLib.Variant("(us)", (41, "reply")))
    setup.user_closes(41)
    assert spawned == [["duplex", "--reply", "dev", "k1"]]
    assert setup.dismissed == []
    setup.post("k2")
    assert setup.actions == {}


def test_mirrored_title_names_the_phone_only_with_several(monkeypatch):
    from types import SimpleNamespace

    setup = MirrorSetup(monkeypatch)
    setup.post("k1")
    assert setup.shown[-1][0] == "WhatsApp: Maria"
    monkeypatch.setattr(FakeHub.store, "phones", [SimpleNamespace(id="dev", name="POCO"), SimpleNamespace(id="b", name="Flip")])
    setup.post("k2")
    assert setup.shown[-1][0] == "WhatsApp: Maria · POCO"


def test_mirrored_notification_is_quiet_while_another_computer_is_in_use(monkeypatch):
    setup = MirrorSetup(monkeypatch)
    setup.post("k1")
    assert setup.quiet is False
    monkeypatch.setattr(setup.notifier.hub, "active", False, raising=False)
    setup.post("k2")
    assert setup.quiet is False
    monkeypatch.setattr(setup.notifier.hub, "another_active", lambda: True, raising=False)
    setup.post("k3", urgent=True)
    assert setup.quiet is True and setup.shown[-1][3] is False
