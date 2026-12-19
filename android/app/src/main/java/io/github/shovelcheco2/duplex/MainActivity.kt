package io.github.shovelcheco2.duplex

import android.Manifest
import android.content.ActivityNotFoundException
import android.content.ClipboardManager
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Bundle
import android.os.PowerManager
import android.provider.Settings
import android.text.format.DateUtils
import android.text.format.Formatter
import androidx.activity.ComponentActivity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.activity.viewModels
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilledTonalButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.dynamicDarkColorScheme
import androidx.compose.material3.dynamicLightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.google.mlkit.vision.barcode.common.Barcode
import com.google.mlkit.vision.codescanner.GmsBarcodeScannerOptions
import com.google.mlkit.vision.codescanner.GmsBarcodeScanning

class MainActivity : ComponentActivity() {
    private val model: MainViewModel by viewModels()

    override fun onCreate(savedInstanceState: Bundle?) {
        enableEdgeToEdge()
        super.onCreate(savedInstanceState)
        setContent {
            val context = LocalContext.current
            val colors = if (isSystemInDarkTheme()) dynamicDarkColorScheme(context) else dynamicLightColorScheme(context)
            MaterialTheme(colorScheme = colors) {
                DuplexApp(model, onScan = ::scan)
            }
        }
    }

    override fun onStart() {
        super.onStart()
        connection.setVisible(true)
    }

