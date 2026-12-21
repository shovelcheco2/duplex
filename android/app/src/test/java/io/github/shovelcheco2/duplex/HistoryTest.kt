package io.github.shovelcheco2.duplex

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.junit.Assert.assertEquals
import org.junit.Test
import java.nio.file.Files

class HistoryTest {
    private val note = Activity("0b5d8e3a-1f2c-4a6b-8c9d-0e1f2a3b4c5d", true, "link", "https://exemplo.com/", 10, true)
    private val done = TransferItem("7f1c9a52-3b0e-4c8e-9d6f-2a4b5c6d7e8f", false, "a.jpg", 5, "image/jpeg",
        TransferState.DONE, 5, location = "content://x/1", at = 20)
    private val running = TransferItem("1e2d3c4b-5a69-4788-9a0b-1c2d3e4f5a6b", true, "b.bin", 5, "application/octet-stream",
        TransferState.TRANSFERRING, 2, at = 30)

    @Test
    fun roundTripKeepsOnlyFinishedTransfers() {
        val saved = SavedHistory(listOf(note), listOf(running, done), mapOf("m" to "{}"), listOf("x"))
        val back = HistoryFile.decode(HistoryFile.encode(saved))
        assertEquals(saved.copy(transfers = listOf(done)), back)
    }

    @Test
    fun deletionSurvivesRestartUntilTheComputerConfirms() = runBlocking {
        val dir = Files.createTempDirectory("duplex-history").toFile()
        val cred = Credential("127.0.0.1", 1, ByteArray(32), "dev", "t".repeat(43), "PC")
        val sink = object : Sink {
            override fun create(name: String, mime: String) = throw UnsupportedOperationException()
        }
        try {
            HistoryFile(dir, "dev").save(SavedHistory(listOf(note), listOf(done)))
            val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
            val phone = Phone(cred, "Teste", sink, scope, history = HistoryFile(dir, "dev"))
            assertEquals(listOf(note), phone.activity.value)
            phone.deleteHistory(listOf(note.id, running.id))
            assertEquals(emptyList<Activity>(), phone.activity.value)
            withTimeout(5_000) {
                while (HistoryFile(dir, "dev").load().pendingDeletes != listOf(note.id)) delay(20)
            }
            scope.cancel()

            val reloaded = HistoryFile(dir, "dev").load()
            assertEquals(emptyList<Activity>(), reloaded.activity)
            assertEquals(listOf(done), reloaded.transfers)
        } finally {
            dir.deleteRecursively()
        }
    }
}
