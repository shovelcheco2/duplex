package io.github.shovelcheco2.duplex

import android.app.Notification
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.pm.ApplicationInfo
import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.drawable.Drawable
import android.provider.Settings
import android.service.notification.NotificationListenerService
import android.service.notification.StatusBarNotification
import android.util.Base64
import androidx.annotation.WorkerThread
import androidx.core.app.NotificationManagerCompat
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import org.json.JSONArray
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.util.UUID
import java.util.concurrent.Executors

/** What the user chose for one app; every app starts off, sending nothing. */
data class AppChoice(
    val label: String,
    val send: Boolean = false,
    val hide: Boolean = false,
    val interactive: Boolean = true,
    val urgent: Boolean = false,
)

/** What leaves the phone for one notification; [picture] allows the sender's photo, otherwise only the app icon goes. */
data class Mirrored(
    val app: String,
    val title: String?,
    val text: String?,
    val urgent: Boolean,
    val dismissable: Boolean,
    val picture: Boolean,
)

/** Decides whether a notification goes to the desktop and with what; null keeps it on the phone. */
fun mirrored(
    choice: AppChoice?,
    ongoing: Boolean,
    summary: Boolean,
    secret: Boolean,
    clearable: Boolean,
    title: CharSequence?,
    text: CharSequence?,
): Mirrored? {
    if (choice == null || !choice.send || ongoing || summary) return null
    val hidden = choice.hide || secret
    return Mirrored(
        app = Protocol.toLine(choice.label, 100) ?: "App",
        title = if (hidden) null else Protocol.toLine(title, 200),
        text = if (hidden) null else Protocol.toBody(text, 2000),
        urgent = choice.urgent,
        dismissable = choice.interactive && clearable,
        picture = !hidden,
    )
}

class NotificationApps(context: Context) {
    private val prefs = context.getSharedPreferences("notification_apps", Context.MODE_PRIVATE)
    private val _apps = MutableStateFlow(
        prefs.all.mapNotNull { (pkg, raw) -> (raw as? String)?.let { pkg to decode(it) } }.toMap(),
    )
    val apps: StateFlow<Map<String, AppChoice>> = _apps.asStateFlow()

    fun seen(pkg: String, label: () -> String) {
        if (pkg !in _apps.value) set(pkg, AppChoice(label()))
    }

    fun set(pkg: String, choice: AppChoice) {
        prefs.edit().putString(pkg, encode(choice)).apply()
        _apps.update { it + (pkg to choice) }
    }

    private fun encode(c: AppChoice) = JSONObject().put("label", c.label).put("send", c.send).put("hide", c.hide)
        .put("interactive", c.interactive).put("urgent", c.urgent).toString()

    private fun decode(raw: String) = JSONObject(raw).let {
        AppChoice(
            it.getString("label"), it.optBoolean("send"), it.optBoolean("hide"),
            it.optBoolean("interactive", true), it.optBoolean("urgent"),
        )
    }
}

object NotificationAccess {
    fun granted(context: Context) = context.packageName in NotificationManagerCompat.getEnabledListenerPackages(context)

