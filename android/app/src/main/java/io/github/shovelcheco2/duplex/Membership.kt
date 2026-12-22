package io.github.shovelcheco2.duplex

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import org.json.JSONObject
import java.io.File
import java.security.KeyPairGenerator
import java.security.KeyStore
import java.security.PrivateKey
import java.security.Signature
import java.security.spec.ECGenParameterSpec
import java.util.Base64

/** This phone's group key, kept in the Android Keystore; the private half never leaves it. */
class GroupKey {
    private val store = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }

    private fun entry(): KeyStore.PrivateKeyEntry {
        (store.getEntry(ALIAS, null) as? KeyStore.PrivateKeyEntry)?.let { return it }
        KeyPairGenerator.getInstance(KeyProperties.KEY_ALGORITHM_EC, "AndroidKeyStore").run {
            initialize(
                KeyGenParameterSpec.Builder(ALIAS, KeyProperties.PURPOSE_SIGN)
                    .setAlgorithmParameterSpec(ECGenParameterSpec("secp256r1"))
                    .setDigests(KeyProperties.DIGEST_SHA256)
                    .build(),
            )
            generateKeyPair()
        }
        return store.getEntry(ALIAS, null) as KeyStore.PrivateKeyEntry
    }

    val key: String by lazy { Base64.getEncoder().encodeToString(entry().certificate.publicKey.encoded) }
    val id: String by lazy { GroupCrypto.memberId(entry().certificate.publicKey.encoded) }

    fun sign(text: String): String = Signature.getInstance("SHA256withECDSA").run {
        initSign(entry().privateKey as PrivateKey)
        update(text.toByteArray())
        Base64.getEncoder().encodeToString(sign())
    }

    private companion object {
        const val ALIAS = "duplex_group"
    }
}

/**
 * This phone's copy of the group. The records are signed, not secret, so a plain file is enough;
 * every change is saved before anyone else hears of it.
 */
class Membership(context: Context, val signer: GroupKey = GroupKey(), private val clock: () -> Long = System::currentTimeMillis) {
    private val file = File(context.filesDir, "group.json")

    @Volatile var state: GroupState? = runCatching { GroupState.load(JSONObject(file.readText())) }.getOrNull()
        private set

    val id: String? get() = state?.takeIf { it.valid(signer.id) }?.group

    private fun save() {
        val current = state
        if (current == null) {
            file.delete()
            return
        }
        val tmp = File(file.path + ".tmp")
        tmp.writeText(current.payload().toString())
        if (!tmp.renameTo(file)) tmp.delete()
    }

    /** A group.sync from a paired computer; true when something changed. */
    fun receive(payload: JSONObject): Boolean {
        val current = state
        if (current == null || id == null) {
            // Nothing to keep: take the computer's group if it lists this phone.
            val adopted = parseSync(payload)
            if (!adopted.valid(signer.id)) return false
            state = adopted
            save()
            return true
        }
        val merged = current.copy()
        if (!merged.mergeSync(payload)) return false
        state = merged
        save()
        return true
    }

    /** Admits a computer this phone paired with (its pin checked in TLS); returns the new group.sync or null. */
    fun admitComputer(key: String, pin: ByteArray): JSONObject? {
        val current = state ?: return null
        if (id == null) return null
        val spki = GroupCrypto.spki(key) ?: return null
        val mid = GroupCrypto.memberId(spki)
        if (current.valid(mid)) return null
        val at = after(current.removals[mid])
        val draft = Member(mid, "computer", key, GroupCrypto.b64url(pin), signer.id, at, "")
        val member = draft.copy(sig = signer.sign(draft.text(current.group)))
        val merged = current.copy()
        if (!merged.merge(listOf(member), emptyList(), emptyList())) return null
        state = merged
        save()
        return merged.payload()
    }

    /** Removes a member everywhere; returns the new group.sync or null when there was nothing to remove. */
    fun remove(mid: String): JSONObject? {
        val current = state ?: return null
        if (id == null || !current.valid(mid)) return null
        val draft = Removal(mid, signer.id, after(current.members[mid], current.removals[mid]), "")
        val merged = current.copy()
        merged.removals[mid] = draft.copy(sig = signer.sign(draft.text(current.group)))
        state = merged
        save()
        return merged.payload()
    }

    /** Signs this phone's name into the group so the other phones can show it; the new group.sync, or null. */
    fun setProfile(name: String): JSONObject? {
        val current = state ?: return null
        if (id == null) return null
        val existing = current.profiles[signer.id]
        if (existing != null && existing.name == name && existing.addresses.isEmpty()) return null
        val draft = Profile(signer.id, name, emptyList(), maxOf(clock(), (existing?.at ?: -1L) + 1), "")
        val merged = current.copy()
        merged.profiles[signer.id] = draft.copy(sig = signer.sign(draft.text(current.group)))
        state = merged
        save()
        return merged.payload()
    }

    /** The other phones of the group with the name each one signed. */
    fun phones(): List<Pair<String, String>> {
        val current = state ?: return emptyList()
        return current.validMembers().filter { it.kind == "phone" && it.id != signer.id }
            .mapNotNull { m -> current.profiles[m.id]?.let { m.id to it.name } }
    }

    fun leave() {
        state = null
        save()
    }

    /** The member behind a computer pairing, matched by its certificate pin. */
    fun computerFor(pin: ByteArray): Member? {
        val encoded = GroupCrypto.b64url(pin)
        return state?.members?.values?.firstOrNull { it.kind == "computer" && it.pin == encoded }
    }

    fun joinRequest(computer: Member, deviceName: String): JSONObject {
        val current = requireNotNull(state)
        val at = clock()
        val pin = requireNotNull(computer.pin)
        return JSONObject()
            .put("v", Protocol.VERSION)
            .put("group", current.group)
            .put("member", signer.id)
            .put("at", at)
            .put("sig", signer.sign(GroupCrypto.joinText(current.group, pin, signer.id, at)))
            .put("device_name", deviceName)
            .put("state", current.payload())
    }

    private fun after(vararg records: Any?): Long = maxOf(clock(), records.maxOfOrNull {
        when (it) {
            is Member -> it.at + 1
            is Removal -> it.at + 1
            else -> 0L
        }
    } ?: 0L)
}
