package io.github.shovelcheco2.duplex

import org.json.JSONArray
import org.json.JSONException
import org.json.JSONObject
import java.util.UUID

object Protocol {
    const val VERSION = 1
    const val MAX_MESSAGE_BYTES = 64 * 1024
    const val MAX_NAME_LENGTH = 64
    const val MAX_TEXT_LENGTH = 16_000
    const val MAX_URL_LENGTH = 2048
    const val MAX_FILE_SIZE = 1L shl 40
    const val MAX_HISTORY_IDS = 1000
    const val MAX_ICON_LENGTH = 40_000
    const val MAX_IMAGE_SIZE = 20L * 1024 * 1024
    val IMAGE_MIMES = setOf("image/png", "image/jpeg")

    /** Announced only while the user wants copied images here. */
    const val CLIPBOARD_IMAGE = "clipboard_image"
    val BATTERY_ALERTS = setOf("low", "full")
    val CAPABILITIES = listOf("ping", "status", "text", "link", "transfer", "clipboard", "history", "notifications", "group", "presence", "relay")
    val REJECT_REASONS = setOf("declined", "too_large", "no_space", "expired", "busy")
    val RESULT_CODES = setOf("bad_hash", "bad_size", "io_error", "cancelled")

    private val sha256 = Regex("[0-9a-f]{64}")
    private val mime = Regex("[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*/[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*")
    private val ipv6 = Regex("[0-9A-Fa-f:.]*:[0-9A-Fa-f:.]*")
    private val memberIdPattern = Regex("[A-Za-z0-9_-]{43}")
    private val base64Pattern = Regex("(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?")
    private val addressPattern = Regex("(\\d{1,3}(?:\\.\\d{1,3}){3}|\\[[0-9A-Fa-f:.]+\\]):(\\d{1,5})")

    fun isMemberId(value: Any?) = value is String && memberIdPattern.matches(value)

    fun isBase64(value: Any?, limit: Int) = value is String && value.length in 1..limit && base64Pattern.matches(value)

    fun isTimestamp(value: Any?) = (value is Int && value >= 0) || (value is Long && value in 0 until (1L shl 53))

    fun isGroupAddress(value: Any?): Boolean {
        val match = (value as? String)?.let(addressPattern::matchEntire) ?: return false
        val host = match.groupValues[1]
        val port = match.groupValues[2].toInt()
        val hostOk = if (host.startsWith("[")) ipv6.matches(host.trim('[', ']'))
        else host.split('.').all { it.toInt() <= 255 }
        return hostOk && port in 1..65535
    }

    private fun isMember(value: Any?): Boolean {
        val m = value as? JSONObject ?: return false
        val computer = m.opt("kind") == "computer"
        val keys = setOf("id", "kind", "key", "by", "at", "sig") + (if (computer) setOf("pin") else emptySet())
        return m.keySet() == keys && m.opt("kind") in setOf("phone", "computer") &&
            isMemberId(m.opt("id")) && isMemberId(m.opt("by")) && (!computer || isMemberId(m.opt("pin"))) &&
            isBase64(m.opt("key"), 256) && isBase64(m.opt("sig"), 128) && isTimestamp(m.opt("at"))
    }

    private fun isProfile(value: Any?): Boolean {
        val p = value as? JSONObject ?: return false
        val addresses = p.opt("addresses") as? JSONArray ?: return false
        val list = (0 until addresses.length()).map { addresses.get(it) }
        return p.keySet() == setOf("id", "name", "addresses", "at", "sig") &&
            isMemberId(p.opt("id")) && validName(p.opt("name")) && isTimestamp(p.opt("at")) && isBase64(p.opt("sig"), 128) &&
            list.size <= 4 && list.toSet().size == list.size && list.all(::isGroupAddress)
    }

    private fun isRemoval(value: Any?): Boolean {
        val r = value as? JSONObject ?: return false
        return r.keySet() == setOf("id", "by", "at", "sig") && isMemberId(r.opt("id")) && isMemberId(r.opt("by")) &&
            isTimestamp(r.opt("at")) && isBase64(r.opt("sig"), 128)
    }

