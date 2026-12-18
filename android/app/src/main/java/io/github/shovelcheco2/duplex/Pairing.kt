package io.github.shovelcheco2.duplex

import java.net.Inet6Address
import java.net.InetAddress
import java.net.URLDecoder
import java.util.Base64

const val SECRET_BYTES = 32
private const val FINGERPRINT_BYTES = 32

class PairingUriException(message: String) : Exception(message)

class PairingInfo(
    val host: String,
    val port: Int,
    val fingerprint: ByteArray,
    val secret: ByteArray,
    val name: String,
)

fun b64url(data: ByteArray): String = Base64.getUrlEncoder().withoutPadding().encodeToString(data)

private fun b64urlDecode(text: String): ByteArray? =
    if (text.contains('=')) null else runCatching { Base64.getUrlDecoder().decode(text) }.getOrNull()

private val ipv4 = Regex("""^(25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(\.(25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)){3}$""")
private val ipv6Chars = Regex("""^[0-9a-fA-F:.]+$""")

// Only IP literals are accepted; a hostname would mean a DNS lookup the user
// never approved, and InetAddress.getByName only skips DNS for literals.
private fun ipLiteral(text: String): String? = when {
    ipv4.matches(text) -> text
    text.contains(':') && ipv6Chars.matches(text) ->
        runCatching { InetAddress.getByName(text) as? Inet6Address }.getOrNull()?.let { text }
    else -> null
}

fun parsePairingUri(uri: String): PairingInfo {
    val prefix = "duplex://pair?"
    if (!uri.startsWith(prefix)) throw PairingUriException("Não é um código de pareamento do Duplex")
    val fields = mutableMapOf<String, String>()
    val repeated = mutableSetOf<String>()
    for (pair in uri.removePrefix(prefix).split('&')) {
        val (key, value) = pair.split('=', limit = 2).takeIf { it.size == 2 }
            ?: throw PairingUriException("Código de pareamento corrompido")
        val decoded = runCatching { URLDecoder.decode(value, Charsets.UTF_8) }.getOrNull()
            ?: throw PairingUriException("Código de pareamento corrompido")
        if (fields.put(key, decoded) != null) repeated += key
    }
    repeated.forEach { fields.remove(it) }

    if (fields["v"] != Protocol.VERSION.toString()) throw PairingUriException("Versão de pareamento não suportada")
    val host = ipLiteral(fields["host"].orEmpty()) ?: throw PairingUriException("Endereço inválido")
    val port = fields["port"]?.toIntOrNull()?.takeIf { it in 1..65535 }
        ?: throw PairingUriException("Porta inválida")
    val fingerprint = b64urlDecode(fields["fp"].orEmpty())
    val secret = b64urlDecode(fields["s"].orEmpty())
    if (fingerprint?.size != FINGERPRINT_BYTES || secret?.size != SECRET_BYTES) {
        throw PairingUriException("Código de pareamento corrompido")
    }
    val name = fields["name"].orEmpty()
    if (!Protocol.validName(name)) throw PairingUriException("Nome do computador inválido")
    return PairingInfo(host, port, fingerprint, secret, name)
}
