import os
import shutil

from gi.repository import GObject, Gio, GLib, Nautilus

BUS_NAME = "io.github.shovelcheco2.Duplex.Service"
OBJECT_PATH = "/io/github/shovelcheco2/Duplex/Service"
INTERFACE = "io.github.shovelcheco2.Duplex1"
COMMAND = shutil.which("duplex-service") or os.path.expanduser("~/.local/bin/duplex-service")


def _phone_name() -> str | None:
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        reply = bus.call_sync(
            BUS_NAME, OBJECT_PATH, INTERFACE, "ListDevices", None, GLib.VariantType("(aa{sv})"),
            Gio.DBusCallFlags.NO_AUTO_START, 500, None,
        )
    except GLib.Error:
        return None
    devices = reply.unpack()[0]
    if not devices:
        return None
    return next((d for d in devices if d["connected"]), devices[0])["name"]


class DuplexMenu(GObject.GObject, Nautilus.MenuProvider):
    def get_file_items(self, files):
        paths = [f.get_location().get_path() for f in files if not f.is_directory()]
        if not paths or None in paths:
            return []
        name = _phone_name()
        if name is None:
            return []
        item = Nautilus.MenuItem(name="Duplex::Send", label=f"Enviar para {name}", icon="phone-symbolic")
        item.connect("activate", lambda _item: Gio.Subprocess.new([COMMAND, "send", *paths], Gio.SubprocessFlags.NONE))
        return [item]
