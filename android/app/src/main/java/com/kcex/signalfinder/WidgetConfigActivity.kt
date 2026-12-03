package com.kcex.signalfinder

import android.appwidget.AppWidgetManager
import android.content.Intent
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.FilterChip
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.kcex.signalfinder.data.Prefs
import com.kcex.signalfinder.data.WidgetConfig
import com.kcex.signalfinder.widget.Kind
import com.kcex.signalfinder.widget.Updater
import com.kcex.signalfinder.widget.kindOfReceiver
import kotlinx.coroutines.launch

/** Per-widget settings, opened when a widget is added (and on reconfigure). */
class WidgetConfigActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val appWidgetId = intent?.extras?.getInt(AppWidgetManager.EXTRA_APPWIDGET_ID, AppWidgetManager.INVALID_APPWIDGET_ID)
            ?: AppWidgetManager.INVALID_APPWIDGET_ID
        setResult(RESULT_CANCELED, Intent().putExtra(AppWidgetManager.EXTRA_APPWIDGET_ID, appWidgetId))
        if (appWidgetId == AppWidgetManager.INVALID_APPWIDGET_ID) { finish(); return }
        val info = AppWidgetManager.getInstance(this).getAppWidgetInfo(appWidgetId)
        val kind = info?.provider?.className?.let { kindOfReceiver(it) } ?: Kind.PRICES
        val cfg = Prefs.widgetConfig(this, appWidgetId)
        setContent {
            MaterialTheme(colorScheme = KcexColors) {
                Surface(Modifier.fillMaxSize()) {
                    ConfigScreen(kind, cfg) { newCfg ->
                        Prefs.saveWidgetConfig(this, appWidgetId, newCfg)
                        setResult(RESULT_OK, Intent().putExtra(AppWidgetManager.EXTRA_APPWIDGET_ID, appWidgetId))
                        finish()
                    }
                }
            }
        }
    }

    @Composable
    private fun ConfigScreen(kind: Kind, cfg: WidgetConfig, onSave: (WidgetConfig) -> Unit) {
        val scope = rememberCoroutineScope()
        var symbols by remember { mutableStateOf(cfg.symbols) }
        var symbol by remember { mutableStateOf(cfg.symbol) }
        var tf by remember { mutableStateOf(cfg.timeframe) }
        var preset by remember { mutableStateOf(cfg.preset) }
        var limit by remember { mutableStateOf(cfg.limit.toString()) }
        var title by remember { mutableStateOf(cfg.title) }
        var server by remember { mutableStateOf(cfg.serverUrl) }
        var token by remember { mutableStateOf(cfg.token) }
        val appWidgetId = intent.getIntExtra(AppWidgetManager.EXTRA_APPWIDGET_ID, 0)

        Column(Modifier.fillMaxSize().padding(16.dp).verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(10.dp)) {
            Text("Widget: ${kind.name.lowercase()}", style = MaterialTheme.typography.headlineSmall, color = MaterialTheme.colorScheme.primary)
            OutlinedTextField(title, { title = it }, label = { Text("Title (optional)") }, singleLine = true, modifier = Modifier.fillMaxWidth())
            when (kind) {
                Kind.PRICES -> OutlinedTextField(symbols, { symbols = it }, label = { Text("Coins, comma separated (BTC,ETH,SOL)") },
                    modifier = Modifier.fillMaxWidth())
                Kind.COIN -> {
                    OutlinedTextField(symbol, { symbol = it }, label = { Text("Coin (BTC)") }, singleLine = true, modifier = Modifier.fillMaxWidth())
                    Text("Sparkline timeframe")
                    Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        listOf("15m", "1h", "4h", "1d").forEach { FilterChip(selected = tf == it, onClick = { tf = it }, label = { Text(it) }) }
                    }
                }
                Kind.MOVERS -> {
                    Text("Scanner preset")
                    val presets = listOf("top_movers", "gainers", "losers", "volume_leaders", "funding_extremes", "breakouts",
                        "volume_spike", "oversold", "overbought", "trend_flips", "divergences", "liquidation_moves", "new_listings", "best_setups")
                    presets.chunked(3).forEach { row ->
                        Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                            row.forEach { FilterChip(selected = preset == it, onClick = { preset = it }, label = { Text(it.replace('_', ' ')) }) }
                        }
                    }
                }
                else -> {}
            }
            if (kind != Kind.PRICES && kind != Kind.COIN) {
                OutlinedTextField(limit, { limit = it.filter { c -> c.isDigit() } }, label = { Text("Rows") }, singleLine = true,
                    modifier = Modifier.fillMaxWidth())
            }
            Text("Server override (leave empty to use the app's server)", style = MaterialTheme.typography.bodySmall)
            OutlinedTextField(server, { server = it }, label = { Text("Server URL") }, singleLine = true, modifier = Modifier.fillMaxWidth())
            OutlinedTextField(token, { token = it }, label = { Text("API token") }, singleLine = true, modifier = Modifier.fillMaxWidth())
            Button(onClick = {
                val c = WidgetConfig(serverUrl = server, token = token, symbols = symbols.uppercase().replace(" ", ""),
                    symbol = symbol.uppercase().trim(), timeframe = tf, preset = preset, limit = (limit.toIntOrNull() ?: 6).coerceIn(1, 20),
                    title = title)
                Prefs.saveWidgetConfig(this@WidgetConfigActivity, appWidgetId, c)
                scope.launch {
                    try { Updater.refreshByAppWidgetId(this@WidgetConfigActivity, appWidgetId) } catch (_: Exception) { }
                    onSave(c)
                }
            }, modifier = Modifier.fillMaxWidth()) { Text("Save widget") }
        }
    }
}