    override fun onStop() {
        super.onStop()
        if (!isChangingConfigurations) connection.setVisible(false)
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

    LaunchedEffect(state.message) {
        state.message?.let {
            snackbar.showSnackbar(it)
            model.dismissMessage()
        }
    }

    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text("Duplex") },
                actions = {
                    if (credential != null) {
                        TextButton(onClick = { menu = true }) { Text("Mais") }
                        DropdownMenu(expanded = menu, onDismissRequest = { menu = false }) {
                            DropdownMenuItem(text = { Text("Limpar histórico") }, onClick = {
                                menu = false
                                model.connection.clearHistory()
                            })
                            DropdownMenuItem(text = { Text("Desparear") }, onClick = {
                                menu = false
                                confirmUnpair = true
                            })
                        }
                    }
                },
            )
        },
        snackbarHost = { SnackbarHost(snackbar) },
    ) { padding ->
        val contentPadding = PaddingValues(
            start = 16.dp, end = 16.dp, top = padding.calculateTopPadding() + 8.dp,
            bottom = padding.calculateBottomPadding() + 16.dp,
        )
        when {
            !loaded -> Unit
            credential == null -> PairingScreen(state, model, onScan, contentPadding)
            else -> ConnectedScreen(credential!!, model, contentPadding)
        }
    }

    state.pending?.let { info ->
        AlertDialog(
            onDismissRequest = model::cancelPairing,
            title = { Text("Parear com ${info.name}?") },
            text = {
                Text(
                    "Endereço ${info.host}:${info.port}\n" +
                        "Certificado ${b64url(info.fingerprint).take(12)}…\n\n" +
                        "Depois de continuar, confirme o pedido no computador.",
                )
            },
            confirmButton = { TextButton(onClick = model::confirmPairing, enabled = !state.busy) { Text("Parear") } },
            dismissButton = { TextButton(onClick = model::cancelPairing) { Text("Cancelar") } },
        )
    }

    if (confirmUnpair) {
        AlertDialog(
            onDismissRequest = { confirmUnpair = false },
            title = { Text("Desparear?") },
            text = { Text("O computador esquece este celular. Para usar de novo, será preciso parear outra vez.") },
            confirmButton = {
                TextButton(onClick = {
                    confirmUnpair = false
                    model.unpair()
                }) { Text("Desparear") }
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
        Text("Nenhum computador pareado.", style = MaterialTheme.typography.titleMedium)
        Text(
            "No computador, abra o Duplex e escolha Parear celular. Os dois precisam estar na mesma rede Wi-Fi.",
            style = MaterialTheme.typography.bodyLarge,
        )
        Button(onClick = onScan, modifier = Modifier.fillMaxWidth(), enabled = !state.busy) { Text("Escanear código") }
        OutlinedTextField(
            value = pasted,
            onValueChange = { pasted = it },
            label = { Text("Ou cole o código duplex://") },
            singleLine = true,
            modifier = Modifier.fillMaxWidth(),
        )
        OutlinedButton(
            onClick = { model.onScanned(pasted) },
            modifier = Modifier.fillMaxWidth(),
            enabled = pasted.isNotBlank() && !state.busy,
        ) { Text("Usar código colado") }
        if (state.busy) CircularProgressIndicator(Modifier.align(Alignment.CenterHorizontally))
    }
}

@OptIn(androidx.compose.foundation.layout.ExperimentalLayoutApi::class)
@Composable
private fun ConnectedScreen(cred: Credential, model: MainViewModel, padding: PaddingValues) {
    val link by model.connection.link.collectAsStateWithLifecycle()
    val transfers by model.connection.transfers.collectAsStateWithLifecycle()
    val activity by model.connection.activity.collectAsStateWithLifecycle()
    val keepConnected by model.connection.keepConnected.collectAsStateWithLifecycle()
    val autoAccept by model.connection.autoAccept.collectAsStateWithLifecycle()
    val state by model.state.collectAsStateWithLifecycle()
    val context = LocalContext.current
    val notificationPermission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) {}
    LaunchedEffect(Unit) {
        if (context.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            notificationPermission.launch(Manifest.permission.POST_NOTIFICATIONS)
        }
    }
    var compose by rememberSaveable { mutableStateOf<String?>(null) }
    val picker = rememberLauncherForActivityResult(ActivityResultContracts.OpenMultipleDocuments()) { uris ->
        if (uris.isNotEmpty()) model.sendUris(uris)
    }
    val online = link == Link.Online

    LazyColumn(contentPadding = padding, verticalArrangement = Arrangement.spacedBy(12.dp)) {
        item {
            Card(Modifier.fillMaxWidth()) {
                Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                    Text(cred.serverName, style = MaterialTheme.typography.titleLarge, color = MaterialTheme.colorScheme.onSurface)
                    Text(
                        when (val l = link) {
                            Link.Online -> "Conectado"
                            Link.Connecting -> "Conectando…"
                            Link.Offline -> "Desconectado"
                            Link.Revoked -> "Despareado"
                            is Link.Failed -> "Sem conexão: ${l.message}"
                        },
                        style = MaterialTheme.typography.bodyMedium,
                        color = if (online) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    Text(
                        "${cred.host}:${cred.port}",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    if (link is Link.Failed) {
                        TextButton(onClick = model.connection::retry, contentPadding = PaddingValues(0.dp)) { Text("Tentar agora") }
                    }
                }
            }
        }
        item {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Button(onClick = { picker.launch(arrayOf("*/*")) }, enabled = !state.busy, modifier = Modifier.weight(1f)) {
                        Text("Enviar arquivo")
                    }
                    FilledTonalButton(onClick = {
                        val clip = context.getSystemService(ClipboardManager::class.java).primaryClip
                        val text = clip?.takeIf { it.itemCount > 0 }?.getItemAt(0)?.coerceToText(context)?.toString()
                        if (text.isNullOrBlank()) model.show("Nada copiado para enviar") else model.sendClipboard(text)
                    }, modifier = Modifier.weight(1f)) { Text("Enviar copiado") }
                }
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    FilledTonalButton(onClick = { compose = "text" }, modifier = Modifier.weight(1f)) { Text("Escrever texto") }
                    FilledTonalButton(onClick = { compose = "link" }, modifier = Modifier.weight(1f)) { Text("Enviar link") }
                }
            }
        }
        item {
            Card(Modifier.fillMaxWidth()) {
                Column(Modifier.padding(vertical = 8.dp)) {
                    SettingSwitch(
                        "Ficar conectado",
                        "Recebe do computador com o app fechado. O Android mostra um aviso fixo, que pode ser ocultado.",
                        keepConnected,
                        { enabled ->
                            model.connection.setKeepConnected(enabled)
                            // Without the exemption, Doze cuts the network for minutes at a time.
                            val power = context.getSystemService(PowerManager::class.java)
                            if (enabled && !power.isIgnoringBatteryOptimizations(context.packageName)) {
                                runCatching {
                                    context.startActivity(
                                        Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, Uri.parse("package:${context.packageName}")),
                                    )
                                }
                            }
                        },
                    )
                    SettingSwitch(
                        "Receber arquivos sem perguntar",
                        "Fotos vão para Imagens/Duplex e o resto para Downloads/Duplex.",
                        autoAccept, model.connection::setAutoAccept,
                    )
                }
            }
        }
        if (transfers.isNotEmpty()) {
            item { Text("Transferências", style = MaterialTheme.typography.titleMedium) }
            items(transfers, key = { "t" + it.id }) { TransferCard(it, model) }
        }
        if (activity.isNotEmpty()) {
            item { Text("Atividade", style = MaterialTheme.typography.titleMedium) }
            items(activity, key = { "a" + it.id }) { ActivityCard(it) }
        }
        if (transfers.isEmpty() && activity.isEmpty()) {
            item {
                Text(
                    "Nada enviado ou recebido ainda. Em qualquer app, toque em Compartilhar e escolha Duplex.",
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }
    }

    compose?.let { kind ->
        ComposeDialog(
            kind = kind,
            onDismiss = { compose = null },
            onSend = { value ->
                compose = null
                if (kind == "text") model.sendText(value) else model.sendLink(value)
            },
        )
    }
}

