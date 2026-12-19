import time

from gi.repository import GLib

from duplex_service import notify
from duplex_service.store import Transfer


class FakeHub:
    class store:
        @staticmethod
        def get(_device_id):
            return None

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
