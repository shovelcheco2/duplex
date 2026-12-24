package io.github.shovelcheco2.duplex

import org.junit.Assert.assertEquals
import org.junit.Test

class ComputersTest {
    private val off = Link.Offline
    private val on = Link.Online

    @Test
    fun targetPrefersRequestThenSelectedThenWhoeverIsOnline() {
        val links = listOf(Reach("a", off), Reach("b", on), Reach("c", off))
        assertEquals("c", chooseTarget("c", "a", links))
        assertEquals("b", chooseTarget(null, "a", links))
        assertEquals("b", chooseTarget(null, "b", links))
        assertEquals("b", chooseTarget("gone", "a", links))
        assertEquals("a", chooseTarget(null, "a", listOf(Reach("a", off), Reach("c", off))))
        assertEquals("a", chooseTarget(null, "gone", listOf(Reach("a", off))))
        assertEquals(null, chooseTarget(null, null, emptyList()))
    }

    @Test
    fun computerInUseWinsOnlyAmongSeveralOnline() {
        val home = Reach("casa", on, inUse = true)
        val laptop = Reach("note", on, inUse = false)
        assertEquals("casa", chooseTarget(null, "note", listOf(home, laptop)))
        assertEquals("note", chooseTarget("note", "casa", listOf(home, laptop)))
        // Both in use, or none: the selected one decides.
        assertEquals("note", chooseTarget(null, "note", listOf(home, laptop.copy(inUse = true))))
        assertEquals("note", chooseTarget(null, "note", listOf(home.copy(inUse = false), laptop)))
        assertEquals("note", chooseTarget(null, "note", listOf(home.copy(link = off), laptop)))
    }

    @Test
    fun openingTheAppShowsTheComputerInUseAsLinksAndPresenceArrive() {
        val desktop = Reach("pc", Link.Connecting)
        val laptop = Reach("note", Link.Connecting)
        fun shown(vararg computers: Reach) = chooseTarget(null, "pc", computers.toList())
        assertEquals("pc", shown(desktop, laptop))
        assertEquals("note", shown(desktop, laptop.copy(link = on)))
        assertEquals("note", shown(desktop, laptop.copy(link = on, inUse = false)))
        // Both online before the idle one says so, then after.
        assertEquals("pc", shown(desktop.copy(link = on), laptop.copy(link = on)))
        assertEquals("note", shown(desktop.copy(link = on, inUse = false), laptop.copy(link = on)))
        assertEquals("pc", shown(desktop.copy(link = on, inUse = false), laptop.copy(link = on, inUse = false)))
        assertEquals("pc", shown(desktop.copy(link = off), laptop.copy(link = off)))
    }

    @Test
    fun summaryNamesOnlineComputersElseTheSelectedOne() {
        assertEquals(Summary(null, off), summarize(emptyList(), null))
        assertEquals(Summary("PC", on), summarize(listOf("PC" to on), "PC"))
        assertEquals(Summary("Casa, Notebook", on), summarize(listOf("Casa" to on, "Notebook" to on, "X" to off), "X"))
        assertEquals(Summary("Notebook", Link.Connecting), summarize(listOf("Casa" to Link.Connecting, "Notebook" to off), "Notebook"))
        assertEquals(Summary("Casa", off), summarize(listOf("Casa" to off, "Notebook" to off), null))
    }
}
