import time

import pytest
from gi.repository import GLib

from duplex_ui import files_menu


def run(monkeypatch, tmp_path, command, plugin):
    script = tmp_path / "Enviar com Duplex"
    script.touch()
    monkeypatch.setattr(files_menu, "INSTALL", command)
    monkeypatch.setattr(files_menu, "FALLBACK_SCRIPT", script)
    monkeypatch.setattr(files_menu, "available", lambda: plugin)
    results = []
    files_menu.install(lambda: results.append("ok"), results.append)
    deadline = time.monotonic() + 5
    while not results and time.monotonic() < deadline:
        GLib.MainContext.default().iteration(False)
    return results, script.exists()


def test_installed_replaces_the_script(monkeypatch, tmp_path):
    assert run(monkeypatch, tmp_path, ["true"], True) == (["ok"], False)


@pytest.mark.parametrize("command, text", [
    (["sh", "-c", "exit 126"], "cancelada"),
    (["sh", "-c", "exit 100"], "sudo apt install"),
    (["sh", "-c", "kill -9 $$"], "sudo apt install"),
    (["duplex-programa-inexistente"], "duplex-programa-inexistente"),
])
def test_failure_keeps_the_script(monkeypatch, tmp_path, command, text):
    results, script_kept = run(monkeypatch, tmp_path, command, False)
    assert len(results) == 1 and text in results[0]
    assert script_kept


def test_finds_the_plugin(tmp_path):
    assert not files_menu.available(tmp_path)
    plugin = tmp_path / "x86_64-linux-gnu/nautilus/extensions-4/libnautilus-python.so"
    plugin.parent.mkdir(parents=True)
    plugin.touch()
    assert files_menu.available(tmp_path)
