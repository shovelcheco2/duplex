import logging

from gi.repository import Gio, GLib

from .pairing import b64encode

log = logging.getLogger("duplex")

AVAHI = "org.freedesktop.Avahi"
SERVICE_TYPE = "_duplex._tcp"
IF_UNSPEC = -1
PROTO_INET = 0


class Announcer:
    """DNS-SD through avahi-daemon, so a paired phone finds the computer after its IP changes."""

    def __init__(self, service):
        self.service = service
        self._group: str | None = None
        self._published: tuple | None = None
        try:
            self._bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        except GLib.Error as e:
            log.info("sem barramento do sistema, descoberta desligada (%s)", e.message)
            self._bus = None
        service.hub.subscribe(self._on_event)
        self.update()

    def _call(self, path: str, interface: str, method: str, params: GLib.Variant | None = None):
        return self._bus.call_sync(AVAHI, path, interface, method, params, None, Gio.DBusCallFlags.NONE, 5000, None)

    def _on_event(self, event: str, _data) -> None:
        if event == "state-changed":
            self.update()

    def update(self) -> None:
        if self._bus is None:
            return
        wanted = None
        if self.service.host is not None:
            wanted = (self.service.name, self.service.port, b64encode(self.service.identity.fingerprint))
        if wanted == self._published:
            return
        try:
            self._withdraw()
            if wanted is not None:
                self._publish(*wanted)
        except GLib.Error as e:
            # Without avahi-daemon the phone just keeps the address from pairing.
            log.warning("não consegui anunciar na rede (%s)", e.message)
            self._group = None
            self._published = None

    def _publish(self, name: str, port: int, fingerprint: str) -> None:
        (group,) = self._call("/", f"{AVAHI}.Server", "EntryGroupNew").unpack()
        txt = [list(item.encode()) for item in ("v=1", f"fp={fingerprint}")]
        self._call(
            group, f"{AVAHI}.EntryGroup", "AddService",
            GLib.Variant("(iiussssqaay)", (IF_UNSPEC, PROTO_INET, 0, name, SERVICE_TYPE, "", "", port, txt)),
        )
        self._call(group, f"{AVAHI}.EntryGroup", "Commit")
        self._group = group
        self._published = (name, port, fingerprint)
        log.info("anunciado na rede como %r", name)

    def _withdraw(self) -> None:
        if self._group is not None:
            try:
                self._call(self._group, f"{AVAHI}.EntryGroup", "Free")
            finally:
                self._group = None
                self._published = None

    def close(self) -> None:
        self.service.hub.unsubscribe(self._on_event)
        if self._bus is not None:
            try:
                self._withdraw()
            except GLib.Error:
                pass
