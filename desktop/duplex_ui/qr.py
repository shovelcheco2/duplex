import qrcode
from gi.repository import Gdk, GObject, Graphene, Gtk


class QrCode(Gtk.Widget):
    __gtype_name__ = "DuplexQrCode"

    def __init__(self, data: str, size: int = 240):
        super().__init__()
        code = qrcode.QRCode(border=2, error_correction=qrcode.constants.ERROR_CORRECT_M)
        code.add_data(data)
        code.make(fit=True)
        self._matrix = code.get_matrix()
        self._size = size
        self.set_size_request(size, size)
        self.set_halign(Gtk.Align.CENTER)
        self.set_accessible_role(Gtk.AccessibleRole.IMG)
        self.update_property([Gtk.AccessibleProperty.LABEL], ["Código QR de pareamento"])

    def do_snapshot(self, snapshot: Gtk.Snapshot) -> None:
        width, height = self.get_width(), self.get_height()
        cells = len(self._matrix)
        # Whole-pixel modules keep edges crisp; fractional ones blur into stripes that scanners misread.
        cell = max(1, min(width, height) // cells)
        side = cell * cells
        x0, y0 = (width - side) // 2, (height - side) // 2
        # The code must stay dark-on-light in dark themes too, or many scanners fail.
        white, black = Gdk.RGBA(), Gdk.RGBA()
        white.parse("#ffffff")
        black.parse("#000000")
        snapshot.append_color(white, Graphene.Rect().init(x0, y0, side, side))
        for row, line in enumerate(self._matrix):
            for col, dark in enumerate(line):
                if dark:
                    rect = Graphene.Rect().init(x0 + col * cell, y0 + row * cell, cell, cell)
                    snapshot.append_color(black, rect)


GObject.type_ensure(QrCode)
