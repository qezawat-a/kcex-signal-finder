package com.kcex.signalfinder.data

import android.content.Context
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLEncoder

/** Talks to the KCEX Signal Finder server (compact JSON from the widget endpoints). No exchange keys anywhere. */
class Api(private val baseUrl: String, private val token: String) {

    companion object {
        fun forWidget(c: Context, cfg: WidgetConfig) = Api(
            cfg.serverUrl.ifBlank { Prefs.serverUrl(c) }, cfg.token.ifBlank { Prefs.token(c) })
        fun global(c: Context) = Api(Prefs.serverUrl(c), Prefs.token(c))
        private fun enc(s: String) = URLEncoder.encode(s, "UTF-8")
    }

    suspend fun get(path: String, params: Map<String, String> = emptyMap()): JSONObject = withContext(Dispatchers.IO) {
        val q = params.entries.joinToString("&") { "${enc(it.key)}=${enc(it.value)}" }
        val url = URL(baseUrl.trimEnd('/') + path + if (q.isNotEmpty()) "?$q" else "")
        val conn = url.openConnection() as HttpURLConnection
        conn.connectTimeout = 10_000
        conn.readTimeout = 20_000
        if (token.isNotBlank()) conn.setRequestProperty("Authorization", "Bearer $token")
        conn.setRequestProperty("Accept", "application/json")
        try {
            val code = conn.responseCode
            val stream = if (code in 200..299) conn.inputStream else conn.errorStream
            val body = stream?.bufferedReader()?.use { it.readText() } ?: "{}"
            if (code !in 200..299) throw RuntimeException("HTTP $code: ${body.take(160)}")
            if (body.trimStart().startsWith("[")) JSONObject().put("items", org.json.JSONArray(body)) else JSONObject(body)
        } finally {
            conn.disconnect()
        }
    }

    suspend fun prices(symbols: String) = get("/widget/prices", mapOf("symbols" to symbols))
    suspend fun coin(symbol: String, tf: String, points: Int = 48) =
        get("/widget/coin", mapOf("symbol" to symbol, "tf" to tf, "points" to points.toString()))
    suspend fun signals(limit: Int) = get("/widget/signals", mapOf("limit" to limit.toString()))
    suspend fun movers(preset: String, limit: Int) = get("/widget/movers", mapOf("preset" to preset, "limit" to limit.toString()))
    suspend fun alerts(sinceId: Int, limit: Int) = get("/widget/alerts", mapOf("since_id" to sinceId.toString(), "limit" to limit.toString()))
    suspend fun health() = get("/health")
    suspend fun types() = get("/widget/types")
}
