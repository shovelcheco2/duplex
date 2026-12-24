package io.github.shovelcheco2.duplex

import android.Manifest
import android.app.StatusBarManager
import android.content.ActivityNotFoundException
import android.content.ClipboardManager
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.drawable.Icon
import android.net.Uri
import android.os.Bundle
import android.text.format.DateFormat
import android.text.format.DateUtils
import android.text.format.Formatter
import androidx.activity.ComponentActivity
import androidx.activity.SystemBarStyle
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.activity.viewModels
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyListScope
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Checkbox
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Switch
import androidx.compose.material3.SwitchDefaults
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.graphics.drawable.toBitmap
import androidx.lifecycle.compose.LifecycleResumeEffect
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.google.mlkit.vision.barcode.common.Barcode
import com.google.mlkit.vision.codescanner.GmsBarcodeScannerOptions
import com.google.mlkit.vision.codescanner.GmsBarcodeScanning
import java.util.Calendar

class MainActivity : ComponentActivity() {
    private val model: MainViewModel by viewModels()

    override fun onCreate(savedInstanceState: Bundle?) {
        enableEdgeToEdge(
            statusBarStyle = SystemBarStyle.dark(android.graphics.Color.TRANSPARENT),
            navigationBarStyle = SystemBarStyle.dark(android.graphics.Color.TRANSPARENT),
        )
        super.onCreate(savedInstanceState)
        setContent {
            DuplexTheme {
                DuplexApp(model, onScan = ::scan)
            }
        }
    }

    override fun onStart() {
        super.onStart()
        model.onShown()
    }

    override fun onStop() {
        super.onStop()
        if (!isChangingConfigurations) model.onHidden()
    }

    override fun onUserInteraction() {
        super.onUserInteraction()
        connection.settle()
    }

