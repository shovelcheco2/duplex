package io.github.shovelcheco2.duplex

import android.app.Application
import android.net.Uri
import android.os.Build
import android.provider.Settings
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.flatMapLatest
import kotlinx.coroutines.flow.flowOf
import kotlinx.coroutines.flow.stateIn
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

data class UiState(
    val loaded: Boolean = false,
    val credential: Credential? = null,
    val pending: PairingInfo? = null,
    val busy: Boolean = false,
    val message: String? = null,
)

class MainViewModel(app: Application) : AndroidViewModel(app) {
    private val store = CredentialStore(app)
    private val sink = MediaStoreSink(app.contentResolver)
    private val battery = BatteryWatcher(app) { level, charging -> phone.value?.updateStatus(level, charging) }

    private val _state = MutableStateFlow(UiState())
    val state: StateFlow<UiState> = _state.asStateFlow()

    private val phone = MutableStateFlow<Phone?>(null)
    private var foreground = false

    @OptIn(ExperimentalCoroutinesApi::class)
    val link: StateFlow<Link> = phone.flatMapLatest { it?.link ?: flowOf(Link.Offline) }
        .stateIn(viewModelScope, SharingStarted.Eagerly, Link.Offline)

    @OptIn(ExperimentalCoroutinesApi::class)
    val activity: StateFlow<List<Activity>> = phone.flatMapLatest { it?.activity ?: flowOf(emptyList()) }
        .stateIn(viewModelScope, SharingStarted.Eagerly, emptyList())

    @OptIn(ExperimentalCoroutinesApi::class)
    val transfers: StateFlow<List<TransferItem>> = phone.flatMapLatest { it?.transfers ?: flowOf(emptyList()) }
        .stateIn(viewModelScope, SharingStarted.Eagerly, emptyList())

    val deviceName: String =
        Settings.Global.getString(app.contentResolver, Settings.Global.DEVICE_NAME)
            ?.takeIf { Protocol.validName(it) }
            ?: Build.MODEL.take(Protocol.MAX_NAME_LENGTH)

    init {
        viewModelScope.launch {
            val cred = withContext(Dispatchers.IO) { store.load() }
            _state.update { it.copy(loaded = true, credential = cred) }
            cred?.let(::attach)
        }
        viewModelScope.launch {
            link.collect { if (it == Link.Revoked) dropCredential("Este celular foi desconectado no computador.") }
        }
    }

    private fun attach(cred: Credential) {
        phone.value?.stop()
        phone.value = Phone(cred, deviceName, sink, viewModelScope)
        if (foreground) connect()
    }

    private fun connect() {
        battery.start()
        phone.value?.start()
    }

    // The session lives only while the app is visible; Android limits background networking.
    fun setForeground(visible: Boolean) {
        foreground = visible
        if (visible) {
            connect()
        } else {
            phone.value?.stop()
            battery.stop()
        }
    }

    fun retry() {
        phone.value?.stop()
        phone.value?.start()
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
            val cred = DuplexClient.pair(info, deviceName)
            store.save(cred)
            _state.update { it.copy(credential = cred, pending = null) }
            withContext(Dispatchers.Main) { attach(cred) }
        }
    }

    fun sendText(text: String) = act { requirePhone().sendText(text) }

    fun sendLink(url: String) = act {
        if (!Protocol.validUrl(url)) throw DuplexException("Use um link http ou https completo")
        requirePhone().sendLink(url)
    }

    fun sendUris(uris: List<Uri>) {
        val resolver = getApplication<Application>().contentResolver
        launchBusy {
            for (uri in uris) requirePhone().sendFile(UriSource.from(resolver, uri))
        }
    }

    /** Text shared from another app: a lone http(s) URL goes as a link, anything else as text. */
    fun sendShared(text: String) {
        val trimmed = text.trim()
        if (Protocol.validUrl(trimmed)) sendLink(trimmed) else sendText(trimmed.take(Protocol.MAX_TEXT_LENGTH))
    }

    fun accept(id: String) = act { requirePhone().accept(id) }

    fun reject(id: String) = act { requirePhone().reject(id) }

    fun cancel(id: String) = act { requirePhone().cancel(id) }

    fun clearHistory() {
        phone.value?.clearHistory()
    }

    fun unpair() = launchBusy {
        requirePhone().unpair()
        dropCredential("Pareamento removido nos dois aparelhos.")
    }

    fun forget() = dropCredential(null)

    private fun dropCredential(message: String?) {
        phone.value?.stop()
        phone.value = null
        battery.stop()
        store.clear()
        _state.value = UiState(loaded = true, message = message)
    }

    fun show(message: String) = _state.update { it.copy(message = message) }

    fun dismissMessage() = _state.update { it.copy(message = null) }

    private fun requirePhone(): Phone = phone.value ?: throw DuplexException("Nenhum computador pareado")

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
                withContext(Dispatchers.IO) { block() }
            } catch (e: DuplexException) {
                show(e.message ?: "Erro")
            } catch (e: java.io.IOException) {
                show(e.message ?: "Erro de leitura")
            } catch (e: SecurityException) {
                show("Sem permissão para ler o arquivo compartilhado")
            } finally {
                _state.update { it.copy(busy = false) }
            }
        }
    }

    override fun onCleared() {
        phone.value?.stop()
        battery.stop()
    }
}
