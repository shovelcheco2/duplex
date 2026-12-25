import shutil
from collections.abc import Callable
from pathlib import Path

from gi.repository import Gio, GLib

PLUGIN = "*/nautilus/extensions-4/libnautilus-python.so"
FALLBACK_SCRIPT = Path(GLib.get_user_data_dir(), "nautilus", "scripts", "Enviar com Duplex")
INSTALL = ["pkexec", "apt-get", "-o", "DPkg::Lock::Timeout=60", "install", "-y", "python3-nautilus"]

# pkexec: 126 when the password dialog is dismissed, 127 when authorization is denied.
NOT_AUTHORIZED = (126, 127)


def available(libraries: Path = Path("/usr/lib")) -> bool:
    return any(libraries.glob(PLUGIN))


def can_install() -> bool:
    return all(shutil.which(program) for program in ("nautilus", "pkexec", "apt-get"))


def failure(status: int) -> str:
    if status in NOT_AUTHORIZED:
        return "Instalação cancelada: a senha não foi confirmada"
    return "Não consegui instalar. No terminal: sudo apt install python3-nautilus"


def install(done: Callable[[], None], failed: Callable[[str], None]) -> None:
    def finished(process, result):
        try:
            process.wait_finish(result)
        except GLib.Error as error:
            failed(error.message)
            return
        status = process.get_exit_status() if process.get_if_exited() else -1
        if status == 0 and available():
            FALLBACK_SCRIPT.unlink(missing_ok=True)
            done()
        else:
            failed(failure(status))

    try:
        process = Gio.Subprocess.new(INSTALL, Gio.SubprocessFlags.NONE)
    except GLib.Error as error:
        failed(error.message)
        return
    process.wait_async(None, finished)


def close_files() -> None:
    Gio.Subprocess.new(["nautilus", "-q"], Gio.SubprocessFlags.NONE)