    // The Play services scanner runs in its own process and returns only the
    // decoded text, so the app never needs the camera permission.
    private fun scan() {
        val options = GmsBarcodeScannerOptions.Builder().setBarcodeFormats(Barcode.FORMAT_QR_CODE).build()
        GmsBarcodeScanning.getClient(this, options).startScan()
            .addOnSuccessListener { barcode -> barcode.rawValue?.let(model::onScanned) }
            .addOnFailureListener { model.show("Não foi possível abrir o leitor de QR. Cole o código manualmente.") }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun DuplexApp(model: MainViewModel, onScan: () -> Unit) {
    val state by model.state.collectAsStateWithLifecycle()
    val loaded by model.connection.loaded.collectAsStateWithLifecycle()
    val credential by model.connection.credential.collectAsStateWithLifecycle()
    val snackbar = remember { SnackbarHostState() }
    var menu by remember { mutableStateOf(false) }
    var confirmUnpair by remember { mutableStateOf(false) }
    var confirmClear by remember { mutableStateOf(false) }
    var background by rememberSaveable { mutableStateOf(false) }

    LaunchedEffect(state.message) {
        state.message?.let {
            snackbar.showSnackbar(it)
            model.dismissMessage()
        }
    }

    Scaffold(
        containerColor = Console.ground,
        topBar = {
            TopAppBar(
                colors = TopAppBarDefaults.topAppBarColors(containerColor = Console.ground),
                title = { Text("DUPLEX", fontFamily = Lexend, fontWeight = FontWeight(600), fontSize = 15.sp, letterSpacing = 3.sp) },
                actions = {
                    if (credential != null) {
                        IconButton(onClick = { menu = true }) {
                            Icon(painterResource(R.drawable.ic_more), contentDescription = "Mais opções", tint = Console.muted)
                        }
                        DropdownMenu(expanded = menu, onDismissRequest = { menu = false }, containerColor = Console.raised) {
                            DropdownMenuItem(text = { Text("Funcionar em segundo plano") }, onClick = {
                                menu = false
                                background = true
                            })
                            DropdownMenuItem(text = { Text("Limpar histórico") }, onClick = {
                                menu = false
                                confirmClear = true
                            })
                        }
                    }
                },
            )
        },
        snackbarHost = { SnackbarHost(snackbar) },
    ) { padding ->
        val contentPadding = PaddingValues(
            start = 16.dp, end = 16.dp, top = padding.calculateTopPadding() + 4.dp,
            bottom = padding.calculateBottomPadding() + 24.dp,
        )
        when {
            !loaded -> Unit
            credential == null -> PairingScreen(state, model, onScan, contentPadding)
            else -> ConnectedScreen(
                credential!!, model, contentPadding,
                onUnpair = { confirmUnpair = true }, onBackground = { background = true }, onAdd = onScan,
            )
        }
    }

    state.pending?.let { info ->
        AlertDialog(
            onDismissRequest = model::cancelPairing,
            containerColor = Console.raised,
            title = { Text("Parear com ${info.name}?") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("${info.host}:${info.port}", style = monoSmall, color = Console.muted)
                    Text("Certificado ${b64url(info.fingerprint).take(12)}…", style = monoSmall, color = Console.muted)
                    Text("Depois de continuar, confirme o pedido no computador.")
                }
            },
            confirmButton = { TextButton(onClick = model::confirmPairing, enabled = !state.busy) { Text("Parear") } },
            dismissButton = { TextButton(onClick = model::cancelPairing) { Text("Cancelar") } },
        )
    }

    if (background) BackgroundDialog(onDismiss = { background = false })

    if (confirmClear) {
        ConfirmDelete(
            title = "Limpar histórico?",
            text = "Apaga textos, links e transferências concluídas daqui e do computador. Os arquivos recebidos continuam na pasta.",
            action = "Limpar",
            onDismiss = { confirmClear = false },
            onConfirm = {
                confirmClear = false
                model.clearHistory()
            },
        )
    }

    if (confirmUnpair) {
        AlertDialog(
            onDismissRequest = { confirmUnpair = false },
            containerColor = Console.raised,
            title = { Text("Desparear de ${credential?.serverName.orEmpty()}?") },
            text = {
                Text(
                    if (model.connection.selectedInGroup()) {
                        "O computador sai do grupo: deixa de falar com este celular e com os outros aparelhos. Para usar de novo, será preciso parear outra vez."
                    } else {
                        "O computador esquece este celular. Para usar de novo, será preciso parear outra vez."
                    },
                )
            },
            confirmButton = {
                TextButton(onClick = {
                    confirmUnpair = false
                    model.unpair()
                }, colors = ButtonDefaults.textButtonColors(contentColor = Console.bad)) { Text("Desparear") }
            },
            dismissButton = {
                Row {
                    TextButton(onClick = {
                        confirmUnpair = false
                        model.connection.forget()
                    }) { Text("Só neste celular") }
                    TextButton(onClick = { confirmUnpair = false }) { Text("Cancelar") }
                }
            },
        )
    }
}

@Composable
private fun PairingScreen(state: UiState, model: MainViewModel, onScan: () -> Unit, padding: PaddingValues) {
    var pasted by rememberSaveable { mutableStateOf("") }
    Column(
        Modifier.fillMaxSize().padding(padding),
        verticalArrangement = Arrangement.spacedBy(16.dp),
    ) {
        Spacer(Modifier.height(24.dp))
        Text("Nenhum computador pareado", style = androidx.compose.material3.MaterialTheme.typography.headlineSmall)
        Text(
            "No computador, abra o Duplex e toque em Parear. Os dois precisam estar na mesma rede Wi-Fi.",
            color = Console.muted,
        )
        Button(
            onClick = onScan, modifier = Modifier.fillMaxWidth().height(48.dp), enabled = !state.busy,
            shape = Console.controlShape, border = BorderStroke(1.dp, Console.primaryEdge),
        ) { Text("Escanear código") }
        Spacer(Modifier.height(8.dp))
        Panel("Ou cole o código") {
            Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                OutlinedTextField(
                    value = pasted,
                    onValueChange = { pasted = it },
                    placeholder = { Text("duplex://pair?…", style = monoSmall) },
                    singleLine = true,
                    textStyle = monoSmall.copy(color = Console.text),
                    modifier = Modifier.fillMaxWidth(),
                    shape = Console.controlShape,
                )
                OutlinedButton(
                    onClick = { model.onScanned(pasted) },
                    modifier = Modifier.fillMaxWidth(),
                    enabled = pasted.isNotBlank() && !state.busy,
                    shape = Console.controlShape, border = consoleBorder, colors = consoleButtonColors(),
                ) { Text("Usar código colado") }
            }
        }
        if (state.busy) CircularProgressIndicator(Modifier.align(Alignment.CenterHorizontally), color = Console.move)
    }
}

private sealed interface Entry {
    val at: Long
    val key: String
    data class File(val item: TransferItem) : Entry {
        override val at get() = item.at
        override val key get() = "t" + item.id
    }
    data class Note(val item: Activity) : Entry {
        override val at get() = item.at
        override val key get() = "a" + item.id
    }
}