@Composable
private fun SettingSwitch(title: String, detail: String, checked: Boolean, onChange: (Boolean) -> Unit) {
    Row(
        Modifier.fillMaxWidth().toggleable(value = checked, role = Role.Switch, onValueChange = onChange)
            .padding(horizontal = 16.dp, vertical = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(Modifier.weight(1f)) {
            Text(title, style = MaterialTheme.typography.bodyLarge)
            Text(detail, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
        Spacer(Modifier.width(16.dp))
        Switch(checked = checked, onCheckedChange = null)
    }
}

@Composable
private fun ComposeDialog(kind: String, onDismiss: () -> Unit, onSend: (String) -> Unit) {
    var value by rememberSaveable { mutableStateOf("") }
    val isLink = kind == "link"
    AlertDialog(
        onDismissRequest = onDismiss,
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

@Composable
private fun TransferCard(item: TransferItem, model: MainViewModel) {
    val context = LocalContext.current
    Card(Modifier.fillMaxWidth()) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Text(
                (if (item.incoming) "Recebendo " else "Enviando ") + item.name,
                style = MaterialTheme.typography.titleSmall,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis,
            )
            val size = Formatter.formatShortFileSize(context, item.size)
            Text("${describe(item)} · $size", style = MaterialTheme.typography.bodySmall)
            if (item.state == TransferState.TRANSFERRING && item.size > 0) {
                LinearProgressIndicator(
                    progress = { (item.transferred.toFloat() / item.size).coerceIn(0f, 1f) },
                    modifier = Modifier.fillMaxWidth(),
                )
            }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                when {
                    item.incoming && item.state == TransferState.OFFERED -> {
                        Button(onClick = { model.accept(item.id) }) { Text("Aceitar") }
                        OutlinedButton(onClick = { model.reject(item.id) }) { Text("Recusar") }
                    }
                    !item.state.finished -> OutlinedButton(onClick = { model.cancel(item.id) }) { Text("Cancelar") }
                    item.state == TransferState.DONE && item.location != null -> {
                        OutlinedButton(onClick = { openFile(context, Uri.parse(item.location), item.mime) }) { Text("Abrir") }
                    }
                }
            }
        }
    }
}

private fun describe(item: TransferItem): String = when (item.state) {
    TransferState.OFFERED -> if (item.incoming) "Aguardando seu aceite" else "Aguardando aceite no computador"
    TransferState.ACCEPTED -> "Aceito"
    TransferState.TRANSFERRING -> "Transferindo"
    TransferState.DONE -> if (!item.incoming) "Enviado" else if (item.mime.startsWith("image/") || item.mime.startsWith("video/")) "Salvo em Imagens/Duplex" else "Salvo em Downloads/Duplex"
    TransferState.REJECTED -> "Recusado"
    TransferState.CANCELLED -> "Cancelado"
    TransferState.FAILED -> when (item.code) {
        "bad_hash", "bad_size" -> "Falhou: o arquivo chegou diferente"
        "no_space" -> "Falhou: sem espaço"
        "too_large" -> "Falhou: grande demais"
        else -> "Falhou"
    }
}

@Composable
private fun ActivityCard(item: Activity) {
    val context = LocalContext.current
    Card(Modifier.fillMaxWidth()) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Text(item.content, style = MaterialTheme.typography.bodyLarge, maxLines = 6, overflow = TextOverflow.Ellipsis)
            val status = when {
                item.incoming -> "Recebido"
                item.delivered -> "Entregue"
                else -> "Aguardando o computador"
            }
            val ago = DateUtils.getRelativeTimeSpanString(item.at, System.currentTimeMillis(), DateUtils.MINUTE_IN_MILLIS)
            Text("$status · $ago", style = MaterialTheme.typography.bodySmall)
            Row {
                TextButton(onClick = { copyToClipboard(context, item.content) }, contentPadding = PaddingValues(0.dp)) { Text("Copiar") }
                if (item.kind == "link") {
                    Spacer(Modifier.width(16.dp))
                    TextButton(onClick = { openLink(context, item.content) }, contentPadding = PaddingValues(0.dp)) { Text("Abrir") }
                }
            }
        }
    }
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
