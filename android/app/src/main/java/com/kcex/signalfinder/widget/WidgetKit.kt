package com.kcex.signalfinder.widget

import android.content.Context
import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Paint
import android.graphics.Path
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.longPreferencesKey
import androidx.datastore.preferences.core.stringPreferencesKey
import androidx.glance.GlanceId
import androidx.glance.GlanceModifier
import androidx.glance.action.ActionParameters
import androidx.glance.action.clickable
import androidx.glance.appwidget.GlanceAppWidget
import androidx.glance.appwidget.GlanceAppWidgetManager
import androidx.glance.appwidget.action.ActionCallback
import androidx.glance.appwidget.action.actionRunCallback
import androidx.glance.appwidget.cornerRadius
import androidx.glance.appwidget.state.updateAppWidgetState
import androidx.glance.background
import androidx.glance.layout.Alignment
import androidx.glance.layout.Box
import androidx.glance.layout.Column
import androidx.glance.layout.Row
import androidx.glance.layout.fillMaxSize
import androidx.glance.layout.fillMaxWidth
import androidx.glance.layout.padding
import androidx.glance.state.PreferencesGlanceStateDefinition
import androidx.glance.text.FontWeight
import androidx.glance.text.Text
import androidx.glance.text.TextStyle
import androidx.glance.unit.ColorProvider
import com.kcex.signalfinder.data.Api
import com.kcex.signalfinder.data.Prefs
import org.json.JSONObject
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

val KEY_JSON = stringPreferencesKey("json")
val KEY_ERROR = stringPreferencesKey("error")
val KEY_UPDATED = longPreferencesKey("updated")

object Palette {
    val bg = Color(0xE6101418)
    val card = Color(0xFF1A1F26)
    val text = ColorProvider(Color.White)
    val dim = ColorProvider(Color(0xFF9AA4B2))
    val up = ColorProvider(Color(0xFF00E39A))
    val down = ColorProvider(Color(0xFFFF5470))
    val warn = ColorProvider(Color(0xFFFFC857))
    fun change(c: Double) = if (c >= 0) up else down
}

enum class Kind { PRICES, COIN, SIGNALS, MOVERS, ALERTS }

fun widgetFor(kind: Kind): GlanceAppWidget = when (kind) {
    Kind.PRICES -> PriceListWidget()
    Kind.COIN -> CoinWidget()
    Kind.SIGNALS -> SignalsWidget()
    Kind.MOVERS -> MoversWidget()
    Kind.ALERTS -> AlertsWidget()
}

fun kindOfReceiver(className: String): Kind? = when {
    className.endsWith("PriceListReceiver") -> Kind.PRICES
    className.endsWith("CoinReceiver") -> Kind.COIN
    className.endsWith("SignalsReceiver") -> Kind.SIGNALS
    className.endsWith("MoversReceiver") -> Kind.MOVERS
    className.endsWith("AlertsReceiver") -> Kind.ALERTS
    else -> null
}

object Updater {
    /** Fetch fresh data for one widget and push it into its Glance state. */
    suspend fun refresh(context: Context, glanceId: GlanceId, kind: Kind) {
        val mgr = GlanceAppWidgetManager(context)
        val appWidgetId = mgr.getAppWidgetId(glanceId)
        val cfg = Prefs.widgetConfig(context, appWidgetId)
        val api = Api.forWidget(context, cfg)
        var json: String? = null
        var err: String? = null
        try {
            val o: JSONObject = when (kind) {
                Kind.PRICES -> api.prices(cfg.symbols)
                Kind.COIN -> api.coin(cfg.symbol, cfg.timeframe, 48)
                Kind.SIGNALS -> api.signals(cfg.limit)
                Kind.MOVERS -> api.movers(cfg.preset, cfg.limit)
                Kind.ALERTS -> api.alerts(0, cfg.limit)
            }
            o.put("_title", cfg.title)
            json = o.toString()
        } catch (e: Exception) {
            err = e.message ?: e.javaClass.simpleName
        }
        updateAppWidgetState(context, PreferencesGlanceStateDefinition, glanceId) { prefs ->
            prefs.toMutablePreferences().apply {
                if (json != null) { this[KEY_JSON] = json; this.remove(KEY_ERROR); this[KEY_UPDATED] = System.currentTimeMillis() }
                else this[KEY_ERROR] = err ?: "error"
            }
        }
        widgetFor(kind).update(context, glanceId)
    }

    suspend fun refreshAll(context: Context) {
        val mgr = GlanceAppWidgetManager(context)
        for (kind in Kind.values()) {
            val cls = widgetFor(kind).javaClass
            for (id in mgr.getGlanceIds(cls)) {
                try { refresh(context, id, kind) } catch (_: Exception) { }
            }
        }
    }