@Composable
private fun ConnectedScreen(
    cred: Credential, model: MainViewModel, padding: PaddingValues, onUnpair: () -> Unit, onBackground: () -> Unit,
    onAdd: () -> Unit,
) {
    val link by model.connection.link.collectAsStateWithLifecycle()
    val computers by model.connection.computers.collectAsStateWithLifecycle()
    val links by model.connection.links.collectAsStateWithLifecycle()
    val transfers by model.connection.transfers.collectAsStateWithLifecycle()
    val activity by model.connection.activity.collectAsStateWithLifecycle()
    val keepConnected by model.connection.keepConnected.collectAsStateWithLifecycle()
    val autoAccept by model.connection.autoAccept.collectAsStateWithLifecycle()
    val openOnComputer by model.connection.openOnComputer.collectAsStateWithLifecycle()
    val clipboardImages by model.connection.clipboardImages.collectAsStateWithLifecycle()
    val batteryAlerts by model.connection.batteryAlerts.collectAsStateWithLifecycle()
    val batteryUrgent by model.connection.batteryUrgent.collectAsStateWithLifecycle()
    val state by model.state.collectAsStateWithLifecycle()
    val context = LocalContext.current
    val notificationPermission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) {}
    LaunchedEffect(Unit) {
        if (context.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            notificationPermission.launch(Manifest.permission.POST_NOTIFICATIONS)
        }
    }
    var compose by rememberSaveable { mutableStateOf<String?>(null) }
    var settings by rememberSaveable { mutableStateOf(false) }
    var deleting by remember { mutableStateOf<Pair<String, String>?>(null) }
    val backgroundTip by model.connection.backgroundTip.collectAsStateWithLifecycle()
    var unrestricted by remember { mutableStateOf(BackgroundAccess.unrestricted(context)) }
    var notificationAccess by remember { mutableStateOf(NotificationAccess.granted(context)) }
    LifecycleResumeEffect(Unit) {
        unrestricted = BackgroundAccess.unrestricted(context)
        notificationAccess = NotificationAccess.granted(context)
        onPauseOrDispose {}
    }
    val mirror = model.connection.mirrorNotifications.collectAsStateWithLifecycle().value && notificationAccess
    var choosingApps by rememberSaveable { mutableStateOf(false) }
    if (choosingApps) AppsDialog(model.connection.notificationApps, onDismiss = { choosingApps = false })
    var tile by remember { mutableStateOf(ConnectionTile.isEnabled(context)) }
    val appName = stringResource(R.string.app_name)
    val setTile = { enabled: Boolean ->
        ConnectionTile.setEnabled(context, enabled)
        tile = enabled
        if (enabled) {
            context.getSystemService(StatusBarManager::class.java).requestAddTileService(
                ConnectionTile.component(context),
                appName,
                Icon.createWithResource(context, R.drawable.ic_stat_duplex),
                context.mainExecutor,
            ) { result ->
                when (result) {
                    StatusBarManager.TILE_ADD_REQUEST_RESULT_TILE_ADDED,
                    StatusBarManager.TILE_ADD_REQUEST_RESULT_TILE_ALREADY_ADDED -> Unit
                    StatusBarManager.TILE_ADD_REQUEST_RESULT_TILE_NOT_ADDED -> {
                        ConnectionTile.setEnabled(context, false)
                        tile = false
                    }
                    else -> model.show("Adicione o bloco Duplex pelo Editar do painel")
                }
            }
        }
    }
    val picker = rememberLauncherForActivityResult(ActivityResultContracts.OpenMultipleDocuments()) { uris ->
        model.endComposing()
        if (uris.isNotEmpty()) model.sendUris(uris)
    }
    val entries = remember(transfers, activity) {
        (transfers.map { Entry.File(it) } + activity.map { Entry.Note(it) }).sortedByDescending { it.at }
    }

    LazyColumn(contentPadding = padding) {
        if (backgroundTip && !unrestricted) {
            item { BackgroundTip(onAdjust = onBackground, onDismiss = model.connection::dismissBackgroundTip) }
        }
        item {
            ConnectionPanel(
                cred, link, computers, links,
                onRetry = model.connection::retry, onSelect = model.connection::select, onAdd = onAdd,
            )
        }
        item {
            Row(Modifier.padding(vertical = 12.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                SendButton(R.drawable.ic_file, "Arquivo", enabled = !state.busy, Modifier.weight(1f)) {
                    model.startComposing()
                    picker.launch(arrayOf("*/*"))
                }
                SendButton(R.drawable.ic_clipboard, "Copiado", enabled = true, Modifier.weight(1f)) {
                    val clip = context.getSystemService(ClipboardManager::class.java).primaryClip
                    val text = clip?.takeIf { it.itemCount > 0 }?.getItemAt(0)?.coerceToText(context)?.toString()
                    if (text.isNullOrBlank()) model.show("Nada copiado para enviar") else model.sendClipboard(text)
                }
                SendButton(R.drawable.ic_text, "Texto", enabled = true, Modifier.weight(1f)) {
                    model.startComposing()
                    compose = "text"
                }
                SendButton(R.drawable.ic_link, "Link", enabled = true, Modifier.weight(1f)) {
                    model.startComposing()
                    compose = "link"
                }
            }
        }
        item {
            Panel("Ajustes", trailing = if (settings) null else summary(keepConnected, autoAccept, openOnComputer, clipboardImages, batteryAlerts, mirror, tile)) {
                if (!settings) {
                    Text(
                        "Mostrar ajustes",
                        color = Console.move,
                        modifier = Modifier.fillMaxWidth().clickable { settings = true }.padding(14.dp),
                    )
                } else {
                    SettingSwitch(
                        "Ficar conectado",
                        "Recebe do computador com a tela acesa, mesmo com o app fechado. O Android mostra um aviso fixo, que pode ser ocultado.",
                        keepConnected, model.connection::setKeepConnected,
                    )
                    Seam()
                    SettingSwitch(
                        "Receber arquivos sem perguntar",
                        "Fotos vão para Imagens/Duplex e o resto para Downloads/Duplex.",
                        autoAccept, model.connection::setAutoAccept,
                    )
                    Seam()
                    SettingSwitch(
                        "Abrir no computador o que eu enviar",
                        "Links e arquivos mandados pelo app ou pelo Compartilhar abrem sozinhos no computador. O que você copia continua só indo para a área de transferência.",
                        openOnComputer, model.connection::setOpenOnComputer,
                    )
                    Seam()
                    SettingSwitch(
                        "Imagens copiadas",
                        "Capturas de tela e imagens copiadas no computador podem ser coladas aqui, e as fotos que você compartilhar ficam prontas para colar lá.",
                        clipboardImages, model.connection::setClipboardImages,
                    )
                    Seam()
                    SettingSwitch(
                        "Avisar no computador sobre a bateria",
                        "O computador avisa quando a bateria do celular fica baixa e quando termina de carregar.",
                        batteryAlerts, model.connection::setBatteryAlerts,
                    )
                    if (batteryAlerts) {
                        Seam()
                        SettingSwitch(
                            "Avisos de bateria no Não perturbe",
                            "Os avisos de bateria aparecem no computador mesmo com o Não perturbe ligado.",
                            batteryUrgent, model.connection::setBatteryUrgent,
                        )
                    }
                    Seam()
                    SettingSwitch(
                        "Notificações no computador",
                        "As notificações dos apps que você escolher aparecem no computador enquanto o celular está conectado.",
                        mirror,
                    ) { on ->
                        model.connection.setMirrorNotifications(on)
                        if (on && !notificationAccess) NotificationAccess.open(context)
                    }
                    if (mirror) {
                        Text(
                            "Escolher apps",
                            color = Console.move,
                            modifier = Modifier.fillMaxWidth().clickable { choosingApps = true }
                                .padding(horizontal = 14.dp, vertical = 12.dp),
                        )
                    }
                    Seam()
                    SettingSwitch(
                        "Bloco nas configurações rápidas",
                        "Mostra no painel se o celular está conectado ao computador. Tocar nele reconecta.",
                        tile, setTile,
                    )
                    Seam()
                    Row(Modifier.fillMaxWidth().padding(horizontal = 6.dp, vertical = 4.dp), horizontalArrangement = Arrangement.SpaceBetween) {
                        TextButton(onClick = { settings = false }) { Text("Ocultar", color = Console.muted) }
                        TextButton(onClick = onUnpair, colors = ButtonDefaults.textButtonColors(contentColor = Console.bad)) { Text("Desparear") }
                    }
                }
            }
        }
        item {
            Column(
                Modifier.padding(top = 12.dp).fillMaxWidth().background(
                    Console.panel,
                    if (entries.isEmpty()) Console.panelShape else RoundedCornerShape(topStart = 8.dp, topEnd = 8.dp),
                ),
            ) {
                Row(Modifier.fillMaxWidth().padding(horizontal = 14.dp, vertical = 12.dp)) {
                    Text("REGISTRO", style = panelTitle, modifier = Modifier.weight(1f))
                    if (entries.isNotEmpty()) Text(entries.size.toString(), style = panelTitle)
                }
                Seam()
                if (entries.isEmpty()) {
                    Text(
                        "Nada passou por aqui ainda. Em qualquer app, toque em Compartilhar e escolha Duplex.",
                        color = Console.muted,
                        modifier = Modifier.padding(14.dp),
                    )
                }
            }
        }
        logItems(entries, model) { id, what -> deleting = id to what }
    }

    deleting?.let { (id, what) ->
        ConfirmDelete(
            title = "Excluir do histórico?",
            text = "Remove $what do histórico aqui e no computador. Arquivos recebidos continuam na pasta.",
            action = "Excluir",
            onDismiss = { deleting = null },
            onConfirm = {
                deleting = null
                model.deleteHistory(id)
            },
        )
    }

    compose?.let { kind ->
        ComposeDialog(
            kind = kind,
            onDismiss = {
                model.endComposing()
                compose = null
            },
            onSend = { value ->
                model.endComposing()
                compose = null
                if (kind == "text") model.sendText(value) else model.sendLink(value)
            },
        )
    }
}