    fun open(context: Context) {
        val component = ComponentName(context, MirrorService::class.java).flattenToString()
        val detail = Intent(Settings.ACTION_NOTIFICATION_LISTENER_DETAIL_SETTINGS)
            .putExtra(Settings.EXTRA_NOTIFICATION_LISTENER_COMPONENT_NAME, component)
        runCatching { context.startActivity(detail.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }
            .onFailure {
                context.startActivity(Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
            }
    }
}

class MirrorService : NotificationListenerService() {
    // Android's notification key stays on the phone; the desktop only sees a random id. Main thread only.
    private val keys = HashMap<String, String>()
    private val dismissable = HashSet<String>()
    private val appIcons = HashMap<String, String?>()
    private val worker = Executors.newSingleThreadExecutor()

    override fun onListenerConnected() {
        instance = this
    }

    override fun onListenerDisconnected() {
        instance = null
    }

    override fun onDestroy() {
        if (instance === this) instance = null
        worker.shutdown()
        super.onDestroy()
    }

    override fun onNotificationPosted(sbn: StatusBarNotification) {
        val connection = connection
        if (!connection.mirrorNotifications.value || sbn.packageName == packageName) return
        val n = sbn.notification
        val ongoing = n.flags and (Notification.FLAG_ONGOING_EVENT or Notification.FLAG_FOREGROUND_SERVICE) != 0
        val summary = n.flags and Notification.FLAG_GROUP_SUMMARY != 0
        if (!ongoing && !summary) {
            connection.notificationApps.seen(sbn.packageName) { appLabel(sbn.packageName, n) }
        }
        val extras = n.extras
        val item = mirrored(
            connection.notificationApps.apps.value[sbn.packageName], ongoing, summary,
            secret = n.visibility == Notification.VISIBILITY_SECRET,
            clearable = sbn.isClearable,
            title = extras.getCharSequence(Notification.EXTRA_TITLE),
            text = extras.getCharSequence(Notification.EXTRA_BIG_TEXT) ?: extras.getCharSequence(Notification.EXTRA_TEXT),
        )
        if (item == null) {
            removed(sbn.key)
            return
        }
        val id = keys.getOrPut(sbn.key) { UUID.randomUUID().toString() }
        if (item.dismissable) dismissable.add(id) else dismissable.remove(id)
        val payload = JSONObject().put("key", id).put("app", item.app).put("urgent", item.urgent)
            .put("actions", JSONArray(if (item.dismissable) listOf("dismiss") else emptyList<String>()))
        item.title?.let { payload.put("title", it) }
        item.text?.let { payload.put("text", it) }
        val pkg = sbn.packageName
        // Drawing the icon may read a content URI; one worker keeps posts and removals in order.
        worker.execute {
            icon(pkg, n, item.picture)?.let { payload.put("icon", it) }
            connection.sendNotification("notification.posted", payload)
        }
    }

    // The notification carries its app's info, which works even for apps hidden by package visibility.
    private fun appLabel(pkg: String, n: Notification): String {
        val info = n.extras.getParcelable(EXTRA_APP_INFO, ApplicationInfo::class.java)
            ?: runCatching { packageManager.getApplicationInfo(pkg, 0) }.getOrNull()
        return info?.let { packageManager.getApplicationLabel(it).toString() }?.takeIf { it.isNotBlank() } ?: pkg
    }

    @WorkerThread
    private fun icon(pkg: String, n: Notification, picture: Boolean): String? {
        val photo = if (picture) n.getLargeIcon()?.let { runCatching { it.loadDrawable(this) }.getOrNull() } else null
        if (photo != null) return Icons.png(photo)
        return appIcons.getOrPut(pkg) {
            val info = n.extras.getParcelable(EXTRA_APP_INFO, ApplicationInfo::class.java)
                ?: runCatching { packageManager.getApplicationInfo(pkg, 0) }.getOrNull()
            info?.let { Icons.png(packageManager.getApplicationIcon(it)) }
        }
    }

    override fun onNotificationRemoved(sbn: StatusBarNotification) = removed(sbn.key)

    private fun removed(key: String) {
        val id = keys.remove(key) ?: return
        dismissable.remove(id)
        val payload = JSONObject().put("key", id)
        worker.execute { connection.sendNotification("notification.removed", payload) }
    }

    fun dismiss(id: String) {
        if (id !in dismissable) return
        val key = keys.entries.firstOrNull { it.value == id }?.key ?: return
        runCatching { cancelNotification(key) }
    }

    companion object {
        private const val EXTRA_APP_INFO = "android.appInfo"

        @Volatile var instance: MirrorService? = null
            private set
    }
}

object Icons {
    private val SIDES = intArrayOf(96, 64, 48)

    /** A square PNG in base64 that fits the protocol limit, trying smaller sides; null if none fits. */
    @WorkerThread
    fun png(drawable: Drawable): String? {
        for (side in SIDES) {
            val bitmap = Bitmap.createBitmap(side, side, Bitmap.Config.ARGB_8888)
            drawable.setBounds(0, 0, side, side)
            drawable.draw(Canvas(bitmap))
            val bytes = ByteArrayOutputStream().also { bitmap.compress(Bitmap.CompressFormat.PNG, 100, it) }.toByteArray()
            bitmap.recycle()
            val encoded = Base64.encodeToString(bytes, Base64.NO_WRAP)
            if (encoded.length <= Protocol.MAX_ICON_LENGTH) return encoded
        }
        return null
    }
}
