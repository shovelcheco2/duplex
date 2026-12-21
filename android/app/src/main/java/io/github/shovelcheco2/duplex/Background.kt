package io.github.shovelcheco2.duplex

import android.app.ForegroundServiceStartNotAllowedException
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.BroadcastReceiver
import android.content.ClipData
import android.content.ClipboardManager
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.graphics.drawable.Icon
import android.net.Uri
import android.os.Bundle
import android.service.quicksettings.Tile
import android.service.quicksettings.TileService
import android.util.Log
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.core.content.pm.ShortcutInfoCompat
import androidx.core.content.pm.ShortcutManagerCompat
import androidx.core.graphics.drawable.IconCompat
import androidx.lifecycle.lifecycleScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull

/**
 * Keeps the session alive with the screen off. Android only allows that from a foreground
 * service, which must show a notification; its channel has minimum importance.
 */
class ConnectionService : Service() {
    private var watcher: Job? = null

    override fun onBind(intent: Intent?) = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val connection = connection
        val notifications = Notifications(this)
        startForeground(
            Notifications.CONNECTION_ID,
            notifications.connection(connection.serverName, connection.link.value),
            ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE,
        )
        if (watcher == null) {
            val manager = getSystemService(NotificationManager::class.java)
            watcher = connection.scope.launch {
                combine(connection.credential, connection.link) { cred, link -> cred?.serverName to link }
                    .collect { (server, link) -> manager.notify(Notifications.CONNECTION_ID, notifications.connection(server, link)) }
            }
        }
        when (intent?.action) {
            ACTION_STOP -> connection.setKeepConnected(false)
            ACTION_SEND_FILES -> {
                val clip = intent.clipData
                val uris = (0 until (clip?.itemCount ?: 0)).mapNotNull { clip!!.getItemAt(it).uri }
                connection.scope.launch {
                    try {
                        connection.sendUris(uris)
                    } catch (e: DuplexException) {
                        toast(this@ConnectionService, e.message ?: "Não foi possível enviar")
                    } catch (e: SecurityException) {
                        toast(this@ConnectionService, "Sem permissão para ler o arquivo compartilhado")
                    } catch (e: java.io.IOException) {
                        toast(this@ConnectionService, e.message ?: "Não foi possível ler o arquivo")
                    }
                }
            }
        }
        return START_STICKY
    }

    override fun onDestroy() {
        running = false
        watcher?.cancel()
        watcher = null
        super.onDestroy()
    }

    companion object {
        const val ACTION_STOP = "io.github.shovelcheco2.duplex.STOP"
        private const val ACTION_SEND_FILES = "io.github.shovelcheco2.duplex.SEND_FILES"
        private var running = false

        fun start(context: Context) {
            if (running) return
            running = launch(context, Intent(context, ConnectionService::class.java))
        }

        fun stop(context: Context) {
            if (!running) return
            running = false
            context.stopService(Intent(context, ConnectionService::class.java))
        }

        /** The read grant travels with this intent, so it outlives the share screen that received it. */
        fun sendFiles(context: Context, uris: List<Uri>) {
            val clip = ClipData.newRawUri(null, uris.first())
            uris.drop(1).forEach { clip.addItem(ClipData.Item(it)) }
            val intent = Intent(context, ConnectionService::class.java)
                .setAction(ACTION_SEND_FILES)
                .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            intent.clipData = clip
            if (launch(context, intent)) running = true
        }

        private fun launch(context: Context, intent: Intent): Boolean = try {
            context.startForegroundService(intent)
            true
        } catch (e: ForegroundServiceStartNotAllowedException) {
            Log.w("Duplex", "o Android não deixou iniciar a conexão em segundo plano")
            false
        }
    }
}

/** Accept and reject buttons of the "wants to send a file" notification. */
class TransferActionReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val id = intent.getStringExtra(Notifications.EXTRA_TRANSFER) ?: return
        val pending = goAsync()
        val connection = context.connection
        Notifications(context).cancel(id)
        connection.scope.launch {
            try {
                if (intent.action == ACCEPT) connection.accept(id) else connection.reject(id)
            } catch (e: DuplexException) {
                toast(context, e.message ?: "Erro")
            } finally {
                pending.finish()
            }
        }
    }

    companion object {
        const val ACCEPT = "io.github.shovelcheco2.duplex.ACCEPT"
        const val REJECT = "io.github.shovelcheco2.duplex.REJECT"
    }
}

