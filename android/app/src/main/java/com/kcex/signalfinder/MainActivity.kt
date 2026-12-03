package com.kcex.signalfinder

import android.Manifest
import android.appwidget.AppWidgetManager
import android.content.ComponentName
import android.content.Context
import android.os.Build
import android.os.Bundle
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.unit.dp
import com.kcex.signalfinder.data.Api
import com.kcex.signalfinder.data.Prefs
import com.kcex.signalfinder.widget.AlertsReceiver
import com.kcex.signalfinder.widget.CoinReceiver
import com.kcex.signalfinder.widget.MoversReceiver
import com.kcex.signalfinder.widget.PriceListReceiver
import com.kcex.signalfinder.widget.SignalsReceiver
import com.kcex.signalfinder.work.AlertNotifier
import com.kcex.signalfinder.work.LiveUpdateService
import com.kcex.signalfinder.work.RefreshScheduler
import kotlinx.coroutines.launch

val KcexColors = darkColorScheme(primary = Color(0xFF00E39A), background = Color(0xFF101418), surface = Color(0xFF1A1F26))

class MainActivity : ComponentActivity() {
    private val notifPerm = registerForActivityResult(ActivityResultContracts.RequestPermission()) { }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        AlertNotifier.createChannel(this)
        if (Build.VERSION.SDK_INT >= 33) notifPerm.launch(Manifest.permission.POST_NOTIFICATIONS)
        RefreshScheduler.ensureScheduled(this)
        setContent { MaterialTheme(colorScheme = KcexColors) { Surface(Modifier.fillMaxSize()) { Home(this) } } }
    }
}

/** Pin a widget of this type straight onto the home screen (Android 8+ launchers that support it). */
fun pinWidget(c: Context, receiver: Class<*>) {
    val mgr = AppWidgetManager.getInstance(c)
    if (Build.VERSION.SDK_INT >= 26 && mgr.isRequestPinAppWidgetSupported) {
        mgr.requestPinAppWidget(ComponentName(c, receiver), null, null)
    } else {
        Toast.makeText(c, "Long-press your home screen → Widgets → KCEX Signals", Toast.LENGTH_LONG).show()
    }
}

@Composable
fun Home(ctx: Context) {
    val scope = rememberCoroutineScope()
    var url by remember { mutableStateOf(Prefs.serverUrl(ctx)) }
    var token by remember { mutableStateOf(Prefs.token(ctx)) }
    var status by remember { mutableStateOf("") }
    var live by remember { mutableStateOf(Prefs.liveMode(ctx)) }
    var liveSec by remember { mutableStateOf(Prefs.liveSeconds(ctx).toString()) }
    var notif by remember { mutableStateOf(Prefs.notifications(ctx)) }

    Column(Modifier.fillMaxSize().padding(16.dp).verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(10.dp)) {
        Text("KCEX Signal Finder", style = MaterialTheme.typography.headlineSmall, color = MaterialTheme.colorScheme.primary)
        Text("Read-only futures scanner · no trading · no exchange keys", style = MaterialTheme.typography.bodySmall)
        Card(Modifier.fillMaxWidth()) {
            Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("Server", style = MaterialTheme.typography.titleMedium)
                OutlinedTextField(url, { url = it }, label = { Text("Server URL (e.g. http://192.168.1.10:8080)") }, singleLine = true,
                    modifier = Modifier.fillMaxWidth())
                OutlinedTextField(token, { token = it }, label = { Text("API token") }, singleLine = true, modifier = Modifier.fillMaxWidth())
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Button(onClick = {
                        Prefs.saveServer(ctx, url, token)
                        scope.launch {
                            status = try {
                                val h = Api.global(ctx).health()
                                "✅ v${h.optString("version")} · source ${h.optString("active_source")}" +
                                    if (h.optBoolean("region_blocked")) " · KCEX region-blocked (fallback)" else ""
                            } catch (e: Exception) { "❌ ${e.message}" }
                            RefreshScheduler.refreshNow(ctx)
                        }
                    }) { Text("Save & test") }
                    OutlinedButton(onClick = { RefreshScheduler.refreshNow(ctx) }) { Text("Refresh widgets") }
                }
                if (status.isNotEmpty()) Text(status, style = MaterialTheme.typography.bodySmall)
            }
        }
        Card(Modifier.fillMaxWidth()) {
            Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                Text("Add a widget to the home screen", style = MaterialTheme.typography.titleMedium)
                Text("Each widget is resizable and has its own settings (coins, preset, timeframe, refresh).",
                    style = MaterialTheme.typography.bodySmall)
                WidgetButton("Price list (several coins)") { pinWidget(ctx, PriceListReceiver::class.java) }
                WidgetButton("Single coin – big price + sparkline") { pinWidget(ctx, CoinReceiver::class.java) }
                WidgetButton("Latest signals") { pinWidget(ctx, SignalsReceiver::class.java) }
                WidgetButton("Scanner top movers / preset") { pinWidget(ctx, MoversReceiver::class.java) }
                WidgetButton("Recent alarms") { pinWidget(ctx, AlertsReceiver::class.java) }
            }
        }
        Card(Modifier.fillMaxWidth()) {
            Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                Text("Updates", style = MaterialTheme.typography.titleMedium)
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text("Alarm notifications", Modifier.weight(1f))
                    Switch(notif, { notif = it; Prefs.setNotifications(ctx, it) })
                }
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text("Live mode (foreground, like a clock)", Modifier.weight(1f))
                    Switch(live, {
                        live = it
                        Prefs.setLive(ctx, it, liveSec.toIntOrNull() ?: 30)
                        if (it) LiveUpdateService.start(ctx) else LiveUpdateService.stop(ctx)
                    })
                }
                OutlinedTextField(liveSec, {
                    liveSec = it.filter { ch -> ch.isDigit() }
                    Prefs.setLive(ctx, live, liveSec.toIntOrNull() ?: 30)
                }, label = { Text("Live refresh seconds (10–3600)") }, singleLine = true, modifier = Modifier.fillMaxWidth())
                Text("Without live mode Android refreshes widgets every 15 min (system minimum); tap any widget to refresh it now.",
                    style = MaterialTheme.typography.bodySmall)
            }
        }
        Spacer(Modifier.height(24.dp))
    }
}

@Composable
fun WidgetButton(label: String, onClick: () -> Unit) {
    OutlinedButton(onClick = onClick, modifier = Modifier.fillMaxWidth()) { Text("＋  $label") }
}
