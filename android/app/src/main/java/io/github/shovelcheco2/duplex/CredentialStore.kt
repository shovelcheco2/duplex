package io.github.shovelcheco2.duplex

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import org.json.JSONArray
import org.json.JSONObject
import java.security.KeyStore
import java.util.Base64
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

// The credential is encrypted with a non-exportable Android Keystore key, so a
// copy of the app's data directory alone does not reveal the token.
class CredentialStore(context: Context) {
    private val prefs = context.getSharedPreferences("credential", Context.MODE_PRIVATE)

    private fun key(): SecretKey {
        val store = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        (store.getKey(KEY_ALIAS, null) as? SecretKey)?.let { return it }
        val spec = KeyGenParameterSpec.Builder(KEY_ALIAS, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
            .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
            .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
            .setKeySize(256)
            .build()
        return KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore")
            .apply { init(spec) }
            .generateKey()
    }

    /** Adds or replaces the pairing with the same device id or the same computer certificate. */
    fun save(cred: Credential) {
        val others = loadAll().filterNot { it.deviceId == cred.deviceId || it.fingerprint.contentEquals(cred.fingerprint) }
        write(others + cred)
    }

    fun remove(deviceId: String) = write(loadAll().filterNot { it.deviceId == deviceId })

    fun loadAll(): List<Credential> {
        prefs.getString(PREF_ALL, null)?.let { sealed ->
            return runCatching { decodeAll(JSONArray(open(sealed))) }.getOrElse {
                prefs.edit().remove(PREF_ALL).commit()
                emptyList()
            }
        }
        // Before 0.10 there was a single pairing under PREF.
        val single = prefs.getString(PREF, null) ?: return emptyList()
        val migrated = runCatching { listOf(decode(JSONObject(open(single)))) }.getOrDefault(emptyList())
        write(migrated)
        return migrated
    }

    fun clear() {
        prefs.edit().remove(PREF).remove(PREF_ALL).commit()
    }

    private fun write(all: List<Credential>) {
        val json = JSONArray(all.map(::encode)).toString()
        val cipher = Cipher.getInstance(TRANSFORMATION).apply { init(Cipher.ENCRYPT_MODE, key()) }
        val sealed = cipher.iv + cipher.doFinal(json.toByteArray())
        prefs.edit().putString(PREF_ALL, Base64.getEncoder().encodeToString(sealed)).remove(PREF).commit()
    }

    private fun open(stored: String): String {
        val sealed = Base64.getDecoder().decode(stored)
        val cipher = Cipher.getInstance(TRANSFORMATION).apply {
            init(Cipher.DECRYPT_MODE, key(), GCMParameterSpec(128, sealed, 0, IV_BYTES))
        }
        return String(cipher.doFinal(sealed, IV_BYTES, sealed.size - IV_BYTES))
    }

    private fun encode(cred: Credential) = JSONObject()
        .put("host", cred.host)
        .put("port", cred.port)
        .put("fingerprint", b64url(cred.fingerprint))
        .put("device_id", cred.deviceId)
        .put("token", cred.token)
        .put("server_name", cred.serverName)

    private fun decode(json: JSONObject) = Credential(
        json.getString("host"),
        json.getInt("port"),
        Base64.getUrlDecoder().decode(json.getString("fingerprint")),
        json.getString("device_id"),
        json.getString("token"),
        json.getString("server_name"),
    )

    private fun decodeAll(array: JSONArray) = (0 until array.length()).map { decode(array.getJSONObject(it)) }

    private companion object {
        const val KEY_ALIAS = "duplex-credential"
        const val PREF = "sealed"
        const val PREF_ALL = "sealed_all"
        const val TRANSFORMATION = "AES/GCM/NoPadding"
        const val IV_BYTES = 12
    }
}
