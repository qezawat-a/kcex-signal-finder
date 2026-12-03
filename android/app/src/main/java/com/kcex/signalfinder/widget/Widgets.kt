package com.kcex.signalfinder.widget

import android.content.Context
import androidx.compose.runtime.Composable
import androidx.compose.ui.unit.DpSize
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.datastore.preferences.core.Preferences
import androidx.glance.GlanceId
import androidx.glance.GlanceModifier
import androidx.glance.Image
import androidx.glance.ImageProvider
import androidx.glance.LocalSize
import androidx.glance.appwidget.GlanceAppWidget
import androidx.glance.appwidget.GlanceAppWidgetReceiver
import androidx.glance.appwidget.SizeMode
import androidx.glance.appwidget.lazy.LazyColumn
import androidx.glance.appwidget.lazy.items
import androidx.glance.appwidget.provideContent
import androidx.glance.currentState
import androidx.glance.layout.Alignment
import androidx.glance.layout.Column
import androidx.glance.layout.Row
import androidx.glance.layout.Spacer
import androidx.glance.layout.fillMaxSize
import androidx.glance.layout.fillMaxWidth
import androidx.glance.layout.height
import androidx.glance.layout.padding
import androidx.glance.state.GlanceStateDefinition
import androidx.glance.state.PreferencesGlanceStateDefinition
import androidx.glance.text.FontWeight
import androidx.glance.text.Text
import androidx.glance.text.TextStyle
import com.kcex.signalfinder.work.RefreshScheduler
import org.json.JSONObject

/** Base: reads cached JSON from Glance state, adapts to the widget's current size. */
abstract class KcexWidget(private val kind: Kind) : GlanceAppWidget() {
    override val sizeMode = SizeMode.Exact
    override val stateDefinition: GlanceStateDefinition<*> = PreferencesGlanceStateDefinition

    override suspend fun provideGlance(context: Context, id: GlanceId) {
        RefreshScheduler.ensureScheduled(context)
        provideContent {
            val (json, error, updated) = parseState(currentState<Preferences>())
            Frame {
                if (json == null) EmptyState(error) else Body(json, error, updated, LocalSize.current)
            }
        }
    }

    @Composable
    abstract fun Body(o: JSONObject, error: String?, updated: Long, size: DpSize)
}

private fun title(o: JSONObject, def: String) = o.optString("_title").ifBlank { def }

class PriceListWidget : KcexWidget(Kind.PRICES) {
    @Composable
    override fun Body(o: JSONObject, error: String?, updated: Long, size: DpSize) {
        val items = o.optJSONArray("items")
        val big = size.height > 160.dp
        Column(modifier = GlanceModifier.fillMaxSize()) {
            Header(title(o, "KCEX Futures"), updated, o.optBoolean("fb"), error)
            Spacer(GlanceModifier.height(4.dp))
            val list = (0 until (items?.length() ?: 0)).map { items!!.getJSONObject(it) }
            LazyColumn {
                items(list) { it ->
                    Row(modifier = GlanceModifier.fillMaxWidth().padding(vertical = if (big) 4.dp else 2.dp),
                        verticalAlignment = Alignment.CenterVertically) {
                        Text(it.optString("s"), style = TextStyle(color = Palette.text, fontSize = if (big) 15.sp else 13.sp,
                            fontWeight = FontWeight.Medium), modifier = GlanceModifier.defaultWeight())
                        Text(it.optString("p"), style = TextStyle(color = Palette.text, fontSize = if (big) 15.sp else 13.sp))
                        val c = it.optDouble("c", 0.0)
                        Text("  %+.2f%%".format(c), style = TextStyle(color = Palette.change(c), fontSize = if (big) 14.sp else 12.sp,
                            fontWeight = FontWeight.Bold))
                    }
                }
            }
        }
    }
}

class CoinWidget : KcexWidget(Kind.COIN) {
    @Composable
    override fun Body(o: JSONObject, error: String?, updated: Long, size: DpSize) {
        val c = o.optDouble("c", 0.0)
        val small = size.width < 150.dp || size.height < 100.dp
        Column(modifier = GlanceModifier.fillMaxSize()) {
            Header(title(o, o.optString("s") + " · " + o.optString("tf")), updated, o.optBoolean("fb"), error)
            Text(o.optString("p"), style = TextStyle(color = Palette.text, fontSize = if (small) 22.sp else 34.sp,
                fontWeight = FontWeight.Bold))
            Text("%+.2f%%  24h".format(c), style = TextStyle(color = Palette.change(c), fontSize = if (small) 12.sp else 15.sp,
                fontWeight = FontWeight.Bold))
            if (!small) {
                val spark = o.optJSONArray("spark")
                val vals = (0 until (spark?.length() ?: 0)).map { spark!!.getDouble(it) }
                val wPx = (size.width.value * 2.5f).toInt()
                val hPx = ((size.height.value - 95f).coerceAtLeast(24f) * 2.5f).toInt()
                if (vals.size > 1) {
                    Spacer(GlanceModifier.height(4.dp))
                    Image(provider = ImageProvider(sparkline(vals, wPx, hPx, vals.last() >= vals.first())),
                        contentDescription = "sparkline", modifier = GlanceModifier.fillMaxWidth().defaultWeight())
                }
                Row(modifier = GlanceModifier.fillMaxWidth()) {
                    Text("H ${o.optString("h")}  L ${o.optString("l")}", style = TextStyle(color = Palette.dim, fontSize = 10.sp),
                        modifier = GlanceModifier.defaultWeight())
                    val rsi = o.optDouble("rsi", Double.NaN)
                    if (!rsi.isNaN()) Text("RSI %.0f".format(rsi), style = TextStyle(color = Palette.dim, fontSize = 10.sp))
                }
            }
        }
    }
}

