package io.github.shovelcheco2.duplex

import android.app.Application
import android.net.Uri
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.SavedStateHandle
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch

data class UiState(
    val pending: PairingInfo? = null,
    val busy: Boolean = false,
    val message: String? = null,
)

/** Screen state on top of the app-wide [Connection]. */
class MainViewModel(app: Application, private val saved: SavedStateHandle) : AndroidViewModel(app) {
    val connection = app.connection

    private var shown = false

    /** Writing a text or picking files, possibly in another app: coming back must not change the computer. */
    private var composing: Boolean
        get() = saved["composing"] ?: false
        set(value) = saved.set("composing", value)

    fun startComposing() {
        connection.keepShown()
        composing = true
    }

    fun endComposing() {
        composing = false
    }

    // Survives rotation, which restarts the activity without the user leaving the app.
    fun onShown() {
        if (shown) return
        shown = true
        connection.setVisible(true)
        if (!composing) connection.followInUse()
    }

    fun onHidden() {
        shown = false
        connection.setVisible(false)
    }

    private val _state = MutableStateFlow(UiState())
    val state: StateFlow<UiState> = _state.asStateFlow()

    init {
        viewModelScope.launch { connection.messages.collect(::show) }
    }

    fun onScanned(raw: String) {
        runCatching { parsePairingUri(raw.trim()) }
            .onSuccess { info -> _state.update { it.copy(pending = info, message = null) } }
            .onFailure { e -> show(e.message ?: "Código inválido") }
    }

    fun cancelPairing() = _state.update { it.copy(pending = null) }

    fun confirmPairing() {
        val info = _state.value.pending ?: return
        launchBusy {
            connection.pair(info)
            _state.update { it.copy(pending = null) }
        }
    }

    fun sendText(text: String) = act { connection.sendText(text) }

    fun sendLink(url: String) = act { connection.sendLink(url) }

    fun sendClipboard(text: String) = act {
        show("Pronto para colar em ${connection.sendClipboard(text, connection.credential.value?.deviceId)}")
    }

    fun sendUris(uris: List<Uri>) = launchBusy { connection.sendUris(uris) }

    fun accept(id: String) = act { connection.accept(id) }

    fun reject(id: String) = act { connection.reject(id) }

    fun cancel(id: String) = act { connection.cancel(id) }

    fun deleteHistory(id: String) = act { connection.deleteHistory(listOf(id)) }

    fun clearHistory() = act { connection.clearHistory() }

    fun unpair() = launchBusy {
        connection.unpair()
        show("Pareamento removido nos dois aparelhos.")
    }

    fun show(message: String) = _state.update { it.copy(message = message) }

    fun dismissMessage() = _state.update { it.copy(message = null) }

    private fun act(block: suspend () -> Unit) {
        viewModelScope.launch {
            try {
                block()
            } catch (e: DuplexException) {
                show(e.message ?: "Erro")
            }
        }
    }

    private fun launchBusy(block: suspend () -> Unit) {
        if (_state.value.busy) return
        _state.update { it.copy(busy = true, message = null) }
        viewModelScope.launch {
            try {
                block()
            } catch (e: DuplexException) {
                show(e.message ?: "Erro")
            } catch (e: java.io.IOException) {
                show(e.message ?: "Erro de leitura")
            } catch (e: SecurityException) {
                show("Sem permissão para ler o arquivo")
            } finally {
                _state.update { it.copy(busy = false) }
            }
        }
    }
}
