package io.github.shovelcheco2.duplex

import org.json.JSONArray
import org.json.JSONObject
import java.security.KeyFactory
import java.security.MessageDigest
import java.security.Signature
import java.security.interfaces.ECPublicKey
import java.security.spec.X509EncodedKeySpec
import java.util.Base64

// Same records, texts and rules as desktop/duplex_service/group.py; protocol/fixtures/group.json checks both.

data class Member(val id: String, val kind: String, val key: String, val pin: String?, val by: String, val at: Long, val sig: String) {
    fun text(group: String) = listOf("duplex-member-v1", group, id, kind, key, pin.orEmpty(), by, at.toString()).joinToString("\n")

    fun toJson(): JSONObject = JSONObject().put("id", id).put("kind", kind).put("key", key).put("by", by).put("at", at).put("sig", sig)
        .also { json -> pin?.let { json.put("pin", it) } }
}

data class Profile(val id: String, val name: String, val addresses: List<String>, val at: Long, val sig: String) {
    fun text(group: String) = listOf("duplex-profile-v1", group, id, name, addresses.joinToString(" "), at.toString()).joinToString("\n")

    fun toJson(): JSONObject =
        JSONObject().put("id", id).put("name", name).put("addresses", JSONArray(addresses)).put("at", at).put("sig", sig)
}

data class Removal(val id: String, val by: String, val at: Long, val sig: String) {
    fun text(group: String) = listOf("duplex-removal-v1", group, id, by, at.toString()).joinToString("\n")

    fun toJson(): JSONObject = JSONObject().put("id", id).put("by", by).put("at", at).put("sig", sig)
}

object GroupCrypto {
    const val CLOCK_SKEW_MS = 10 * 60 * 1000L

    fun b64url(data: ByteArray): String = Base64.getUrlEncoder().withoutPadding().encodeToString(data)

    fun memberId(spki: ByteArray): String = b64url(MessageDigest.getInstance("SHA-256").digest(spki))

    fun spki(key: String): ByteArray? = runCatching { Base64.getDecoder().decode(key) }.getOrNull()

    fun joinText(group: String, pin: String, member: String, at: Long) =
        listOf("duplex-join-v1", group, pin, member, at.toString()).joinToString("\n")

    fun verify(key: String, text: String, sig: String): Boolean = runCatching {
        val public = KeyFactory.getInstance("EC").generatePublic(X509EncodedKeySpec(spki(key))) as? ECPublicKey
            ?: return false
        // P-256 has a 256-bit field; anything else is not a key this protocol uses.
        if (public.params.curve.field.fieldSize != 256) return false
        Signature.getInstance("SHA256withECDSA").run {
            initVerify(public)
            update(text.toByteArray())
            verify(Base64.getDecoder().decode(sig))
        }
    }.getOrDefault(false)

}

fun parseSync(p: JSONObject): GroupState {
    val state = GroupState(p.getString("group"))
    state.merge(members(p), profiles(p), removals(p))
    return state
}

private fun members(p: JSONObject): List<Member> {
    val a = p.getJSONArray("members")
    return (0 until a.length()).map { a.getJSONObject(it) }.map {
        Member(it.getString("id"), it.getString("kind"), it.getString("key"), it.optString("pin").takeIf { _ -> it.has("pin") },
            it.getString("by"), it.getLong("at"), it.getString("sig"))
    }
}

private fun profiles(p: JSONObject): List<Profile> {
    val a = p.getJSONArray("profiles")
    return (0 until a.length()).map { a.getJSONObject(it) }.map { o ->
        val addresses = o.getJSONArray("addresses")
        Profile(o.getString("id"), o.getString("name"), (0 until addresses.length()).map { addresses.getString(it) },
            o.getLong("at"), o.getString("sig"))
    }
}

private fun removals(p: JSONObject): List<Removal> {
    val a = p.getJSONArray("removals")
    return (0 until a.length()).map { a.getJSONObject(it) }.map {
        Removal(it.getString("id"), it.getString("by"), it.getLong("at"), it.getString("sig"))
    }
}