    private fun JSONArray.within(limit: Int, check: (Any?) -> Boolean) =
        length() <= limit && (0 until length()).all { check(get(it)) }

    fun isGroupSync(p: JSONObject): Boolean {
        val members = p.opt("members") as? JSONArray ?: return false
        val profiles = p.opt("profiles") as? JSONArray ?: return false
        val removals = p.opt("removals") as? JSONArray ?: return false
        return p.keySet() == setOf("group", "members", "profiles", "removals") && isMemberId(p.opt("group")) &&
            members.within(32, ::isMember) && profiles.within(32, ::isProfile) && removals.within(64, ::isRemoval)
    }

    private val envelopeKeys = setOf("v", "type", "id", "payload")

    class Error(val code: String) : Exception(code)

    data class Message(val type: String, val id: String, val payload: JSONObject)

    fun isUuid(value: Any?): Boolean =
        value is String && runCatching { UUID.fromString(value).toString() == value }.getOrDefault(false)

    // Same rule as Python's str.isprintable(), so both ends accept the same names.
    private fun printable(cp: Int): Boolean = when (Character.getType(cp).toByte()) {
        Character.CONTROL, Character.FORMAT, Character.SURROGATE, Character.PRIVATE_USE,
        Character.UNASSIGNED, Character.LINE_SEPARATOR, Character.PARAGRAPH_SEPARATOR -> false
        Character.SPACE_SEPARATOR -> cp == ' '.code
        else -> true
    }

    private fun String.allPrintable() = codePoints().allMatch(::printable)

    private fun String.hasLoneSurrogate() =
        codePoints().anyMatch { Character.getType(it).toByte() == Character.SURROGATE }

    private fun String.length(): Int = codePointCount(0, length)

    private fun breaksLine(cp: Int) = Character.getType(cp).toByte().let {
        it == Character.CONTROL || it == Character.LINE_SEPARATOR || it == Character.PARAGRAPH_SEPARATOR
    }

    // Same rule as the desktop's _line: emoji joined by format characters are allowed.
    private val PNG_SIGNATURE = byteArrayOf(0x89.toByte(), 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A)

    // java.util.Base64 also accepts missing padding; the desktop does not, so it is checked here.
    fun validPng(value: Any?): Boolean {
        if (value !is String || value.length !in 1..MAX_ICON_LENGTH || value.length % 4 != 0) return false
        val bytes = runCatching { java.util.Base64.getDecoder().decode(value) }.getOrNull() ?: return false
        return bytes.size >= PNG_SIGNATURE.size && bytes.copyOf(PNG_SIGNATURE.size).contentEquals(PNG_SIGNATURE)
    }

    fun validLine(value: Any?, limit: Int): Boolean =
        value is String && value.length() in 1..limit && !value.hasLoneSurrogate() && value.codePoints().noneMatch(::breaksLine)

    fun validBody(value: Any?, limit: Int): Boolean =
        value is String && value.length() in 1..limit && !value.hasLoneSurrogate()

    /** Fits free text from another app into a line: separators become spaces, then it is cut to [limit]. */
    fun toLine(value: CharSequence?, limit: Int): String? =
        fit(value?.toString()?.codePoints()?.map { if (breaksLine(it)) ' '.code else it }
            ?.collect(::StringBuilder, StringBuilder::appendCodePoint, StringBuilder::append)?.toString(), limit)

    fun toBody(value: CharSequence?, limit: Int): String? = fit(value?.toString(), limit)

    private fun fit(value: String?, limit: Int): String? {
        val clean = value?.codePoints()?.filter { Character.getType(it).toByte() != Character.SURROGATE }
            ?.limit(limit.toLong())?.collect(::StringBuilder, StringBuilder::appendCodePoint, StringBuilder::append)
            ?.toString()?.trim()
        return clean?.takeIf { it.isNotEmpty() }
    }

