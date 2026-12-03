package com.kcex.signalfinder.work

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import com.kcex.signalfinder.MainActivity
import com.kcex.signalfinder.R
import com.kcex.signalfinder.data.Api
import com.kcex.signalfinder.data.Prefs
import com.kcex.signalfinder.widget.Updater
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import java.util.concurrent.TimeUnit

/** Refreshes every widget and polls new alarms for notifications. */
class RefreshWorker(ctx: Context, params: WorkerParameters) : CoroutineWorker(ctx, params) {
    override suspend fun doWork(): Result {
        Updater.refreshAll(applicationContext)
        AlertNotifier.poll(applicationContext)
        return Result.success()
    }
}

object RefreshScheduler {
    private const val PERIODIC = "kcex_periodic_refresh"
    private const val NOW = "kcex_refresh_now"
    private val net = Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build()

    /** WorkManager's minimum periodic interval is 15 min. Faster = Live mode (foreground service). */
    fun ensureScheduled(context: Context) {
        val req = PeriodicWorkRequestBuilder<RefreshWorker>(15, TimeUnit.MINUTES).setConstraints(net).build()
        WorkManager.getInstance(context).enqueueUniquePeriodicWork(PERIODIC, ExistingPeriodicWorkPolicy.KEEP, req)
        if (Prefs.liveMode(context)) try { LiveUpdateService.start(context) } catch (_: Exception) { /* background start not allowed */ }
    }

    fun refreshNow(context: Context) {
        val req = OneTimeWorkRequestBuilder<RefreshWorker>().setConstraints(net).build()
        WorkManager.getInstance(context).enqueueUniqueWork(NOW, ExistingWorkPolicy.REPLACE, req)
    }
}

object AlertNotifier {
    const val CHANNEL = "kcex_alarms"

    fun createChannel(context: Context) {
        if (Build.VERSION.SDK_INT >= 26) {
            val ch = NotificationChannel(CHANNEL, "KCEX alarms & signals", NotificationManager.IMPORTANCE_HIGH)
            context.getSystemService(NotificationManager::class.java).createNotificationChannel(ch)
        }
    }

    /** Fetch alarms newer than the last seen id and post a notification for each. */
    suspend fun poll(context: Context) {
        if (!Prefs.notifications(context)) return
        val last = Prefs.lastEventId(context)
        val o = try { Api.global(context).alerts(if (last < 0) 0 else last, 20) } catch (_: Exception) { return }
        val newest = o.optInt("last_id", last)
        if (last < 0) { Prefs.setLastEventId(context, newest); return } // first run: don't flood
        val items = o.optJSONArray("items") ?: return
        createChannel(context)
        val nm = NotificationManagerCompat.from(context)
        val open = PendingIntent.getActivity(context, 0, Intent(context, MainActivity::class.java),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        for (i in items.length() - 1 downTo 0) {
            val a = items.getJSONObject(i)
            val id = a.optInt("id")
            if (id <= last) continue
            val n = NotificationCompat.Builder(context, CHANNEL).setSmallIcon(R.drawable.ic_stat)
                .setContentTitle(a.optString("title")).setContentText(a.optString("body"))
                .setStyle(NotificationCompat.BigTextStyle().bigText(a.optString("body")))
                .setContentIntent(open).setAutoCancel(true).setPriority(NotificationCompat.PRIORITY_HIGH).build()
            try { nm.notify(id, n) } catch (_: SecurityException) { }
        }
        if (newest > last) Prefs.setLastEventId(context, newest)
    }
}

/** Optional "Live mode": foreground service refreshing widgets every N seconds (clock-like freshness). */
class LiveUpdateService : Service() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private var job: Job? = null

    companion object {
        private const val CH = "kcex_live"
        fun start(context: Context) {
            val i = Intent(context, LiveUpdateService::class.java)
            if (Build.VERSION.SDK_INT >= 26) context.startForegroundService(i) else context.startService(i)
        }
        fun stop(context: Context) { context.stopService(Intent(context, LiveUpdateService::class.java)) }
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (Build.VERSION.SDK_INT >= 26) {
            val ch = NotificationChannel(CH, "Live widget updates", NotificationManager.IMPORTANCE_MIN)
            getSystemService(NotificationManager::class.java).createNotificationChannel(ch)
        }
        val n: Notification = NotificationCompat.Builder(this, CH).setSmallIcon(R.drawable.ic_stat)
            .setContentTitle("KCEX widgets live").setContentText("Updating every ${Prefs.liveSeconds(this)} s")
            .setOngoing(true).setPriority(NotificationCompat.PRIORITY_MIN).build()
        if (Build.VERSION.SDK_INT >= 29) startForeground(42, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC)
        else startForeground(42, n)
        if (job?.isActive != true) {
            job = scope.launch {
                while (isActive && Prefs.liveMode(this@LiveUpdateService)) {
                    try {
                        Updater.refreshAll(this@LiveUpdateService)
                        AlertNotifier.poll(this@LiveUpdateService)
                    } catch (_: Exception) { }
                    delay(Prefs.liveSeconds(this@LiveUpdateService) * 1000L)
                }
                stopSelf()
            }
        }
        return START_STICKY
    }

    override fun onDestroy() {
        job?.cancel()
        super.onDestroy()
    }
}

class BootReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action == Intent.ACTION_BOOT_COMPLETED) RefreshScheduler.ensureScheduled(context)
    }
}