class SignalsWidget : KcexWidget(Kind.SIGNALS) {
    @Composable
    override fun Body(o: JSONObject, error: String?, updated: Long, size: DpSize) {
        val items = o.optJSONArray("items")
        val list = (0 until (items?.length() ?: 0)).map { items!!.getJSONObject(it) }
        Column(modifier = GlanceModifier.fillMaxSize()) {
            Header(title(o, "Signals"), updated, list.any { it.optBoolean("fb") }, error)
            if (list.isEmpty()) Text("No signals yet", style = TextStyle(color = Palette.dim, fontSize = 12.sp))
            LazyColumn {
                items(list) { s ->
                    Column(modifier = GlanceModifier.fillMaxWidth().padding(vertical = 3.dp)) {
                        val long = s.optString("side") == "LONG"
                        Row(modifier = GlanceModifier.fillMaxWidth()) {
                            Text((if (long) "▲ " else "▼ ") + s.optString("s"), style = TextStyle(
                                color = if (long) Palette.up else Palette.down, fontSize = 13.sp, fontWeight = FontWeight.Bold),
                                modifier = GlanceModifier.defaultWeight())
                            Text("${s.optString("tf")} · ${s.optString("st")} · ${s.optString("status")}",
                                style = TextStyle(color = Palette.dim, fontSize = 10.sp))
                        }
                        Text("E ${s.optString("e")}  SL ${s.optString("sl")}  TP ${s.optString("tp")}  R:R ${s.optDouble("rr", 0.0)}",
                            style = TextStyle(color = Palette.text, fontSize = 11.sp))
                    }
                }
            }
        }
    }
}

class MoversWidget : KcexWidget(Kind.MOVERS) {
    @Composable
    override fun Body(o: JSONObject, error: String?, updated: Long, size: DpSize) {
        val items = o.optJSONArray("items")
        val list = (0 until (items?.length() ?: 0)).map { items!!.getJSONObject(it) }
        val wide = size.width > 220.dp
        Column(modifier = GlanceModifier.fillMaxSize()) {
            Header(title(o, "Scan · " + o.optString("preset")), updated, o.optBoolean("fb"), error)
            if (list.isEmpty()) Text("No matches", style = TextStyle(color = Palette.dim, fontSize = 12.sp))
            LazyColumn {
                items(list) { m ->
                    Row(modifier = GlanceModifier.fillMaxWidth().padding(vertical = 2.dp), verticalAlignment = Alignment.CenterVertically) {
                        Text(m.optString("s"), style = TextStyle(color = Palette.text, fontSize = 13.sp, fontWeight = FontWeight.Medium),
                            modifier = GlanceModifier.defaultWeight())
                        if (wide) {
                            val tags = m.optJSONArray("tags")
                            val t = if (tags != null && tags.length() > 0) tags.getString(0).replace('_', ' ') else m.optString("b")
                            Text("$t  ", style = TextStyle(color = Palette.dim, fontSize = 10.sp))
                        }
                        Text(m.optString("p") + "  ", style = TextStyle(color = Palette.text, fontSize = 12.sp))
                        val c = m.optDouble("c", 0.0)
                        Text("%+.1f%%".format(c), style = TextStyle(color = Palette.change(c), fontSize = 12.sp, fontWeight = FontWeight.Bold))
                    }
                }
            }
        }
    }
}

class AlertsWidget : KcexWidget(Kind.ALERTS) {
    @Composable
    override fun Body(o: JSONObject, error: String?, updated: Long, size: DpSize) {
        val items = o.optJSONArray("items")
        val list = (0 until (items?.length() ?: 0)).map { items!!.getJSONObject(it) }
        Column(modifier = GlanceModifier.fillMaxSize()) {
            Header(title(o, "Alarms"), updated, false, error)
            if (list.isEmpty()) Text("No alarms yet", style = TextStyle(color = Palette.dim, fontSize = 12.sp))
            LazyColumn {
                items(list) { a ->
                    Column(modifier = GlanceModifier.fillMaxWidth().padding(vertical = 2.dp)) {
                        Text(a.optString("title"), style = TextStyle(color = Palette.text, fontSize = 12.sp, fontWeight = FontWeight.Bold),
                            maxLines = 1)
                        Text("${hhmm(a.optLong("ts") * 1000)}  ${a.optString("body")}", style = TextStyle(color = Palette.dim, fontSize = 10.sp),
                            maxLines = 2)
                    }
                }
            }
        }
    }
}

abstract class KcexReceiver(kind: Kind) : GlanceAppWidgetReceiver() {
    override val glanceAppWidget: GlanceAppWidget = widgetFor(kind)

    override fun onUpdate(context: Context, appWidgetManager: android.appwidget.AppWidgetManager, appWidgetIds: IntArray) {
        super.onUpdate(context, appWidgetManager, appWidgetIds)
        RefreshScheduler.refreshNow(context)
    }

    override fun onDeleted(context: Context, appWidgetIds: IntArray) {
        super.onDeleted(context, appWidgetIds)
        appWidgetIds.forEach { com.kcex.signalfinder.data.Prefs.deleteWidgetConfig(context, it) }
    }
}

class PriceListReceiver : KcexReceiver(Kind.PRICES)
class CoinReceiver : KcexReceiver(Kind.COIN)
class SignalsReceiver : KcexReceiver(Kind.SIGNALS)
class MoversReceiver : KcexReceiver(Kind.MOVERS)
class AlertsReceiver : KcexReceiver(Kind.ALERTS)