private fun summary(
    keepConnected: Boolean, autoAccept: Boolean, openOnComputer: Boolean, clipboardImages: Boolean, batteryAlerts: Boolean,
    mirror: Boolean, tile: Boolean,
) =
    listOfNotNull(
        "fixo".takeIf { keepConnected }, "aceite auto".takeIf { autoAccept },
        "abrir no PC".takeIf { openOnComputer }, "imagens copiadas".takeIf { clipboardImages },
        "bateria".takeIf { batteryAlerts }, "notificações".takeIf { mirror }, "bloco".takeIf { tile },
    )
        .joinToString(" · ").ifEmpty { "padrão" }

@Composable
private fun ConnectionPanel(
    cred: Credential, link: Link, computers: List<Credential>, links: Map<String, Link>,
    onRetry: () -> Unit, onSelect: (String) -> Unit, onAdd: () -> Unit,
) {
    val (word, tone) = when (link) {
        Link.Online -> "conectado" to Console.ok
        Link.Connecting -> "conectando…" to Console.wait
        Link.Offline -> "fora · conecta com a tela acesa" to Console.muted
        Link.Revoked -> "despareado no computador" to Console.bad
        is Link.Failed -> "sem conexão · ${link.message}" to Console.wait
    }
    val online = computers.count { links[it.deviceId] == Link.Online }
    Panel("Conexão", trailing = if (online > 1) "$online conectados" else null) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Text(
                cred.serverName, style = androidx.compose.material3.MaterialTheme.typography.headlineSmall,
                maxLines = 1, overflow = TextOverflow.Ellipsis,
            )
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Box(Modifier.size(8.dp).background(tone, CircleShape))
                Text(word, style = monoSmall.copy(fontSize = 13.sp), color = tone, maxLines = 2, overflow = TextOverflow.Ellipsis)
            }
            Spacer(Modifier.height(6.dp))
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                Text("este celular", style = monoSmall, color = Console.muted)
                Box(Modifier.weight(1f).height(2.dp).background(if (link == Link.Online) Console.ok else Console.seam, CircleShape))
                Text("${cred.host}:${cred.port}", style = monoSmall, color = Console.muted)
            }
            if (link is Link.Failed) {
                TextButton(onClick = onRetry, contentPadding = PaddingValues(0.dp)) { Text("Tentar agora", color = Console.move) }
            }
        }
        val others = computers.filter { it.deviceId != cred.deviceId }
        others.forEach { other ->
            Seam()
            OtherComputer(other, links[other.deviceId] ?: Link.Offline) { onSelect(other.deviceId) }
        }
        Seam()
        TextButton(onClick = onAdd, modifier = Modifier.padding(horizontal = 6.dp)) {
            Text("Adicionar computador", color = Console.move)
        }
    }
}

