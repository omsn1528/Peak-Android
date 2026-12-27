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
        const val ACTION_OPEN = "com.peakcut.app.ACTION_OPEN"
        const val ACTION_EXIT = "com.peakcut.app.ACTION_EXIT"
        const val NOTIF_ID = 101
        private const val WAKELOCK_TIMEOUT_MS = 30 * 60 * 1000L
        @Volatile
        var instance: PeakCutService? = null
    }

    private var wakeLock: PowerManager.WakeLock? = null
    private var wifiLock: WifiManager.WifiLock? = null
    @Volatile
    private var started = false
    @Volatile
    private var shuttingDown = false
    @Volatile
    private var activeWork = false
    private var alertSeq = 200

    override fun onCreate() {
        super.onCreate()
        instance = this
        shuttingDown = false
        createChannels()
        val fgType = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC
        } else 0
        ServiceCompat.startForeground(this, NOTIF_ID, buildBgNotification("Starting PeakExe engine\u2026"), fgType)
        val pm = getSystemService(POWER_SERVICE) as PowerManager
        wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "PeakExe::ClipLock").apply {
            setReferenceCounted(false)
        }
        try {
            val wm = applicationContext.getSystemService(WIFI_SERVICE) as WifiManager
            @Suppress("DEPRECATION")
            val wifiMode = WifiManager.WIFI_MODE_FULL_HIGH_PERF
            wifiLock = wm.createWifiLock(wifiMode, "PeakExe::WifiLock").apply {
                setReferenceCounted(false)
            }
        } catch (_: Exception) {}
        acquirePowerLocks()
        bootPythonServer()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_EXIT) {
            performFullExit()
            return START_NOT_STICKY
        }
        if (shuttingDown) return START_NOT_STICKY
        if (!started) {
            acquirePowerLocks()
            bootPythonServer()
        } else if (activeWork) {
            acquirePowerLocks()
        }
        return START_STICKY
    }

    override fun onTaskRemoved(rootIntent: Intent?) {
        // Only keep wake locks when an active render/download job is running.
        if (activeWork && !shuttingDown) {
            acquirePowerLocks()
        } else {
            releasePowerLocks()
        }
        super.onTaskRemoved(rootIntent)
    }

    override fun onDestroy() {
        releasePowerLocks()
        instance = null
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null

    private fun isIdleStatus(text: String): Boolean {
        val t = text.lowercase()
        return t.contains("is ready") || t.contains("startup error") || t.contains("stopped") || t.contains("idle")
    }

    private fun acquirePowerLocks() {
        if (shuttingDown) return
        try {
            wakeLock?.acquire(WAKELOCK_TIMEOUT_MS)
        } catch (_: Exception) {}
        try {
            wifiLock?.acquire()
        } catch (_: Exception) {}
    }

    private fun releasePowerLocks() {
        try {
            wakeLock?.let { if (it.isHeld) it.release() }
        } catch (_: Exception) {}
        try {
            wifiLock?.let { if (it.isHeld) it.release() }
        } catch (_: Exception) {}
    }

    fun updateStatus(text: String) {
        if (shuttingDown) return
        val idle = isIdleStatus(text)
        activeWork = !idle
        if (idle) {
            releasePowerLocks()
            try {
                val prefs = getSharedPreferences("peakexe_prefs", Context.MODE_PRIVATE)
                if (prefs.getBoolean("ota_boot_pending", false)) {
                    prefs.edit().putBoolean("ota_boot_pending", false).apply()
                }
            } catch (_: Exception) {}
        } else {
            acquirePowerLocks()
        }
        val nm = getSystemService(NotificationManager::class.java)
        nm.notify(NOTIF_ID, buildBgNotification(text))
    }

    private fun performFullExit() {
        if (shuttingDown) return
        shuttingDown = true
        activeWork = false
        releasePowerLocks()
        try {
            val nm = getSystemService(NotificationManager::class.java)
            nm.cancelAll()
        } catch (_: Exception) {}
        try {
            ServiceCompat.stopForeground(this, ServiceCompat.STOP_FOREGROUND_REMOVE)
        } catch (_: Exception) {}
        try {
            MainActivity.finishAndExit()
        } catch (_: Exception) {}
        thread(name = "PeakExeShutdown", isDaemon = true) {
            try {
                if (Python.isStarted()) {
                    val py = Python.getInstance()
                    py.getModule("studio.android_entry").callAttr("stop")
                }
            } catch (_: Throwable) {}
            try {
                Thread.sleep(350L)
            } catch (_: InterruptedException) {}
            try {
                stopSelf()
            } catch (_: Exception) {}
            try {
                android.os.Process.killProcess(android.os.Process.myPid())
            } catch (_: Exception) {}
            try {
                kotlin.system.exitProcess(0)
            } catch (_: Exception) {}
        }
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
                prepareOtaSysPath(py)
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

    private fun prepareOtaSysPath(py: Python) {
        try {
            val prefs = getSharedPreferences("peakexe_prefs", Context.MODE_PRIVATE)
            val otaDir = File(filesDir, "ota")
            val metaFile = File(otaDir, "ota_meta.json")
            if (prefs.getBoolean("ota_boot_pending", false)) {
                otaDir.deleteRecursively()
                prefs.edit().putBoolean("ota_boot_pending", false).remove("ota_version").apply()
                return
            }
            if (!otaDir.isDirectory || !metaFile.isFile) return
            val info = packageManager.getPackageInfo(packageName, 0)
            val curCode = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) info.longVersionCode else @Suppress("DEPRECATION") info.versionCode.toLong()
            val meta = org.json.JSONObject(metaFile.readText())
            val baseCode = meta.optLong("baseVersionCode", -1L)
            if (baseCode in 1 until curCode) {
                otaDir.deleteRecursively()
                prefs.edit().remove("ota_version").apply()
                return
            }
            if (File(otaDir, "studio").isDirectory) {
                prefs.edit().putBoolean("ota_boot_pending", true).apply()
                py.getModule("sys").get("path")?.callAttr("insert", 0, otaDir.absolutePath)
                val otaWeb = File(otaDir, "web")
                if (File(otaWeb, "index.html").isFile) {
                    android.system.Os.setenv("PEAKCUT_OTA_WEB", otaWeb.absolutePath, true)
                }
            }
        } catch (_: Exception) {
            try { File(filesDir, "ota").deleteRecursively() } catch (_: Exception) {}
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
        val openIntent = Intent(this, MainActivity::class.java).apply {
            action = ACTION_OPEN
            flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
        }
        val openPi = PendingIntent.getActivity(
            this, 0, openIntent,
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        )
        val exitIntent = Intent(this, PeakCutService::class.java).apply {
            action = ACTION_EXIT
        }
        val exitPi = PendingIntent.getService(
            this, 1, exitIntent,
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        )
        return NotificationCompat.Builder(this, CHANNEL_BG)
            .setContentTitle("PeakExe")
            .setContentText(text)
            .setSmallIcon(R.drawable.ic_stat_peakexe)
            .setColor(0xFFFF5A1F.toInt())
            .setContentIntent(openPi)
            .setOngoing(true)
            .setSilent(true)
            .setPriority(NotificationCompat.PRIORITY_LOW)
            .setVisibility(NotificationCompat.VISIBILITY_PUBLIC)
            .addAction(0, "OPEN", openPi)
            .addAction(0, "EXIT", exitPi)
            .build()
    }
}