/** Reconnects after a reboot or an update when "keep connected" is on. */
class BootReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action != Intent.ACTION_BOOT_COMPLETED && intent.action != Intent.ACTION_MY_PACKAGE_REPLACED) return
        val pending = goAsync()
        val connection = context.connection
        connection.scope.launch {
            connection.loaded.first { it }
            pending.finish()
        }
    }
}

/**
 * The share sheet entry. It has no screen of its own: it hands the content to the session and
 * closes, so sharing a photo never opens the app.
 */
class ShareActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val connection = connection
        lifecycleScope.launch {
            connection.loaded.first { it }
            val server = connection.serverName
            if (server == null) {
                startActivity(Intent(this@ShareActivity, MainActivity::class.java))
                toast(this@ShareActivity, "Pareie o celular com o computador primeiro")
                finish()
                return@launch
            }
            Shortcuts.reportUsed(this@ShareActivity)
            val uris = sharedUris(intent)
            val text = intent.getStringExtra(Intent.EXTRA_TEXT)
            when {
                uris.isNotEmpty() -> {
                    ConnectionService.sendFiles(this@ShareActivity, uris)
                    toast(this@ShareActivity, if (uris.size == 1) "Enviando para $server" else "Enviando ${uris.size} arquivos para $server")
                }
                !text.isNullOrBlank() -> {
                    val app = applicationContext
                    connection.scope.launch {
                        try {
                            connection.sendShared(text)
                            toast(app, "Enviado para $server")
                        } catch (e: DuplexException) {
                            toast(app, e.message ?: "Não foi possível enviar")
                        }
                    }
                }
            }
            finish()
        }
    }

    private fun sharedUris(intent: Intent): List<Uri> = when (intent.action) {
        Intent.ACTION_SEND -> listOfNotNull(intent.getParcelableExtra(Intent.EXTRA_STREAM, Uri::class.java))
        Intent.ACTION_SEND_MULTIPLE -> intent.getParcelableArrayListExtra(Intent.EXTRA_STREAM, Uri::class.java).orEmpty()
        else -> emptyList()
    }
}

/**
 * Android lets an app read the clipboard only while one of its windows has focus, so the tile
 * opens this invisible screen, reads once focus arrives and closes.
 */
class ClipboardActivity : ComponentActivity() {
    private var done = false

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        if (!hasFocus || done) return
        done = true
        val clip = getSystemService(ClipboardManager::class.java).primaryClip
        val text = clip?.takeIf { it.itemCount > 0 }?.getItemAt(0)?.coerceToText(this)?.toString()
        val app = applicationContext
        val connection = connection
        if (text.isNullOrBlank()) {
            toast(app, "Nada copiado para enviar")
        } else {
            connection.scope.launch {
                try {
                    connection.sendClipboard(text)
                    toast(app, "Pronto para colar em ${connection.serverName}")
                } catch (e: DuplexException) {
                    toast(app, e.message ?: "Não foi possível enviar")
                }
            }
        }
        finish()
    }
}

class ClipboardTileService : TileService() {
    private var watcher: Job? = null

    override fun onStartListening() {
        super.onStartListening()
        val connection = connection
        watcher = connection.scope.launch {
            combine(connection.credential, connection.link) { cred, link -> cred?.serverName to link }.collect { (server, link) ->
                val tile = qsTile ?: return@collect
                tile.label = "Enviar copiado"
                tile.subtitle = when {
                    server == null -> "Não pareado"
                    link == Link.Online -> server
                    else -> "$server · fora da rede"
                }
                tile.icon = Icon.createWithResource(this@ClipboardTileService, R.drawable.ic_stat_duplex)
                tile.state = if (server == null) Tile.STATE_UNAVAILABLE else Tile.STATE_INACTIVE
                tile.updateTile()
            }
        }
    }

    override fun onStopListening() {
        watcher?.cancel()
        watcher = null
        super.onStopListening()
    }

    override fun onClick() {
        super.onClick()
        val open = PendingIntent.getActivity(
            this, 0,
            Intent(this, ClipboardActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
            PendingIntent.FLAG_IMMUTABLE,
        )
        if (isLocked) unlockAndRun { startActivityAndCollapse(open) } else startActivityAndCollapse(open)
    }
}

/** Started from the connection tile: Android only lets the connection service come back from something on screen. */
class ReconnectActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val connection = connection
        lifecycleScope.launch {
            connection.loaded.first { it }
            connection.reconnect()
            val app = applicationContext
            connection.scope.launch {
                val server = connection.serverName ?: return@launch
                val online = withTimeoutOrNull(10_000) { connection.link.first { it == Link.Online } } != null
                toast(app, if (online) "Conectado a $server" else "$server não encontrado na rede")
            }
            finish()
        }
    }
}