@Composable
private fun OtherComputer(cred: Credential, link: Link, onSelect: () -> Unit) {
    val tone = when (link) {
        Link.Online -> Console.ok
        Link.Connecting, is Link.Failed -> Console.wait
        Link.Revoked -> Console.bad
        Link.Offline -> Console.muted
    }
    Row(
        Modifier.fillMaxWidth().clickable(onClickLabel = "Mostrar ${cred.serverName}", onClick = onSelect)
            .padding(horizontal = 16.dp, vertical = 12.dp),
        verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        Box(Modifier.size(8.dp).background(tone, CircleShape))
        Text(cred.serverName, modifier = Modifier.weight(1f), maxLines = 1, overflow = TextOverflow.Ellipsis)
        Text(if (link == Link.Online) "conectado" else "fora", style = monoSmall, color = tone)
    }
}

@Composable
private fun SendButton(icon: Int, label: String, enabled: Boolean, modifier: Modifier, onClick: () -> Unit) {
    OutlinedButton(
        onClick = onClick, enabled = enabled, modifier = modifier.height(64.dp),
        shape = Console.controlShape, border = consoleBorder, colors = consoleButtonColors(),
        contentPadding = PaddingValues(4.dp),
    ) {
        Column(horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Icon(painterResource(icon), contentDescription = null, modifier = Modifier.size(20.dp))
            Text(label, fontSize = 12.sp, maxLines = 1)
        }
    }
}

private fun dayLabel(at: Long): String {
    if (DateUtils.isToday(at)) return "HOJE"
    if (DateUtils.isToday(at + DateUtils.DAY_IN_MILLIS)) return "ONTEM"
    val c = Calendar.getInstance().apply { timeInMillis = at }
    return "%02d/%02d/%d".format(c.get(Calendar.DAY_OF_MONTH), c.get(Calendar.MONTH) + 1, c.get(Calendar.YEAR))
}

private fun LazyListScope.logItems(entries: List<Entry>, model: MainViewModel, onDelete: (String, String) -> Unit) {
    var day: String? = null
    entries.forEachIndexed { index, entry ->
        val label = dayLabel(entry.at)
        val newDay = label != day
        day = label
        item(key = entry.key) {
            Column(
                Modifier.fillMaxWidth().clip(
                    RoundedCornerShape(
                        bottomStart = if (index == entries.lastIndex) 8.dp else 0.dp, bottomEnd = if (index == entries.lastIndex) 8.dp else 0.dp,
                    ),
                ).background(Console.panel),
            ) {
                if (newDay) Text(label, style = panelTitle, modifier = Modifier.padding(start = 14.dp, top = 12.dp, bottom = 2.dp))
                when (entry) {
                    is Entry.File -> FileRow(entry.item, model) { onDelete(entry.item.id, "este arquivo") }
                    is Entry.Note -> NoteRow(entry.item) {
                        onDelete(entry.item.id, if (entry.item.kind == "link") "este link" else "este texto")
                    }
                }
                if (index != entries.lastIndex) Seam(Modifier.padding(start = 14.dp))
            }
        }
    }
}

