package io.github.shovelcheco2.duplex

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

// The group in protocol/fixtures/group.json was signed by the desktop code; both ends must agree on it.
class GroupTest {
    private val fixture = JSONObject(File(System.getProperty("duplex.fixtures"), "group.json").readText())
    private val state = fixture.getJSONObject("state")

    private fun ids(name: String): Set<String> {
        val a = fixture.getJSONArray(name)
        return (0 until a.length()).map { a.getString(it) }.toSet()
    }

    @Test
    fun signedGroupFromTheDesktopIsReadTheSameWay() {
        val group = parseSync(state)
        assertEquals(ids("valid"), group.validMembers().map { it.id }.toSet())
        ids("removed").forEach { assertTrue(it in group.members); assertFalse(group.valid(it)) }
        ids("rejected").forEach { assertFalse(group.valid(it)) }
    }

    @Test
    fun recordOrderDoesNotMatter() {
        val reversed = JSONObject(state.toString())
        val members = state.getJSONArray("members")
        reversed.put("members", JSONArray((members.length() - 1 downTo 0).map { members.get(it) }))
        assertEquals(parseSync(state).validMembers().map { it.id }.toSet(), parseSync(reversed).validMembers().map { it.id }.toSet())
    }

    @Test
    fun joinSignatureFromTheFixtureVerifies() {
        val group = parseSync(state)
        val join = fixture.getJSONObject("join")
        val member = group.members.getValue(join.getString("member"))
        val text = GroupCrypto.joinText(join.getString("group"), join.getString("pin"), member.id, join.getLong("at"))
        assertTrue(GroupCrypto.verify(member.key, text, join.getString("sig")))
        assertFalse(GroupCrypto.verify(member.key, text + "x", join.getString("sig")))
    }

    @Test
    fun savedStateRoundTrips() {
        val group = parseSync(state)
        val again = GroupState.load(JSONObject(group.payload().toString()))
        assertEquals(group.validMembers(), again.validMembers())
        assertEquals(group.payload().toString(), again.payload().toString())
    }
}
