package io.github.shovelcheco2.duplex

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.net.Uri
import android.util.Size
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

class Notifications(private val context: Context) {
    private val manager = context.getSystemService(NotificationManager::class.java)

    private fun allowed() =
        context.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED

    private fun builder(channel: String) = Notification.Builder(context, channel)
        .setSmallIcon(R.drawable.ic_stat_duplex)
        .setColor(context.getColor(R.color.brand))

    fun connection(server: String?, link: Link): Notification {
        val text = when (link) {
            Link.Online -> "Conectado. Fotos e textos vão direto."
            Link.Connecting -> "Procurando o computador na rede…"
            else -> "Fora da rede. Volta a conectar sozinho."
        }
        val stop = PendingIntent.getService(
            context, 0, Intent(context, ConnectionService::class.java).setAction(ConnectionService.ACTION_STOP),
            PendingIntent.FLAG_IMMUTABLE,
        )
        return builder(CHANNEL_CONNECTION)
            .setContentTitle(server ?: "Duplex")
            .setContentText(text)
            .setContentIntent(openApp(0))
            .setOngoing(true)
            .setShowWhen(false)
            .setCategory(Notification.CATEGORY_SERVICE)
            .addAction(Notification.Action.Builder(null, "Desligar", stop).build())
            .build()
    }

    fun received(server: String, item: Activity) {
        if (!allowed()) return
        val isLink = item.kind == "link"
        val tap = if (isLink) {
            PendingIntent.getActivity(
                context, item.id.hashCode(),
                Intent(Intent.ACTION_VIEW, Uri.parse(item.content)).addCategory(Intent.CATEGORY_BROWSABLE),
                PendingIntent.FLAG_IMMUTABLE,
            )
        } else {
            openApp(item.id.hashCode())
        }
        manager.notify(
            item.id.hashCode(),
            builder(CHANNEL_RECEIVED)
                .setContentTitle(if (isLink) "Link de $server" else "Texto de $server copiado")
                .setContentText(item.content.take(200))
                .setStyle(Notification.BigTextStyle().bigText(item.content.take(1000)))
                .setContentIntent(tap)
                .setAutoCancel(true)
                .build(),
        )
    }

    fun offered(server: String, item: TransferItem) {
        if (!allowed()) return
        fun action(label: String, action: String) = Notification.Action.Builder(
            null, label,
            PendingIntent.getBroadcast(
                context, (item.id + action).hashCode(),
                Intent(context, TransferActionReceiver::class.java).setAction(action).putExtra(EXTRA_TRANSFER, item.id),
                PendingIntent.FLAG_IMMUTABLE,
            ),
        ).build()
        manager.notify(
            item.id.hashCode(),
            builder(CHANNEL_OFFERS)
                .setContentTitle("$server quer enviar um arquivo")
                .setContentText(item.name)
                .setContentIntent(openApp(item.id.hashCode()))
                .addAction(action("Recusar", TransferActionReceiver.REJECT))
                .addAction(action("Aceitar", TransferActionReceiver.ACCEPT))
                .setAutoCancel(true)
                .build(),
        )
    }

    fun fileReceived(server: String, item: TransferItem) {
        manager.cancel(item.id.hashCode())
        if (!allowed()) return
        val uri = item.location?.let(Uri::parse) ?: return
        val view = Intent(Intent.ACTION_VIEW).setDataAndType(uri, item.mime)
            .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK)
        val tap = PendingIntent.getActivity(context, item.id.hashCode(), view, PendingIntent.FLAG_IMMUTABLE)
        val media = item.mime.startsWith("image/") || item.mime.startsWith("video/")
        context.connection.scope.launch {
            val thumbnail: Bitmap? = if (media) {
                withContext(Dispatchers.IO) {
                    runCatching { context.contentResolver.loadThumbnail(uri, Size(720, 720), null) }.getOrNull()
                }
            } else {
                null
            }
            val builder = builder(CHANNEL_RECEIVED)
                .setContentTitle(if (media) "Foto de $server" else "Arquivo de $server")
                .setContentText(if (media) "${item.name} · em Imagens/Duplex" else "${item.name} · em Downloads/Duplex")
                .setContentIntent(tap)
                .setAutoCancel(true)
            thumbnail?.let { builder.setLargeIcon(it).setStyle(Notification.BigPictureStyle().bigPicture(it)) }
            manager.notify(item.id.hashCode(), builder.build())
        }
    }

    fun cancel(id: String) = manager.cancel(id.hashCode())

    fun cancelAll() {
        manager.activeNotifications.filter { it.id != CONNECTION_ID }.forEach { manager.cancel(it.id) }
    }

    private fun openApp(code: Int) = PendingIntent.getActivity(
        context, code,
        Intent(context, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP),
        PendingIntent.FLAG_IMMUTABLE,
    )

    companion object {
        const val CONNECTION_ID = 1
        const val EXTRA_TRANSFER = "transfer_id"
        private const val CHANNEL_CONNECTION = "connection"
        private const val CHANNEL_RECEIVED = "received"
        private const val CHANNEL_OFFERS = "offers"

        fun createChannels(context: Context) {
            val manager = context.getSystemService(NotificationManager::class.java)
            manager.createNotificationChannels(
                listOf(
                    // Minimum importance keeps it out of the status bar and folded at the bottom of the shade.
                    NotificationChannel(CHANNEL_CONNECTION, "Conexão em segundo plano", NotificationManager.IMPORTANCE_MIN).apply {
                        description = "Aviso fixo exigido pelo Android enquanto o Duplex fica conectado. Pode ser ocultado."
                        setShowBadge(false)
                    },
                    NotificationChannel(CHANNEL_RECEIVED, "Recebidos do computador", NotificationManager.IMPORTANCE_DEFAULT),
                    NotificationChannel(CHANNEL_OFFERS, "Arquivos aguardando aceite", NotificationManager.IMPORTANCE_HIGH),
                ),
            )
        }
    }
}