@Composable
private fun LogRow(
    at: Long, incoming: Boolean, lead: @Composable () -> Unit, title: String, detail: String, tone: Color,
    size: String?, actions: @Composable () -> Unit, extra: (@Composable () -> Unit)? = null,
    onDelete: (() -> Unit)? = null,
) {
    val context = LocalContext.current
    val press = if (onDelete == null) Modifier else Modifier.combinedClickable(
        onClickLabel = null, onClick = {}, onLongClickLabel = "Excluir do histórico", onLongClick = onDelete,
    )
    Row(
        Modifier.fillMaxWidth().then(press).padding(start = 14.dp, end = 4.dp, top = 10.dp, bottom = 10.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        Column(horizontalAlignment = Alignment.CenterHorizontally, modifier = Modifier.width(40.dp)) {
            Text(DateFormat.getTimeFormat(context).format(at), style = monoSmall, color = Console.muted, maxLines = 1)
            Icon(
                painterResource(if (incoming) R.drawable.ic_in else R.drawable.ic_out),
                contentDescription = if (incoming) "Recebido do computador" else "Enviado ao computador",
                tint = if (incoming) Console.move else Console.muted,
                modifier = Modifier.size(14.dp),
            )
        }
        lead()
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
            Text(title, maxLines = 1, overflow = TextOverflow.MiddleEllipsis, fontWeight = FontWeight.Medium)
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(detail, style = androidx.compose.material3.MaterialTheme.typography.bodySmall, color = tone, maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f, fill = false))
                if (size != null) Text(size, style = monoSmall, color = Console.muted, maxLines = 1)
            }
            extra?.invoke()
        }
        actions()
    }
}

@Composable
private fun KindIcon(icon: Int) {
    Box(Modifier.size(40.dp).background(Console.raised, Console.controlShape), contentAlignment = Alignment.Center) {
        Icon(painterResource(icon), contentDescription = null, tint = Console.muted, modifier = Modifier.size(18.dp))
    }
}

@Composable
private fun Thumbnail(uri: String, fallback: Int) {
    val context = LocalContext.current
    val bitmap by androidx.compose.runtime.produceState<android.graphics.Bitmap?>(null, uri) {
        value = kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.IO) {
            runCatching { context.contentResolver.loadThumbnail(Uri.parse(uri), android.util.Size(160, 160), null) }.getOrNull()
        }
    }
    val image = bitmap
    if (image == null) {
        KindIcon(fallback)
    } else {
        androidx.compose.foundation.Image(
            image.asImageBitmap(), contentDescription = null, contentScale = ContentScale.Crop,
            modifier = Modifier.size(40.dp).clip(Console.controlShape),
        )
    }
}



@Composable
private fun Action(icon: Int, description: String, tint: Color = Console.muted, onClick: () -> Unit) {
    IconButton(onClick = onClick) { Icon(painterResource(icon), contentDescription = description, tint = tint, modifier = Modifier.size(20.dp)) }
}

@Composable
private fun FileRow(item: TransferItem, model: MainViewModel, onDelete: () -> Unit) {
    val context = LocalContext.current
    val visual = item.mime.startsWith("image/") || item.mime.startsWith("video/")
    val (detail, tone) = describe(item)
    LogRow(
        at = item.at, incoming = item.incoming,
        lead = {
            if (item.state == TransferState.DONE && item.location != null && visual) Thumbnail(item.location, R.drawable.ic_image)
            else KindIcon(if (visual) R.drawable.ic_image else R.drawable.ic_file)
        },
        title = item.name, detail = detail, tone = tone,
        size = Formatter.formatShortFileSize(context, item.size),
        actions = {
            when {
                item.incoming && item.state == TransferState.OFFERED -> Row {
                    Action(R.drawable.ic_close, "Recusar") { model.reject(item.id) }
                    TextButton(onClick = { model.accept(item.id) }) { Text("Aceitar", color = Console.move) }
                }
                !item.state.finished -> Action(R.drawable.ic_close, "Cancelar") { model.cancel(item.id) }
                item.state == TransferState.DONE && item.location != null ->
                    Action(R.drawable.ic_open, "Abrir") { openFile(context, Uri.parse(item.location), item.mime) }
            }
        },
        extra = if (item.state == TransferState.TRANSFERRING && item.size > 0) {
            {
                LinearProgressIndicator(
                    progress = { (item.transferred.toFloat() / item.size).coerceIn(0f, 1f) },
                    modifier = Modifier.fillMaxWidth().padding(top = 4.dp).height(3.dp),
                    color = Console.move, trackColor = Console.seam, drawStopIndicator = {},
                )
            }
        } else null,
        onDelete = onDelete.takeIf { item.state.finished },
    )
}

