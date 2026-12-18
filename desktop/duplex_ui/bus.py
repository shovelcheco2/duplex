from collections.abc import Callable

from gi.repository import Gio, GLib

from duplex_service.ipc import BUS_NAME, INTERFACE, OBJECT_PATH


def error_message(error: GLib.Error) -> str:
    remote = Gio.DBusError.get_remote_error(error)
    if remote:
        return error.message.removeprefix(f"GDBus.Error:{remote}: ")
    return error.message


class ServiceClient:
    """Async wrapper around the service's D-Bus API. Callbacks run on the GTK main loop."""

    def __init__(self, on_signal: Callable[[str, tuple], None], on_owner: Callable[[bool], None]):
        self._on_signal = on_signal
        self._on_owner = on_owner
        self.proxy: Gio.DBusProxy | None = None
        Gio.DBusProxy.new_for_bus(
            Gio.BusType.SESSION, Gio.DBusProxyFlags.NONE, None,
            BUS_NAME, OBJECT_PATH, INTERFACE, None, self._ready,
        )

    def _ready(self, _source, result) -> None:
        try:
            self.proxy = Gio.DBusProxy.new_for_bus_finish(result)
        except GLib.Error as e:
            print(f"Duplex: sem barramento de sessão: {e.message}")
            self._on_owner(False)
            return
        self.proxy.connect("g-signal", lambda _p, _s, name, params: self._on_signal(name, params.unpack()))
        self.proxy.connect("notify::g-name-owner", lambda *_: self._on_owner(self.running))
        self._on_owner(self.running)

    @property
    def running(self) -> bool:
        return self.proxy is not None and self.proxy.get_name_owner() is not None

    def call(
        self,
        method: str,
        signature: str | None = None,
        *args,
        done: Callable[[tuple], None] | None = None,
        failed: Callable[[str], None] | None = None,
        timeout: int = 30_000,
    ) -> None:
        if self.proxy is None:
            if failed:
                failed("serviço indisponível")
            return
        params = GLib.Variant(f"({signature})", args) if signature else None

        def finish(proxy, result):
            try:
                value = proxy.call_finish(result)
            except GLib.Error as e:
                if failed:
                    failed(error_message(e))
                return
            if done:
                done(value.unpack() if value is not None else ())

        self.proxy.call(method, params, Gio.DBusCallFlags.NONE, timeout, None, finish)

    def start_service(self, failed: Callable[[str], None]) -> None:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)

        def finish(conn, result):
            try:
                conn.call_finish(result)
            except GLib.Error as e:
                failed(error_message(e))

        bus.call(
            "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "StartServiceByName",
            GLib.Variant("(su)", (BUS_NAME, 0)), None, Gio.DBusCallFlags.NONE, 30_000, None, finish,
        )
