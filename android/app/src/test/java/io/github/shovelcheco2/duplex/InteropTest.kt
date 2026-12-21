package io.github.shovelcheco2.duplex

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeout
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Test
import java.io.File
import java.io.FileOutputStream
import java.io.InputStream
import java.io.OutputStream
import java.nio.file.Files
import kotlin.random.Random

// Talks to a real desktop service started by tools/interop.sh, which also
// approves the pairing request and lets the test drive the desktop through its
// CLI. Skipped when DUPLEX_PAIR_URI is not set.
class InteropTest {
    private val uri = System.getenv("DUPLEX_PAIR_URI")

    private fun failure(block: suspend () -> Unit): DuplexException =
        runCatching { runBlocking { block() } }.exceptionOrNull() as? DuplexException
            ?: throw AssertionError("expected DuplexException")

    @Test
    fun pairsWithPinnedCertificateThenExchangesEverything() = runBlocking {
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

        if (System.getenv("DUPLEX_ROOT") != null) exchangeEverything(cred)
    }

    private class Bytes(override val name: String, private val data: ByteArray) : Source {
        override val size = data.size.toLong()
        override val mime = "application/octet-stream"
        override fun open(): InputStream = data.inputStream()
    }

    private class DirSink(private val dir: File) : Sink {
        override fun create(name: String, mime: String): Sink.Pending {
            val part = File(dir, "$name.part")
            return object : Sink.Pending {
                override val output: OutputStream = FileOutputStream(part)
                override fun commit(): String = File(dir, name).also { part.renameTo(it) }.path
                override fun discard() {
                    part.delete()
                }
            }
        }
    }

    private fun cli(vararg args: String): String {
        val root = System.getenv("DUPLEX_ROOT")!!
        val process = ProcessBuilder(listOf("$root/.venv/bin/python", "-m", "duplex_service") + args)
            .redirectErrorStream(true)
            .also {
                it.environment()["PYTHONPATH"] = "$root/desktop"
                it.environment()["XDG_DATA_HOME"] = System.getenv("DUPLEX_DATA")!!
            }
            .start()
        val out = process.inputStream.bufferedReader().readText()
        assertEquals(out, 0, process.waitFor())
        return out
    }

    private suspend fun until(what: String, check: () -> Boolean) {
        withTimeout(10_000) {
            while (!check()) delay(50)
        }
        assertTrue(what, check())
    }

    private suspend fun exchangeEverything(cred: Credential) {
        val received = Files.createTempDirectory("duplex-phone").toFile()
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
        var autoAccept = false
        // The upload is a .bin, which the desktop never opens: this checks it accepts the flag without launching anything.
        val phone = Phone(cred, "Teste JVM", DirSink(received), scope, autoAccept = { autoAccept }, openOnArrival = { true })
        val events = java.util.concurrent.CopyOnWriteArrayList<PhoneEvent>()
        scope.launch { phone.events.collect { events.add(it) } }
        try {
            phone.updateStatus(42, false, "low")
            phone.start()
            withTimeout(10_000) { phone.link.first { it == Link.Online } }
            until("bateria no desktop") { cli("status").contains("Teste JVM  conectado, bateria 42%") }

            val sent = phone.sendText("olá do celular")
            until("texto entregue") { phone.activity.value.first { it.id == sent.id }.delivered }

            cli("send-text", cred.deviceId, "olá do computador")
            until("texto recebido") { phone.activity.value.any { it.incoming && it.content == "olá do computador" } }

            val upload = Random(1).nextBytes(300_000)
            val offer = phone.sendFile(Bytes("foto do celular.bin", upload))
            until("oferta no desktop") { cli("transfers").contains(offer.id) }
            cli("accept", offer.id)
            until("upload concluído") { phone.transfers.value.first { it.id == offer.id }.state == TransferState.DONE }
            val stored = File(System.getenv("DUPLEX_DOWNLOADS")!!, "foto do celular.bin")
            assertArrayEquals(upload, stored.readBytes())

            val download = Random(2).nextBytes(500_000)
            val local = File(received.parentFile, "duplex-desktop-${System.nanoTime()}.bin").also { it.writeBytes(download) }
            cli("send-file", cred.deviceId, local.path)
            until("oferta no celular") { phone.transfers.value.any { it.incoming && it.state == TransferState.OFFERED } }
            val incoming = phone.transfers.value.first { it.incoming }
            phone.accept(incoming.id)
            until("download concluído") { phone.transfers.value.first { it.id == incoming.id }.state == TransferState.DONE }
            assertArrayEquals(download, File(received, local.name).readBytes())
            until("resultado no desktop") { cli("transfers").lines().any { incoming.id in it && it.endsWith("done") } }
            local.delete()

            autoAccept = true
            val again = File(received.parentFile, "duplex-auto-${System.nanoTime()}.bin").also { it.writeBytes(download) }
            cli("send-file", cred.deviceId, again.path)
            until("aceite automático no celular") { events.any { it is PhoneEvent.FileReceived && it.item.name == again.name } }
            assertArrayEquals(download, File(received, again.name).readBytes())
            again.delete()

            phone.stop()
            until("celular desconectado") { phone.link.value == Link.Offline }
            delay(300)
            val waiting = File(received.parentFile, "duplex-espera-${System.nanoTime()}.bin").also { it.writeBytes(download) }
            cli("send-file", cred.deviceId, waiting.path)
            cli("clip", "copiado com o celular fora")
            phone.start()
            until("arquivo guardado chega ao reconectar") { events.any { it is PhoneEvent.FileReceived && it.item.name == waiting.name } }
            until("área de transferência guardada") { events.contains(PhoneEvent.Clipboard("copiado com o celular fora")) }
            assertArrayEquals(download, File(received, waiting.name).readBytes())
            waiting.delete()

            cli("clip", "copiado no computador")
            until("área de transferência no celular") { events.contains(PhoneEvent.Clipboard("copiado no computador")) }
            phone.sendClipboard("copiado no celular")
            until("área de transferência sem histórico") { phone.activity.value.none { it.content == "copiado no celular" } }

            phone.deleteHistory(listOf(sent.id))
            until("exclusão do celular chega ao computador") { sent.id !in cli("history") }
            val fromComputer = phone.activity.value.first { it.content == "olá do computador" }
            assertTrue(fromComputer.id in cli("history"))
            cli("forget", fromComputer.id)
            until("exclusão do computador chega ao celular") { phone.activity.value.none { it.id == fromComputer.id } }

            phone.stop()
            until("celular desconectado de novo") { phone.link.value == Link.Offline }
            val offline = phone.transfers.value.first { it.name == waiting.name }
            phone.deleteHistory(listOf(offline.id))
            cli("forget")
            phone.start()
            until("limpeza do computador chega ao celular reconectado") {
                phone.activity.value.isEmpty() && phone.transfers.value.none { it.state.finished }
            }
            until("exclusão feita fora da rede chega ao computador") { offline.id !in cli("transfers") }

            phone.unpair()
            assertEquals(Link.Revoked, phone.link.value)
            assertTrue(cli("status").contains("Nenhum dispositivo pareado."))
        } finally {
            phone.stop()
            scope.cancel()
            received.deleteRecursively()
        }
    }
}