private fun describe(item: TransferItem): Pair<String, Color> = when (item.state) {
    TransferState.OFFERED -> (if (item.incoming) "Aguardando seu aceite" else "Esperando o computador") to Console.wait
    TransferState.ACCEPTED -> "Aceito" to Console.move
    TransferState.TRANSFERRING -> (if (item.incoming) "Recebendo" else "Enviando") to Console.move
    TransferState.DONE -> (if (!item.incoming) "Entregue" else if (item.mime.startsWith("image/") || item.mime.startsWith("video/")) "Imagens/Duplex" else "Downloads/Duplex") to Console.muted
    TransferState.REJECTED -> "Recusado" to Console.muted
    TransferState.CANCELLED -> "Cancelado" to Console.muted
    TransferState.FAILED -> when (item.code) {
        "bad_hash", "bad_size" -> "Falhou · chegou diferente"
        "no_space" -> "Falhou · sem espaço"
        "too_large" -> "Falhou · grande demais"
        else -> "Falhou"
    } to Console.bad
}

@Composable
private fun NoteRow(item: Activity, onDelete: () -> Unit) {
    val context = LocalContext.current
    val isLink = item.kind == "link"
    val title = if (isLink) Uri.parse(item.content).host ?: item.content else item.content.replace(Regex("\\s+"), " ")
    val status = when {
        item.incoming -> "Copiado aqui"
        item.delivered -> "Entregue"
        else -> "Esperando o computador"
    }
    LogRow(
        at = item.at, incoming = item.incoming,
        lead = { KindIcon(if (isLink) R.drawable.ic_link else R.drawable.ic_text) },
        title = title,
        detail = if (isLink) "$status · ${item.content}" else status,
        tone = if (!item.incoming && !item.delivered) Console.wait else Console.muted,
        size = null,
        actions = {
            if (isLink) Action(R.drawable.ic_open, "Abrir link") { openLink(context, item.content) }
            else Action(R.drawable.ic_copy, "Copiar") { copyToClipboard(context, item.content) }
        },
        onDelete = onDelete,
    )
}

@Composable
private fun BackgroundTip(onAdjust: () -> Unit, onDismiss: () -> Unit) {
    Column(
        Modifier.fillMaxWidth().padding(bottom = 12.dp).background(Console.panel, Console.panelShape)
            .padding(start = 14.dp, end = 4.dp, top = 12.dp),
    ) {
        Text("O sistema pode fechar o Duplex para poupar bateria, e aí ele desconecta.", modifier = Modifier.padding(end = 10.dp))
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.End) {
            TextButton(onClick = onDismiss) { Text("Não mostrar mais", color = Console.muted) }
            TextButton(onClick = onAdjust) { Text("Ajustar") }
        }
    }
}

@Composable
private fun BackgroundDialog(onDismiss: () -> Unit) {
    val context = LocalContext.current
    var unrestricted by remember { mutableStateOf(BackgroundAccess.unrestricted(context)) }
    LifecycleResumeEffect(Unit) {
        unrestricted = BackgroundAccess.unrestricted(context)
        onPauseOrDispose {}
    }
    AlertDialog(
        onDismissRequest = onDismiss,
        containerColor = Console.raised,
        title = { Text("Funcionar em segundo plano") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(14.dp)) {
                Text("Para o Duplex ficar conectado com o app fechado e o bloco reconectar sempre:", color = Console.muted)
                BackgroundStep(
                    "Bateria sem restrições",
                    if (unrestricted) "Feito" else "O sistema pode fechar o app para poupar bateria.",
                    done = unrestricted,
                ) { BackgroundAccess.openBattery(context) }
                if (BackgroundAccess.isXiaomi) {
                    BackgroundStep("Início automático", "Ligue o Duplex na lista. O app não consegue conferir este.") {
                        BackgroundAccess.openAutostart(context)
                    }
                }
                BackgroundStep("Outros ajustes do app", "Notificações, bateria e permissões do Duplex.") {
                    BackgroundAccess.openAppDetails(context)
                }
            }
        },
        confirmButton = { TextButton(onClick = onDismiss) { Text("Fechar") } },
    )
}

@Composable
private fun AppsDialog(store: NotificationApps, onDismiss: () -> Unit) {
    val apps by store.apps.collectAsStateWithLifecycle()
    val sorted = apps.entries.sortedWith(compareBy({ !it.value.send }, { it.value.label.lowercase() }))
    AlertDialog(
        onDismissRequest = onDismiss,
        containerColor = Console.raised,
        title = { Text("Notificações no computador") },
        text = {
            if (sorted.isEmpty()) {
                Text(
                    "Nenhum app notificou ainda. Cada app aparece aqui depois da primeira notificação, desligado.",
                    color = Console.muted,
                )
            } else {
                LazyColumn(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    items(sorted.size, key = { sorted[it].key }) { i ->
                        val (pkg, choice) = sorted[i]
                        AppChoiceRow(pkg, choice) { store.set(pkg, it) }
                    }
                }
            }
        },
        confirmButton = { TextButton(onClick = onDismiss) { Text("Fechar") } },
    )
}