data class TileLook(val state: Int, val connected: Boolean, val subtitle: String)

fun tileLook(server: String?, link: Link): TileLook = when {
    server == null -> TileLook(Tile.STATE_UNAVAILABLE, false, "Não pareado")
    link == Link.Revoked -> TileLook(Tile.STATE_UNAVAILABLE, false, "Pareamento removido")
    link == Link.Online -> TileLook(Tile.STATE_ACTIVE, true, server)
    link == Link.Connecting -> TileLook(Tile.STATE_INACTIVE, false, "Conectando")
    else -> TileLook(Tile.STATE_INACTIVE, false, "Desconectado")
}

class ConnectionTileService : TileService() {
    private var watcher: Job? = null

    override fun onStartListening() {
        super.onStartListening()
        val connection = connection
        watcher = connection.scope.launch {
            combine(connection.credential, connection.link) { cred, link -> tileLook(cred?.serverName, link) }.collect { look ->
                val tile = qsTile ?: return@collect
                tile.label = getString(R.string.app_name)
                tile.subtitle = look.subtitle
                tile.icon = Icon.createWithResource(
                    this@ConnectionTileService,
                    if (look.connected) R.drawable.ic_stat_duplex else R.drawable.ic_tile_disconnected,
                )
                tile.state = look.state
                tile.updateTile()
            }
        }
    }

    override fun onStopListening() {
        watcher?.cancel()
        watcher = null
        super.onStopListening()
    }

    override fun onClick() {
        super.onClick()
        val connection = connection
        // Without "keep connected" the link only lives while the app is open, so the tile opens it.
        val target = if (connection.link.value == Link.Online || !connection.keepConnected.value) MainActivity::class.java
        else ReconnectActivity::class.java
        val open = PendingIntent.getActivity(this, 0, Intent(this, target).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK), PendingIntent.FLAG_IMMUTABLE)
        if (isLocked) unlockAndRun { startActivityAndCollapse(open) } else startActivityAndCollapse(open)
    }
}

/** The tile is opt-in: its component ships disabled, which also keeps it out of the panel's edit list. */
object ConnectionTile {
    fun component(context: Context) = ComponentName(context, ConnectionTileService::class.java)

    fun isEnabled(context: Context) =
        context.packageManager.getComponentEnabledSetting(component(context)) == PackageManager.COMPONENT_ENABLED_STATE_ENABLED

    fun setEnabled(context: Context, enabled: Boolean) {
        context.packageManager.setComponentEnabledSetting(
            component(context),
            if (enabled) PackageManager.COMPONENT_ENABLED_STATE_ENABLED else PackageManager.COMPONENT_ENABLED_STATE_DISABLED,
            PackageManager.DONT_KILL_APP,
        )
    }
}

/** A direct share target named after the computer, shown in the share sheet's top row. */
object Shortcuts {
    private const val ID = "computer"
    private const val CATEGORY = "io.github.shovelcheco2.duplex.category.SHARE_TARGET"

    fun publish(context: Context, server: String) {
        val shortcut = ShortcutInfoCompat.Builder(context, ID)
            .setShortLabel(server.take(25))
            .setLongLabel("Enviar para $server")
            .setIcon(IconCompat.createWithResource(context, R.mipmap.ic_launcher))
            .setIntent(Intent(Intent.ACTION_MAIN, null, context, MainActivity::class.java))
            .setCategories(setOf(CATEGORY))
            .setLongLived(true)
            .build()
        ShortcutManagerCompat.pushDynamicShortcut(context, shortcut)
    }

    // The share sheet ranks direct-share targets by reported use.
    fun reportUsed(context: Context) = ShortcutManagerCompat.reportShortcutUsed(context, ID)

    fun remove(context: Context) = ShortcutManagerCompat.removeLongLivedShortcuts(context, listOf(ID))
}

fun toast(context: Context, message: String) {
    Toast.makeText(context.applicationContext, message, Toast.LENGTH_SHORT).show()
}
