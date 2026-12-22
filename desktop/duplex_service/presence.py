import asyncio
import logging

from gi.repository import Gio, GLib

from .hub import Hub

log = logging.getLogger("duplex")

IDLE_LIMIT_MS = 2 * 60 * 1000
POLL_SECONDS = 5


async def _call(connection: Gio.DBusConnection, name: str, path: str, iface: str, method: str):
    future = asyncio.get_running_loop().create_future()

    def done(conn, result):
        try:
            value = conn.call_finish(result).unpack()[0]
        except GLib.Error as e:
            if not future.done():
                future.set_exception(e)
            return
        if not future.done():
            future.set_result(value)

    connection.call(name, path, iface, method, None, None, Gio.DBusCallFlags.NO_AUTO_START, 2000, None, done)
    return await future


async def read_active(connection: Gio.DBusConnection) -> bool:
    """In use: unlocked screen and some input in the last two minutes. Outside GNOME it counts as in use."""
    try:
        idle = await _call(
            connection, "org.gnome.Mutter.IdleMonitor", "/org/gnome/Mutter/IdleMonitor/Core",
            "org.gnome.Mutter.IdleMonitor", "GetIdletime",
        )
        locked = await _call(connection, "org.gnome.ScreenSaver", "/org/gnome/ScreenSaver", "org.gnome.ScreenSaver", "GetActive")
    except GLib.Error:
        return True
    return not locked and idle < IDLE_LIMIT_MS


class PresenceWatcher:
    def __init__(self, hub: Hub, connection: Gio.DBusConnection):
        self._task = asyncio.ensure_future(self._run(hub, connection))

    async def _run(self, hub: Hub, connection: Gio.DBusConnection) -> None:
        while True:
            try:
                await hub.set_active(await read_active(connection))
            except Exception:
                log.exception("falha ao ler se o computador está em uso")
            await asyncio.sleep(POLL_SECONDS)

    def close(self) -> None:
        self._task.cancel()
