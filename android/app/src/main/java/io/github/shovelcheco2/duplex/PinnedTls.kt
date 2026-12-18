package io.github.shovelcheco2.duplex

import okhttp3.OkHttpClient
import java.security.MessageDigest
import java.security.cert.CertificateException
import java.security.cert.X509Certificate
import javax.net.ssl.SSLContext
import javax.net.ssl.X509TrustManager

class PinMismatchException : CertificateException("certificate does not match the paired fingerprint")

// The desktop uses a self-signed certificate, so there is no CA chain to
// validate. Trust is the exact SHA-256 of the certificate scanned from the QR
// code; anything else fails the handshake before a request byte is sent.
class PinnedTrustManager(private val fingerprint: ByteArray) : X509TrustManager {
    fun matches(cert: X509Certificate): Boolean =
        MessageDigest.isEqual(MessageDigest.getInstance("SHA-256").digest(cert.encoded), fingerprint)

    override fun checkServerTrusted(chain: Array<out X509Certificate>?, authType: String?) {
        val leaf = chain?.firstOrNull() ?: throw CertificateException("empty chain")
        if (!matches(leaf)) throw PinMismatchException()
        leaf.checkValidity()
    }

    override fun checkClientTrusted(chain: Array<out X509Certificate>?, authType: String?) =
        throw CertificateException("client certificates are not accepted")

    override fun getAcceptedIssuers(): Array<X509Certificate> = emptyArray()
}

fun OkHttpClient.Builder.pinnedTo(fingerprint: ByteArray): OkHttpClient.Builder {
    val trust = PinnedTrustManager(fingerprint)
    val context = SSLContext.getInstance("TLS").apply { init(null, arrayOf(trust), null) }
    return sslSocketFactory(context.socketFactory, trust)
        // The certificate names no host (the desktop's LAN address changes), so
        // identity is the pin itself, checked again here for the session in use.
        .hostnameVerifier { _, session ->
            (session.peerCertificates.firstOrNull() as? X509Certificate)?.let(trust::matches) == true
        }
}
