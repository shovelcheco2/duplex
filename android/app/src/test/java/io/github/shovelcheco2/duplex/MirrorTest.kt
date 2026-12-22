package io.github.shovelcheco2.duplex

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class MirrorTest {
    private val on = AppChoice("WhatsApp", send = true)

    private fun mirror(
        choice: AppChoice? = on, ongoing: Boolean = false, summary: Boolean = false, secret: Boolean = false,
        clearable: Boolean = true, title: String? = "Maria", text: String? = "oi", canReply: Boolean = false,
    ) = mirrored(choice, ongoing, summary, secret, clearable, title, text, canReply)

    @Test
    fun replyOnlyWhenTheAppOffersItAndTheChoiceIsInteractive() {
        assertEquals(true, mirror(canReply = true)!!.replyable)
        assertEquals(false, mirror()!!.replyable)
        assertEquals(false, mirror(choice = on.copy(interactive = false), canReply = true)!!.replyable)
        assertEquals(true, mirror(choice = on.copy(hide = true), canReply = true)!!.replyable)
    }

    @Test
    fun onlyChosenAppsAndRealNotificationsLeave() {
        assertNull(mirror(choice = null))
        assertNull(mirror(choice = AppChoice("WhatsApp")))
        assertNull(mirror(ongoing = true))
        assertNull(mirror(summary = true))
        assertEquals(Mirrored("WhatsApp", "Maria", "oi", urgent = false, dismissable = true, picture = true), mirror())
    }

    @Test
    fun contentIsHiddenWhenAskedOrSecret() {
        assertEquals(Mirrored("WhatsApp", null, null, false, true, picture = false), mirror(choice = on.copy(hide = true)))
        assertEquals(Mirrored("WhatsApp", null, null, false, true, picture = false), mirror(secret = true))
    }

    @Test
    fun choicesShapeUrgencyAndDismissal() {
        assertTrue(mirror(choice = on.copy(urgent = true))!!.urgent)
        assertEquals(false, mirror(choice = on.copy(interactive = false))!!.dismissable)
        assertEquals(false, mirror(clearable = false)!!.dismissable)
    }

    @Test
    fun heldNotificationsKeepTheLastWordAndExpire() {
        var now = 0L
        val held = HeldNotifications { now }
        held.hold("a", "a1")
        held.hold("b", "b1")
        now = 10_000
        held.hold("a", "a2")
        assertEquals(listOf("b1", "a2"), held.drain())
        assertEquals(emptyList<String>(), held.drain())
        held.hold("c", "c1")
        now += HeldNotifications.HOLD_MS - 1
        held.hold("d", "d1")
        now += 2
        assertEquals(listOf("d1"), held.drain())
    }

    @Test
    fun textIsFittedToWhatTheDesktopAccepts() {
        val item = mirror(title = "Ana\nSilva\u2028 👩\u200d🍳 ", text = "😀".repeat(2001))!!
        assertEquals("Ana Silva  👩\u200d🍳", item.title)
        assertEquals(2000, item.text!!.codePointCount(0, item.text!!.length))
        assertTrue(Protocol.validLine(item.title, 200) && Protocol.validBody(item.text, 2000))
        assertNull(mirror(title = " \n ", text = "")!!.title)
    }
}
