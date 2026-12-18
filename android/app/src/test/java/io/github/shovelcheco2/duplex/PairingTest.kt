package io.github.shovelcheco2.duplex

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Test
import java.io.File

class PairingTest {
    private val fixtures = JSONObject(File(System.getProperty("duplex.fixtures"), "pairing.json").readText())

    @Test
    fun parsesValidFixtures() {
        val valid = fixtures.getJSONArray("valid")
        for (i in 0 until valid.length()) {
            val case = valid.getJSONObject(i)
            val info = parsePairingUri(case.getString("uri"))
            assertEquals(case.getString("host"), info.host)
            assertEquals(case.getInt("port"), info.port)
            assertEquals(case.getString("fp"), b64url(info.fingerprint))
            assertEquals(case.getString("s"), b64url(info.secret))
            assertEquals(case.getString("name"), info.name)
        }
    }

    @Test
    fun rejectsInvalidFixtures() {
        val invalid = fixtures.getJSONArray("invalid")
        for (i in 0 until invalid.length()) {
            val uri = invalid.getString(i)
            assertThrows(uri, PairingUriException::class.java) { parsePairingUri(uri) }
        }
    }
}