/** The records of one group; validity depends only on the records, never on the order they arrived in. */
class GroupState(val group: String) {
    val members = LinkedHashMap<String, Member>()
    val profiles = LinkedHashMap<String, Profile>()
    val removals = LinkedHashMap<String, Removal>()

    fun valid(id: String) = validAt(id, Long.MAX_VALUE / 2)

    fun validAt(id: String, t: Long, seen: Set<String> = emptySet()): Boolean {
        val member = members[id] ?: return false
        if (member.at > t + GroupCrypto.CLOCK_SKEW_MS || id in seen) return false
        val removal = removals[id]
        if (removal != null && removal.at in member.at..t) return false
        if (member.by == id) return id == group
        return validAt(member.by, member.at, seen + id)
    }

    fun validMembers() = members.values.filter { valid(it.id) }

    fun payload(): JSONObject = JSONObject()
        .put("group", group)
        .put("members", JSONArray(members.values.map { it.toJson() }))
        .put("profiles", JSONArray(profiles.values.filter { it.id in members }.map { it.toJson() }))
        .put("removals", JSONArray(removals.values.map { it.toJson() }))

    private fun memberOk(m: Member): Boolean {
        val spki = GroupCrypto.spki(m.key) ?: return false
        if (m.kind !in setOf("phone", "computer") || GroupCrypto.memberId(spki) != m.id || (m.kind == "computer") != (m.pin != null)) {
            return false
        }
        if (m.by == m.id) return m.id == group && GroupCrypto.verify(m.key, m.text(group), m.sig)
        val signer = members[m.by] ?: return false
        return validAt(m.by, m.at) && GroupCrypto.verify(signer.key, m.text(group), m.sig)
    }

    private fun acceptMember(m: Member): Boolean {
        val current = members[m.id]
        if (current != null && (current.at >= m.at || current.key != m.key)) return false
        if (!memberOk(m)) return false
        members[m.id] = m
        return true
    }

    private fun acceptProfile(p: Profile): Boolean {
        val current = profiles[p.id]
        if (current != null && current.at >= p.at) return false
        if (!valid(p.id) || !GroupCrypto.verify(members.getValue(p.id).key, p.text(group), p.sig)) return false
        profiles[p.id] = p
        return true
    }

    private fun acceptRemoval(r: Removal): Boolean {
        val current = removals[r.id]
        if (current != null && current.at >= r.at) return false
        val signer = members[r.by] ?: return false
        // The removed member may sign its own removal (leaving).
        if (!(validAt(r.by, r.at) || r.by == r.id) || !GroupCrypto.verify(signer.key, r.text(group), r.sig)) return false
        removals[r.id] = r
        return true
    }

    /** Accepts what a currently valid member signed, repeating until nothing new; true if anything changed. */
    fun merge(members: List<Member>, profiles: List<Profile>, removals: List<Removal>): Boolean {
        var changed = false
        val pendingMembers = members.toMutableList()
        val pendingRemovals = removals.toMutableList()
        var progress = true
        while (progress) {
            progress = false
            pendingMembers.removeAll { m -> acceptMember(m).also { if (it) { progress = true; changed = true } } }
            pendingRemovals.removeAll { r -> acceptRemoval(r).also { if (it) { progress = true; changed = true } } }
        }
        for (p in profiles) changed = acceptProfile(p) || changed
        return changed
    }

    fun mergeSync(p: JSONObject): Boolean = p.getString("group") == group && merge(members(p), profiles(p), removals(p))

    fun copy(): GroupState = GroupState(group).also {
        it.members.putAll(members)
        it.profiles.putAll(profiles)
        it.removals.putAll(removals)
    }

    companion object {
        /** A saved state, trusted as written by this app. */
        fun load(p: JSONObject): GroupState = GroupState(p.getString("group")).also { state ->
            members(p).forEach { state.members[it.id] = it }
            profiles(p).forEach { state.profiles[it.id] = it }
            removals(p).forEach { state.removals[it.id] = it }
        }
    }
}
