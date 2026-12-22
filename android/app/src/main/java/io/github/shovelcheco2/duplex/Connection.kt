package io.github.shovelcheco2.duplex

import android.app.Application
import android.content.BroadcastReceiver
import android.content.ClipData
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
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asSharedFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.emptyFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.flatMapLatest
import kotlinx.coroutines.flow.flowOf
import kotlinx.coroutines.flow.stateIn
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import org.json.JSONObject

class DuplexApplication : Application() {
    val connection by lazy { Connection(this) }

    override fun onCreate() {
        super.onCreate()
        Notifications.createChannels(this)
        connection.load()
    }
}

val Context.connection: Connection get() = (applicationContext as DuplexApplication).connection

/**
 * The single session with the paired computer, shared by the screen, the share sheet, the
 * quick settings tile and the background service.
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

    private val _credential = MutableStateFlow<Credential?>(null)
    val credential: StateFlow<Credential?> = _credential.asStateFlow()

    private val phone = MutableStateFlow<Phone?>(null)

    val link: StateFlow<Link> = phone.flatMapLatest { it?.link ?: flowOf(Link.Offline) }
        .stateIn(scope, SharingStarted.Eagerly, Link.Offline)
    val activity: StateFlow<List<Activity>> = phone.flatMapLatest { it?.activity ?: flowOf(emptyList()) }
        .stateIn(scope, SharingStarted.Eagerly, emptyList())
    val transfers: StateFlow<List<TransferItem>> = phone.flatMapLatest { it?.transfers ?: flowOf(emptyList()) }
        .stateIn(scope, SharingStarted.Eagerly, emptyList())

    private val _keepConnected = MutableStateFlow(prefs.getBoolean(KEEP_CONNECTED, true))
    val keepConnected: StateFlow<Boolean> = _keepConnected.asStateFlow()

    private val _autoAccept = MutableStateFlow(prefs.getBoolean(AUTO_ACCEPT, true))
    val autoAccept: StateFlow<Boolean> = _autoAccept.asStateFlow()

    private val _openOnComputer = MutableStateFlow(prefs.getBoolean(OPEN_ON_COMPUTER, false))
    val openOnComputer: StateFlow<Boolean> = _openOnComputer.asStateFlow()

    private val _batteryAlerts = MutableStateFlow(prefs.getBoolean(BATTERY_ALERTS, false))
    val batteryAlerts: StateFlow<Boolean> = _batteryAlerts.asStateFlow()

    val notificationApps = NotificationApps(app)

    private val _mirrorNotifications = MutableStateFlow(prefs.getBoolean(MIRROR_NOTIFICATIONS, false))
    val mirrorNotifications: StateFlow<Boolean> = _mirrorNotifications.asStateFlow()

    fun setMirrorNotifications(enabled: Boolean) {
        prefs.edit().putBoolean(MIRROR_NOTIFICATIONS, enabled).apply()
        _mirrorNotifications.value = enabled
    }

    fun sendNotification(type: String, payload: JSONObject) = phone.value?.sendNotification(type, payload) ?: false

    private val _batteryUrgent = MutableStateFlow(prefs.getBoolean(BATTERY_URGENT, true))
    val batteryUrgent: StateFlow<Boolean> = _batteryUrgent.asStateFlow()

    private val _messages = MutableSharedFlow<String>(extraBufferCapacity = 8)
    val messages: SharedFlow<String> = _messages.asSharedFlow()

    private var visible = 0

    val deviceName: String =
        Settings.Global.getString(app.contentResolver, Settings.Global.DEVICE_NAME)
            ?.takeIf { Protocol.validName(it) }
            ?: Build.MODEL.take(Protocol.MAX_NAME_LENGTH)

    val serverName: String? get() = _credential.value?.serverName

    fun load() {
        scope.launch {
            val cred = withContext(Dispatchers.IO) { store.load() }
            _credential.value = cred
            cred?.let(::attach)
            _loaded.value = true
            refresh()
        }
        scope.launch {
            link.collect { if (it == Link.Revoked) drop("Este celular foi desconectado no computador.") }
        }
        scope.launch {
            phone.flatMapLatest { it?.events ?: emptyFlow() }.collect(::onEvent)
        }
        scope.launch {
            transfers.collect { refresh() }
        }
        // Connected only while the screen is on: what the computer sends meanwhile waits there,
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

    /** Saved only after the pinned connection opened at the new address. */
    private suspend fun moveTo(cred: Credential, address: Address) {
        if (_credential.value?.deviceId != cred.deviceId) return
        val updated = cred.copy(host = address.host, port = address.port)
        withContext(Dispatchers.IO) { store.save(updated) }
        _credential.value = updated
    }

    private fun attach(cred: Credential) {
        phone.value?.stop()
        phone.value = Phone(
            cred, deviceName, sink, scope,
            autoAccept = { _autoAccept.value },
            openOnArrival = { _openOnComputer.value },
            locate = discovery::find,
            onMoved = { address -> scope.launch { moveTo(cred, address) } },
            history = HistoryFile(app.filesDir, cred.deviceId),
        )
        reportBattery()
        Shortcuts.publish(app, cred.serverName)
        refresh()
    }

    /** Connected while the screen is open, while "keep connected" is on, or while a file is going out. */
    private var screenOn = app.getSystemService(PowerManager::class.java).isInteractive

    private fun refresh() {
        val current = phone.value
        val moving = transfers.value.any { !it.state.finished && it.state != TransferState.OFFERED }
        val background = current != null && (_keepConnected.value || moving)
        if (current != null && (visible > 0 || moving || (_keepConnected.value && screenOn))) {
            battery.start()
            current.start()
        } else {
            current?.stop()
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
        phone.value?.nudge()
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
        phone.value?.updateStatus(reading.level, reading.charging, alert, _batteryUrgent.value)
    }

    fun setOpenOnComputer(enabled: Boolean) {
        prefs.edit().putBoolean(OPEN_ON_COMPUTER, enabled).apply()
        _openOnComputer.value = enabled
    }

    fun retry() {
        phone.value?.stop()
        refresh()
    }

    suspend fun pair(info: PairingInfo) {
        val cred = withContext(Dispatchers.IO) { DuplexClient.pair(info, deviceName) }
        withContext(Dispatchers.IO) { store.save(cred) }
        _credential.value = cred
        attach(cred)
    }

    suspend fun unpair() {
        requirePhone().unpair()
        drop(null)
    }

    fun forget() = drop(null)

    private fun drop(message: String?) {
        phone.value?.stop()
        phone.value = null
        battery.stop()
        store.clear()
        HistoryFile.deleteAll(app.filesDir)
        _credential.value = null
        Shortcuts.remove(app)
        notifications.cancelAll()
        refresh()
        message?.let(_messages::tryEmit)
    }

    suspend fun deleteHistory(ids: Collection<String>) {
        phone.value?.deleteHistory(ids)
    }

    suspend fun clearHistory() {
        phone.value?.clearHistory()
    }

    private fun requirePhone(): Phone = phone.value ?: throw DuplexException("Nenhum computador pareado")

    /** Wakes the session up for a send started outside the app, then waits for the computer. */
    private suspend fun online(): Phone {
        val current = requirePhone()
        battery.start()
        current.start()
        withTimeoutOrNull(ONLINE_TIMEOUT_MS) { link.first { it == Link.Online || it == Link.Revoked } }
        if (link.value != Link.Online) {
            refresh()
            throw DuplexException("${current.serverName} não respondeu. Ele está ligado e na mesma rede?")
        }
        return current
    }

    /** Text shared from another app: a lone http(s) URL goes as a link, anything else as text. */
    suspend fun sendShared(text: String) {
        val trimmed = text.trim()
        val target = online()
        if (Protocol.validUrl(trimmed)) target.sendLink(trimmed) else target.sendText(trimmed.take(Protocol.MAX_TEXT_LENGTH))
        refresh()
    }

    suspend fun sendText(text: String) = online().sendText(text)

    suspend fun sendLink(url: String) {
        if (!Protocol.validUrl(url)) throw DuplexException("Use um link http ou https completo")
        online().sendLink(url)
    }

    suspend fun sendClipboard(text: String) {
        online().sendClipboard(text.take(Protocol.MAX_TEXT_LENGTH))
        refresh()
    }

    suspend fun sendUris(uris: List<Uri>) {
        val target = online()
        for (uri in uris) {
            val source = withContext(Dispatchers.IO) { UriSource.from(app.contentResolver, uri) }
            target.sendFile(source)
        }
    }

    suspend fun accept(id: String) = requirePhone().accept(id)

    suspend fun reject(id: String) = requirePhone().reject(id)

    suspend fun cancel(id: String) = requirePhone().cancel(id)

    private fun onEvent(event: PhoneEvent) {
        when (event) {
            is PhoneEvent.Clipboard -> copyToClipboard(app, event.text)
            is PhoneEvent.Received -> {
                // Something sent from the computer is meant to be pasted here.
                copyToClipboard(app, event.activity.content)
                notifications.received(serverName.orEmpty(), event.activity)
            }
            is PhoneEvent.FileOffered -> notifications.offered(serverName.orEmpty(), event.item)
            is PhoneEvent.FileReceived -> notifications.fileReceived(serverName.orEmpty(), event.item)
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
        private const val BATTERY_ALERTS = "battery_alerts"
        private const val BATTERY_URGENT = "battery_urgent"
        private const val MIRROR_NOTIFICATIONS = "mirror_notifications"
        private const val BACKGROUND_TIP_DISMISSED = "background_tip_dismissed"
        private const val ONLINE_TIMEOUT_MS = 8_000L
    }
}

fun copyToClipboard(context: Context, text: String) {
    context.getSystemService(ClipboardManager::class.java).setPrimaryClip(ClipData.newPlainText("Duplex", text))
}
