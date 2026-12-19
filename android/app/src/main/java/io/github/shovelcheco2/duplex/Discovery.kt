package io.github.shovelcheco2.duplex

import android.content.Context
import android.net.nsd.NsdManager
import android.net.nsd.NsdServiceInfo
import android.net.wifi.WifiManager
import kotlinx.coroutines.channels.awaitClose
import kotlinx.coroutines.flow.callbackFlow
import kotlinx.coroutines.flow.firstOrNull
import kotlinx.coroutines.withTimeoutOrNull
import java.net.Inet4Address
import java.util.concurrent.Executors

data class Address(val host: String, val port: Int)

/**
 * Finds the paired computer over DNS-SD after its IP changed. Only the announcement carrying the
 * paired fingerprint counts, and the connection still checks the pin, so a forged one goes nowhere.
 */
class Discovery(context: Context) {
    private val nsd = context.getSystemService(NsdManager::class.java)
    private val executor = Executors.newSingleThreadExecutor()
    // With the screen off, Wi-Fi drops multicast to save power, and the mDNS answers never arrive.
    private val multicast = context.getSystemService(WifiManager::class.java)
        .createMulticastLock("duplex-discovery").apply { setReferenceCounted(false) }

    suspend fun find(fingerprint: ByteArray, current: Address, timeoutMs: Long = 8_000): Address? = withTimeoutOrNull(timeoutMs) {
        val expected = b64url(fingerprint)
        callbackFlow {
            val watching = mutableListOf<NsdManager.ServiceInfoCallback>()
            val discovery = object : NsdManager.DiscoveryListener {
                override fun onServiceFound(service: NsdServiceInfo) {
                    val callback = object : NsdManager.ServiceInfoCallback {
                        override fun onServiceUpdated(info: NsdServiceInfo) {
                            val fp = info.attributes["fp"]?.toString(Charsets.UTF_8)
                            val host = info.hostAddresses.firstOrNull { it is Inet4Address }?.hostAddress
                            if (fp != expected || host == null || info.port !in 1..65535) return
                            // A stale cached record for the address that just failed must not end the search.
                            Address(host, info.port).takeIf { it != current }?.let { trySend(it) }
                        }
                        override fun onServiceInfoCallbackRegistrationFailed(errorCode: Int) = Unit
                        override fun onServiceLost() = Unit
                        override fun onServiceInfoCallbackUnregistered() = Unit
                    }
                    synchronized(watching) { watching += callback }
                    runCatching { nsd.registerServiceInfoCallback(service, executor, callback) }
                }
                override fun onServiceLost(service: NsdServiceInfo) = Unit
                override fun onDiscoveryStarted(serviceType: String) = Unit
                override fun onDiscoveryStopped(serviceType: String) = Unit
                override fun onStartDiscoveryFailed(serviceType: String, errorCode: Int) { close() }
                override fun onStopDiscoveryFailed(serviceType: String, errorCode: Int) = Unit
            }
            multicast.acquire()
            nsd.discoverServices(SERVICE_TYPE, NsdManager.PROTOCOL_DNS_SD, discovery)
            awaitClose {
                multicast.release()
                runCatching { nsd.stopServiceDiscovery(discovery) }
                synchronized(watching) { watching.forEach { runCatching { nsd.unregisterServiceInfoCallback(it) } } }
            }
        }.firstOrNull()
    }

    private companion object {
        const val SERVICE_TYPE = "_duplex._tcp"
    }
}
