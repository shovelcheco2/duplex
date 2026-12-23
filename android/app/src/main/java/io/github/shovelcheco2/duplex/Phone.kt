package io.github.shovelcheco2.duplex

import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.asSharedFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.conflate
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import okhttp3.Call
import okhttp3.MediaType.Companion.toMediaTypeOrNull
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.BufferedSink
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.io.IOException
import java.io.InputStream
import java.io.OutputStream
import java.security.MessageDigest
import java.util.UUID
import java.util.concurrent.TimeUnit

sealed interface Link {
    data object Offline : Link
    data object Connecting : Link
    data object Online : Link
    data class Failed(val message: String) : Link
    data object Revoked : Link
}

data class Activity(
    val id: String,
    val incoming: Boolean,
    val kind: String,
    val content: String,
    val at: Long,
    val delivered: Boolean,
)

enum class TransferState(val finished: Boolean) {
    OFFERED(false), ACCEPTED(false), TRANSFERRING(false),
    DONE(true), REJECTED(true), CANCELLED(true), FAILED(true),
}

data class TransferItem(
    val id: String,
    val incoming: Boolean,
    val name: String,
    val size: Long,
    val mime: String,
    val state: TransferState,
    val transferred: Long = 0,
    val code: String? = null,
    val location: String? = null,
    val at: Long = System.currentTimeMillis(),
)

/** What arrived from the computer, for the clipboard and notifications. */
sealed interface PhoneEvent {
    data class Clipboard(val text: String) : PhoneEvent
    data class ClipboardImage(val file: File, val mime: String) : PhoneEvent
    data class Received(val activity: Activity) : PhoneEvent
    data class FileOffered(val item: TransferItem) : PhoneEvent
    data class FileReceived(val item: TransferItem) : PhoneEvent
    data class NotificationDismissed(val key: String) : PhoneEvent

    /** The computer answered the hello; its group key and id are on the Phone. */
    data object Hello : PhoneEvent

    data class GroupSync(val payload: JSONObject) : PhoneEvent

    data class Relayed(val from: String, val kind: String, val content: String) : PhoneEvent

    /** [respond] takes null once the app got the reply, or the error code for the computer. */
    data class NotificationReply(val key: String, val text: String, val respond: (String?) -> Unit) : PhoneEvent
}

/** Something the phone can send: read twice, once to hash and once to upload. */
interface Source {
    val name: String
    val size: Long
    val mime: String
    fun open(): InputStream
}

/** Where a received file goes; Android uses MediaStore, tests use a directory. */
interface Sink {
    fun create(name: String, mime: String): Pending

    interface Pending {
        val output: OutputStream
        fun commit(): String
        fun discard()
    }
}

private const val CHUNK = 64 * 1024
private const val PROGRESS_EVERY_MS = 200L
private const val RELAY_TIMEOUT_MS = 20_000L
private val RECONNECT_DELAYS = listOf(1_000L, 2_000L, 5_000L, 10_000L, 30_000L)

private fun sha256Hex(digest: MessageDigest) = digest.digest().joinToString("") { "%02x".format(it) }

// Blocking OkHttp calls ignore coroutine cancellation; cancelling the call closes its socket.
private suspend fun Call.executeCancellable(): Response {
    kotlin.coroutines.coroutineContext[Job]?.invokeOnCompletion { cancel() }
    return execute()
}

private data class Status(val battery: Int, val charging: Boolean, val alert: String?, val urgent: Boolean)