    fun validName(value: Any?): Boolean =
        value is String &&
            value.length() in 1..MAX_NAME_LENGTH &&
            value == value.trim() &&
            value.allPrintable()

    fun validFileName(value: Any?): Boolean =
        value is String &&
            value != "." && value != ".." &&
            !value.hasLoneSurrogate() &&
            value.toByteArray(Charsets.UTF_8).size in 1..255 &&
            value.allPrintable() &&
            value.none { it == '/' || it == '\\' }

    fun validMime(value: String): Boolean = value.length <= 127 && mime.matches(value)

    fun validUrl(value: Any?): Boolean {
        if (value !is String || value.length() !in 1..MAX_URL_LENGTH) return false
        if (!value.allPrintable() || ' ' in value) return false
        val colon = value.indexOf(':')
        if (colon <= 0 || value.substring(0, colon).lowercase() !in setOf("http", "https")) return false
        val rest = value.substring(colon + 1)
        if (!rest.startsWith("//")) return false
        val netloc = rest.substring(2).takeWhile { it != '/' && it != '?' && it != '#' }
        val hostPort = netloc.substringAfterLast('@')
        if ('[' in netloc || ']' in netloc) {
            if (!hostPort.startsWith('[') || ']' !in hostPort) return false
            return ipv6.matches(hostPort.substring(1, hostPort.indexOf(']')))
        }
        return hostPort.substringBefore(':').isNotEmpty()
    }

    fun build(type: String, payload: JSONObject, id: String = UUID.randomUUID().toString()): String =
        JSONObject()
            .put("v", VERSION)
            .put("type", type)
            .put("id", id)
            .put("payload", payload)
            .toString()

    fun hello(name: String, key: String? = null, group: String? = null, images: Boolean = false): String {
        val caps = if (images) CAPABILITIES + CLIPBOARD_IMAGE else CAPABILITIES
        val payload = JSONObject().put("name", name).put("capabilities", JSONArray(caps))
        key?.let { payload.put("key", it) }
        group?.let { payload.put("group", it) }
        return build("hello", payload)
    }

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

    private fun isInt(value: Any?, range: LongRange): Boolean =
        (value is Int || value is Long) && (value as Number).toLong() in range

    // Phone to phone through a computer: "to" from the phone, "from" from the computer, never both.
    private fun route(p: JSONObject) = !(p.has("to") && p.has("from")) &&
        (!p.has("to") || isMemberId(p.get("to"))) && (!p.has("from") || isMemberId(p.get("from")))

    private fun textPayload(p: JSONObject): Boolean {
        val text = p.opt("text") as? String
        return p.keySet() == setOf("text") && text != null &&
            text.length() in 1..MAX_TEXT_LENGTH && !text.hasLoneSurrogate()
    }

    private fun openFlag(p: JSONObject) = !p.has("open") || p.get("open") is Boolean

    private fun transferRef(p: JSONObject) = p.keySet() == setOf("transfer_id") && isUuid(p.get("transfer_id"))