    suspend fun refreshByAppWidgetId(context: Context, appWidgetId: Int) {
        val mgr = GlanceAppWidgetManager(context)
        val glanceId = mgr.getGlanceIdBy(appWidgetId)
        val info = android.appwidget.AppWidgetManager.getInstance(context).getAppWidgetInfo(appWidgetId) ?: return
        val kind = kindOfReceiver(info.provider.className) ?: return
        refresh(context, glanceId, kind)
    }
}

/** Tap on a widget -> refresh it now. */
class RefreshAction : ActionCallback {
    override suspend fun onAction(context: Context, glanceId: GlanceId, parameters: ActionParameters) {
        val mgr = GlanceAppWidgetManager(context)
        val id = mgr.getAppWidgetId(glanceId)
        Updater.refreshByAppWidgetId(context, id)
    }
}

fun parseState(prefs: Preferences): Triple<JSONObject?, String?, Long> {
    val raw = prefs[KEY_JSON]
    val o = try { raw?.let { JSONObject(it) } } catch (_: Exception) { null }
    return Triple(o, prefs[KEY_ERROR], prefs[KEY_UPDATED] ?: 0L)
}

fun hhmm(ms: Long): String = if (ms <= 0) "--:--" else SimpleDateFormat("HH:mm", Locale.US).format(Date(ms))

@androidx.compose.runtime.Composable
fun Frame(content: @androidx.compose.runtime.Composable () -> Unit) {
    Box(
        modifier = GlanceModifier.fillMaxSize().background(Palette.bg).cornerRadius(18.dp).padding(10.dp)
            .clickable(actionRunCallback<RefreshAction>()),
    ) { content() }
}

@androidx.compose.runtime.Composable
fun Header(title: String, updated: Long, fallback: Boolean, error: String?) {
    Row(modifier = GlanceModifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        Text(title, style = TextStyle(color = Palette.text, fontSize = 13.sp, fontWeight = FontWeight.Bold),
            modifier = GlanceModifier.defaultWeight())
        if (fallback) Text("FALLBACK ", style = TextStyle(color = Palette.warn, fontSize = 10.sp))
        Text(if (error != null) "⚠ ${hhmm(updated)}" else hhmm(updated),
            style = TextStyle(color = if (error != null) Palette.warn else Palette.dim, fontSize = 10.sp))
    }
}

@androidx.compose.runtime.Composable
fun EmptyState(error: String?) {
    Column(modifier = GlanceModifier.fillMaxSize(), verticalAlignment = Alignment.CenterVertically,
        horizontalAlignment = Alignment.CenterHorizontally) {
        Text(if (error != null) "⚠ ${error.take(80)}" else "Tap to load…",
            style = TextStyle(color = if (error != null) Palette.warn else Palette.dim, fontSize = 12.sp))
        Text("Set server in the KCEX Signals app", style = TextStyle(color = Palette.dim, fontSize = 10.sp))
    }
}

/** Draw a sparkline (values normalised 0..1) into a bitmap for an Image. */
fun sparkline(values: List<Double>, w: Int, h: Int, up: Boolean): Bitmap {
    val bmp = Bitmap.createBitmap(w.coerceAtLeast(20), h.coerceAtLeast(10), Bitmap.Config.ARGB_8888)
    if (values.size < 2) return bmp
    val c = Canvas(bmp)
    val color = if (up) 0xFF00E39A.toInt() else 0xFFFF5470.toInt()
    val line = Paint(Paint.ANTI_ALIAS_FLAG).apply { this.color = color; strokeWidth = h / 22f + 2f; style = Paint.Style.STROKE
        strokeJoin = Paint.Join.ROUND; strokeCap = Paint.Cap.ROUND }
    val fill = Paint(Paint.ANTI_ALIAS_FLAG).apply { this.color = (color and 0x00FFFFFF) or 0x33000000; style = Paint.Style.FILL }
    val pad = line.strokeWidth
    val path = Path()
    val area = Path()
    values.forEachIndexed { i, v ->
        val x = pad + (bmp.width - 2 * pad) * i / (values.size - 1)
        val y = pad + (bmp.height - 2 * pad) * (1 - v.toFloat())
        if (i == 0) { path.moveTo(x, y); area.moveTo(x, bmp.height.toFloat()); area.lineTo(x, y) } else { path.lineTo(x, y); area.lineTo(x, y) }
    }
    area.lineTo(bmp.width - pad, bmp.height.toFloat()); area.close()
    c.drawPath(area, fill)
    c.drawPath(path, line)
    return bmp
}
