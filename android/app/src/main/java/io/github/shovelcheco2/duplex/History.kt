package io.github.shovelcheco2.duplex

import org.json.JSONArray
import org.json.JSONObject
import java.io.File

const val HISTORY_LIMIT = 200

data class SavedHistory(
    val activity: List<Activity> = emptyList(),
    val transfers: List<TransferItem> = emptyList(),
    /** Text and link offers not acknowledged yet, by message id. */
    val outbox: Map<String, String> = emptyMap(),
    /** Ids deleted here that the computer has not confirmed deleting. */
    val pendingDeletes: List<String> = emptyList(),
)

/** One file per pairing, so a write racing an unpair can only leave a file nobody reads. */
class HistoryFile(private val dir: File, deviceId: String) {
    private val file = File(dir, "history-$deviceId.json")

    fun load(): SavedHistory = try {
        decode(JSONObject(file.readText()))
    } catch (e: Exception) {
        SavedHistory()
    }

    fun save(history: SavedHistory) {
        val tmp = File(file.path + ".tmp")
        tmp.writeText(encode(history).toString())
        if (!tmp.renameTo(file)) tmp.delete()
    }

    fun delete() {
        file.delete()
    }

    companion object {
        fun deleteAll(dir: File) {
            dir.listFiles { f -> f.name.startsWith("history-") }?.forEach { it.delete() }
        }

        fun encode(h: SavedHistory): JSONObject = JSONObject()
            .put("v", 1)
            .put("activity", JSONArray(h.activity.take(HISTORY_LIMIT).map {
                JSONObject().put("id", it.id).put("incoming", it.incoming).put("kind", it.kind)
                    .put("content", it.content).put("at", it.at).put("delivered", it.delivered)
            }))
            .put("transfers", JSONArray(h.transfers.filter { it.state.finished }.take(HISTORY_LIMIT).map {
                JSONObject().put("id", it.id).put("incoming", it.incoming).put("name", it.name).put("size", it.size)
                    .put("mime", it.mime).put("state", it.state.name).put("transferred", it.transferred)
                    .put("code", it.code).put("location", it.location).put("at", it.at)
            }))
            .put("outbox", JSONObject(h.outbox))
            .put("pending_deletes", JSONArray(h.pendingDeletes))

        fun decode(o: JSONObject): SavedHistory {
            val activity = o.getJSONArray("activity").objects().map {
                Activity(it.getString("id"), it.getBoolean("incoming"), it.getString("kind"), it.getString("content"),
                    it.getLong("at"), it.getBoolean("delivered"))
            }
            val transfers = o.getJSONArray("transfers").objects().map {
                TransferItem(it.getString("id"), it.getBoolean("incoming"), it.getString("name"), it.getLong("size"),
                    it.getString("mime"), TransferState.valueOf(it.getString("state")), it.getLong("transferred"),
                    it.optString("code").takeIf { c -> c.isNotEmpty() }, it.optString("location").takeIf { l -> l.isNotEmpty() },
                    it.getLong("at"))
            }
            val outbox = o.getJSONObject("outbox").let { box -> box.keys().asSequence().associateWith { box.getString(it) } }
            val pending = o.getJSONArray("pending_deletes").let { a -> (0 until a.length()).map { a.getString(it) } }
            return SavedHistory(activity, transfers, outbox, pending)
        }

        private fun JSONArray.objects() = (0 until length()).map { getJSONObject(it) }
    }
}
