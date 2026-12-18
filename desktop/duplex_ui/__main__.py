import sys

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gio, Gtk  # noqa: E402

from .window import Window  # noqa: E402

APP_ID = "io.github.shovelcheco2.Duplex"
VERSION = "0.1.0"


class Application(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        about = Gio.SimpleAction(name="about")
        about.connect("activate", self._about)
        self.add_action(about)
        quit_action = Gio.SimpleAction(name="quit")
        quit_action.connect("activate", lambda *_: self.quit())
        self.add_action(quit_action)
        self.set_accels_for_action("app.quit", ["<Control>q"])
        self.set_accels_for_action("window.close", ["<Control>w"])
        self.set_accels_for_action("win.send-file", ["<Control>o"])
        self.set_accels_for_action("win.send-text", ["<Control>t"])
        self.set_accels_for_action("win.send-link", ["<Control>l"])
        self.set_accels_for_action("win.preferences", ["<Control>comma"])

    def do_activate(self):
        window = self.get_active_window() or Window(self)
        window.present()

    def _about(self, *_):
        Adw.AboutDialog(
            application_name="Duplex",
            application_icon=APP_ID,
            version=VERSION,
            developer_name="shovelcheco2",
            license_type=Gtk.License.MIT_X11,
            website="https://github.com/shovelcheco2/duplex",
            comments="Conecta o celular Android ao computador pela rede local.",
        ).present(self.get_active_window())


def main() -> int:
    return Application().run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
