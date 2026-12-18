package io.github.shovelcheco2.duplex

import android.app.Application
import android.os.Build
import android.provider.Settings
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

data class UiState(
    val credential: Credential? = null,
    val pending: PairingInfo? = null,
    val busy: Boolean = false,
    val lastPing: String? = null,
    val error: String? = null,
)

class MainViewModel(app: Application) : AndroidViewModel(app) {
    private val store = CredentialStore(app)
    private val _state = MutableStateFlow(UiState())
    val state: StateFlow<UiState> = _state.asStateFlow()

    val deviceName: String =
        Settings.Global.getString(app.contentResolver, Settings.Global.DEVICE_NAME)
            ?.takeIf { Protocol.validName(it) }
            ?: Build.MODEL.take(Protocol.MAX_NAME_LENGTH)

    init {
        viewModelScope.launch {
            val cred = withContext(Dispatchers.IO) { store.load() }
            _state.update { it.copy(credential = cred) }
        }
    }

    fun onScanned(raw: String) {
        runCatching { parsePairingUri(raw) }
            .onSuccess { info -> _state.update { it.copy(pending = info, error = null) } }
            .onFailure { e -> _state.update { it.copy(error = e.message) } }
    }

    fun cancelPairing() = _state.update { it.copy(pending = null) }

    fun confirmPairing() {
        val info = _state.value.pending ?: return
        launchBusy {
            val cred = DuplexClient.pair(info, deviceName)
            store.save(cred)
            _state.update { it.copy(credential = cred, pending = null, lastPing = null) }
        }
    }

    fun ping() {
        val cred = _state.value.credential ?: return
        launchBusy {
            val result = DuplexClient.ping(cred, deviceName)
            _state.update { it.copy(lastPing = "Resposta de ${result.serverName} em ${"%.1f".format(result.millis)} ms") }
        }
    }

    fun forget() {
        store.clear()
        _state.update { UiState() }
    }

    fun showError(message: String) = _state.update { it.copy(error = message) }

    fun dismissError() = _state.update { it.copy(error = null) }

    private fun launchBusy(block: suspend () -> Unit) {
        if (_state.value.busy) return
        _state.update { it.copy(busy = true, error = null) }
        viewModelScope.launch {
            try {
                withContext(Dispatchers.IO) { block() }
            } catch (e: DuplexException) {
                if (e.revoked) store.clear()
                _state.update { if (e.revoked) UiState(error = e.message) else it.copy(error = e.message) }
            } finally {
                _state.update { it.copy(busy = false) }
            }
        }
    }
}
