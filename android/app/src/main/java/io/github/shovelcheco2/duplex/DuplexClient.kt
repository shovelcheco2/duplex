package io.github.shovelcheco2.duplex

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeout
import okhttp3.Call
import okhttp3.Callback
import okhttp3.HttpUrl
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.json.JSONObject
import java.io.IOException
import java.util.concurrent.TimeUnit
import javax.net.ssl.SSLHandshakeException
import kotlin.coroutines.resume
import kotlin.coroutines.resumeWithException

data class Credential(
    val host: String,
    val port: Int,
    val fingerprint: ByteArray,
    val deviceId: String,
    val token: String,
    val serverName: String,
) {
    override fun toString() = "Credential(host=$host, port=$port, deviceId=$deviceId, serverName=$serverName)"
}

class DuplexException(message: String, val revoked: Boolean = false) : Exception(message)

data class PingResult(val serverName: String, val millis: Double)

private fun url(host: String, port: Int, path: String): HttpUrl =
    HttpUrl.Builder().scheme("https").host(host).port(port).encodedPath(path).build()

internal fun IOException.describe(): String = when {
    generateSequence<Throwable>(this) { it.cause }.any { it is PinMismatchException } ->
        "O certificado do computador não confere com o código de pareamento"
    this is SSLHandshakeException -> "Falha na conexão segura com o computador"
    else -> "Não foi possível alcançar o computador"
}

private val pairErrors = mapOf(
    "pairing_closed" to "O código expirou ou já foi usado. Gere outro no computador.",
    "pairing_invalid" to "Código de pareamento inválido.",
    "rejected" to "O pareamento foi recusado no computador.",
)

private suspend fun Call.await(): Response = suspendCancellableCoroutine { cont ->
    cont.invokeOnCancellation { cancel() }
    enqueue(object : Callback {
        override fun onResponse(call: Call, response: Response) = cont.resume(response)
        override fun onFailure(call: Call, e: IOException) = cont.resumeWithException(e)
    })
}

object DuplexClient {
    private val base = OkHttpClient()

    suspend fun pair(info: PairingInfo, deviceName: String): Credential {
        val client = base.newBuilder()
            .pinnedTo(info.fingerprint)
            .readTimeout(120, TimeUnit.SECONDS)
            .build()
        val body = JSONObject()
            .put("v", Protocol.VERSION)
            .put("secret", b64url(info.secret))
            .put("device_name", deviceName)
            .toString()
            .toRequestBody("application/json".toMediaType())
        val request = Request.Builder().url(url(info.host, info.port, "/v1/pair")).post(body).build()
        val response = try {
            client.newCall(request).await()
        } catch (e: IOException) {
            throw DuplexException(e.describe())
        }
        val data = withContext(Dispatchers.IO) {
            response.use { runCatching { JSONObject(it.body.string()) }.getOrNull() }
        } ?: throw DuplexException("Resposta inválida do computador")
        if (response.code != 200) {
            val code = data.optString("error")
            throw DuplexException(pairErrors[code] ?: "Pareamento recusado ($code)")
        }
        return Credential(
            info.host, info.port, info.fingerprint,
            data.getString("device_id"), data.getString("token"), data.getString("server_name"),
        )
    }

    /** A credential from a computer of the group, signed with the phone's group key instead of a QR secret. */
    suspend fun join(address: Address, pin: ByteArray, body: JSONObject): Credential {
        val client = base.newBuilder().pinnedTo(pin).build()
        val request = Request.Builder().url(url(address.host, address.port, "/v1/group/join"))
            .post(body.toString().toRequestBody("application/json".toMediaType())).build()
        val response = try {
            client.newCall(request).await()
        } catch (e: IOException) {
            throw DuplexException(e.describe())
        }
        val data = withContext(Dispatchers.IO) {
            response.use { runCatching { JSONObject(it.body.string()) }.getOrNull() }
        } ?: throw DuplexException("Resposta inválida do computador")
        if (response.code != 200) throw DuplexException("Entrada no grupo recusada (${data.optString("error")})")
        return Credential(
            address.host, address.port, pin,
            data.getString("device_id"), data.getString("token"), data.getString("server_name"),
        )
    }

    suspend fun ping(cred: Credential, deviceName: String): PingResult {
        val client = base.newBuilder().pinnedTo(cred.fingerprint).build()
        val request = Request.Builder()
            .url(url(cred.host, cred.port, "/v1/events"))
            .header("Authorization", "Bearer ${cred.deviceId}.${cred.token}")
            .build()
        val incoming = Channel<Result<String>>(Channel.UNLIMITED)
        val ws = client.newWebSocket(request, object : WebSocketListener() {
            override fun onMessage(webSocket: WebSocket, text: String) {
                incoming.trySend(Result.success(text))
            }

            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                val error = if (code == 4401) {
                    DuplexException("Este celular foi desconectado no computador", revoked = true)
                } else {
                    DuplexException("Conexão encerrada ($code)")
                }
                incoming.trySend(Result.failure(error))
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                val error = when {
                    response?.code == 401 ->
                        DuplexException("O computador não reconhece mais este celular. Pareie de novo.", revoked = true)
                    t is IOException -> DuplexException(t.describe())
                    else -> DuplexException("Falha na conexão")
                }
                incoming.trySend(Result.failure(error))
            }
        })
        try {
            return withTimeout(15_000) {
                // The computer may push other messages (group.sync, status) right after its hello.
                suspend fun receive(): Protocol.Message {
                    while (true) {
                        val msg = try {
                            Protocol.parse(incoming.receive().getOrThrow())
                        } catch (e: Protocol.Error) {
                            throw DuplexException("Mensagem inválida do computador (${e.code})")
                        }
                        if (msg.type == "hello" || msg.type == "pong") return msg
                    }
                }

                ws.send(Protocol.hello(deviceName))
                val hello = receive()
                if (hello.type != "hello") throw DuplexException("Resposta inesperada: ${hello.type}")
                val pingId = java.util.UUID.randomUUID().toString()
                val started = System.nanoTime()
                ws.send(Protocol.build("ping", JSONObject(), pingId))
                val pong = receive()
                val elapsed = (System.nanoTime() - started) / 1e6
                if (pong.type != "pong" || pong.payload.getString("re") != pingId) {
                    throw DuplexException("Resposta inesperada: ${pong.type}")
                }
                PingResult(hello.payload.getString("name"), elapsed)
            }
        } finally {
            ws.close(1000, null)
        }
    }
}
