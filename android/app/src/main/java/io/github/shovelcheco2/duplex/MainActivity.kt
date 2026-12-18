package io.github.shovelcheco2.duplex

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.viewModels
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.dynamicDarkColorScheme
import androidx.compose.material3.dynamicLightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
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
                val state by model.state.collectAsStateWithLifecycle()
                DuplexScreen(state, model, onScan = ::scan)
            }
        }
    }

    // The Play services scanner runs in its own process and returns only the
    // decoded text, so the app never needs the camera permission.
    private fun scan() {
        val options = GmsBarcodeScannerOptions.Builder().setBarcodeFormats(Barcode.FORMAT_QR_CODE).build()
        GmsBarcodeScanning.getClient(this, options).startScan()
            .addOnSuccessListener { barcode -> barcode.rawValue?.let(model::onScanned) }
            .addOnFailureListener { model.showError("Não foi possível abrir o leitor de QR. Cole o código manualmente.") }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun DuplexScreen(state: UiState, model: MainViewModel, onScan: () -> Unit) {
    Scaffold(topBar = { TopAppBar(title = { Text("Duplex") }) }) { padding ->
        Column(
            Modifier
                .fillMaxSize()
                .padding(padding)
                .padding(16.dp)
                .verticalScroll(rememberScrollState()),
            verticalArrangement = Arrangement.spacedBy(16.dp),
        ) {
            val cred = state.credential
            if (cred == null) {
                Unpaired(state.busy, onScan, model::onScanned)
            } else {
                Paired(cred, state, model::ping, model::forget)
            }
            if (state.busy) {
                CircularProgressIndicator(Modifier.align(Alignment.CenterHorizontally))
            }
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
            confirmButton = { TextButton(onClick = model::confirmPairing) { Text("Parear") } },
            dismissButton = { TextButton(onClick = model::cancelPairing) { Text("Cancelar") } },
        )
    }

    state.error?.let { message ->
        AlertDialog(
            onDismissRequest = model::dismissError,
            text = { Text(message) },
            confirmButton = { TextButton(onClick = model::dismissError) { Text("OK") } },
        )
    }
}

@Composable
private fun Unpaired(busy: Boolean, onScan: () -> Unit, onCode: (String) -> Unit) {
    var manual by rememberSaveable { mutableStateOf("") }
    Text("Nenhum computador pareado.", style = MaterialTheme.typography.titleMedium)
    Text("No computador, rode o serviço com --pair e escaneie o QR que aparece no terminal.")
    Button(onClick = onScan, enabled = !busy, modifier = Modifier.fillMaxWidth()) { Text("Escanear código") }
    OutlinedTextField(
        value = manual,
        onValueChange = { manual = it.trim() },
        label = { Text("Ou cole o código duplex://") },
        singleLine = true,
        modifier = Modifier.fillMaxWidth(),
    )
    OutlinedButton(onClick = { onCode(manual) }, enabled = !busy && manual.isNotEmpty(), modifier = Modifier.fillMaxWidth()) {
        Text("Usar código colado")
    }
}

@Composable
private fun Paired(cred: Credential, state: UiState, onPing: () -> Unit, onForget: () -> Unit) {
    Card(Modifier.fillMaxWidth()) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Text(cred.serverName, style = MaterialTheme.typography.titleLarge)
            Text("${cred.host}:${cred.port}", style = MaterialTheme.typography.bodyMedium)
            Text(state.lastPing ?: "Ainda não testado nesta sessão", style = MaterialTheme.typography.bodyMedium)
        }
    }
    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        Button(onClick = onPing, enabled = !state.busy) { Text("Testar conexão") }
        OutlinedButton(onClick = onForget, enabled = !state.busy) { Text("Esquecer") }
    }
}
