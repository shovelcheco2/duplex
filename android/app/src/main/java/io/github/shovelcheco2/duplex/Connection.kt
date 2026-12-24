package io.github.shovelcheco2.duplex

import android.app.Application
import android.content.BroadcastReceiver
import android.content.ClipData
import android.content.ClipDescription
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.net.ConnectivityManager
import android.net.Network
import android.net.Uri
import android.os.Build
import android.os.PowerManager
import android.provider.Settings
import androidx.core.content.FileProvider
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asSharedFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.filter
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.flatMapLatest
import kotlinx.coroutines.flow.flowOf
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.merge
import kotlinx.coroutines.flow.stateIn
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import org.json.JSONObject
import java.io.File
import java.util.Base64

class DuplexApplication : Application() {
    val connection by lazy { Connection(this) }

    override fun onCreate() {
        super.onCreate()
        Notifications.createChannels(this)
        connection.load()
    }
}

val Context.connection: Connection get() = (applicationContext as DuplexApplication).connection

/** What the tile, the service notification and the reconnect toast show for all computers together. */
data class Summary(val label: String?, val link: Link)

/** Online wins, then connecting; the label names the computers that are online, else the selected one. */
fun summarize(computers: List<Pair<String, Link>>, selected: String?): Summary {
    if (computers.isEmpty()) return Summary(null, Link.Offline)
    val online = computers.filter { it.second == Link.Online }.map { it.first }
    if (online.isNotEmpty()) return Summary(online.joinToString(", "), Link.Online)
    val chosen = computers.firstOrNull { it.first == selected } ?: computers.first()
    val link = if (computers.any { it.second == Link.Connecting }) Link.Connecting else chosen.second
    return Summary(chosen.first, link)
}

/** One computer as the share sheet and the tiles see it. */
data class Reach(val id: String, val link: Link, val inUse: Boolean = true)

/**
 * Where a send from outside the app goes: the computer asked for, else the one in use, else the
 * selected one, else whichever is online now, so sharing still works when the last used computer is off.
 */
fun chooseTarget(requested: String?, selected: String?, computers: List<Reach>): String? {
    val ids = computers.map { it.id }
    if (requested != null && requested in ids) return requested
    val online = computers.filter { it.link == Link.Online }
    // Only meaningful with several computers online: one is in use, the others are not.
    online.singleOrNull { it.inUse }?.takeIf { online.size > 1 }?.let { return it.id }
    val preferred = selected?.takeIf { it in ids } ?: ids.firstOrNull() ?: return null
    if (computers.first { it.id == preferred }.link == Link.Online) return preferred
    return online.firstOrNull()?.id ?: preferred
}

private class Peer(val cred: Credential, val phone: Phone) {
    fun reach() = Reach(cred.deviceId, phone.link.value, phone.active.value)
}