class Phone(
    private val credential: Credential,
    private val deviceName: String,
    private val sink: Sink,
    private val scope: CoroutineScope,
    base: OkHttpClient = OkHttpClient(),
    private val clock: () -> Long = System::currentTimeMillis,
    private val autoAccept: () -> Boolean = { false },
    private val openOnArrival: () -> Boolean = { false },
    private val locate: suspend (ByteArray, Address) -> Address? = { _, _ -> null },
    private val onMoved: (Address) -> Unit = {},
    private val history: HistoryFile? = null,
    // Where a copied image waits to be pasted; only the latest is kept.
    private val imageDir: File? = null,
    private val clipboardImages: () -> Boolean = { false },
    // This phone's group key and group id for the hello; both null keeps the pre-group behaviour.
    private val groupHello: () -> Pair<String, String?>? = { null },
) {
    /** What the computer said about the group in its last hello. */
    @Volatile var serverKey: String? = null
        private set
    @Volatile var serverGroup: String? = null
        private set
    @Volatile private var serverGroups = false

    @Volatile private var serverRelay = false
    private val relays = java.util.concurrent.ConcurrentHashMap<String, CompletableDeferred<String?>>()

    /**
     * Text or link to another phone of the group through this computer; null once that phone got it,
     * else why not ("offline" when it is not connected here).
     */
    suspend fun relay(to: String, kind: String, content: String): String? {
        if (_link.value != Link.Online || !serverRelay) return "offline"
        val payload = JSONObject().put(if (kind == "text") "text" else "url", content).put("to", to)
        val raw = Protocol.build("$kind.offer", payload)
        val id = try {
            Protocol.parse(raw).id
        } catch (e: Protocol.Error) {
            throw DuplexException(if (kind == "text") "Texto vazio ou longo demais" else "Link não aceito")
        }
        val answer = CompletableDeferred<String?>()
        relays[id] = answer
        return try {
            if (!send(raw)) "offline" else withTimeoutOrNull(RELAY_TIMEOUT_MS) { answer.await() } ?: "offline"
        } finally {
            relays.remove(id)
        }
    }

    /** Whether someone is using that computer, as it last said; true until it says otherwise. */
    private val _active = MutableStateFlow(true)
    val active: StateFlow<Boolean> = _active.asStateFlow()

    // Starts at the paired address; discovery may move it when the computer's IP changes.
    @Volatile private var address = Address(credential.host, credential.port)
    @Volatile private var moved = false
    @Volatile private var serverOpens = false
    @Volatile private var serverAlerts = false
    @Volatile private var serverNotifications = false
    @Volatile private var serverHistory = false

    private val http = base.newBuilder()
        .pinnedTo(credential.fingerprint)
        .pingInterval(25, TimeUnit.SECONDS)
        .readTimeout(60, TimeUnit.SECONDS)
        .build()

    private val _link = MutableStateFlow<Link>(Link.Offline)
    val link: StateFlow<Link> = _link.asStateFlow()

    private val _activity = MutableStateFlow<List<Activity>>(emptyList())
    val activity: StateFlow<List<Activity>> = _activity.asStateFlow()

    private val _transfers = MutableStateFlow<List<TransferItem>>(emptyList())
    val transfers: StateFlow<List<TransferItem>> = _transfers.asStateFlow()

    private val _events = MutableSharedFlow<PhoneEvent>(extraBufferCapacity = 64)
    val events: SharedFlow<PhoneEvent> = _events.asSharedFlow()

    val serverName: String get() = credential.serverName

    private var socket: WebSocket? = null
    private var runner: Job? = null
    private var imageJob: Job? = null
    private val seen = LinkedHashSet<String>()
    private val outbox = LinkedHashMap<String, String>()
    private val pendingDeletes = LinkedHashSet<String>()
    // history.delete id -> item ids; they leave pendingDeletes when the computer acknowledges.
    private val sentDeletes = HashMap<String, List<String>>()
    // Bumped when the outbox or pendingDeletes change, which are not flows themselves.
    private val queues = MutableStateFlow(0)
    private val lock = Mutex()
    private val sources = HashMap<String, Source>()
    private val jobs = HashMap<String, Job>()
    private val expectedHashes = HashMap<String, String>()
    private var lastStatus: Status? = null
    private val held = HeldNotifications(clock)
    @Volatile private var failures = 0
    private val wake = Channel<Unit>(Channel.CONFLATED)
    // One consumer keeps messages in arrival order; OkHttp calls back on its own thread.
    private val inbox = Channel<Pair<WebSocket, String>>(Channel.UNLIMITED)

    init {
        history?.load()?.let { saved ->
            _activity.value = saved.activity
            _transfers.value = saved.transfers
            outbox.putAll(saved.outbox)
            pendingDeletes.addAll(saved.pendingDeletes)
        }
        scope.launch(Dispatchers.IO) {
            for ((ws, raw) in inbox) lock.withLock { handle(ws, raw) }
        }
        if (history != null) {
            scope.launch(Dispatchers.IO) {
                combine(_activity, _transfers, queues) { _, _, _ -> }.conflate().collect {
                    history.save(snapshot())
                }
            }
        }
    }

    private suspend fun snapshot(): SavedHistory = lock.withLock {
        val activity = _activity.value
        val texts = activity.mapTo(HashSet()) { it.id }
        SavedHistory(activity, _transfers.value, outbox.filterKeys { it in texts }, pendingDeletes.toList())
    }

    private fun auth(builder: Request.Builder) =
        builder.header("Authorization", "Bearer ${credential.deviceId}.${credential.token}")

    private fun url(path: String) =
        okhttp3.HttpUrl.Builder().scheme("https").host(address.host).port(address.port).encodedPath(path).build()

    fun start() {
        if (runner?.isActive == true || _link.value == Link.Revoked) return
        runner = scope.launch(Dispatchers.IO) { connectLoop() }
    }

    /** Skips the wait before the next attempt; a connection that is open or opening is left alone. */
    fun nudge() {
        wake.trySend(Unit)
    }

    fun stop() {
        runner?.cancel()
        runner = null
        socket?.close(1000, null)
        socket = null
        if (_link.value != Link.Revoked) _link.value = Link.Offline
    }

    private suspend fun connectLoop() {
        while (scope.isActive && _link.value != Link.Revoked) {
            _link.value = Link.Connecting
            val closed = CompletableDeferred<Link>()
            val request = auth(Request.Builder().url(url("/v1/events"))).build()
            val ws = http.newWebSocket(request, Listener(closed))
            socket = ws
            val outcome = closed.await()
            socket = null
            lock.withLock { failOpenTransfers() }
            _link.value = outcome
            if (outcome == Link.Revoked) return
            // Searching costs a few seconds of multicast; with the computer off, do it only now and then.
            if (failures in 1..4 || failures % 4 == 0) {
                locate(credential.fingerprint, address)?.let {
                    address = it
                    moved = true
                    continue
                }
            }
            val wait = RECONNECT_DELAYS[minOf(failures, RECONNECT_DELAYS.lastIndex)]
            failures++
            wake.tryReceive()
            withTimeoutOrNull(wait) { wake.receive() }
        }
    }

    private inner class Listener(private val closed: CompletableDeferred<Link>) : WebSocketListener() {
        override fun onOpen(webSocket: WebSocket, response: Response) {
            webSocket.send(hello())
        }

        override fun onMessage(webSocket: WebSocket, text: String) {
            inbox.trySend(webSocket to text)
        }

        override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
            webSocket.close(code, null)
            closed.complete(
                when (code) {
                    4401 -> Link.Revoked
                    4409 -> Link.Failed("Outra conexão deste celular assumiu")
                    else -> Link.Failed("O computador encerrou a conexão")
                },
            )
        }

        override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
            closed.complete(
                when {
                    response?.code == 401 -> Link.Revoked
                    t is IOException -> Link.Failed(t.describe())
                    else -> Link.Failed("Falha na conexão")
                },
            )
        }
    }

    private fun hello(): String {
        val group = groupHello()
        return Protocol.hello(deviceName, group?.first, group?.second, clipboardImages())
    }

    /** Says hello again on the open connection, after a setting the computer needs to know changed. */
    fun announce() {
        if (_link.value == Link.Online) send(hello())
    }

    private fun send(raw: String): Boolean = socket?.send(raw) ?: false

    private fun handle(ws: WebSocket, raw: String) {
        val msg = try {
            Protocol.parse(raw)
        } catch (e: Protocol.Error) {
            return
        }
        when (msg.type) {
            "hello" -> {
                failures = 0
                val caps = msg.payload.getJSONArray("capabilities")
                serverOpens = (0 until caps.length()).any { caps.get(it) == "open" }
                serverHistory = (0 until caps.length()).any { caps.get(it) == "history" }
                serverAlerts = (0 until caps.length()).any { caps.get(it) == "battery_alert" }
                serverNotifications = (0 until caps.length()).any { caps.get(it) == "notifications" }
                serverGroups = (0 until caps.length()).any { caps.get(it) == "group" }
                serverRelay = (0 until caps.length()).any { caps.get(it) == "relay" }
                serverKey = msg.payload.optString("key").takeIf { serverGroups && msg.payload.has("key") }
                serverGroup = msg.payload.optString("group").takeIf { serverGroups && msg.payload.has("group") }
                _events.tryEmit(PhoneEvent.Hello)
                if (moved) {
                    moved = false
                    onMoved(address)
                }
                synchronized(held) {
                    _link.value = Link.Online
                    val waiting = held.drain()
                    if (serverNotifications) waiting.forEach { ws.send(it) }
                }
                lastStatus?.let { ws.send(statusMessage(it)) }
                outbox.values.forEach { ws.send(it) }
                sendDeletes(ws)
                // An offer that arrived just as the link dropped was acked but never accepted.
                if (autoAccept()) {
                    _transfers.value.filter { it.incoming && it.state == TransferState.OFFERED }
                        .forEach { runCatching { acceptLocked(it.id) } }
                }
            }
            "ping" -> ws.send(Protocol.build("pong", JSONObject().put("re", msg.id)))
            "notification.removed" -> _events.tryEmit(PhoneEvent.NotificationDismissed(msg.payload.getString("key")))
            "group.sync" -> if (serverGroups) _events.tryEmit(PhoneEvent.GroupSync(msg.payload))
            "presence" -> _active.value = msg.payload.getBoolean("active")
            "notification.reply" -> {
                val re = msg.id
                val respond = { code: String? ->
                    val answer = JSONObject().put("re", re)
                    send(if (code == null) Protocol.build("ack", answer) else Protocol.build("error", answer.put("code", code)))
                    Unit
                }
                val event = PhoneEvent.NotificationReply(msg.payload.getString("key"), msg.payload.getString("text"), respond)
                if (!_events.tryEmit(event)) respond("failed")
            }
            "ack" -> {
                val re = msg.payload.getString("re")
                relays.remove(re)?.complete(null) ?: acknowledged(re)
            }
            "error" -> msg.payload.optString("re").takeIf { it.isNotEmpty() }?.let { relays.remove(it) }
                ?.complete(msg.payload.getString("code"))
            "history.delete" -> {
                val ids = msg.payload.getJSONArray("ids")
                remove((0 until ids.length()).map { ids.getString(it) })
                ws.send(Protocol.build("ack", JSONObject().put("re", msg.id)))
            }
            "text.offer", "link.offer" -> {
                val from = msg.payload.optString("from").takeIf { msg.payload.has("from") }
                if (from != null) {
                    // From another phone: not part of this computer's history.
                    if (remember(msg.id)) {
                        val kind = msg.type.substringBefore('.')
                        _events.tryEmit(PhoneEvent.Relayed(from, kind, msg.payload.getString(if (kind == "text") "text" else "url")))
                    }
                } else if (remember(msg.id)) {
                    val kind = msg.type.substringBefore('.')
                    val content = msg.payload.getString(if (kind == "text") "text" else "url")
                    val item = Activity(msg.id, true, kind, content, clock(), true)
                    _activity.update { listOf(item) + it }
                    _events.tryEmit(PhoneEvent.Received(item))
                }
                ws.send(Protocol.build("ack", JSONObject().put("re", msg.id)))
            }
            "clipboard.set" -> {
                ws.send(Protocol.build("ack", JSONObject().put("re", msg.id)))
                _events.tryEmit(PhoneEvent.Clipboard(msg.payload.getString("text")))
            }
            "clipboard.image" -> {
                if (imageDir == null || !clipboardImages()) {
                    ws.send(Protocol.build("error", JSONObject().put("code", "disabled").put("re", msg.id)))
                    return
                }
                ws.send(Protocol.build("ack", JSONObject().put("re", msg.id)))
                imageJob?.cancel()
                imageJob = scope.launch(Dispatchers.IO) { fetchImage(imageDir, msg.payload) }
            }
            "transfer.offer" -> {
                ws.send(Protocol.build("ack", JSONObject().put("re", msg.id)))
                val p = msg.payload
                val id = p.getString("transfer_id")
                if (_transfers.value.none { it.id == id }) {
                    val item = TransferItem(id, true, p.getString("name"), p.getLong("size"), p.getString("mime"), TransferState.OFFERED)
                    expectedHashes[id] = p.getString("sha256")
                    _transfers.update { listOf(item) + it }
                    if (!autoAccept() || runCatching { acceptLocked(id) }.isFailure) _events.tryEmit(PhoneEvent.FileOffered(item))
                }
            }
            "transfer.accept" -> startUpload(msg.payload.getString("transfer_id"))
            "transfer.reject" -> finish(msg.payload.getString("transfer_id"), TransferState.REJECTED, msg.payload.getString("reason"))
            "transfer.cancel" -> {
                val id = msg.payload.getString("transfer_id")
                jobs.remove(id)?.cancel()
                finish(id, TransferState.CANCELLED, null)
            }
        }
    }

    private suspend fun fetchImage(dir: File, offer: JSONObject) {
        val id = offer.getString("image_id")
        val size = offer.getLong("size")
        val mime = offer.getString("mime")
        val file = File(dir, id + if (mime == "image/png") ".png" else ".jpg")
        val complete = try {
            dir.mkdirs()
            val request = auth(Request.Builder().url(url("/v1/clipboard/$id"))).build()
            http.newCall(request).executeCancellable().use { response ->
                response.code == 200 && response.body.byteStream().use { copyExactly(it, file, size) } == offer.getString("sha256")
            }
        } catch (e: IOException) {
            false
        }
        if (!complete) {
            file.delete()
            return
        }
        dir.listFiles()?.forEach { if (it != file) it.delete() }
        _events.tryEmit(PhoneEvent.ClipboardImage(file, mime))
    }

    /** The hash of what was written, or null if it was not exactly [size] bytes. */
    private fun copyExactly(input: InputStream, file: File, size: Long): String? {
        val digest = MessageDigest.getInstance("SHA-256")
        val buffer = ByteArray(CHUNK)
        var total = 0L
        file.outputStream().use { out ->
            while (true) {
                val n = input.read(buffer)
                if (n < 0) break
                total += n
                if (total > size) return null
                out.write(buffer, 0, n)
                digest.update(buffer, 0, n)
            }
        }
        return if (total == size) sha256Hex(digest) else null
    }

    private fun remember(id: String): Boolean {
        if (!seen.add(id)) return false
        if (seen.size > 1000) seen.remove(seen.first())
        return true
    }

    private fun acknowledged(id: String) {
        sentDeletes.remove(id)?.let { ids ->
            pendingDeletes.removeAll(ids.toSet())
            queues.update { it + 1 }
            return
        }
        if (outbox.remove(id) != null) queues.update { it + 1 }
        _activity.update { list -> list.map { if (it.id == id) it.copy(delivered = true) else it } }
    }

    private fun update(id: String, change: (TransferItem) -> TransferItem) =
        _transfers.update { list -> list.map { if (it.id == id) change(it) else it } }

    private fun finish(id: String, state: TransferState, code: String?, location: String? = null) {
        sources.remove(id)
        expectedHashes.remove(id)
        update(id) { if (it.state.finished) it else it.copy(state = state, code = code, location = location ?: it.location) }
    }

    private fun failOpenTransfers() {
        jobs.values.forEach { it.cancel() }
        jobs.clear()
        _transfers.value.filter { !it.state.finished && it.state != TransferState.OFFERED }
            .forEach { finish(it.id, TransferState.FAILED, "io_error") }
    }


    /** Not queued: a copy made while offline is stale by the time the link is back. */
    suspend fun sendClipboard(text: String) = lock.withLock {
        val raw = Protocol.build("clipboard.set", JSONObject().put("text", text))
        try {
            Protocol.parse(raw)
        } catch (e: Protocol.Error) {
            throw DuplexException("Texto vazio ou longo demais")
        }
        if (_link.value != Link.Online || !send(raw)) throw DuplexException("O computador não está conectado")
    }

    fun sendGroup(payload: JSONObject): Boolean =
        _link.value == Link.Online && serverGroups && send(Protocol.build("group.sync", payload))

    /** True if it went out now; while the link is down it waits a little for the next hello. */
    fun sendNotification(type: String, payload: JSONObject): Boolean {
        val raw = Protocol.build(type, payload)
        return synchronized(held) {
            if (_link.value == Link.Online) {
                serverNotifications && send(raw)
            } else {
                held.hold(payload.getString("key"), raw)
                false
            }
        }
    }

    suspend fun sendText(text: String) = offer("text", text, JSONObject().put("text", text))

    suspend fun sendLink(url: String) = offer("link", url, JSONObject().put("url", url).withOpen())

    /** Only for what the user sends on purpose; a copy is meant to be pasted, never opened. */
    private fun JSONObject.withOpen() = apply { if (openOnArrival() && serverOpens) put("open", true) }

    // Unacknowledged offers stay in the outbox and go again after the next hello.
    private suspend fun offer(kind: String, content: String, payload: JSONObject): Activity = lock.withLock {
        val raw = Protocol.build("$kind.offer", payload)
        val msg = try {
            Protocol.parse(raw)
        } catch (e: Protocol.Error) {
            throw DuplexException(if (kind == "text") "Texto vazio ou longo demais" else "Link não aceito")
        }
        val item = Activity(msg.id, false, kind, content, clock(), false)
        outbox[msg.id] = raw
        _activity.update { listOf(item) + it }
        queues.update { it + 1 }
        send(raw)
        item
    }

    private fun statusMessage(status: Status) = Protocol.build(
        "device.status",
        JSONObject().put("battery", status.battery).put("charging", status.charging)
            .apply {
                if (status.alert != null && serverAlerts) {
                    put("alert", status.alert)
                    if (status.urgent) put("urgent", true)
                }
            },
    )

    fun updateStatus(battery: Int, charging: Boolean, alert: String?, urgent: Boolean = false) {
        val status = Status(battery.coerceIn(0, 100), charging, alert, urgent)
        if (status == lastStatus) return
        lastStatus = status
        if (_link.value == Link.Online) send(statusMessage(status))
    }

    /** Removes finished items here and asks the computer to do the same, now or after the next hello. */
    suspend fun deleteHistory(ids: Collection<String>) = lock.withLock {
        val removed = remove(ids)
        // Deleting an offer the computer has not acknowledged also stops it from being sent.
        removed.forEach { outbox.remove(it) }
        pendingDeletes.addAll(removed)
        queues.update { it + 1 }
        socket?.takeIf { _link.value == Link.Online }?.let(::sendDeletes)
    }

    suspend fun clearHistory() =
        deleteHistory(_activity.value.map { it.id } + _transfers.value.filter { it.state.finished }.map { it.id })

    private fun remove(ids: Collection<String>): List<String> {
        val wanted = ids.toSet()
        val gone = _activity.value.filter { it.id in wanted }.map { it.id } +
            _transfers.value.filter { it.id in wanted && it.state.finished }.map { it.id }
        val goneSet = gone.toSet()
        _activity.update { list -> list.filter { it.id !in goneSet } }
        _transfers.update { list -> list.filter { it.id !in goneSet } }
        return gone
    }

    private fun sendDeletes(ws: WebSocket) {
        if (!serverHistory) return
        sentDeletes.clear()
        pendingDeletes.toList().chunked(Protocol.MAX_HISTORY_IDS).forEach { ids ->
            val raw = Protocol.build("history.delete", JSONObject().put("ids", JSONArray(ids)))
            sentDeletes[Protocol.parse(raw).id] = ids
            ws.send(raw)
        }
    }


    suspend fun sendFile(source: Source): TransferItem = withContext(Dispatchers.IO) {
        if (!Protocol.validFileName(source.name)) throw DuplexException("Nome de arquivo não aceito: ${source.name}")
        val digest = MessageDigest.getInstance("SHA-256")
        var counted = 0L
        source.open().use { input ->
            val buffer = ByteArray(CHUNK)
            while (true) {
                val n = input.read(buffer)
                if (n < 0) break
                digest.update(buffer, 0, n)
                counted += n
            }
        }
        if (counted != source.size) throw DuplexException("O tamanho do arquivo mudou durante a leitura")
        val id = UUID.randomUUID().toString()
        val payload = JSONObject()
            .put("transfer_id", id)
            .put("name", source.name)
            .put("size", source.size)
            .put("sha256", sha256Hex(digest))
            .put("mime", source.mime.takeIf(Protocol::validMime) ?: "application/octet-stream")
            .withOpen()
        val raw = Protocol.build("transfer.offer", payload)
        val item = TransferItem(id, false, source.name, source.size, payload.getString("mime"), TransferState.OFFERED)
        lock.withLock {
            sources[id] = source
            outbox[Protocol.parse(raw).id] = raw
            _transfers.update { listOf(item) + it }
        }
        if (!send(raw)) throw DuplexException("O computador não está conectado")
        item
    }

    private fun startUpload(id: String) {
        val source = sources[id] ?: return
        update(id) { it.copy(state = TransferState.TRANSFERRING) }
        jobs[id] = scope.launch(Dispatchers.IO) {
            val body = object : RequestBody() {
                override fun contentType() = source.mime.toMediaTypeOrNull()
                override fun contentLength() = source.size
                override fun writeTo(sink: BufferedSink) {
                    val progress = Progress(id)
                    source.open().use { input ->
                        val buffer = ByteArray(CHUNK)
                        while (true) {
                            val n = input.read(buffer)
                            if (n < 0) break
                            sink.write(buffer, 0, n)
                            progress.add(n)
                        }
                    }
                }
            }
            val request = auth(Request.Builder().url(url("/v1/transfers/$id/content")).put(body)).build()
            val outcome = runCatching {
                http.newCall(request).executeCancellable().use { response ->
                    if (response.code == 204) null
                    else runCatching { JSONObject(response.body.string()).getString("error") }.getOrDefault("io_error")
                }
            }
            withContext(NonCancellable) {
                lock.withLock {
                    jobs.remove(id)
                    outcome.fold(
                        onSuccess = { code -> finish(id, if (code == null) TransferState.DONE else TransferState.FAILED, code) },
                        onFailure = { if (_transfers.value.find { it.id == id }?.state?.finished != true) finish(id, TransferState.FAILED, "io_error") },
                    )
                }
            }
        }
    }

    private inner class Progress(private val id: String) {
        private var done = 0L
        private var reported = 0L

        fun add(n: Int) {
            done += n
            val now = clock()
            if (now - reported >= PROGRESS_EVERY_MS) {
                reported = now
                val value = done
                update(id) { it.copy(transferred = value) }
            }
        }

        fun total() = done
    }


    suspend fun accept(id: String) = lock.withLock { acceptLocked(id) }

    private fun acceptLocked(id: String) {
        val item = _transfers.value.find { it.id == id && it.incoming && it.state == TransferState.OFFERED } ?: return
        if (!send(Protocol.build("transfer.accept", JSONObject().put("transfer_id", id)))) {
            throw DuplexException("O computador não está conectado")
        }
        update(id) { it.copy(state = TransferState.TRANSFERRING) }
        val expected = expectedHashes[id] ?: return
        jobs[id] = scope.launch(Dispatchers.IO) { download(item, expected) }
    }

    suspend fun reject(id: String) = lock.withLock {
        val item = _transfers.value.find { it.id == id && it.incoming && it.state == TransferState.OFFERED } ?: return@withLock
        send(Protocol.build("transfer.reject", JSONObject().put("transfer_id", item.id).put("reason", "declined")))
        finish(id, TransferState.REJECTED, "declined")
    }

    suspend fun cancel(id: String) = lock.withLock {
        val item = _transfers.value.find { it.id == id && !it.state.finished } ?: return@withLock
        send(Protocol.build("transfer.cancel", JSONObject().put("transfer_id", item.id)))
        jobs.remove(id)?.cancel()
        finish(id, TransferState.CANCELLED, null)
    }

    private suspend fun download(item: TransferItem, expected: String) {
        val request = auth(Request.Builder().url(url("/v1/transfers/${item.id}/content"))).build()
        var pending: Sink.Pending? = null
        var code: String? = "io_error"
        var location: String? = null
        try {
            http.newCall(request).executeCancellable().use { response ->
                if (response.code != 200) {
                    code = runCatching { JSONObject(response.body.string()).getString("error") }.getOrDefault("io_error")
                    return@use
                }
                val target = sink.create(item.name, item.mime)
                pending = target
                val digest = MessageDigest.getInstance("SHA-256")
                val progress = Progress(item.id)
                val buffer = ByteArray(CHUNK)
                response.body.byteStream().use { input ->
                    target.output.use { out ->
                        while (true) {
                            val n = input.read(buffer)
                            if (n < 0) break
                            if (progress.total() + n > item.size) {
                                code = "bad_size"
                                return@use
                            }
                            out.write(buffer, 0, n)
                            digest.update(buffer, 0, n)
                            progress.add(n)
                        }
                        code = when {
                            progress.total() != item.size -> "bad_size"
                            sha256Hex(digest) != expected -> "bad_hash"
                            else -> null
                        }
                    }
                }
                if (code == null) {
                    location = target.commit()
                    pending = null
                }
            }
        } catch (e: IOException) {
            code = "io_error"
        } finally {
            withContext(NonCancellable) {
                pending?.discard()
                lock.withLock {
                    jobs.remove(item.id)
                    val current = _transfers.value.find { it.id == item.id }
                    if (current != null && !current.state.finished) {
                        val result = JSONObject().put("transfer_id", item.id).put("ok", code == null)
                        code?.let { result.put("code", if (it in Protocol.RESULT_CODES) it else "io_error") }
                        send(Protocol.build("transfer.result", result))
                        finish(item.id, if (code == null) TransferState.DONE else TransferState.FAILED, code, location)
                        _transfers.value.find { it.id == item.id && it.state == TransferState.DONE }
                            ?.let { _events.tryEmit(PhoneEvent.FileReceived(it)) }
                    }
                }
            }
        }
    }


    suspend fun unpair() = withContext(Dispatchers.IO) {
        val request = auth(Request.Builder().url(url("/v1/device")).delete()).build()
        try {
            http.newCall(request).execute().use { response ->
                if (response.code != 204 && response.code != 401) {
                    throw DuplexException("O computador recusou o despareamento (${response.code})")
                }
            }
        } catch (e: IOException) {
            throw DuplexException(e.describe())
        }
        stop()
        _link.value = Link.Revoked
    }
}
