package io.github.shovelcheco2.duplex

import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Test

// Talks to a real desktop service started by tools/interop.sh, which also
// approves the pairing request. Skipped when DUPLEX_PAIR_URI is not set.
class InteropTest {
    private val uri = System.getenv("DUPLEX_PAIR_URI")

    private fun failure(block: suspend () -> Unit): DuplexException =
        runCatching { runBlocking { block() } }.exceptionOrNull() as? DuplexException
            ?: throw AssertionError("expected DuplexException")

    @Test
    fun pairsAndPingsWithPinnedCertificate() = runBlocking {
        assumeTrue(uri != null)
        val info = parsePairingUri(uri!!)

        val forged = info.fingerprint.copyOf().also { it[0] = (it[0].toInt() xor 1).toByte() }
        val wrongPin = PairingInfo(info.host, info.port, forged, info.secret, info.name)
        val mismatch = failure { DuplexClient.pair(wrongPin, "Teste JVM") }
        assertTrue(mismatch.message, mismatch.message!!.contains("não confere"))

        // The forged attempt must not have consumed the window: the secret is
        // only sent after the pin check succeeds.
        val cred = DuplexClient.pair(info, "Teste JVM")
        assertEquals(info.name, cred.serverName)

        val reused = failure { DuplexClient.pair(info, "Outro") }
        assertTrue(reused.message, reused.message!!.contains("expirou"))

        val pong = DuplexClient.ping(cred, "Teste JVM")
        assertEquals(info.name, pong.serverName)

        val badToken = failure { DuplexClient.ping(cred.copy(token = "x".repeat(43)), "Teste JVM") }
        assertTrue(badToken.revoked)
    }
}
