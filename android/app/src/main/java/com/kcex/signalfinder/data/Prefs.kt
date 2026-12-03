package com.kcex.signalfinder.data

import android.content.Context
import org.json.JSONObject

/** Global server settings + per-widget configuration (keyed by appWidgetId). */
object Prefs {
    private const val FILE = "kcex_prefs"
    private fun sp(c: Context) = c.getSharedPreferences(FILE, Context.MODE_PRIVATE)

    fun serverUrl(c: Context): String = sp(c).getString("server_url", "http://127.0.0.1:8080")!!.trimEnd('/')
    fun token(c: Context): String = sp(c).getString("token", "")!!
    fun liveMode(c: Context): Boolean = sp(c).getBoolean("live_mode", false)
    fun liveSeconds(c: Context): Int = sp(c).getInt("live_seconds", 30)
    fun notifications(c: Context): Boolean = sp(c).getBoolean("notifications", true)
    fun lastEventId(c: Context): Int = sp(c).getInt("last_event_id", -1)

    fun saveServer(c: Context, url: String, token: String) =
        sp(c).edit().putString("server_url", url.trim().trimEnd('/')).putString("token", token.trim()).apply()
    fun setLive(c: Context, on: Boolean, seconds: Int) =
        sp(c).edit().putBoolean("live_mode", on).putInt("live_seconds", seconds.coerceIn(10, 3600)).apply()
    fun setNotifications(c: Context, on: Boolean) = sp(c).edit().putBoolean("notifications", on).apply()
    fun setLastEventId(c: Context, id: Int) = sp(c).edit().putInt("last_event_id", id).apply()

    fun widgetConfig(c: Context, appWidgetId: Int): WidgetConfig {
        val raw = sp(c).getString("w_$appWidgetId", null) ?: return WidgetConfig()
        return WidgetConfig.fromJson(JSONObject(raw))
    }
    fun saveWidgetConfig(c: Context, appWidgetId: Int, cfg: WidgetConfig) =
        sp(c).edit().putString("w_$appWidgetId", cfg.toJson().toString()).apply()
    fun deleteWidgetConfig(c: Context, appWidgetId: Int) = sp(c).edit().remove("w_$appWidgetId").apply()
}

/** What one widget instance shows. Empty serverUrl/token = use the global settings. */
data class WidgetConfig(
    val serverUrl: String = "",
    val token: String = "",
    val symbols: String = "BTC,ETH,SOL",
    val symbol: String = "BTC",
    val timeframe: String = "1h",
    val preset: String = "top_movers",
    val limit: Int = 6,
    val refreshMinutes: Int = 15,
    val title: String = "",
) {
    fun toJson(): JSONObject = JSONObject()
        .put("serverUrl", serverUrl).put("token", token).put("symbols", symbols).put("symbol", symbol)
        .put("timeframe", timeframe).put("preset", preset).put("limit", limit)
        .put("refreshMinutes", refreshMinutes).put("title", title)

    companion object {
        fun fromJson(o: JSONObject) = WidgetConfig(
            serverUrl = o.optString("serverUrl", ""), token = o.optString("token", ""),
            symbols = o.optString("symbols", "BTC,ETH,SOL"), symbol = o.optString("symbol", "BTC"),
            timeframe = o.optString("timeframe", "1h"), preset = o.optString("preset", "top_movers"),
            limit = o.optInt("limit", 6), refreshMinutes = o.optInt("refreshMinutes", 15), title = o.optString("title", ""),
        )
    }
}
