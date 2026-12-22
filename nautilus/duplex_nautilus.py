import os
import shutil

from gi.repository import GObject, Gio, GLib, Nautilus

BUS_NAME = "io.github.shovelcheco2.Duplex.Service"
OBJECT_PATH = "/io/github/shovelcheco2/Duplex/Service"
INTERFACE = "io.github.shovelcheco2.Duplex1"
COMMAND = shutil.which("duplex-service") or os.path.expanduser("~/.local/bin/duplex-service")


def _phones() -> list[dict]:
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        reply = bus.call_sync(
            BUS_NAME, OBJECT_PATH, INTERFACE, "ListDevices", None, GLib.VariantType("(aa{sv})"),
            Gio.DBusCallFlags.NO_AUTO_START, 500, None,
        )
    except GLib.Error:
        return []
    return reply.unpack()[0]


class DuplexMenu(GObject.GObject, Nautilus.MenuProvider):
    def get_file_items(self, files):
        paths = [f.get_location().get_path() for f in files if not f.is_directory()]
        if not paths or None in paths:
            return []
        phones = _phones()
        # Connected phones first, so the likely target is on top.
        phones.sort(key=lambda d: not d["connected"])
        items = []
        for phone in phones:
            item = Nautilus.MenuItem(name=f"Duplex::Send::{phone['id']}", label=f"Enviar para {phone['name']}", icon="computer-symbolic" if phone.get("kind") == "computer" else "phone-symbolic")
            item.connect("activate", lambda _item, device_id=phone["id"]: Gio.Subprocess.new(
                [COMMAND, "send", "--to", device_id, *paths], Gio.SubprocessFlags.NONE))
            items.append(item)
        return items
