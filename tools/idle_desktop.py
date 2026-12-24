"""An idle GNOME session, so the interop test checks presence without depending on the real one."""
from gi.repository import Gio, GLib

SERVICES = {
    "org.gnome.Mutter.IdleMonitor": ("/org/gnome/Mutter/IdleMonitor/Core", "GetIdletime", GLib.Variant("(t)", (3_600_000,))),
    "org.gnome.ScreenSaver": ("/org/gnome/ScreenSaver", "GetActive", GLib.Variant("(b)", (False,))),
}

bus = Gio.bus_get_sync(Gio.BusType.SESSION)
for name, (path, method, answer) in SERVICES.items():
    kind = answer.get_type_string()[1]
    xml = f'<node><interface name="{name}"><method name="{method}"><arg type="{kind}" direction="out"/></method></interface></node>'
    bus.register_object(
        path, Gio.DBusNodeInfo.new_for_xml(xml).interfaces[0],
        lambda *args, answer=answer: args[-1].return_value(answer), None, None,
    )
    Gio.bus_own_name_on_connection(bus, name, Gio.BusNameOwnerFlags.NONE, None, None)
GLib.MainLoop().run()
