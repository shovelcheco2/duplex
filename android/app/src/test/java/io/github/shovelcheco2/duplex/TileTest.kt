package io.github.shovelcheco2.duplex

import android.service.quicksettings.Tile
import org.junit.Assert.assertEquals
import org.junit.Test

class TileTest {
    @Test
    fun showsConnectionState() {
        assertEquals(TileLook(Tile.STATE_UNAVAILABLE, false, "Não pareado"), tileLook(null, Link.Online))
        assertEquals(TileLook(Tile.STATE_UNAVAILABLE, false, "Pareamento removido"), tileLook("PC", Link.Revoked))
        assertEquals(TileLook(Tile.STATE_ACTIVE, true, "PC"), tileLook("PC", Link.Online))
        assertEquals(TileLook(Tile.STATE_INACTIVE, false, "Conectando"), tileLook("PC", Link.Connecting))
        assertEquals(TileLook(Tile.STATE_INACTIVE, false, "Desconectado"), tileLook("PC", Link.Offline))
        assertEquals(TileLook(Tile.STATE_INACTIVE, false, "Desconectado"), tileLook("PC", Link.Failed("x")))
    }
}
