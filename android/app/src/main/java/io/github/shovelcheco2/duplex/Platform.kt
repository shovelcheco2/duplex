package io.github.shovelcheco2.duplex

import android.content.BroadcastReceiver
import android.content.ContentResolver
import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.net.Uri
import android.os.BatteryManager
import android.os.Environment
import android.provider.MediaStore
import android.provider.OpenableColumns
import java.io.InputStream
import java.io.OutputStream

/**
 * Pictures and videos land in Pictures/Duplex (so the gallery shows them), everything else in
 * Downloads/Duplex. MediaStore needs no storage permission for files the app creates.
 */
class MediaStoreSink(private val resolver: ContentResolver) : Sink {
    override fun create(name: String, mime: String): Sink.Pending {
        val (collection, folder) = when {
            mime.startsWith("image/") ->
                MediaStore.Images.Media.getContentUri(MediaStore.VOLUME_EXTERNAL_PRIMARY) to Environment.DIRECTORY_PICTURES
            mime.startsWith("video/") ->
                MediaStore.Video.Media.getContentUri(MediaStore.VOLUME_EXTERNAL_PRIMARY) to Environment.DIRECTORY_PICTURES
            else ->
                MediaStore.Downloads.getContentUri(MediaStore.VOLUME_EXTERNAL_PRIMARY) to Environment.DIRECTORY_DOWNLOADS
        }
        val values = ContentValues().apply {
            // A leading dot would hide the file.
            put(MediaStore.MediaColumns.DISPLAY_NAME, name.trimStart('.', ' ').ifEmpty { "arquivo" })
            put(MediaStore.MediaColumns.MIME_TYPE, mime)
            put(MediaStore.MediaColumns.RELATIVE_PATH, "$folder/Duplex")
            put(MediaStore.MediaColumns.IS_PENDING, 1)
        }
        val uri = resolver.insert(collection, values)
            ?: throw java.io.IOException("Não foi possível criar o arquivo")
        val output = resolver.openOutputStream(uri, "w") ?: run {
            resolver.delete(uri, null, null)
            throw java.io.IOException("Não foi possível abrir o arquivo")
        }
        return object : Sink.Pending {
            override val output: OutputStream = output

            override fun commit(): String {
                resolver.update(uri, ContentValues().apply { put(MediaStore.MediaColumns.IS_PENDING, 0) }, null, null)
                return uri.toString()
            }

            override fun discard() {
                runCatching { output.close() }
                resolver.delete(uri, null, null)
            }
        }
    }
}

/** A shared or picked document, read through ContentResolver; there may be no real path behind it. */
class UriSource private constructor(
    private val resolver: ContentResolver,
    private val uri: Uri,
    override val name: String,
    override val size: Long,
    override val mime: String,
) : Source {
    override fun open(): InputStream =
        resolver.openInputStream(uri) ?: throw java.io.IOException("Não foi possível ler o arquivo")

    companion object {
        fun from(resolver: ContentResolver, uri: Uri): UriSource {
            var name: String? = null
            var size = -1L
            resolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE), null, null, null)?.use { c ->
                if (c.moveToFirst()) {
                    name = c.getColumnIndex(OpenableColumns.DISPLAY_NAME).takeIf { it >= 0 }?.let(c::getString)
                    size = c.getColumnIndex(OpenableColumns.SIZE).takeIf { it >= 0 && !c.isNull(it) }?.let(c::getLong) ?: -1
                }
            }
            if (size < 0) {
                size = resolver.openAssetFileDescriptor(uri, "r")?.use { it.length } ?: -1
            }
            if (size < 0) throw DuplexException("Este app não informa o tamanho do arquivo")
            return UriSource(resolver, uri, safeName(name), size, resolver.getType(uri) ?: "application/octet-stream")
        }

        // Names come from other apps; keep only what the protocol accepts.
        fun safeName(raw: String?): String {
            val cleaned = raw.orEmpty()
                .map { if (it == '/' || it == '\\' || Character.isISOControl(it)) '_' else it }
                .joinToString("")
                .trim()
            var name = cleaned.takeIf { it.isNotEmpty() && it != "." && it != ".." } ?: "arquivo"
            while (name.toByteArray(Charsets.UTF_8).size > 255) name = name.dropLast(1)
            return if (Protocol.validFileName(name)) name else "arquivo"
        }
    }
}

data class BatteryReading(val level: Int, val charging: Boolean, val low: Boolean, val full: Boolean)

/** `low` is the system's own low-battery state, so the threshold follows the phone's settings. */
fun batteryAlert(reading: BatteryReading): String? = when {
    reading.full -> "full"
    reading.low && !reading.charging -> "low"
    else -> null
}

/** Reports battery changes while registered; the sticky broadcast gives the current value at once. */
class BatteryWatcher(private val context: Context, private val onChange: (BatteryReading) -> Unit) {
    private val receiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) = report(intent)
    }

    private fun report(intent: Intent) {
        val level = intent.getIntExtra(BatteryManager.EXTRA_LEVEL, -1)
        val scale = intent.getIntExtra(BatteryManager.EXTRA_SCALE, -1)
        if (level < 0 || scale <= 0) return
        val status = intent.getIntExtra(BatteryManager.EXTRA_STATUS, -1)
        val charging = status == BatteryManager.BATTERY_STATUS_CHARGING || status == BatteryManager.BATTERY_STATUS_FULL
        val percent = level * 100 / scale
        val full = status == BatteryManager.BATTERY_STATUS_FULL || (charging && percent == 100)
        onChange(BatteryReading(percent, charging, intent.getBooleanExtra(BatteryManager.EXTRA_BATTERY_LOW, false), full))
    }

    private var registered = false

    fun start() {
        if (registered) return
        registered = true
        context.registerReceiver(receiver, IntentFilter(Intent.ACTION_BATTERY_CHANGED))?.let(::report)
    }

    fun stop() {
        if (!registered) return
        registered = false
        context.unregisterReceiver(receiver)
    }
}
