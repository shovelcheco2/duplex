package io.github.shovelcheco2.duplex

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Test
import java.io.File

// Runs the same fixtures as the desktop tests so both ends agree on the contract.
class ProtocolTest {
    private val fixtures = JSONObject(File(System.getProperty("duplex.fixtures"), "messages.json").readText())

    @Test
    fun acceptsValidFixtures() {
        val valid = fixtures.getJSONArray("valid")
        for (i in 0 until valid.length()) {
            val obj = valid.getJSONObject(i)
            val message = Protocol.parse(obj.toString())
            assertEquals(obj.getString("type"), message.type)
            assertEquals(obj.getString("id"), message.id)
        }
    }

    @Test
    fun rejectsInvalidFixturesWithTheSameCode() {
        val invalid = fixtures.getJSONArray("invalid")
        for (i in 0 until invalid.length()) {
            val case = invalid.getJSONObject(i)
            val error = assertThrows(case.getString("raw"), Protocol.Error::class.java) {
                Protocol.parse(case.getString("raw"))
            }
            assertEquals(case.getString("raw"), case.getString("error"), error.code)
        }
    }

    @Test
    fun rejectsOversizedMessage() {
        val big = Protocol.build("hello", JSONObject().put("name", "x".repeat(Protocol.MAX_MESSAGE_BYTES)).put("capabilities", org.json.JSONArray()))
        assertThrows(Protocol.Error::class.java) { Protocol.parse(big) }
    }
}
