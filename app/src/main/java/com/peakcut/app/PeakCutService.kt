package com.peakcut.app

import android.Manifest
import android.app.ActivityManager
import android.app.ForegroundServiceStartNotAllowedException
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.graphics.BitmapFactory
import android.net.wifi.WifiManager
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.PowerManager
import android.util.Log
import androidx.core.app.NotificationCompat
import androidx.core.app.ServiceCompat
import androidx.core.content.ContextCompat
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import java.io.File
import java.net.HttpURLConnection
import java.net.URL
import java.util.concurrent.atomic.AtomicBoolean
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
        private const val WAKELOCK_RENEW_INTERVAL_MS = 10 * 60 * 1000L
        private const val PREF_LAST_EXIT_TS = "last_logged_exit_ts"
        private const val SERVER_HOST = "127.0.0.1"
        private const val SERVER_PORT = 8765
        private const val HEALTH_URL = "http://$SERVER_HOST:$SERVER_PORT/healthz"
        private val serverBooting = AtomicBoolean(false)
        @Volatile
        private var serverThread: Thread? = null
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
    @Volatile
    private var isForeground = false
    private var alertSeq = 200
    private val wakeRenewHandler = Handler(Looper.getMainLooper())
    private val wakeRenewTask = object : Runnable {
        override fun run() {
            if (activeWork && !shuttingDown && isForeground) {
                acquirePowerLocks()
                wakeRenewHandler.postDelayed(this, WAKELOCK_RENEW_INTERVAL_MS)
            }
        }
    }

    override fun onCreate() {
        super.onCreate()
        instance = this
        shuttingDown = false
        createChannels()
        if (!startForegroundSafe("Starting PeakExe engine\u2026")) {
            // Avoid ForegroundServiceDidNotStartInTimeException when OS denies FGS start from background.
            Log.w("PeakCutService", "Foreground promotion denied in onCreate; stopping cleanly")
            stopSelf()
            return
        }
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
        logLatestExitInfoIfNew()
        bootPythonServer()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_EXIT) {
            performFullExit()
            return START_NOT_STICKY
        }
        if (shuttingDown) return START_NOT_STICKY
        if (intent == null || (flags and START_FLAG_REDELIVERY) != 0 || (flags and START_FLAG_RETRY) != 0) {
            logLifecycleEvent(
                "warn",
                "sticky_restart",
                "restarted",
                "START_STICKY restart (intentNull=${intent == null}, flags=$flags, startId=$startId)"
            )
        }
        if (!isForeground && !startForegroundSafe("Starting PeakExe engine\u2026")) {
            Log.w("PeakCutService", "Foreground promotion denied in onStartCommand; stopping without sticky restart")
            stopSelf(startId)
            return START_NOT_STICKY
        }
        if (!started) {
            acquirePowerLocks()
            bootPythonServer()
        } else if (activeWork) {
            acquirePowerLocks()
        }
        return if (isForeground) START_STICKY else START_NOT_STICKY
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

    private fun startForegroundSafe(text: String): Boolean {
        val fgType = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC
        } else 0
        return try {
            ServiceCompat.startForeground(this, NOTIF_ID, buildBgNotification(text), fgType)
            isForeground = true
            true
        } catch (e: Exception) {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S && e is ForegroundServiceStartNotAllowedException) {
                Log.w("PeakCutService", "startForeground blocked by OS (FGS not allowed): ${e.message}")
            } else if (e is SecurityException || e is IllegalStateException) {
                Log.w("PeakCutService", "startForeground rejected: ${e.javaClass.simpleName}: ${e.message}")
            } else {
                Log.e("PeakCutService", "Unexpected startForeground failure: ${e.javaClass.simpleName}: ${e.message}", e)
            }
            isForeground = false
            false
        }
    }

    private fun canPostNotifications(): Boolean {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            return ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) ==
                PackageManager.PERMISSION_GRANTED
        }
        return true
    }

    private fun safeNotify(id: Int, notification: Notification) {
        if (!canPostNotifications()) return
        try {
            val nm = getSystemService(NotificationManager::class.java) ?: return
            nm.notify(id, notification)
        } catch (_: SecurityException) {
            Log.w("PeakCutService", "Notification blocked (SecurityException) for id=$id")
        } catch (_: Exception) {}
    }

    private fun handleFgsTimeout(startId: Int) {
        activeWork = false
        isForeground = false
        releasePowerLocks()
        logLifecycleEvent(
            "warn",
            "fgs_timeout",
            "timeout",
            "dataSync timeout startId=$startId api=${Build.VERSION.SDK_INT}",
            flushNow = true
        )
        safeNotify(NOTIF_ID, buildBgNotification("Paused at system time limit \u2014 reopen PeakExe to resume"))
        try {
            stopSelf(startId)
        } catch (_: Exception) {}
    }

    override fun onTimeout(startId: Int) {
        // Android 14+ foreground-service timeout guard: release locks and stop cleanly instead of crashing.
        handleFgsTimeout(startId)
        super.onTimeout(startId)
    }

    // Android 15 (API 35) 6h dataSync foreground-service timeout callback.
    // Intentionally omits `override` while compileSdk = 34; ART dispatches it on API 35+.
    // Add `override` and `super.onTimeout(startId, fgsType)` when bumping compileSdk to 35.
    @Suppress("unused")
    fun onTimeout(startId: Int, fgsType: Int) {
        Log.w("PeakCutService", "onTimeout(startId=$startId, fgsType=$fgsType) — stopping cleanly")
        handleFgsTimeout(startId)
    }

    override fun onDestroy() {
        isForeground = false
        stopWakeRenewLoop()
        releasePowerLocks()
        instance = null
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null

    private fun isIdleStatus(text: String): Boolean {
        val t = text.trim().lowercase()
        if (t.contains("picking up") || t.contains("resuming") || t.contains("where it stopped")) {
            return false
        }
        return t.contains("is ready") ||
            t.contains("startup error") ||
            t == "stopped" ||
            t.startsWith("stopped by") ||
            t.contains("engine stopped") ||
            t == "idle" ||
            t.startsWith("idle")
    }

    private fun startWakeRenewLoop() {
        wakeRenewHandler.removeCallbacks(wakeRenewTask)
        if (activeWork && !shuttingDown && isForeground) {
            wakeRenewHandler.postDelayed(wakeRenewTask, WAKELOCK_RENEW_INTERVAL_MS)
        }
    }

    private fun stopWakeRenewLoop() {
        wakeRenewHandler.removeCallbacks(wakeRenewTask)
    }

    private fun acquirePowerLocks() {
        if (shuttingDown) return
        try {
            wakeLock?.acquire(WAKELOCK_TIMEOUT_MS)
        } catch (_: Exception) {}
        try {
            wifiLock?.let { if (!it.isHeld) it.acquire() }
        } catch (_: Exception) {}
    }

    private fun releasePowerLocks() {
        stopWakeRenewLoop()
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
                val prefs = getSharedPreferences("peakexe_prefs", MODE_PRIVATE)
                if (prefs.getBoolean("ota_boot_pending", false) || prefs.getInt("ota_boot_fails", 0) > 0) {
                    prefs.edit().putBoolean("ota_boot_pending", false).putInt("ota_boot_fails", 0).apply()
                    logOtaEvent("info", "boot_confirmed", "ok", "OTA v${prefs.getString("ota_version", "")} booted cleanly", flushNow = true)
                }
                try { flushOtaLogs(Python.getInstance()) } catch (_: Exception) {}
                try { flushDiagLogs(Python.getInstance()) } catch (_: Exception) {}
            } catch (_: Exception) {}
        } else {
            acquirePowerLocks()
            startWakeRenewLoop()
        }
        safeNotify(NOTIF_ID, buildBgNotification(text))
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
        safeNotify(200 + (jobId.hashCode() and 0xFF), builder.build())
    }

    fun deviceInfo(): String {
        return "Android ${Build.VERSION.RELEASE} (API ${Build.VERSION.SDK_INT}) \u00B7 ${Build.MANUFACTURER} ${Build.MODEL}"
    }

    private fun isLocalServerHealthy(timeoutMs: Int = 800): Boolean {
        var conn: HttpURLConnection? = null
        return try {
            conn = (URL(HEALTH_URL).openConnection() as HttpURLConnection).apply {
                requestMethod = "GET"
                connectTimeout = timeoutMs
                readTimeout = timeoutMs
                useCaches = false
            }
            conn.responseCode == 200
        } catch (_: Exception) {
            false
        } finally {
            try { conn?.disconnect() } catch (_: Exception) {}
        }
    }

    private fun bootPythonServer() {
        val existing = serverThread
        if (existing != null && existing.isAlive) {
            started = true
            Log.i("PeakCutService", "PeakExeServer thread already running; skipping duplicate boot")
            return
        }
        if (!serverBooting.compareAndSet(false, true)) {
            started = true
            Log.i("PeakCutService", "Server boot already in progress; skipping duplicate boot")
            return
        }
        started = true
        val worker = thread(name = "PeakExeServer", isDaemon = true) {
            try {
                // On rapid open/close/open, the previous in-process server may already be healthy.
                if (isLocalServerHealthy()) {
                    Log.i("PeakCutService", "Local server already healthy on port $SERVER_PORT; reusing")
                    updateStatus("PeakExe is ready")
                    return@thread
                }

                File(filesDir, "boot_error.txt").delete()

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
                if (!verStamp.exists() || verStamp.readText() != targetVer || !File(webDir, "index.html").exists() || !File(webDir, "brand/favicon.svg").exists() || !File(libDir, "library.json").exists()) {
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
                android.system.Os.setenv("PEAKCUT_ANDROID", "1", true)
                android.system.Os.setenv("PEAKCUT_DATA", File(filesDir, "data").absolutePath, true)
                android.system.Os.setenv("PEAKCUT_WEB_DIR", File(filesDir, "web").absolutePath, true)
                android.system.Os.setenv("PEAKCUT_FONTS_DIR", File(filesDir, "fonts").absolutePath, true)
                android.system.Os.setenv("PEAKCUT_LIBRARY_DIR", File(filesDir, "library").absolutePath, true)
                android.system.Os.setenv("PEAKCUT_CACHE_DIR", cacheDir.absolutePath, true)
                android.system.Os.setenv("PEAKEXE_VERSION", "${pkgInfo.versionName}-android", true)
                prepareOtaSysPath(py)
                flushDiagLogs(py)
                val entry = py.getModule("studio.android_entry")
                entry.callAttr(
                    "start",
                    applicationContext,
                    filesDir.absolutePath,
                    cacheDir.absolutePath
                )
            } catch (t: Throwable) {
                if (isLocalServerHealthy()) {
                    Log.w("PeakCutService", "Ignoring transient boot error because local server is healthy: ${t.message}")
                    updateStatus("PeakExe is ready")
                } else {
                    File(filesDir, "boot_error.txt").writeText(t.stackTraceToString())
                    updateStatus("PeakExe startup error: ${t.message ?: t.javaClass.simpleName}")
                }
            } finally {
                serverThread = null
                serverBooting.set(false)
                started = false
            }
        }
        serverThread = worker
    }

    private val pendingOtaLogs = mutableListOf<Triple<String, String, String>>()
    private val pendingDiagLogs = mutableListOf<Triple<String, String, String>>()

    private fun exitReasonName(reason: Int): String = when (reason) {
        1 -> "EXIT_SELF"
        2 -> "SIGNALED"
        3 -> "LOW_MEMORY"
        4 -> "APP_CRASH"
        5 -> "APP_CRASH_NATIVE"
        6 -> "ANR"
        7 -> "INITIALIZATION_FAILURE"
        8 -> "PERMISSION_CHANGE"
        9 -> "EXCESSIVE_RESOURCE_USAGE"
        10 -> "USER_REQUESTED"
        11 -> "USER_STOPPED"
        12 -> "DEPENDENCY_DIED"
        13 -> "OTHER"
        else -> "UNKNOWN($reason)"
    }

    private fun logLatestExitInfoIfNew() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.R) return
        try {
            val am = getSystemService(ActivityManager::class.java) ?: return
            val reasons = am.getHistoricalProcessExitReasons(packageName, 0, 5)
            val latest = reasons.maxByOrNull { it.timestamp } ?: return
            val prefs = getSharedPreferences("peakexe_prefs", MODE_PRIVATE)
            val lastLoggedTs = prefs.getLong(PREF_LAST_EXIT_TS, 0L)
            if (latest.timestamp <= lastLoggedTs) return
            prefs.edit().putLong(PREF_LAST_EXIT_TS, latest.timestamp).apply()
            val desc = (latest.description ?: "").replace('\n', ' ').take(240)
            val memInfo = ActivityManager.MemoryInfo()
            am.getMemoryInfo(memInfo)
            val totalMemGB = String.format(java.util.Locale.US, "%.1f", memInfo.totalMem / (1024.0 * 1024.0 * 1024.0))
            val pm = getSystemService(PowerManager::class.java)
            val ignoringBatteryOpt = try { pm?.isIgnoringBatteryOptimizations(packageName) ?: false } catch (_: Exception) { false }
            val msg = "reason=${exitReasonName(latest.reason)}(${latest.reason}) status=${latest.status} " +
                "importance=${latest.importance} pssKB=${latest.pss} rssKB=${latest.rss} " +
                "device=${Build.MANUFACTURER} ${Build.MODEL} sdk=${Build.VERSION.SDK_INT} " +
                "totalMemGB=$totalMemGB ignoringBatteryOpt=$ignoringBatteryOpt " +
                "ts=${latest.timestamp} desc=$desc"
            logLifecycleEvent("warn", "last_exit_info", "recorded", msg)
        } catch (e: Exception) {
            Log.w("PeakCutService", "Failed to read ApplicationExitInfo: ${e.message}")
        }
    }

    fun logLifecycleEvent(level: String, op: String, status: String, msg: String = "", flushNow: Boolean = false) {
        when (level) {
            "error" -> Log.e("PeakCutService", "[$level] $op ($status): $msg")
            "warn" -> Log.w("PeakCutService", "[$level] $op ($status): $msg")
            else -> Log.i("PeakCutService", "[$level] $op ($status): $msg")
        }
        try {
            if (flushNow || Python.isStarted()) {
                Python.getInstance().getModule("studio.pxlog").callAttr(
                    "log", level, "lifecycle", op, status,
                    com.chaquo.python.Kwarg("error_msg", msg)
                )
                return
            }
        } catch (_: Exception) {}
        synchronized(pendingDiagLogs) {
            if (pendingDiagLogs.size >= 20) pendingDiagLogs.removeAt(0)
            pendingDiagLogs.add(Triple(level, op, "$status|$msg"))
        }
    }

    private fun flushDiagLogs(py: Python) {
        val snapshot = synchronized(pendingDiagLogs) {
            if (pendingDiagLogs.isEmpty()) return
            pendingDiagLogs.toList().also { pendingDiagLogs.clear() }
        }
        val px = try { py.getModule("studio.pxlog") } catch (_: Exception) {
            synchronized(pendingDiagLogs) { pendingDiagLogs.addAll(0, snapshot) }
            return
        }
        for ((lvl, op, sm) in snapshot) {
            val parts = sm.split("|", limit = 2)
            val st = parts.getOrNull(0) ?: "ok"
            val msg = parts.getOrNull(1) ?: ""
            try {
                px.callAttr("log", lvl, "lifecycle", op, st, com.chaquo.python.Kwarg("error_msg", msg))
            } catch (_: Exception) {}
        }
    }

    private fun logOtaEvent(level: String, op: String, status: String, msg: String = "", flushNow: Boolean = false) {
        android.util.Log.i("PeakExeOTA", "[$level] $op ($status): $msg")
        if (flushNow) {
            try {
                Python.getInstance().getModule("studio.pxlog").callAttr(
                    "log", level, "ota", op, status,
                    com.chaquo.python.Kwarg("error_msg", msg)
                )
            } catch (_: Exception) {}
        } else {
            pendingOtaLogs.add(Triple(level, op, "$status|$msg"))
        }
    }

    private fun flushOtaLogs(py: Python) {
        if (pendingOtaLogs.isEmpty()) return
        val px = try { py.getModule("studio.pxlog") } catch (_: Exception) { return }
        for ((lvl, op, sm) in pendingOtaLogs) {
            val parts = sm.split("|", limit = 2)
            val st = parts.getOrNull(0) ?: "ok"
            val msg = parts.getOrNull(1) ?: ""
            try {
                px.callAttr("log", lvl, "ota", op, st, com.chaquo.python.Kwarg("error_msg", msg))
            } catch (_: Exception) {}
        }
        pendingOtaLogs.clear()
    }

    private fun prepareOtaSysPath(py: Python) {
        try {
            val prefs = getSharedPreferences("peakexe_prefs", MODE_PRIVATE)
            val otaDir = File(filesDir, "ota")
            val metaFile = File(otaDir, "ota_meta.json")
            if (!otaDir.isDirectory || !metaFile.isFile) {
                if (prefs.getString("ota_version", "").orEmpty().isNotEmpty()) {
                    prefs.edit().remove("ota_version").remove("ota_boot_fails").putBoolean("ota_boot_pending", false).apply()
                    logOtaEvent("warn", "boot_missing_dir", "cleared", "ota dir or meta missing; cleared stale ota_version")
                }
                return
            }
            val fails = prefs.getInt("ota_boot_fails", 0)
            if (prefs.getBoolean("ota_boot_pending", false)) {
                val nextFails = fails + 1
                if (nextFails >= 2) {
                    otaDir.deleteRecursively()
                    prefs.edit().putBoolean("ota_boot_pending", false).putInt("ota_boot_fails", 0).remove("ota_version").apply()
                    logOtaEvent("error", "boot_rollback", "rolled_back", "Rolled back OTA after $nextFails failed boots")
                    return
                }
                prefs.edit().putInt("ota_boot_fails", nextFails).apply()
                logOtaEvent("warn", "boot_retry", "warn", "Previous OTA boot did not mark ready (attempt $nextFails/2)")
            }
            val info = packageManager.getPackageInfo(packageName, 0)
            val curCode = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) info.longVersionCode else @Suppress("DEPRECATION") info.versionCode.toLong()
            val meta = org.json.JSONObject(metaFile.readText())
            val baseCode = meta.optLong("baseVersionCode", -1L)
            val otaVer = meta.optString("otaVersion", "")
            if (baseCode > 0 && baseCode != curCode) {
                otaDir.deleteRecursively()
                prefs.edit().remove("ota_version").putBoolean("ota_boot_pending", false).putInt("ota_boot_fails", 0).apply()
                val reason = if (baseCode < curCode) "boot_cleared_newer_apk" else "boot_cleared_version_mismatch"
                logOtaEvent("info", reason, "ok", "Cleared stale OTA $otaVer (baseCode=$baseCode != curCode=$curCode)")
                return
            }
            if (File(otaDir, "studio").isDirectory) {
                prefs.edit().putBoolean("ota_boot_pending", true).putString("ota_version", otaVer).apply()
                py.getModule("sys").get("path")?.callAttr("insert", 0, otaDir.absolutePath)
                val otaWeb = File(otaDir, "web")
                if (File(otaWeb, "index.html").isFile) {
                    android.system.Os.setenv("PEAKCUT_OTA_WEB", otaWeb.absolutePath, true)
                }
                logOtaEvent("info", "boot_load_ota", "ok", "Loaded OTA v$otaVer from ${otaDir.absolutePath} (baseCode=$baseCode, web=${File(otaWeb, "index.html").isFile})")
            } else {
                logOtaEvent("warn", "boot_no_studio", "warn", "OTA dir exists without studio/: ${otaDir.absolutePath}")
            }
        } catch (e: Exception) {
            logOtaEvent("error", "boot_exception", "failed", e.message ?: e.javaClass.simpleName)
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
