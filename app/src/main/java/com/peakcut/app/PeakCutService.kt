package com.peakcut.app

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Intent
import android.content.pm.ServiceInfo
import android.graphics.BitmapFactory
import android.net.wifi.WifiManager
import android.os.Build
import android.os.IBinder
import android.os.PowerManager
import androidx.core.app.NotificationCompat
import androidx.core.app.ServiceCompat
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import java.io.File
import kotlin.concurrent.thread

/**
 * Keeps PeakExe's local FastAPI server + active rendering alive even when the screen is off
 * or the user switches to YouTube / another app, and posts high-priority alerts when clips finish.
 */
class PeakCutService : Service() {
    companion object {
        const val CHANNEL_BG = "peakexe_bg"
        const val CHANNEL_ALERTS = "peakexe_alerts"
        const val NOTIF_ID = 101
        @Volatile
        var instance: PeakCutService? = null
    }

    private var wakeLock: PowerManager.WakeLock? = null
    private var wifiLock: WifiManager.WifiLock? = null
    @Volatile
    private var started = false
    private var alertSeq = 200

    override fun onCreate() {
        super.onCreate()
        instance = this
        createChannels()
        val fgType = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC
        } else 0
        ServiceCompat.startForeground(this, NOTIF_ID, buildBgNotification("Starting PeakExe engine\u2026"), fgType)
        val pm = getSystemService(POWER_SERVICE) as PowerManager
        wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "PeakExe::ClipLock").apply {
            setReferenceCounted(false)
            acquire(60 * 60 * 1000L)
        }
        try {
            val wm = applicationContext.getSystemService(WIFI_SERVICE) as WifiManager
            val wifiMode = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                WifiManager.WIFI_MODE_FULL_LOW_LATENCY
            } else {
                @Suppress("DEPRECATION")
                WifiManager.WIFI_MODE_FULL_HIGH_PERF
            }
            wifiLock = wm.createWifiLock(wifiMode, "PeakExe::WifiLock").apply {
                setReferenceCounted(false)
                acquire()
            }
        } catch (_: Exception) {}
        bootPythonServer()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        renewWakeLock()
        if (!started) bootPythonServer()
        return START_STICKY
    }

    override fun onTaskRemoved(rootIntent: Intent?) {
        // Keep the foreground service alive when swiped from recents so active renders finish.
        renewWakeLock()
        super.onTaskRemoved(rootIntent)
    }

    override fun onDestroy() {
        wakeLock?.let { if (it.isHeld) it.release() }
        wifiLock?.let { try { if (it.isHeld) it.release() } catch (_: Exception) {} }
        instance = null
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null

    private fun renewWakeLock() {
        try {
            wakeLock?.acquire(60 * 60 * 1000L)
        } catch (_: Exception) {}
        try {
            if (wifiLock?.isHeld == false) wifiLock?.acquire()
        } catch (_: Exception) {}
    }

    fun updateStatus(text: String) {
        renewWakeLock()
        val nm = getSystemService(NotificationManager::class.java)
        nm.notify(NOTIF_ID, buildBgNotification(text))
    }

    fun notifyDone(title: String, body: String, jobId: String = "", isError: Boolean = false) {
        val nm = getSystemService(NotificationManager::class.java)
        val intent = Intent(this, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
            if (jobId.isNotBlank()) putExtra("peakexe_job_id", jobId)
        }
        val pi = PendingIntent.getActivity(
            this, (alertSeq++), intent,
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        )
        val largeIcon = try {
            BitmapFactory.decodeResource(resources, R.mipmap.ic_launcher)
        } catch (_: Exception) {
            null
        }
        val prefix = if (isError) "\u26A0\uFE0F " else "\u2702\uFE0F "
        val builder = NotificationCompat.Builder(this, CHANNEL_ALERTS)
            .setContentTitle(prefix + title)
            .setContentText(body)
            .setStyle(NotificationCompat.BigTextStyle().bigText(body))
            .setSmallIcon(R.drawable.ic_stat_peakexe)
            .setColor(0xFFFF5A1F.toInt())
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setCategory(NotificationCompat.CATEGORY_STATUS)
            .setAutoCancel(true)
            .setContentIntent(pi)
        if (largeIcon != null) builder.setLargeIcon(largeIcon)
        nm.notify(200 + (jobId.hashCode() and 0xFF), builder.build())
    }

    fun deviceInfo(): String {
        return "Android ${Build.VERSION.RELEASE} (API ${Build.VERSION.SDK_INT}) \u00B7 ${Build.MANUFACTURER} ${Build.MODEL}"
    }

    private fun bootPythonServer() {
        if (started) return
        started = true
        File(filesDir, "boot_error.txt").delete()
        thread(name = "PeakExeServer", isDaemon = true) {
            try {
                val verStamp = File(filesDir, ".assets_ver")
                val pkgInfo = packageManager.getPackageInfo(packageName, 0)
                val targetVer = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
                    "${pkgInfo.longVersionCode}:${pkgInfo.versionName}"
                } else {
                    @Suppress("DEPRECATION")
                    "${pkgInfo.versionCode}:${pkgInfo.versionName}"
                }
                val fontsDir = File(filesDir, "fonts")
                val webDir = File(filesDir, "web")
                val libDir = File(filesDir, "library")
                if (!verStamp.exists() || verStamp.readText() != targetVer || !File(webDir, "index.html").exists() || !File(libDir, "library.json").exists()) {
                    copyAssetDir("fonts", fontsDir)
                    copyAssetDir("web", webDir)
                    copyAssetDir("library", libDir)
                    verStamp.writeText(targetVer)
                }
                FFmpegBridge.registerFonts(applicationContext, fontsDir.absolutePath)

                if (!Python.isStarted()) {
                    Python.start(AndroidPlatform(applicationContext))
                }
                val py = Python.getInstance()
                val entry = py.getModule("studio.android_entry")
                entry.callAttr(
                    "start",
                    applicationContext,
                    filesDir.absolutePath,
                    cacheDir.absolutePath
                )
            } catch (t: Throwable) {
                File(filesDir, "boot_error.txt").writeText(t.stackTraceToString())
                updateStatus("PeakExe startup error: ${t.message ?: t.javaClass.simpleName}")
            } finally {
                started = false
            }
        }
    }

    private fun copyAssetDir(assetPath: String, targetDir: File) {
        targetDir.mkdirs()
        val items = assets.list(assetPath) ?: return
        for (name in items) {
            val childAsset = "$assetPath/$name"
            val children = assets.list(childAsset)
            if (children != null && children.isNotEmpty()) {
                copyAssetDir(childAsset, File(targetDir, name))
            } else {
                val outFile = File(targetDir, name)
                assets.open(childAsset).use { inp ->
                    outFile.outputStream().use { out -> inp.copyTo(out) }
                }
            }
        }
    }

    private fun createChannels() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val nm = getSystemService(NotificationManager::class.java)
            val bg = NotificationChannel(
                CHANNEL_BG,
                "PeakExe Engine",
                NotificationManager.IMPORTANCE_LOW
            ).apply {
                description = "Keeps PeakExe running while preparing clips"
                setShowBadge(false)
            }
            val alerts = NotificationChannel(
                CHANNEL_ALERTS,
                "Clip Alerts",
                NotificationManager.IMPORTANCE_HIGH
            ).apply {
                description = "Alerts when clips are ready or need attention"
                enableVibration(true)
            }
            nm.createNotificationChannel(bg)
            nm.createNotificationChannel(alerts)
        }
    }

    private fun buildBgNotification(text: String): Notification {
        val pi = PendingIntent.getActivity(
            this, 0, Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        )
        return NotificationCompat.Builder(this, CHANNEL_BG)
            .setContentTitle("PeakExe")
            .setContentText(text)
            .setSmallIcon(R.drawable.ic_stat_peakexe)
            .setColor(0xFFFF5A1F.toInt())
            .setContentIntent(pi)
            .setOngoing(true)
            .setSilent(true)
            .build()
    }
}