/**
 * The sessions with every paired computer, shared by the screen, the share sheet, the quick
 * settings tiles and the background service. The screen follows the selected computer.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class Connection(private val app: Application) {
    val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private val store = CredentialStore(app)
    private val sink = MediaStoreSink(app.contentResolver)
    private val prefs = app.getSharedPreferences("settings", Context.MODE_PRIVATE)
    private var lastReading: BatteryReading? = null
    private val battery = BatteryWatcher(app) { reading ->
        lastReading = reading
        reportBattery()
    }
    private val notifications = Notifications(app)

    private val _loaded = MutableStateFlow(false)
    val loaded: StateFlow<Boolean> = _loaded.asStateFlow()

    private val peers = MutableStateFlow<List<Peer>>(emptyList())
    private val selectedId = MutableStateFlow(prefs.getString(SELECTED, null))

    private val selected: StateFlow<Peer?> = combine(peers, selectedId) { list, id ->
        list.firstOrNull { it.cred.deviceId == id } ?: list.firstOrNull()
    }.stateIn(scope, SharingStarted.Eagerly, null)

    val computers: StateFlow<List<Credential>> = peers.map { list -> list.map { it.cred } }
        .stateIn(scope, SharingStarted.Eagerly, emptyList())
    val credential: StateFlow<Credential?> = selected.map { it?.cred }
        .stateIn(scope, SharingStarted.Eagerly, null)

    val link: StateFlow<Link> = selected.flatMapLatest { it?.phone?.link ?: flowOf(Link.Offline) }
        .stateIn(scope, SharingStarted.Eagerly, Link.Offline)
    val activity: StateFlow<List<Activity>> = selected.flatMapLatest { it?.phone?.activity ?: flowOf(emptyList()) }
        .stateIn(scope, SharingStarted.Eagerly, emptyList())
    val transfers: StateFlow<List<TransferItem>> = selected.flatMapLatest { it?.phone?.transfers ?: flowOf(emptyList()) }
        .stateIn(scope, SharingStarted.Eagerly, emptyList())

    /** Device id -> link, for every computer. */
    val links: StateFlow<Map<String, Link>> = peers.flatMapLatest { list ->
        if (list.isEmpty()) flowOf(emptyMap())
        else combine(list.map { p -> p.phone.link.map { p.cred.deviceId to it } }) { it.toMap() }
    }.stateIn(scope, SharingStarted.Eagerly, emptyMap())

    private val reach: Flow<List<Reach>> = peers.flatMapLatest { list ->
        if (list.isEmpty()) flowOf(emptyList())
        else combine(list.map { p -> combine(p.phone.link, p.phone.active) { _, _ -> p.reach() } }) { it.toList() }
    }

    val summary: StateFlow<Summary> = combine(peers, links, selected) { list, map, chosen ->
        summarize(list.map { it.cred.serverName to (map[it.cred.deviceId] ?: Link.Offline) }, chosen?.cred?.serverName)
    }.stateIn(scope, SharingStarted.Eagerly, Summary(null, Link.Offline))

    private val moving: StateFlow<Boolean> = peers.flatMapLatest { list ->
        if (list.isEmpty()) flowOf(false)
        else combine(list.map { it.phone.transfers }) { all ->
            all.any { items -> items.any { !it.state.finished && it.state != TransferState.OFFERED } }
        }
    }.stateIn(scope, SharingStarted.Eagerly, false)

    private val _keepConnected = MutableStateFlow(prefs.getBoolean(KEEP_CONNECTED, true))
    val keepConnected: StateFlow<Boolean> = _keepConnected.asStateFlow()

    private val _autoAccept = MutableStateFlow(prefs.getBoolean(AUTO_ACCEPT, true))
    val autoAccept: StateFlow<Boolean> = _autoAccept.asStateFlow()

    private val _openOnComputer = MutableStateFlow(prefs.getBoolean(OPEN_ON_COMPUTER, false))
    val openOnComputer: StateFlow<Boolean> = _openOnComputer.asStateFlow()

    private val imageDir = File(app.cacheDir, "clipboard")
    private val _clipboardImages = MutableStateFlow(prefs.getBoolean(CLIPBOARD_IMAGES, false))
    val clipboardImages: StateFlow<Boolean> = _clipboardImages.asStateFlow()

    fun setClipboardImages(enabled: Boolean) {
        prefs.edit().putBoolean(CLIPBOARD_IMAGES, enabled).apply()
        _clipboardImages.value = enabled
        peers.value.forEach { it.phone.announce() }
        if (!enabled) scope.launch(Dispatchers.IO) { imageDir.deleteRecursively() }
    }

    private val _batteryAlerts = MutableStateFlow(prefs.getBoolean(BATTERY_ALERTS, false))
    val batteryAlerts: StateFlow<Boolean> = _batteryAlerts.asStateFlow()

    val notificationApps = NotificationApps(app)

    private val _mirrorNotifications = MutableStateFlow(prefs.getBoolean(MIRROR_NOTIFICATIONS, false))
    val mirrorNotifications: StateFlow<Boolean> = _mirrorNotifications.asStateFlow()

    fun setMirrorNotifications(enabled: Boolean) {
        prefs.edit().putBoolean(MIRROR_NOTIFICATIONS, enabled).apply()
        _mirrorNotifications.value = enabled
    }

    /** Every connected computer gets the phone's notifications; true if at least one took it. */
    fun sendNotification(type: String, payload: JSONObject): Boolean =
        peers.value.map { it.phone.sendNotification(type, payload) }.any { it }

    private val _batteryUrgent = MutableStateFlow(prefs.getBoolean(BATTERY_URGENT, true))
    val batteryUrgent: StateFlow<Boolean> = _batteryUrgent.asStateFlow()

    private val _messages = MutableSharedFlow<String>(extraBufferCapacity = 8)
    val messages: SharedFlow<String> = _messages.asSharedFlow()

    private var visible = 0

    val deviceName: String =
        Settings.Global.getString(app.contentResolver, Settings.Global.DEVICE_NAME)
            ?.takeIf { Protocol.validName(it) }
            ?: Build.MODEL.take(Protocol.MAX_NAME_LENGTH)

    val serverName: String? get() = selected.value?.cred?.serverName

    fun load() {
        scope.launch {
            val all = withContext(Dispatchers.IO) { store.loadAll() }
            peers.value = all.map(::peer)
            Shortcuts.sync(app, all, membership.phones())
            _phones.value = membership.phones()
            reportBattery()
            _loaded.value = true
            refresh()
            joinMissing()
        }
        scope.launch {
            peers.flatMapLatest { list ->
                list.map { p -> p.phone.link.filter { it == Link.Revoked }.map { p } }.merge()
            }.collect { drop(it, "${it.cred.serverName} desconectou este celular.") }
        }
        scope.launch {
            peers.flatMapLatest { list -> list.map { p -> p.phone.events.map { p to it } }.merge() }
                .collect { (p, event) -> onEvent(p, event) }
        }
        scope.launch {
            moving.collect { refresh() }
        }
        // With the screen off, only a mirrored notification connects, and briefly: what the computer sends meanwhile waits there,
        // and the phone sleeps without holding a connection or needing a battery exemption.
        app.registerReceiver(
            object : BroadcastReceiver() {
                override fun onReceive(context: Context, intent: Intent) {
                    screenOn = intent.action != Intent.ACTION_SCREEN_OFF
                    refresh()
                    if (screenOn) reconnectIfDown()
                }
            },
            IntentFilter().apply {
                addAction(Intent.ACTION_SCREEN_ON)
                addAction(Intent.ACTION_SCREEN_OFF)
                addAction(Intent.ACTION_USER_PRESENT)
            },
        )
        // Switching networks: try now instead of waiting out the backoff.
        app.getSystemService(ConnectivityManager::class.java).registerDefaultNetworkCallback(
            object : ConnectivityManager.NetworkCallback() {
                override fun onAvailable(network: Network) = reconnectIfDown()
            },
        )
    }

    private val discovery = Discovery(app)
    private val membership by lazy { Membership(app) }

    private val _phones = MutableStateFlow<List<Pair<String, String>>>(emptyList())
    /** The other phones of the group (member id, name), reachable through a computer. */
    val phones: StateFlow<List<Pair<String, String>>> = _phones.asStateFlow()

    private fun groupChanged() {
        _phones.value = membership.phones()
        Shortcuts.sync(app, computers.value, _phones.value)
    }

    /** Saved only after the pinned connection opened at the new address. */
    private suspend fun moveTo(deviceId: String, address: Address) {
        val current = peers.value.firstOrNull { it.cred.deviceId == deviceId } ?: return
        val updated = current.cred.copy(host = address.host, port = address.port)
        withContext(Dispatchers.IO) { store.save(updated) }
        peers.update { list -> list.map { if (it === current) Peer(updated, it.phone) else it } }
    }

    private fun peer(cred: Credential) = Peer(
        cred,
        Phone(
            cred, deviceName, sink, scope,
            autoAccept = { _autoAccept.value },
            openOnArrival = { _openOnComputer.value },
            locate = { fingerprint, current -> discovery.find(fingerprint, current) ?: groupAddress(fingerprint, current) },
            onMoved = { address -> scope.launch { moveTo(cred.deviceId, address) } },
            history = HistoryFile(app.filesDir, cred.deviceId),
            imageDir = imageDir,
            clipboardImages = { _clipboardImages.value },
            groupHello = { membership.signer.key to membership.id },
        ),
    )

    private var following: Job? = null

    /**
     * On opening the app, shows the computer in use. Links and presence take a moment to arrive, so it
     * keeps adjusting for a few seconds, always from the user's last choice rather than from its own guess.
     */
    fun followInUse() {
        following?.cancel()
        if (moving.value) return
        val chosen = prefs.getString(SELECTED, null)
        following = scope.launch {
            withTimeoutOrNull(FOLLOW_MS) {
                reach.collect { list -> chooseTarget(null, chosen, list)?.let { selectedId.value = it } }
            }
        }
    }

    /** A touch settles the screen, unless what it shows is offline and the right computer may still connect. */
    fun settle() {
        if (link.value == Link.Online) following?.cancel()
    }

    /** Sending something from the screen counts as choosing the computer it shows. */
    fun keepShown() {
        selected.value?.let { select(it.cred.deviceId) }
    }

    fun select(deviceId: String) {
        following?.cancel()
        prefs.edit().putString(SELECTED, deviceId).apply()
        selectedId.value = deviceId
    }

    private val wakeLock = app.getSystemService(PowerManager::class.java)
        .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "duplex:notification")
        .apply { setReferenceCounted(false) }
    private var waking: Job? = null

    /**
     * Connects with the screen off so a notification reaches the computer, and stays a little for
     * the answer. Gives up early when no computer is around, or every notification would cost a minute awake.
     */
    fun wakeForNotification() {
        if (!_keepConnected.value || peers.value.isEmpty()) return
        wakeLock.acquire(WAKE_CONNECT_MS + WAKE_STAY_MS + 5_000)
        waking?.cancel()
        waking = scope.launch {
            val reached = withTimeoutOrNull(WAKE_CONNECT_MS) { links.first { Link.Online in it.values } }
            if (reached != null) delay(WAKE_STAY_MS)
            waking = null
            refresh()
            if (wakeLock.isHeld) wakeLock.release()
        }
        refresh()
        reconnectIfDown()
    }

    /** "Keep connected" holds the link while the screen is on or a notification is being delivered. */
    private var screenOn = app.getSystemService(PowerManager::class.java).isInteractive

    private fun refresh() {
        val list = peers.value
        val busy = moving.value
        val background = list.isNotEmpty() && (_keepConnected.value || busy)
        if (list.isNotEmpty() && (visible > 0 || busy || (_keepConnected.value && (screenOn || waking != null)))) {
            battery.start()
            list.forEach { it.phone.start() }
        } else {
            list.forEach { it.phone.stop() }
            battery.stop()
        }
        if (background) ConnectionService.start(app) else ConnectionService.stop(app)
    }

    fun setVisible(shown: Boolean) {
        visible = (visible + if (shown) 1 else -1).coerceAtLeast(0)
        refresh()
        if (shown) reconnectIfDown()
    }

    fun reconnect() {
        refresh()
        reconnectIfDown()
    }

    private fun reconnectIfDown() {
        peers.value.forEach { it.phone.nudge() }
    }

    fun setKeepConnected(enabled: Boolean) {
        prefs.edit().putBoolean(KEEP_CONNECTED, enabled).apply()
        _keepConnected.value = enabled
        refresh()
    }

    fun setAutoAccept(enabled: Boolean) {
        prefs.edit().putBoolean(AUTO_ACCEPT, enabled).apply()
        _autoAccept.value = enabled
    }

    private val _backgroundTip = MutableStateFlow(!prefs.getBoolean(BACKGROUND_TIP_DISMISSED, false))
    val backgroundTip: StateFlow<Boolean> = _backgroundTip.asStateFlow()

    fun dismissBackgroundTip() {
        prefs.edit().putBoolean(BACKGROUND_TIP_DISMISSED, true).apply()
        _backgroundTip.value = false
    }

    fun setBatteryAlerts(enabled: Boolean) {
        prefs.edit().putBoolean(BATTERY_ALERTS, enabled).apply()
        _batteryAlerts.value = enabled
        reportBattery()
    }

    fun setBatteryUrgent(enabled: Boolean) {
        prefs.edit().putBoolean(BATTERY_URGENT, enabled).apply()
        _batteryUrgent.value = enabled
        reportBattery()
    }

    private fun reportBattery() {
        val reading = lastReading ?: return
        val alert = if (_batteryAlerts.value) batteryAlert(reading) else null
        peers.value.forEach { it.phone.updateStatus(reading.level, reading.charging, alert, _batteryUrgent.value) }
    }

    fun setOpenOnComputer(enabled: Boolean) {
        prefs.edit().putBoolean(OPEN_ON_COMPUTER, enabled).apply()
        _openOnComputer.value = enabled
    }

    fun retry() {
        selected.value?.phone?.stop()
        refresh()
    }

    /** A new computer joins the others and becomes the selected one; pairing again replaces the old entry. */
    suspend fun pair(info: PairingInfo) {
        val cred = withContext(Dispatchers.IO) { DuplexClient.pair(info, deviceName) }
        withContext(Dispatchers.IO) { store.save(cred) }
        val replaced = peers.value.filter { it.cred.fingerprint.contentEquals(cred.fingerprint) }
        replaced.forEach {
            it.phone.stop()
            HistoryFile(app.filesDir, it.cred.deviceId).delete()
        }
        peers.update { list -> list.filterNot { it in replaced } + peer(cred) }
        select(cred.deviceId)
        Shortcuts.sync(app, computers.value, _phones.value)
        reportBattery()
        refresh()
    }

    /** Whether the selected computer is in this phone's group, so unpairing takes it out for everyone. */
    fun selectedInGroup(): Boolean {
        val cred = selected.value?.cred ?: return false
        return membership.id != null && membership.computerFor(cred.fingerprint) != null
    }

    /** Also removes the computer from the group, so the other phones forget it too. */
    suspend fun unpair() {
        val current = requirePeer()
        val removal = membership.computerFor(current.cred.fingerprint)?.let { membership.remove(it.id) }
        if (removal == null) {
            current.phone.unpair()
        } else {
            spread(removal)
            // The removal reaches that computer through the group even if it is off now.
            runCatching { current.phone.unpair() }
        }
        drop(current, null)
    }

    fun forget() {
        selected.value?.let { drop(it, null) }
    }

    private fun drop(gone: Peer, message: String?) {
        if (gone !in peers.value) return
        gone.phone.stop()
        peers.update { list -> list - gone }
        store.remove(gone.cred.deviceId)
        HistoryFile(app.filesDir, gone.cred.deviceId).delete()
        Shortcuts.sync(app, computers.value, _phones.value)
        if (peers.value.isEmpty()) {
            battery.stop()
            notifications.cancelAll()
            scope.launch(Dispatchers.IO) { imageDir.deleteRecursively() }
        }
        refresh()
        message?.let(_messages::tryEmit)
    }

    suspend fun deleteHistory(ids: Collection<String>) {
        selected.value?.phone?.deleteHistory(ids)
    }

    suspend fun clearHistory() {
        selected.value?.phone?.clearHistory()
    }

    private fun requirePeer(): Peer = selected.value ?: throw DuplexException("Nenhum computador pareado")

    /** The computer a send from outside the app would go to, or null when none is paired. */
    fun target(requested: String? = null): Credential? {
        val list = peers.value
        val id = chooseTarget(requested, selected.value?.cred?.deviceId, list.map { it.reach() })
        return list.firstOrNull { it.cred.deviceId == id }?.cred
    }

    /** Wakes the session up for a send started outside the app, then waits for that computer. */
    private suspend fun online(requested: String? = null): Phone {
        val id = target(requested)?.deviceId ?: throw DuplexException("Nenhum computador pareado")
        val current = peers.value.first { it.cred.deviceId == id }.phone
        battery.start()
        current.start()
        withTimeoutOrNull(ONLINE_TIMEOUT_MS) { current.link.first { it == Link.Online || it == Link.Revoked } }
        if (current.link.value != Link.Online) {
            refresh()
            throw DuplexException("${current.serverName} não respondeu. Ele está ligado e na mesma rede?")
        }
        return current
    }

    /** Text shared from another app: a lone http(s) URL goes as a link, anything else as text. */
    suspend fun sendShared(text: String, requested: String? = null) {
        val trimmed = text.trim()
        val target = online(requested)
        if (Protocol.validUrl(trimmed)) target.sendLink(trimmed) else target.sendText(trimmed.take(Protocol.MAX_TEXT_LENGTH))
        refresh()
    }

    suspend fun sendText(text: String) = online(selected.value?.cred?.deviceId).sendText(text)

    suspend fun sendLink(url: String) {
        if (!Protocol.validUrl(url)) throw DuplexException("Use um link http ou https completo")
        online(selected.value?.cred?.deviceId).sendLink(url)
    }

    /** Returns the name of the computer it went to. */
    suspend fun sendClipboard(text: String, requested: String? = null): String {
        val target = online(requested)
        target.sendClipboard(text.take(Protocol.MAX_TEXT_LENGTH))
        refresh()
        return target.serverName
    }

    suspend fun sendUris(uris: List<Uri>, requested: String? = null) {
        val target = online(requested ?: selected.value?.cred?.deviceId)
        for (uri in uris) {
            val source = withContext(Dispatchers.IO) { UriSource.from(app.contentResolver, uri) }
            target.sendFile(source)
        }
    }

    // Transfer ids are UUIDs, so the computer holding one is found by looking.
    private fun holder(transferId: String): Phone =
        peers.value.firstOrNull { p -> p.phone.transfers.value.any { it.id == transferId } }?.phone ?: requirePeer().phone

    suspend fun accept(id: String) = holder(id).accept(id)

    suspend fun reject(id: String) = holder(id).reject(id)

    suspend fun cancel(id: String) = holder(id).cancel(id)

    private fun spread(payload: JSONObject) {
        peers.value.forEach { it.phone.sendGroup(payload) }
    }

    private fun onHello(from: Peer) {
        membership.setProfile(deviceName)?.let(::spread)
        val key = from.phone.serverKey ?: return
        // A computer without a group joins this phone's; otherwise the computer's group.sync does the work.
        if (membership.id != null && from.phone.serverGroup == null) {
            membership.admitComputer(key, from.cred.fingerprint)?.let(::spread)
        }
        joinMissing()
    }

    private fun onGroupSync(payload: JSONObject) {
        val wasMember = membership.id != null
        if (!membership.receive(payload)) return
        val state = membership.state ?: return
        if (wasMember && membership.id == null) {
            val inGroup = peers.value.filter { membership.computerFor(it.cred.fingerprint) != null }
            membership.leave()
            inGroup.forEach { drop(it, null) }
            _messages.tryEmit("Este celular foi removido do grupo.")
            return
        }
        for (p in peers.value) {
            val member = membership.computerFor(p.cred.fingerprint) ?: continue
            if (!state.valid(member.id)) drop(p, "${p.cred.serverName} saiu do grupo.")
        }
        membership.setProfile(deviceName)
        spread(membership.state?.payload() ?: state.payload())
        groupChanged()
        joinMissing()
    }

    private var joining = false

    /** Asks each computer of the group this phone has no pairing with for a credential. */
    private fun joinMissing() {
        val state = membership.state ?: return
        if (joining || membership.id == null) return
        val known = peers.value.map { GroupCrypto.b64url(it.cred.fingerprint) }.toSet()
        val missing = state.validMembers().filter { it.kind == "computer" && it.pin !in known }
        if (missing.isEmpty()) return
        joining = true
        scope.launch {
            try {
                missing.forEach { join(it) }
            } finally {
                joining = false
            }
        }
    }

    private suspend fun join(computer: Member) {
        val pin = Base64.getUrlDecoder().decode(computer.pin)
        val addresses = membership.state?.profiles?.get(computer.id)?.addresses.orEmpty().mapNotNull(::parseAddress)
        for (address in addresses) {
            val request = withContext(Dispatchers.IO) { membership.joinRequest(computer, deviceName) }
            val cred = runCatching { DuplexClient.join(address, pin, request) }.getOrNull() ?: continue
            withContext(Dispatchers.IO) { store.save(cred) }
            peers.update { list -> list.filterNot { it.cred.fingerprint.contentEquals(pin) } + peer(cred) }
            Shortcuts.sync(app, computers.value, _phones.value)
            reportBattery()
            refresh()
            return
        }
    }

    /** The next address the group lists for this computer, so a phone away from home tries Tailscale. */
    private fun groupAddress(fingerprint: ByteArray, current: Address): Address? {
        val member = membership.computerFor(fingerprint) ?: return null
        val list = membership.state?.profiles?.get(member.id)?.addresses.orEmpty().mapNotNull(::parseAddress)
        if (list.isEmpty()) return null
        return list[(list.indexOf(current) + 1) % list.size].takeIf { it != current }
    }

    /** Text or link to another phone of the group, through whichever computer has it connected. */
    suspend fun sendToPhone(member: String, text: String) {
        val trimmed = text.trim()
        val kind = if (Protocol.validUrl(trimmed)) "link" else "text"
        val content = if (kind == "link") trimmed else trimmed.take(Protocol.MAX_TEXT_LENGTH)
        val name = _phones.value.firstOrNull { it.first == member }?.second ?: "o outro celular"
        val online = peers.value.filter { it.phone.link.value == Link.Online }
        if (online.isEmpty()) throw DuplexException("Nenhum computador ligado para levar até $name")
        for (p in online) {
            if (p.phone.relay(member, kind, content) == null) return
        }
        throw DuplexException("$name não está conectado a nenhum computador ligado")
    }

    private fun onEvent(from: Peer, event: PhoneEvent) {
        val server = from.cred.serverName
        when (event) {
            is PhoneEvent.Relayed -> {
                val name = membership.phones().firstOrNull { it.first == event.from }?.second ?: "outro celular"
                copyToClipboard(app, event.content)
                notifications.received(name, Activity("relay:${event.content.hashCode()}", true, event.kind, event.content, System.currentTimeMillis(), true))
            }
            PhoneEvent.Hello -> onHello(from)
            is PhoneEvent.GroupSync -> onGroupSync(event.payload)
            is PhoneEvent.Clipboard -> copyToClipboard(app, event.text)
            is PhoneEvent.ClipboardImage -> copyImageToClipboard(app, event.file, event.mime)
            is PhoneEvent.Received -> {
                // Something sent from the computer is meant to be pasted here.
                copyToClipboard(app, event.activity.content)
                notifications.received(server, event.activity)
            }
            is PhoneEvent.FileOffered -> notifications.offered(server, event.item)
            is PhoneEvent.FileReceived -> notifications.fileReceived(server, event.item)
            is PhoneEvent.NotificationDismissed -> MirrorService.instance?.let { service ->
                service.mainExecutor.execute { service.dismiss(event.key) }
            }
            is PhoneEvent.NotificationReply -> {
                val service = MirrorService.instance
                if (service == null) event.respond("gone")
                else service.mainExecutor.execute { event.respond(service.reply(event.key, event.text)) }
            }
        }
    }

    companion object {
        private const val KEEP_CONNECTED = "keep_connected"
        private const val AUTO_ACCEPT = "auto_accept"
        private const val OPEN_ON_COMPUTER = "open_on_computer"
        private const val CLIPBOARD_IMAGES = "clipboard_images"
        private const val BATTERY_ALERTS = "battery_alerts"
        private const val BATTERY_URGENT = "battery_urgent"
        private const val MIRROR_NOTIFICATIONS = "mirror_notifications"
        private const val BACKGROUND_TIP_DISMISSED = "background_tip_dismissed"
        private const val SELECTED = "selected_computer"
        private const val ONLINE_TIMEOUT_MS = 8_000L
        private const val FOLLOW_MS = 8_000L
        private const val WAKE_CONNECT_MS = 15_000L
        private const val WAKE_STAY_MS = 60_000L
    }
}

/** "192.168.0.2:41730" or "[fd00::1]:41730", as the group profiles list them. */
fun parseAddress(value: String): Address? {
    val split = value.lastIndexOf(':')
    if (split <= 0) return null
    val port = value.substring(split + 1).toIntOrNull()?.takeIf { it in 1..65535 } ?: return null
    return Address(value.substring(0, split).removePrefix("[").removeSuffix("]"), port)
}

fun copyToClipboard(context: Context, text: String) {
    context.getSystemService(ClipboardManager::class.java).setPrimaryClip(ClipData.newPlainText("Duplex", text))
}

/** Android lets whichever app pastes it read this one file. */
fun copyImageToClipboard(context: Context, file: File, mime: String) {
    val uri = FileProvider.getUriForFile(context, "${context.packageName}.clipboard", file)
    val clip = ClipData(ClipDescription("Duplex", arrayOf(mime)), ClipData.Item(uri))
    context.getSystemService(ClipboardManager::class.java).setPrimaryClip(clip)
}