    private val payloadChecks: Map<String, (JSONObject) -> Boolean> = mapOf(
        "hello" to { p ->
            val caps = p.opt("capabilities") as? JSONArray
            p.keySet() - setOf("key", "group") == setOf("name", "capabilities") &&
                (!p.has("key") || isBase64(p.get("key"), 256)) &&
                (!p.has("group") || isMemberId(p.get("group"))) &&
                validName(p.get("name")) &&
                caps != null && caps.length() <= 32 &&
                (0 until caps.length()).all { (caps.get(it) as? String)?.length in 1..32 }
        },
        "ping" to { p -> p.length() == 0 },
        "group.sync" to ::isGroupSync,
        "presence" to { p -> p.keySet() == setOf("active") && p.opt("active") is Boolean },
        "pong" to { p -> p.keySet() == setOf("re") && isUuid(p.get("re")) },
        "ack" to { p -> p.keySet() == setOf("re") && isUuid(p.get("re")) },
        "error" to { p ->
            val keys = p.keySet()
            val code = p.opt("code") as? String
            "code" in keys && keys.all { it == "code" || it == "re" } &&
                code != null && code.length in 1..64 &&
                (!p.has("re") || isUuid(p.get("re")))
        },
        "device.status" to { p ->
            p.keySet() - setOf("alert", "urgent") == setOf("battery", "charging") &&
                (!p.has("alert") || p.get("alert") in BATTERY_ALERTS) &&
                (!p.has("urgent") || (p.has("alert") && p.get("urgent") is Boolean)) &&
                isInt(p.get("battery"), 0L..100L) &&
                p.get("charging") is Boolean
        },
        "text.offer" to { p ->
            val bare = JSONObject().apply { p.opt("text")?.let { put("text", it) } }
            p.keySet() - setOf("to", "from") == setOf("text") && textPayload(bare) && route(p)
        },
        "clipboard.set" to ::textPayload,
        "clipboard.image" to { p ->
            val size = p.opt("size")
            val hash = p.opt("sha256") as? String
            p.keySet() == setOf("image_id", "size", "sha256", "mime") && isUuid(p.get("image_id")) &&
                (size is Int || size is Long) && (size as Number).toLong() in 1..MAX_IMAGE_SIZE &&
                hash != null && sha256.matches(hash) && p.get("mime") in IMAGE_MIMES
        },
        "history.delete" to { p ->
            val ids = p.opt("ids") as? JSONArray
            p.keySet() == setOf("ids") && ids != null && ids.length() in 1..MAX_HISTORY_IDS &&
                (0 until ids.length()).map { ids.get(it) }.let { list -> list.all(::isUuid) && list.toSet().size == list.size }
        },
        "link.offer" to { p ->
            p.keySet() - setOf("open", "to", "from") == setOf("url") && validUrl(p.get("url")) && openFlag(p) &&
                route(p) && !(p.has("open") && p.has("to"))
        },
        "transfer.offer" to { p ->
            val type = p.opt("mime") as? String
            val hash = p.opt("sha256") as? String
            p.keySet() - "open" == setOf("transfer_id", "name", "size", "sha256", "mime") && openFlag(p) &&
                isUuid(p.get("transfer_id")) &&
                validFileName(p.get("name")) &&
                isInt(p.get("size"), 0L..MAX_FILE_SIZE) &&
                hash != null && sha256.matches(hash) &&
                type != null && validMime(type)
        },
        "notification.posted" to { p ->
            val actions = p.opt("actions") as? JSONArray
            p.keySet() - setOf("title", "text", "icon") == setOf("key", "app", "urgent", "actions") &&
                (!p.has("icon") || validPng(p.get("icon"))) &&
                isUuid(p.get("key")) &&
                validLine(p.get("app"), 100) &&
                (!p.has("title") || validLine(p.get("title"), 200)) &&
                (!p.has("text") || validBody(p.get("text"), 2000)) &&
                p.get("urgent") is Boolean &&
                actions != null && actions.length() <= 8 &&
                (0 until actions.length()).map { actions.get(it) }.let { list ->
                    list.all { (it as? String)?.length in 1..32 } && list.toSet().size == list.size
                }
        },
        "notification.removed" to { p -> p.keySet() == setOf("key") && isUuid(p.get("key")) },
        "notification.reply" to { p ->
            p.keySet() == setOf("key", "text") && isUuid(p.get("key")) && validBody(p.get("text"), 2000)
        },
        "transfer.accept" to ::transferRef,
        "transfer.cancel" to ::transferRef,
        "transfer.reject" to { p ->
            p.keySet() == setOf("transfer_id", "reason") &&
                isUuid(p.get("transfer_id")) &&
                p.get("reason") in REJECT_REASONS
        },
        "transfer.result" to { p ->
            val keys = p.keySet()
            val ok = p.opt("ok")
            keys.containsAll(setOf("transfer_id", "ok")) &&
                keys.all { it in setOf("transfer_id", "ok", "code") } &&
                isUuid(p.get("transfer_id")) && ok is Boolean &&
                if (ok) "code" !in keys else p.opt("code") in RESULT_CODES
        },
    )
}
