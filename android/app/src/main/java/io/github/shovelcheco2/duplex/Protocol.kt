package io.github.shovelcheco2.duplex

import org.json.JSONArray
import org.json.JSONException
import org.json.JSONObject
import java.util.UUID

object Protocol {
    const val VERSION = 1
    const val MAX_MESSAGE_BYTES = 64 * 1024
    const val MAX_NAME_LENGTH = 64
    val CAPABILITIES = listOf("ping")

    private val envelopeKeys = setOf("v", "type", "id", "payload")

    class Error(val code: String) : Exception(code)

    data class Message(val type: String, val id: String, val payload: JSONObject)

    fun isUuid(value: Any?): Boolean =
        value is String && runCatching { UUID.fromString(value).toString() == value }.getOrDefault(false)

    fun validName(value: Any?): Boolean =
        value is String &&
            value.length in 1..MAX_NAME_LENGTH &&
            value == value.trim() &&
            value.none { Character.isISOControl(it) || Character.getType(it) == Character.FORMAT.toInt() }

    fun build(type: String, payload: JSONObject, id: String = UUID.randomUUID().toString()): String =
        JSONObject()
            .put("v", VERSION)
            .put("type", type)
            .put("id", id)
            .put("payload", payload)
            .toString()

    fun hello(name: String): String =
        build("hello", JSONObject().put("name", name).put("capabilities", JSONArray(CAPABILITIES)))

    fun parse(raw: String): Message {
        if (raw.toByteArray().size > MAX_MESSAGE_BYTES) throw Error("too_large")
        val obj = try {
            JSONObject(raw)
        } catch (_: JSONException) {
            throw Error("bad_message")
        }
        if (obj.keySet() != envelopeKeys) throw Error("bad_message")
        val id = obj.get("id")
        if (!isUuid(id)) throw Error("bad_message")
        val version = obj.get("v")
        if (version !is Int || version != VERSION) throw Error("unsupported_version")
        val type = obj.get("type") as? String ?: throw Error("bad_message")
        val check = payloadChecks[type] ?: throw Error("unsupported_type")
        val payload = obj.get("payload") as? JSONObject ?: throw Error("bad_payload")
        if (!check(payload)) throw Error("bad_payload")
        return Message(type, id as String, payload)
    }

    private fun JSONObject.keySet(): Set<String> = keys().asSequence().toSet()

    private val payloadChecks: Map<String, (JSONObject) -> Boolean> = mapOf(
        "hello" to { p ->
            val caps = p.opt("capabilities") as? JSONArray
            p.keySet() == setOf("name", "capabilities") &&
                validName(p.get("name")) &&
                caps != null && caps.length() <= 32 &&
                (0 until caps.length()).all { (caps.get(it) as? String)?.length in 1..32 }
        },
        "ping" to { p -> p.length() == 0 },
        "pong" to { p -> p.keySet() == setOf("re") && isUuid(p.get("re")) },
        "error" to { p ->
            val keys = p.keySet()
            val code = p.opt("code") as? String
            "code" in keys && keys.all { it == "code" || it == "re" } &&
                code != null && code.length in 1..64 &&
                (!p.has("re") || isUuid(p.get("re")))
        },
    )
}