@Composable
private fun AppChoiceRow(pkg: String, choice: AppChoice, onChange: (AppChoice) -> Unit) {
    val context = LocalContext.current
    val icon = remember(pkg) {
        runCatching { context.packageManager.getApplicationIcon(pkg).toBitmap(96, 96).asImageBitmap() }.getOrNull()
    }
    Column {
        Row(
            Modifier.fillMaxWidth().toggleable(choice.send, role = Role.Switch) { onChange(choice.copy(send = it)) }
                .padding(vertical = 6.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            if (icon != null) {
                androidx.compose.foundation.Image(icon, contentDescription = null, modifier = Modifier.size(32.dp))
            } else {
                Spacer(Modifier.size(32.dp))
            }
            Text(choice.label, modifier = Modifier.weight(1f).padding(horizontal = 12.dp))
            Switch(choice.send, onCheckedChange = null)
        }
        if (choice.send) {
            AppOption("Esconder o conteúdo", choice.hide) { onChange(choice.copy(hide = it)) }
            AppOption("Fechar e responder pelo computador", choice.interactive) { onChange(choice.copy(interactive = it)) }
            AppOption("Aparecer no Não perturbe", choice.urgent) { onChange(choice.copy(urgent = it)) }
        }
    }
}

@Composable
private fun AppOption(title: String, checked: Boolean, onChange: (Boolean) -> Unit) {
    Row(
        Modifier.fillMaxWidth().toggleable(checked, role = Role.Checkbox, onValueChange = onChange)
            .padding(start = 44.dp, top = 2.dp, bottom = 2.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(title, style = androidx.compose.material3.MaterialTheme.typography.bodySmall, modifier = Modifier.weight(1f))
        Checkbox(checked, onCheckedChange = null)
    }
}

@Composable
private fun BackgroundStep(title: String, detail: String, done: Boolean = false, onOpen: () -> Unit) {
    Row(verticalAlignment = Alignment.CenterVertically) {
        Column(Modifier.weight(1f)) {
            Text(title)
            Text(detail, style = androidx.compose.material3.MaterialTheme.typography.bodySmall, color = if (done) Console.ok else Console.muted)
        }
        if (!done) TextButton(onClick = onOpen) { Text("Abrir") }
    }
}

@Composable
private fun ConfirmDelete(title: String, text: String, action: String, onDismiss: () -> Unit, onConfirm: () -> Unit) {
    AlertDialog(
        onDismissRequest = onDismiss,
        containerColor = Console.raised,
        title = { Text(title) },
        text = { Text(text) },
        confirmButton = {
            TextButton(onClick = onConfirm, colors = ButtonDefaults.textButtonColors(contentColor = Console.bad)) { Text(action) }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancelar") } },
    )
}

@Composable
private fun SettingSwitch(title: String, detail: String, checked: Boolean, onChange: (Boolean) -> Unit) {
    Row(
        Modifier.fillMaxWidth().toggleable(value = checked, role = Role.Switch, onValueChange = onChange)
            .padding(horizontal = 14.dp, vertical = 12.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(Modifier.weight(1f)) {
            Text(title)
            Text(detail, style = androidx.compose.material3.MaterialTheme.typography.bodySmall, color = Console.muted)
        }
        Spacer(Modifier.width(16.dp))
        Switch(
            checked = checked, onCheckedChange = null,
            colors = SwitchDefaults.colors(
                checkedTrackColor = Console.primary, checkedThumbColor = Color.White, checkedBorderColor = Console.primaryEdge,
                uncheckedTrackColor = Console.raised, uncheckedThumbColor = Console.muted, uncheckedBorderColor = Console.seam,
            ),
        )
    }
}

@Composable
private fun ComposeDialog(kind: String, onDismiss: () -> Unit, onSend: (String) -> Unit) {
    var value by rememberSaveable { mutableStateOf("") }
    val isLink = kind == "link"
    AlertDialog(
        onDismissRequest = onDismiss,
        containerColor = Console.raised,
        title = { Text(if (isLink) "Enviar link" else "Enviar texto") },
        text = {
            OutlinedTextField(
                value = value,
                onValueChange = { value = it },
                singleLine = isLink,
                minLines = if (isLink) 1 else 4,
                placeholder = { Text(if (isLink) "https://" else "Texto") },
                keyboardOptions = KeyboardOptions(keyboardType = if (isLink) KeyboardType.Uri else KeyboardType.Text),
                modifier = Modifier.fillMaxWidth(),
                shape = Console.controlShape,
            )
        },
        confirmButton = {
            TextButton(
                onClick = { onSend(value.trim()) },
                enabled = if (isLink) Protocol.validUrl(value.trim()) else value.isNotBlank(),
            ) { Text("Enviar") }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancelar") } },
    )
}

// Only http(s) links reach here (the protocol rejects other schemes), and only on an explicit tap.
private fun openLink(context: android.content.Context, url: String) {
    try {
        context.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)).addCategory(Intent.CATEGORY_BROWSABLE))
    } catch (e: ActivityNotFoundException) {
        copyToClipboard(context, url)
    }
}

private fun openFile(context: android.content.Context, uri: Uri, mime: String) {
    val view = Intent(Intent.ACTION_VIEW).setDataAndType(uri, mime).addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
    try {
        context.startActivity(Intent.createChooser(view, null))
    } catch (e: ActivityNotFoundException) {
        // No viewer installed; the file is still saved.
    }
}
