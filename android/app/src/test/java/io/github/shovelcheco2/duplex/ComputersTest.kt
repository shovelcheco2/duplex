package io.github.shovelcheco2.duplex

import org.junit.Assert.assertEquals
import org.junit.Test

class ComputersTest {
    private val off = Link.Offline
    private val on = Link.Online

    @Test
    fun targetPrefersRequestThenSelectedThenWhoeverIsOnline() {
        val links = listOf("a" to off, "b" to on, "c" to off)
        assertEquals("c", chooseTarget("c", "a", links))
        assertEquals("b", chooseTarget(null, "a", links))
        assertEquals("b", chooseTarget(null, "b", links))
        assertEquals("b", chooseTarget("gone", "a", links))
        assertEquals("a", chooseTarget(null, "a", listOf("a" to off, "c" to off)))
        assertEquals("a", chooseTarget(null, "gone", listOf("a" to off)))
        assertEquals(null, chooseTarget(null, null, emptyList()))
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
