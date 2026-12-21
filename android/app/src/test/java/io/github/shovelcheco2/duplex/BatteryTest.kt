package io.github.shovelcheco2.duplex

import org.junit.Assert.assertEquals
import org.junit.Test

class BatteryTest {
    @Test
    fun alertFollowsTheSystemState() {
        assertEquals("low", batteryAlert(BatteryReading(15, charging = false, low = true, full = false)))
        assertEquals(null, batteryAlert(BatteryReading(15, charging = true, low = true, full = false)))
        assertEquals(null, batteryAlert(BatteryReading(50, charging = false, low = false, full = false)))
        assertEquals("full", batteryAlert(BatteryReading(100, charging = true, low = false, full = true)))
    }
}
