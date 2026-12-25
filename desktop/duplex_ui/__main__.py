import sys

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("PangoCairo", "1.0")
gi.require_version("GdkPixbuf", "2.0")

from pathlib import Path  # noqa: E402

from gi.repository import Adw, Gdk, Gio, Gtk, PangoCairo  # noqa: E402

from .reply import ReplyWindow, is_reply  # noqa: E402
from .window import Window  # noqa: E402

APP_ID = "io.github.shovelcheco2.Duplex"
VERSION = "0.10.2"


class Application(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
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

    def do_startup(self):
        Adw.Application.do_startup(self)
        # The console look is dark by design; it does not follow the light system theme.
        Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_DARK)
        fonts = Path(__file__).with_name("fonts")
        font_map = PangoCairo.FontMap.get_default()
        for name in ("Lexend.ttf", "JetBrainsMono.ttf"):
            font_map.add_font_file(str(fonts / name))
        Gtk.IconTheme.get_for_display(Gdk.Display.get_default()).add_search_path(str(Path(__file__).with_name("icons")))
        css = Gtk.CssProvider()
        css.load_from_path(str(Path(__file__).with_name("style.css")))
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    def do_command_line(self, command_line):
        args = command_line.get_arguments()[1:]
        if is_reply(args):
            ReplyWindow(self, args[1], args[2]).present()
        else:
            self.activate()
        return 0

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
