package io.github.shovelcheco2.duplex

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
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

    fun save(cred: Credential) {
        val json = JSONObject()
            .put("host", cred.host)
            .put("port", cred.port)
            .put("fingerprint", b64url(cred.fingerprint))
            .put("device_id", cred.deviceId)
            .put("token", cred.token)
            .put("server_name", cred.serverName)
            .toString()
        val cipher = Cipher.getInstance(TRANSFORMATION).apply { init(Cipher.ENCRYPT_MODE, key()) }
        val sealed = cipher.iv + cipher.doFinal(json.toByteArray())
        prefs.edit().putString(PREF, Base64.getEncoder().encodeToString(sealed)).commit()
    }

    fun load(): Credential? {
        val sealed = prefs.getString(PREF, null)?.let { Base64.getDecoder().decode(it) } ?: return null
        return runCatching {
            val cipher = Cipher.getInstance(TRANSFORMATION).apply {
                init(Cipher.DECRYPT_MODE, key(), GCMParameterSpec(128, sealed, 0, IV_BYTES))
            }
            val json = JSONObject(String(cipher.doFinal(sealed, IV_BYTES, sealed.size - IV_BYTES)))
            Credential(
                json.getString("host"),
                json.getInt("port"),
                Base64.getUrlDecoder().decode(json.getString("fingerprint")),
                json.getString("device_id"),
                json.getString("token"),
                json.getString("server_name"),
            )
        }.getOrElse {
            clear()
            null
        }
    }

    fun clear() {
        prefs.edit().remove(PREF).commit()
    }

    private companion object {
        const val KEY_ALIAS = "duplex-credential"
        const val PREF = "sealed"
        const val TRANSFORMATION = "AES/GCM/NoPadding"
        const val IV_BYTES = 12
    }
}
