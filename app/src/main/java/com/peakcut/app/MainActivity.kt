package com.peakcut.app

import android.Manifest
import android.annotation.SuppressLint
import android.app.ForegroundServiceStartNotAllowedException
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.ClipData
import android.content.ClipboardManager
import android.content.ComponentCallbacks2
import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageInstaller
import android.content.pm.PackageManager
import android.graphics.Color
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Environment
import android.os.PowerManager
import android.provider.MediaStore
import android.provider.Settings
import android.system.ErrnoException
import android.system.OsConstants
import android.util.TypedValue
import android.view.Gravity
import android.view.ViewGroup
import android.widget.Button
import android.widget.LinearLayout
import android.widget.TextView
import org.json.JSONObject
import android.webkit.CookieManager
import android.webkit.JavascriptInterface
import android.webkit.RenderProcessGoneDetail
import android.webkit.URLUtil
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Toast
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import androidx.core.content.FileProvider
import java.io.File
import java.net.HttpURLConnection
import java.net.URL
import java.security.MessageDigest
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.concurrent.thread

class MainActivity : AppCompatActivity() {
    companion object {
        @Volatile
        private var currentRef: java.lang.ref.WeakReference<MainActivity>? = null
        @Volatile
        private var lastRenderCrashAt = 0L
        @Volatile
        private var renderCrashCount = 0

        fun finishAndExit() {
            val act = currentRef?.get() ?: return
            act.runOnUiThread {
                try {
                    if (act::webView.isInitialized) {
                        act.webView.stopLoading()
                        act.webView.loadUrl("about:blank")
                        act.webView.destroy()
                    }
                } catch (_: Exception) {}
                try {
                    act.finishAndRemoveTask()
                } catch (_: Exception) {
                    act.finish()
                }
            }
        }
    }

    private lateinit var webView: WebView
    private var fileCallback: ValueCallback<Array<Uri>>? = null
    private var pendingShareUrl: String? = null
    private var pendingShareVideo: Uri? = null
    @Volatile
    private var waitingForServer = false
    private var pendingUpdateApk: File? = null
    @Volatile
    private var updatingApk = false
    private val apkDownloadCancelled = AtomicBoolean(false)

    private val installPermLauncher = registerForActivityResult(ActivityResultContracts.StartActivityForResult()) {
        val apk = pendingUpdateApk
        if (apk != null && apk.exists() && canRequestPackageInstalls()) {
            pendingUpdateApk = null
            launchApkInstaller(apk)
        }
    }

    private val filePicker = registerForActivityResult(ActivityResultContracts.GetMultipleContents()) { uris ->
        fileCallback?.onReceiveValue(uris.toTypedArray())
        fileCallback = null
    }

    private val mediaPermLauncher = registerForActivityResult(ActivityResultContracts.RequestPermission()) {
        localVideoPicker.launch(arrayOf("video/*"))
    }

    private val localVideoPicker = registerForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        if (uri == null) {
            emitLocalVideoPicked(org.json.JSONObject().put("ok", false).put("cancelled", true))
            return@registerForActivityResult
        }
        try {
            contentResolver.takePersistableUriPermission(uri, Intent.FLAG_GRANT_READ_URI_PERMISSION)
        } catch (_: Exception) {}
        val resolved = resolveReadableVideoPath(uri)
        val displayName = queryDisplayName(uri)
        if (resolved != null) {
            val f = File(resolved)
            emitLocalVideoPicked(
                org.json.JSONObject()
                    .put("ok", true)
                    .put("path", f.absolutePath)
                    .put("name", displayName.ifBlank { f.name })
                    .put("size", f.length())
                    .put("staged", false)
            )
        } else {
            // Scoped storage blocked direct POSIX path access: stage directly from the granted URI
            // on a background thread so upload always succeeds without bouncing back to a blocked JS file click.
            val safeName = displayName.ifBlank { "video.mp4" }.replace(Regex("[^a-zA-Z0-9._-]"), "_").takeLast(90)
            emitLocalVideoPicked(org.json.JSONObject().put("ok", false).put("loading", true).put("name", safeName))
            thread(name = "PeakExeStageVideo", isDaemon = true) {
                var dst: File? = null
                try {
                    val stageDir = File(cacheDir, "picked_videos").apply { mkdirs() }
                    val target = File(stageDir, "${System.currentTimeMillis()}_$safeName")
                    dst = target
                    contentResolver.openInputStream(uri)?.use { inp ->
                        target.outputStream().buffered(256 * 1024).use { out -> inp.copyTo(out, 256 * 1024) }
                    } ?: throw RuntimeException("Could not open selected video.")
                    if (!target.isFile || target.length() < 1024L) {
                        target.delete()
                        throw RuntimeException("Selected video appears empty or unreadable.")
                    }
                    emitLocalVideoPicked(
                        org.json.JSONObject()
                            .put("ok", true)
                            .put("path", target.absolutePath)
                            .put("name", displayName.ifBlank { safeName })
                            .put("size", target.length())
                            .put("staged", true)
                    )
                } catch (e: Exception) {
                    try { dst?.delete() } catch (_: Exception) {}
                    android.util.Log.e("PeakExeUpload", "Stage video failed: ${e.message}", e)
                    emitLocalVideoPicked(
                        org.json.JSONObject()
                            .put("ok", false)
                            .put("error", formatIoError(e, "Could not read selected video."))
                    )
                }
            }
        }
    }

    private fun queryDisplayName(uri: Uri): String {
        return try {
            contentResolver.query(uri, arrayOf(android.provider.OpenableColumns.DISPLAY_NAME), null, null, null)?.use { c ->
                if (c.moveToFirst()) c.getString(0) ?: "" else ""
            } ?: ""
        } catch (_: Exception) { "" }
    }

    private fun resolveReadableVideoPath(uri: Uri): String? {
        if (uri.scheme.equals("file", ignoreCase = true)) {
            val p = uri.path ?: return null
            val f = File(p)
            return if (f.isFile && f.canRead()) f.absolutePath else null
        }
        // 1) ExternalStorageProvider primary:/path
        try {
            if (uri.authority == "com.android.externalstorage.documents" && android.provider.DocumentsContract.isDocumentUri(this, uri)) {
                val docId = android.provider.DocumentsContract.getDocumentId(uri)
                val parts = docId.split(":", limit = 2)
                if (parts.size == 2 && parts[0].equals("primary", ignoreCase = true)) {
                    val f = File("/storage/emulated/0", parts[1])
                    if (f.isFile && f.canRead()) return f.absolutePath
                }
            }
        } catch (_: Exception) {}
        // 2) DownloadsProvider raw:/path or numeric public_downloads id
        try {
            if (uri.authority == "com.android.providers.downloads.documents" && android.provider.DocumentsContract.isDocumentUri(this, uri)) {
                val docId = android.provider.DocumentsContract.getDocumentId(uri)
                if (docId.startsWith("raw:")) {
                    val f = File(docId.removePrefix("raw:"))
                    if (f.isFile && f.canRead()) return f.absolutePath
                } else {
                    val idLong = docId.removePrefix("msf:").toLongOrNull()
                    if (idLong != null) {
                        val contentUri = android.content.ContentUris.withAppendedId(
                            Uri.parse("content://downloads/public_downloads"), idLong
                        )
                        contentResolver.query(contentUri, arrayOf(android.provider.MediaStore.Video.Media.DATA), null, null, null)?.use { c ->
                            if (c.moveToFirst()) {
                                val idx = c.getColumnIndex(android.provider.MediaStore.Video.Media.DATA)
                                if (idx >= 0) {
                                    val p = c.getString(idx)
                                    if (!p.isNullOrBlank()) {
                                        val f = File(p)
                                        if (f.isFile && f.canRead()) return f.absolutePath
                                    }
                                }
                            }
                        }
                    }
                }
            }
        } catch (_: Exception) {}
        // 3) MediaDocumentsProvider video:<id> (Gallery / Photos picker)
        try {
            if (uri.authority == "com.android.providers.media.documents" && android.provider.DocumentsContract.isDocumentUri(this, uri)) {
                val docId = android.provider.DocumentsContract.getDocumentId(uri)
                val parts = docId.split(":", limit = 2)
                if (parts.size == 2 && parts[0].equals("video", ignoreCase = true)) {
                    val idLong = parts[1].toLongOrNull()
                    if (idLong != null) {
                        contentResolver.query(
                            android.provider.MediaStore.Video.Media.EXTERNAL_CONTENT_URI,
                            arrayOf(android.provider.MediaStore.Video.Media.DATA),
                            "${android.provider.MediaStore.Video.Media._ID}=?",
                            arrayOf(idLong.toString()),
                            null
                        )?.use { c ->
                            if (c.moveToFirst()) {
                                val idx = c.getColumnIndex(android.provider.MediaStore.Video.Media.DATA)
                                if (idx >= 0) {
                                    val p = c.getString(idx)
                                    if (!p.isNullOrBlank()) {
                                        val f = File(p)
                                        if (f.isFile && f.canRead()) return f.absolutePath
                                    }
                                }
                            }
                        }
                    }
                }
            }
        } catch (_: Exception) {}
        // 4) MediaStore _data column fallback
        try {
            contentResolver.query(uri, arrayOf(android.provider.MediaStore.Video.Media.DATA), null, null, null)?.use { c ->
                if (c.moveToFirst()) {
                    val idx = c.getColumnIndex(android.provider.MediaStore.Video.Media.DATA)
                    if (idx >= 0) {
                        val p = c.getString(idx)
                        if (!p.isNullOrBlank()) {
                            val f = File(p)
                            if (f.isFile && f.canRead()) return f.absolutePath
                        }
                    }
                }
            }
        } catch (_: Exception) {}
        return null
    }

    private fun emitLocalVideoPicked(payload: org.json.JSONObject) {
        val js = "window.__peakexeLocalVideoPicked && window.__peakexeLocalVideoPicked(${payload});"
        runOnUiThread {
            if (::webView.isInitialized) webView.evaluateJavascript(js, null)
        }
    }

    inner class AndroidAppBridge {
        @JavascriptInterface
        fun pickLocalVideo() {
            runOnUiThread {
                val perm = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                    Manifest.permission.READ_MEDIA_VIDEO
                } else {
                    Manifest.permission.READ_EXTERNAL_STORAGE
                }
                if (ContextCompat.checkSelfPermission(this@MainActivity, perm) != PackageManager.PERMISSION_GRANTED) {
                    mediaPermLauncher.launch(perm)
                } else {
                    localVideoPicker.launch(arrayOf("video/*"))
                }
            }
        }

        @JavascriptInterface
        fun copyText(text: String) {
            runOnUiThread {
                val cm = getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                cm.setPrimaryClip(ClipData.newPlainText("PeakExe", text))
            }
        }

        @JavascriptInterface
        fun getDeviceInfo(): String {
            return "Android ${Build.VERSION.RELEASE} (API ${Build.VERSION.SDK_INT}) · ${Build.MANUFACTURER} ${Build.MODEL}"
        }

        @JavascriptInterface
        fun openTelegram(usernameOrUrl: String) {
            runOnUiThread {
                val user = usernameOrUrl.trim()
                    .removePrefix("https://t.me/")
                    .removePrefix("http://t.me/")
                    .removePrefix("tg://resolve?domain=")
                    .removePrefix("@")
                    .substringBefore("?")
                    .substringBefore("/")
                val tgPackages = listOf(
                    "org.telegram.messenger",
                    "org.telegram.messenger.web",
                    "org.thunder.kgram",
                    "org.telegram.plus",
                    "tw.nekomimi.nekogram"
                )
                val tgUri = Uri.parse("tg://resolve?domain=$user")
                for (pkg in tgPackages) {
                    try {
                        val intent = Intent(Intent.ACTION_VIEW, tgUri).apply {
                            setPackage(pkg)
                            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                        }
                        startActivity(intent)
                        return@runOnUiThread
                    } catch (_: Exception) {}
                }
                try {
                    startActivity(Intent(Intent.ACTION_VIEW, tgUri).apply {
                        addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                    })
                    return@runOnUiThread
                } catch (_: Exception) {}
                try {
                    startActivity(Intent(Intent.ACTION_VIEW, Uri.parse("https://t.me/$user")).apply {
                        addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                    })
                } catch (_: Exception) {
                    Toast.makeText(this@MainActivity, "Telegram app not found. Message @$user on Telegram.", Toast.LENGTH_LONG).show()
                }
            }
        }

        @JavascriptInterface
        fun openExternalUrl(url: String) {
            val trimmed = url.trim()
            if (trimmed.startsWith("https://t.me/", ignoreCase = true) || trimmed.startsWith("tg://", ignoreCase = true)) {
                openTelegram(trimmed)
                return
            }
            runOnUiThread {
                try {
                    startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(trimmed)))
                } catch (_: Exception) {
                    Toast.makeText(this@MainActivity, "Could not open browser.", Toast.LENGTH_SHORT).show()
                }
            }
        }

        @JavascriptInterface
        fun openInBrowser(url: String) {
            val trimmed = url.trim()
            runOnUiThread {
                try {
                    val uri = Uri.parse(trimmed)
                    val target = Intent(Intent.ACTION_VIEW, uri).apply {
                        addCategory(Intent.CATEGORY_BROWSABLE)
                    }
                    // Force a real browser package so Android never hijacks OAuth links into the Instagram/Facebook app.
                    val probe = Intent(Intent.ACTION_VIEW, Uri.parse("https://example.com")).apply {
                        addCategory(Intent.CATEGORY_BROWSABLE)
                    }
                    val resolved = packageManager.resolveActivity(probe, 0)?.activityInfo?.packageName
                    if (!resolved.isNullOrBlank() && resolved != "android") {
                        target.setPackage(resolved)
                    }
                    startActivity(target)
                } catch (_: Exception) {
                    try {
                        startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(trimmed)))
                    } catch (_: Exception) {
                        Toast.makeText(this@MainActivity, "Could not open browser.", Toast.LENGTH_SHORT).show()
                    }
                }
            }
        }

        @JavascriptInterface
        fun isIgnoringBatteryOptimizations(): Boolean {
            if (Build.VERSION.SDK_INT < Build.VERSION_CODES.M) return true
            val pm = getSystemService(Context.POWER_SERVICE) as PowerManager
            return pm.isIgnoringBatteryOptimizations(packageName)
        }

        @JavascriptInterface
        fun requestIgnoreBatteryOptimizations() {
            if (Build.VERSION.SDK_INT < Build.VERSION_CODES.M) return
            runOnUiThread {
                try {
                    val intent = Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS).apply {
                        data = Uri.parse("package:$packageName")
                    }
                    startActivity(intent)
                } catch (_: Exception) {
                    openAppBatterySettings()
                }
            }
        }

        @JavascriptInterface
        fun openAppBatterySettings() {
            runOnUiThread {
                try {
                    val intent = Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS).apply {
                        data = Uri.parse("package:$packageName")
                    }
                    startActivity(intent)
                } catch (_: Exception) {
                    try {
                        startActivity(Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS))
                    } catch (_: Exception) {}
                }
            }
        }

        @JavascriptInterface
        fun canRequestPackageInstalls(): Boolean {
            return this@MainActivity.canRequestPackageInstalls()
        }

        @JavascriptInterface
        fun getAppVersionInfo(): String {
            return try {
                val flags = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
                    PackageManager.GET_SIGNING_CERTIFICATES
                } else {
                    @Suppress("DEPRECATION")
                    PackageManager.GET_SIGNATURES
                }
                val info = packageManager.getPackageInfo(packageName, flags)
                val vCode = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) info.longVersionCode else {
                    @Suppress("DEPRECATION")
                    info.versionCode.toLong()
                }
                val buildDate = try { getString(R.string.build_date) } catch (_: Exception) { "" }
                JSONObject().apply {
                    put("versionCode", vCode)
                    put("versionName", info.versionName ?: "")
                    put("buildDate", buildDate)
                    put("certSha256", getInstalledCertSha256())
                    put("canInstall", this@MainActivity.canRequestPackageInstalls())
                }.toString()
            } catch (_: Exception) {
                "{}"
            }
        }

        @JavascriptInterface
        fun cancelApkUpdate() {
            apkDownloadCancelled.set(true)
        }

        @JavascriptInterface
        fun openInstallPermissionSettings() {
            if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
            runOnUiThread {
                try {
                    val intent = Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES).apply {
                        data = Uri.parse("package:$packageName")
                    }
                    installPermLauncher.launch(intent)
                } catch (_: Exception) {
                    Toast.makeText(this@MainActivity, "Open Settings -> Install unknown apps -> Allow PeakExe", Toast.LENGTH_LONG).show()
                }
            }
        }

        @JavascriptInterface
        fun downloadAndInstallApk(apkUrl: String, fileName: String) {
            downloadAndInstallApk(apkUrl, fileName, "")
        }

        @JavascriptInterface
        fun downloadAndInstallApk(apkUrl: String, fileName: String, expectedSha256: String) {
            if (!apkUrl.startsWith("https://")) {
                emitUpdateProgress("error", 0, 0, 0, "Invalid update download URL.")
                return
            }
            if (updatingApk) return
            updatingApk = true
            apkDownloadCancelled.set(false)
            emitUpdateProgress("starting", 0, 0, 0, "Connecting to GitHub...")
            thread(name = "PeakExeUpdater", isDaemon = true) {
                var tmpFile: File? = null
                try {
                    val updatesDir = File(cacheDir, "updates").apply { mkdirs() }
                    val cutoff24h = System.currentTimeMillis() - 24L * 60L * 60L * 1000L
                    updatesDir.listFiles()?.forEach { f ->
                        if (f.name.endsWith(".tmp") || f.name.endsWith(".part") ||
                            (f.name.endsWith(".apk") && f.lastModified() < cutoff24h)
                        ) {
                            f.delete()
                        }
                    }
                    val safeName = if (fileName.endsWith(".apk")) fileName.replace(Regex("[^A-Za-z0-9._-]"), "_") else "PeakExe-update.apk"
                    val outFile = File(updatesDir, safeName)
                    val wantShaPre = expectedSha256.trim().lowercase().replace(Regex("[^a-f0-9]"), "")
                    if (outFile.isFile && outFile.length() > 50 * 1024 && outFile.lastModified() >= cutoff24h) {
                        val shaMatch = if (wantShaPre.length == 64) {
                            val d = MessageDigest.getInstance("SHA-256")
                            outFile.inputStream().use { inp ->
                                val b = ByteArray(256 * 1024)
                                var r = inp.read(b)
                                while (r > 0) { d.update(b, 0, r); r = inp.read(b) }
                            }
                            d.digest().joinToString("") { "%02x".format(it) } == wantShaPre
                        } else true
                        if (shaMatch) {
                            val savedPath = saveApkToDownloads(outFile, safeName)
                            lastDownloadedApkPath = savedPath
                            emitUpdateProgress("ready", 100, outFile.length(), outFile.length(), "Using cached APK · Opening installer...", savedPath)
                            runOnUiThread {
                                if (canRequestPackageInstalls()) {
                                    pendingUpdateApk = null
                                    launchApkInstaller(outFile)
                                } else {
                                    pendingUpdateApk = outFile
                                    emitUpdateProgress("needs_permission", 100, outFile.length(), outFile.length(), "Allow 'Install unknown apps' to finish.", savedPath)
                                    openInstallPermissionSettings()
                                }
                            }
                            return@thread
                        } else {
                            outFile.delete()
                        }
                    }
                    tmpFile = File(updatesDir, "download.tmp")

                    var currentUrl = apkUrl
                    var conn: HttpURLConnection? = null
                    var hops = 0
                    while (hops < 8) {
                        if (apkDownloadCancelled.get()) throw InterruptedException("Cancelled")
                        val c = (URL(currentUrl).openConnection() as HttpURLConnection).apply {
                            instanceFollowRedirects = false
                            useCaches = false
                            connectTimeout = 8000
                            readTimeout = 20000
                            setRequestProperty("Cache-Control", "no-cache")
                            setRequestProperty("Accept-Encoding", "identity")
                            setRequestProperty("Connection", "keep-alive")
                            setRequestProperty("User-Agent", "PeakExe-Android-Updater")
                            setRequestProperty("Accept", "application/octet-stream,application/vnd.android.package-archive,*/*")
                        }
                        val code = c.responseCode
                        if (code == 301 || code == 302 || code == 303 || code == 307 || code == 308) {
                            val loc = c.getHeaderField("Location") ?: break
                            c.disconnect()
                            val nextUrl = URL(URL(currentUrl), loc).toString()
                            if (!nextUrl.startsWith("https://")) throw RuntimeException("Insecure redirect blocked")
                            currentUrl = nextUrl
                            hops++
                            continue
                        }
                        conn = c
                        break
                    }
                    val activeConn = conn ?: throw RuntimeException("Too many redirects")
                    val code = activeConn.responseCode
                    if (code !in 200..299) {
                        activeConn.disconnect()
                        throw RuntimeException("Download failed (HTTP $code)")
                    }
                    val total = activeConn.contentLengthLong.coerceAtLeast(0L)
                    var downloaded = 0L
                    var lastReport = 0L
                    val digest = MessageDigest.getInstance("SHA-256")
                    val magic = ByteArray(4)
                    var magicCount = 0
                    val ioBufSize = 256 * 1024
                    java.io.BufferedInputStream(activeConn.inputStream, ioBufSize).use { inp ->
                        java.io.BufferedOutputStream(tmpFile!!.outputStream(), ioBufSize).use { out ->
                            val buf = ByteArray(ioBufSize)
                            while (true) {
                                if (apkDownloadCancelled.get()) {
                                    throw InterruptedException("Cancelled")
                                }
                                val n = inp.read(buf)
                                if (n <= 0) break
                                if (magicCount < 4) {
                                    val copyLen = minOf(4 - magicCount, n)
                                    System.arraycopy(buf, 0, magic, magicCount, copyLen)
                                    magicCount += copyLen
                                }
                                digest.update(buf, 0, n)
                                out.write(buf, 0, n)
                                downloaded += n
                                val now = System.currentTimeMillis()
                                if (now - lastReport >= 150L || (total > 0 && downloaded >= total)) {
                                    lastReport = now
                                    val pct = if (total > 0) ((downloaded * 100L) / total).toInt().coerceIn(0, 100) else -1
                                    emitUpdateProgress("downloading", pct, downloaded, total, "")
                                }
                            }
                            out.flush()
                        }
                    }
                    activeConn.disconnect()
                    if (apkDownloadCancelled.get()) throw InterruptedException("Cancelled")
                    if (downloaded < 50 * 1024) {
                        throw RuntimeException("Downloaded APK is too small or incomplete ($downloaded bytes).")
                    }
                    if (total > 0 && downloaded != total) {
                        throw RuntimeException("Downloaded APK is incomplete ($downloaded / $total bytes). Please retry.")
                    }
                    if (magicCount < 4 || magic[0] != 0x50.toByte() || magic[1] != 0x4B.toByte() || magic[2] != 0x03.toByte() || magic[3] != 0x04.toByte()) {
                        throw RuntimeException("Downloaded file is not a valid APK package.")
                    }
                    val gotSha = digest.digest().joinToString("") { "%02x".format(it) }
                    val wantSha = expectedSha256.trim().lowercase().replace(Regex("[^a-f0-9]"), "")
                    if (wantSha.length == 64 && gotSha != wantSha) {
                        throw RuntimeException("APK security checksum mismatch. Please retry.")
                    }
                    if (outFile.exists()) outFile.delete()
                    if (!tmpFile!!.renameTo(outFile)) {
                        tmpFile!!.copyTo(outFile, overwrite = true)
                        tmpFile!!.delete()
                    }
                    outFile.setLastModified(System.currentTimeMillis())
                    val savedPath = saveApkToDownloads(outFile, safeName)
                    lastDownloadedApkPath = savedPath
                    val readyMsg = "Saved to $savedPath · Opening installer..."
                    emitUpdateProgress("ready", 100, downloaded, if (total > 0) total else downloaded, readyMsg, savedPath)
                    runOnUiThread {
                        if (canRequestPackageInstalls()) {
                            pendingUpdateApk = null
                            launchApkInstaller(outFile)
                        } else {
                            pendingUpdateApk = outFile
                            emitUpdateProgress("needs_permission", 100, downloaded, if (total > 0) total else downloaded, "Allow 'Install unknown apps' to finish.", savedPath)
                            Toast.makeText(
                                this@MainActivity,
                                "Allow 'Install unknown apps' for PeakExe to install the update",
                                Toast.LENGTH_LONG
                            ).show()
                            openInstallPermissionSettings()
                        }
                    }
                } catch (_: InterruptedException) {
                    tmpFile?.delete()
                    emitUpdateProgress("cancelled", 0, 0, 0, "Download cancelled.")
                } catch (e: Exception) {
                    tmpFile?.delete()
                    emitUpdateProgress("error", 0, 0, 0, formatIoError(e, e.javaClass.simpleName))
                } finally {
                    updatingApk = false
                }
            }
        }

        @JavascriptInterface
        fun downloadAndApplyOta(otaUrl: String, expectedSha256: String, otaVersion: String) {
            if (updatingApk) return
            if (!otaUrl.startsWith("https://")) {
                emitUpdateProgress("error", 0, 0, 0, "Invalid OTA URL.")
                return
            }
            val wantSha = expectedSha256.trim().lowercase().replace(Regex("[^a-f0-9]"), "")
            if (wantSha.length != 64) {
                emitUpdateProgress("error", 0, 0, 0, "Missing OTA security checksum.")
                return
            }
            updatingApk = true
            apkDownloadCancelled.set(false)
            emitUpdateProgress("downloading", 0, 0, 0, "Downloading quick patch…")
            thread(name = "PeakExeOtaDownload", isDaemon = true) {
                val tmpZip = File(cacheDir, "ota_patch.zip.part")
                val otaTmp = File(filesDir, "ota_tmp")
                var curConn: HttpURLConnection? = null
                try {
                    curConn = (URL(otaUrl).openConnection() as HttpURLConnection).apply {
                        connectTimeout = 15000
                        readTimeout = 30000
                        instanceFollowRedirects = false
                        setRequestProperty("User-Agent", "PeakExe-Android")
                    }
                    var redirects = 0
                    while (curConn!!.responseCode in 300..399 && redirects < 5) {
                        val loc = curConn!!.getHeaderField("Location") ?: break
                        curConn!!.disconnect()
                        curConn = null
                        if (!loc.startsWith("https://")) throw RuntimeException("Blocked non-HTTPS redirect")
                        curConn = (URL(loc).openConnection() as HttpURLConnection).apply {
                            connectTimeout = 15000
                            readTimeout = 30000
                            instanceFollowRedirects = false
                            setRequestProperty("User-Agent", "PeakExe-Android")
                        }
                        redirects++
                    }
                    val activeConn = curConn ?: throw RuntimeException("Redirect failed")
                    if (activeConn.responseCode !in 200..299) {
                        throw RuntimeException("Patch download failed (HTTP ${activeConn.responseCode})")
                    }
                    val total = activeConn.contentLengthLong
                    val digest = java.security.MessageDigest.getInstance("SHA-256")
                    var downloaded = 0L
                    activeConn.inputStream.use { inp ->
                        tmpZip.outputStream().use { out ->
                            val buf = ByteArray(16 * 1024)
                            while (true) {
                                if (apkDownloadCancelled.get()) throw InterruptedException()
                                val n = inp.read(buf)
                                if (n <= 0) break
                                out.write(buf, 0, n)
                                digest.update(buf, 0, n)
                                downloaded += n
                                val pct = if (total > 0) ((downloaded * 100) / total).toInt().coerceIn(0, 99) else -1
                                emitUpdateProgress("downloading", pct, downloaded, total, "")
                            }
                        }
                    }
                    if (total > 0 && downloaded != total) {
                        throw RuntimeException("Incomplete patch download ($downloaded / $total bytes).")
                    }
                    val gotSha = digest.digest().joinToString("") { "%02x".format(it) }
                    if (gotSha != wantSha) {
                        throw RuntimeException("Patch checksum mismatch.")
                    }
                    if (otaTmp.exists()) otaTmp.deleteRecursively()
                    otaTmp.mkdirs()
                    val canonBase = otaTmp.canonicalPath + File.separator
                    var extracted = 0
                    java.util.zip.ZipInputStream(tmpZip.inputStream().buffered()).use { zis ->
                        while (true) {
                            val entry = zis.nextEntry ?: break
                            if (!entry.isDirectory) {
                                val norm = entry.name.replace('\\', '/').trimStart('/')
                                if ((norm.startsWith("studio/") && norm.endsWith(".py")) || norm.startsWith("web/")) {
                                    val dst = File(otaTmp, norm)
                                    if (!dst.canonicalPath.startsWith(canonBase)) {
                                        throw RuntimeException("Blocked invalid path in patch.")
                                    }
                                    dst.parentFile?.mkdirs()
                                    dst.outputStream().use { out -> zis.copyTo(out) }
                                    extracted++
                                }
                            }
                            zis.closeEntry()
                        }
                    }
                    if (extracted == 0) {
                        throw RuntimeException("Patch archive contained no valid files.")
                    }
                    val info = packageManager.getPackageInfo(packageName, 0)
                    val curCode = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) info.longVersionCode else @Suppress("DEPRECATION") info.versionCode.toLong()
                    File(otaTmp, "ota_meta.json").writeText(
                        org.json.JSONObject()
                            .put("baseVersionCode", curCode)
                            .put("otaVersion", otaVersion)
                            .toString()
                    )
                    val otaDir = File(filesDir, "ota")
                    if (otaDir.exists()) otaDir.deleteRecursively()
                    if (!otaTmp.renameTo(otaDir)) {
                        otaTmp.copyRecursively(otaDir, overwrite = true)
                        otaTmp.deleteRecursively()
                    }
                    getSharedPreferences("peakexe_prefs", Context.MODE_PRIVATE).edit()
                        .putBoolean("ota_boot_pending", false)
                        .putInt("ota_boot_fails", 0)
                        .putString("ota_version", otaVersion)
                        .apply()
                    runOnUiThread { try { webView.clearCache(true) } catch (_: Exception) {} }
                    android.util.Log.i("PeakExeOTA", "Applied OTA v$otaVersion ($extracted files, $downloaded bytes, sha=$gotSha)")
                    try {
                        com.chaquo.python.Python.getInstance().getModule("studio.pxlog")
                            .callAttr("log", "info", "ota", "apply_ok", "ok",
                                com.chaquo.python.Kwarg("error_msg", "Applied OTA v$otaVersion ($extracted files, $downloaded bytes)"))
                    } catch (_: Exception) {}
                    emitUpdateProgress("ota_ready", 100, downloaded, downloaded, "Patch v$otaVersion applied — tap Restart to launch.")
                } catch (_: InterruptedException) {
                    emitUpdateProgress("cancelled", 0, 0, 0, "Patch cancelled.")
                } catch (e: Exception) {
                    android.util.Log.e("PeakExeOTA", "OTA apply failed: ${e.message}", e)
                    try {
                        com.chaquo.python.Python.getInstance().getModule("studio.pxlog")
                            .callAttr("log", "error", "ota", "apply_failed", "failed",
                                com.chaquo.python.Kwarg("error_msg", e.message ?: e.javaClass.simpleName))
                    } catch (_: Exception) {}
                    if (otaTmp.exists()) otaTmp.deleteRecursively()
                    emitUpdateProgress("error", 0, 0, 0, formatIoError(e, e.javaClass.simpleName))
                } finally {
                    try { curConn?.disconnect() } catch (_: Exception) {}
                    tmpZip.delete()
                    updatingApk = false
                }
            }
        }

        @JavascriptInterface
        fun restartApp() {
            runOnUiThread {
                try {
                    if (com.chaquo.python.Python.isStarted()) {
                        com.chaquo.python.Python.getInstance()
                            .getModule("studio.storage")
                            .callAttr("invalidate_caches")
                    }
                } catch (_: Exception) {}
                try {
                    if (this@MainActivity::webView.isInitialized) {
                        webView.clearCache(true)
                    }
                } catch (_: Exception) {}
                try {
                    stopService(Intent(this@MainActivity, PeakCutService::class.java))
                } catch (_: Exception) {}
                val launch = packageManager.getLaunchIntentForPackage(packageName)?.apply {
                    addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP)
                }
                if (launch != null) {
                    try {
                        startActivity(launch)
                        finishAffinity()
                        return@runOnUiThread
                    } catch (e: Exception) {
                        android.util.Log.w("PeakExeRestart", "Direct restart failed: ${e.message}")
                    }
                }
                try {
                    recreate()
                } catch (_: Exception) {
                    finish()
                }
            }
        }

        @JavascriptInterface
        fun shareToInstagram(mediaUrl: String, captionText: String) {
            runOnUiThread {
                if (captionText.isNotBlank()) {
                    val cm = getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                    cm.setPrimaryClip(ClipData.newPlainText("Instagram Caption", captionText))
                }
                Toast.makeText(this@MainActivity, "Preparing Reel & copied caption…", Toast.LENGTH_SHORT).show()
            }
            thread(isDaemon = true) {
                var outFile: File? = null
                var conn: HttpURLConnection? = null
                try {
                    val fullUrl = if (mediaUrl.startsWith("http")) mediaUrl else "http://127.0.0.1:8765$mediaUrl"
                    val shareDir = File(cacheDir, "share").apply { mkdirs() }
                    val target = File(shareDir, "peakexe_reel_${System.currentTimeMillis()}.mp4")
                    outFile = target
                    // Clean older temporary share files
                    shareDir.listFiles()?.forEach { f ->
                        if (System.currentTimeMillis() - f.lastModified() > 3600_000L) f.delete()
                    }
                    conn = (URL(fullUrl).openConnection() as HttpURLConnection).apply {
                        connectTimeout = 10000
                        readTimeout = 60000
                    }
                    if (conn.responseCode !in 200..299) {
                        throw RuntimeException("HTTP ${conn.responseCode}")
                    }
                    conn.inputStream.use { inp ->
                        target.outputStream().use { out -> inp.copyTo(out) }
                    }
                    val uri = FileProvider.getUriForFile(
                        this@MainActivity,
                        "${packageName}.fileprovider",
                        target
                    )
                    runOnUiThread {
                        val sendIntent = Intent(Intent.ACTION_SEND).apply {
                            type = "video/mp4"
                            putExtra(Intent.EXTRA_STREAM, uri)
                            if (captionText.isNotBlank()) putExtra(Intent.EXTRA_TEXT, captionText)
                            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                        }
                        try {
                            packageManager.getPackageInfo("com.instagram.android", 0)
                            val igIntent = Intent(sendIntent).apply { setPackage("com.instagram.android") }
                            startActivity(igIntent)
                        } catch (_: Exception) {
                            startActivity(Intent.createChooser(sendIntent, "Share Reel to Instagram"))
                        }
                    }
                } catch (e: Exception) {
                    try { outFile?.delete() } catch (_: Exception) {}
                    runOnUiThread {
                        Toast.makeText(
                            this@MainActivity,
                            "Share failed: ${formatIoError(e, e.javaClass.simpleName)}",
                            Toast.LENGTH_LONG
                        ).show()
                    }
                } finally {
                    try { conn?.disconnect() } catch (_: Exception) {}
                }
            }
        }
    }

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        currentRef = java.lang.ref.WeakReference(this)
        requestAppPermissions()
        startPeakCutService()
        notifyIfAppUpdated()
        extractShareIntent(intent)

        try {
            webView = WebView(this).apply {
            setBackgroundColor(Color.parseColor("#FAF8F5"))
            val cacheCleared = try {
                val pInfo = packageManager.getPackageInfo(packageName, 0)
                val vCode = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) pInfo.longVersionCode else @Suppress("DEPRECATION") pInfo.versionCode.toLong()
                val prefs = getSharedPreferences("peakexe_prefs", Context.MODE_PRIVATE)
                val appliedOta = prefs.getString("ota_version", "") ?: ""
                val cacheKey = "${vCode}_${appliedOta}"
                val lastKey = prefs.getString("last_cache_clear_key", "") ?: ""
                val lastCode = prefs.getLong("last_cache_clear_code", -1L)
                if (lastCode != vCode || lastKey != cacheKey) {
                    prefs.edit()
                        .putLong("last_cache_clear_code", vCode)
                        .putString("last_cache_clear_key", cacheKey)
                        .apply()
                    true
                } else false
            } catch (_: Exception) { false }
            clearCache(cacheCleared)
            settings.javaScriptEnabled = true
            settings.domStorageEnabled = true
            settings.allowFileAccess = true
            settings.mediaPlaybackRequiresUserGesture = false
            addJavascriptInterface(AndroidAppBridge(), "PeakExeAndroid")

            setDownloadListener { url, _, contentDisposition, mimeType, _ ->
                handleWebDownload(url, contentDisposition, mimeType)
            }

            webViewClient = object : WebViewClient() {
                override fun shouldOverrideUrlLoading(view: WebView?, request: WebResourceRequest?): Boolean {
                    val u = request?.url?.toString() ?: return false
                    if (u.startsWith("http://127.0.0.1:8765") && !u.contains("/oauth/")) return false
                    try {
                        startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(u)))
                    } catch (_: Exception) {}
                    return true
                }

                override fun onPageFinished(view: WebView?, url: String?) {
                    pendingShareUrl?.let { shared ->
                        pendingShareUrl = null
                        val escaped = shared.replace("\\", "\\\\").replace("'", "\\'")
                        view?.evaluateJavascript(
                            "window.__peakcutShare && window.__peakcutShare('$escaped');",
                            null
                        )
                    }
                    if (url != null && url.startsWith("http://127.0.0.1:8765")) {
                        pendingShareVideo?.let { uri ->
                            pendingShareVideo = null
                            uploadSharedVideo(uri)
                        }
                    }
                }

                override fun onReceivedError(
                    view: WebView?,
                    request: WebResourceRequest?,
                    error: WebResourceError?
                ) {
                    val u = request?.url?.toString() ?: ""
                    if (request?.isForMainFrame == true && u.startsWith("http://127.0.0.1:8765") && !isFinishing && !isDestroyed) {
                        showBootScreen()
                        waitAndLoad()
                    }
                }

                override fun onRenderProcessGone(
                    view: WebView?,
                    detail: RenderProcessGoneDetail?
                ): Boolean {
                    val now = System.currentTimeMillis()
                    if (now - lastRenderCrashAt < 10_000L) {
                        renderCrashCount++
                    } else {
                        renderCrashCount = 1
                    }
                    lastRenderCrashAt = now
                    val didCrash = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) detail?.didCrash() else null
                    val prio = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) detail?.rendererPriorityAtExit() else null
                    val diagMsg = "didCrash=$didCrash prio=$prio count=$renderCrashCount finishing=$isFinishing destroyed=$isDestroyed"
                    android.util.Log.e("PeakExeWebView", "onRenderProcessGone: $diagMsg")
                    logLifecycleEvent("error", "webview_render_gone", "crashed", diagMsg)
                    try {
                        val dead = view ?: if (this@MainActivity::webView.isInitialized) this@MainActivity.webView else null
                        if (dead != null) {
                            (dead.parent as? ViewGroup)?.removeView(dead)
                            dead.stopLoading()
                            dead.destroy()
                        }
                    } catch (_: Exception) {}
                    if (!isFinishing && !isDestroyed) {
                        if (renderCrashCount <= 2) {
                            runOnUiThread {
                                if (!isFinishing && !isDestroyed) {
                                    try {
                                        recreate()
                                    } catch (_: Exception) {}
                                }
                            }
                        } else {
                            logLifecycleEvent("error", "webview_render_halted", "paused", "Stopped auto-recreate after $renderCrashCount rapid crashes")
                            runOnUiThread {
                                Toast.makeText(
                                    this@MainActivity,
                                    "PeakExe UI paused due to low memory. Tap the app icon after closing background apps.",
                                    Toast.LENGTH_LONG
                                ).show()
                            }
                        }
                    }
                    return true
                }
            }
            webChromeClient = object : WebChromeClient() {
                override fun onShowFileChooser(
                    webView: WebView?,
                    filePathCallback: ValueCallback<Array<Uri>>?,
                    fileChooserParams: FileChooserParams?
                ): Boolean {
                    fileCallback?.onReceiveValue(null)
                    fileCallback = filePathCallback
                    val accepts = (fileChooserParams?.acceptTypes?.joinToString(",") ?: "").lowercase()
                    val mime = when {
                        accepts.contains("zip") -> "application/zip"
                        accepts.contains("audio") && !accepts.contains("video") -> "audio/*"
                        accepts.contains("video") -> "video/*"
                        accepts.contains("image") -> "image/*"
                        else -> "*/*"
                    }
                    filePicker.launch(mime)
                    return true
                }
            }
        }
        } catch (t: Throwable) {
            android.util.Log.e("PeakExeWebView", "WebView initialization failed", t)
            showWebViewFallback(t)
            return
        }
        setContentView(webView)
        showBootScreen()
        waitAndLoad()
    }

    private fun showWebViewFallback(cause: Throwable) {
        val pad = TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP, 24f, resources.displayMetrics).toInt()
        val gap = TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP, 12f, resources.displayMetrics).toInt()
        val layout = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER
            setBackgroundColor(Color.parseColor("#FAF8F5"))
            setPadding(pad, pad, pad, pad)
        }
        val title = TextView(this).apply {
            text = "Android System WebView unavailable"
            textSize = 20f
            setTextColor(Color.parseColor("#111111"))
            gravity = Gravity.CENTER
        }
        val detail = TextView(this).apply {
            text = "PeakExe needs Android System WebView to display the studio UI. It may be updating, disabled, or missing. (${cause.javaClass.simpleName})"
            textSize = 14f
            setTextColor(Color.parseColor("#555555"))
            gravity = Gravity.CENTER
            setPadding(0, gap, 0, gap * 2)
        }
        val openStoreBtn = Button(this).apply {
            text = "Open System WebView in Play Store"
            setOnClickListener {
                try {
                    startActivity(Intent(Intent.ACTION_VIEW, Uri.parse("market://details?id=com.google.android.webview")))
                } catch (_: Exception) {
                    try {
                        startActivity(Intent(Intent.ACTION_VIEW, Uri.parse("https://play.google.com/store/apps/details?id=com.google.android.webview")))
                    } catch (_: Exception) {
                        Toast.makeText(this@MainActivity, "Please update Android System WebView in Settings.", Toast.LENGTH_LONG).show()
                    }
                }
            }
        }
        val retryBtn = Button(this).apply {
            text = "Retry"
            setOnClickListener { recreate() }
        }
        layout.addView(title)
        layout.addView(detail)
        layout.addView(openStoreBtn)
        layout.addView(retryBtn)
        setContentView(layout)
    }

    private fun isNoSpaceError(t: Throwable): Boolean {
        var cur: Throwable? = t
        while (cur != null) {
            if (cur is ErrnoException && cur.errno == OsConstants.ENOSPC) return true
            val msg = cur.message?.lowercase().orEmpty()
            if (msg.contains("enospc") || msg.contains("no space left") || msg.contains("not enough space")) {
                return true
            }
            cur = cur.cause
        }
        return false
    }

    private fun formatIoError(t: Throwable, fallback: String): String {
        return if (isNoSpaceError(t)) {
            "Not enough storage space. Free up some space and try again."
        } else {
            t.message ?: fallback
        }
    }

    private fun showBootScreen() {
        if (!this::webView.isInitialized) return
        val verLabel = try {
            val vName = packageManager.getPackageInfo(packageName, 0).versionName?.trim()?.removePrefix("v")?.removePrefix("V") ?: ""
            val otaVer = getSharedPreferences("peakexe_prefs", Context.MODE_PRIVATE).getString("ota_version", "")?.trim()?.removePrefix("v")?.removePrefix("V") ?: ""
            val shown = if (otaVer.isNotBlank()) otaVer else vName
            if (shown.isNotBlank()) " v$shown" else ""
        } catch (_: Exception) { "" }
        val escVer = android.text.TextUtils.htmlEncode(verLabel)
        webView.loadDataWithBaseURL(
            null,
            "<html><body style='margin:0;display:flex;align-items:center;justify-content:center;height:100vh;font-family:sans-serif;background:#faf8f5;color:#111111'><div style='text-align:center;padding:24px'><h2 style='margin:0 0 6px'>Peak Exe<span style='font-size:13px;font-weight:700;opacity:0.6'>$escVer</span></h2><p style='margin:0;color:#666666;font-size:14px'>Starting engine\u2026</p></div></body></html>",
            "text/html",
            "utf-8",
            null
        )
    }

    override fun onResume() {
        super.onResume()
        val pending = pendingUpdateApk
        if (pending != null && pending.exists() && canRequestPackageInstalls()) {
            pendingUpdateApk = null
            launchApkInstaller(pending)
        }
        if (this::webView.isInitialized) {
            webView.evaluateJavascript("window.__peakexeResumed && window.__peakexeResumed();", null)
        }
    }

    private fun trimLevelName(level: Int): String = when (level) {
        ComponentCallbacks2.TRIM_MEMORY_RUNNING_MODERATE -> "RUNNING_MODERATE"
        ComponentCallbacks2.TRIM_MEMORY_RUNNING_LOW -> "RUNNING_LOW"
        ComponentCallbacks2.TRIM_MEMORY_RUNNING_CRITICAL -> "RUNNING_CRITICAL"
        ComponentCallbacks2.TRIM_MEMORY_UI_HIDDEN -> "UI_HIDDEN"
        ComponentCallbacks2.TRIM_MEMORY_BACKGROUND -> "BACKGROUND"
        ComponentCallbacks2.TRIM_MEMORY_MODERATE -> "MODERATE"
        ComponentCallbacks2.TRIM_MEMORY_COMPLETE -> "COMPLETE"
        else -> "LEVEL_$level"
    }

    private fun logLifecycleEvent(level: String, op: String, status: String, msg: String) {
        val svc = PeakCutService.instance
        if (svc != null) {
            svc.logLifecycleEvent(level, op, status, msg)
            return
        }
        when (level) {
            "error" -> android.util.Log.e("PeakExeLifecycle", "[$level] $op ($status): $msg")
            "warn" -> android.util.Log.w("PeakExeLifecycle", "[$level] $op ($status): $msg")
            else -> android.util.Log.i("PeakExeLifecycle", "[$level] $op ($status): $msg")
        }
        thread(name = "PeakExeLifecycleLog", isDaemon = true) {
            try {
                if (com.chaquo.python.Python.isStarted()) {
                    com.chaquo.python.Python.getInstance().getModule("studio.pxlog").callAttr(
                        "log", level, "lifecycle", op, status,
                        com.chaquo.python.Kwarg("error_msg", msg)
                    )
                }
            } catch (_: Exception) {}
        }
    }

    override fun onTrimMemory(level: Int) {
        super.onTrimMemory(level)
        if (level == ComponentCallbacks2.TRIM_MEMORY_RUNNING_CRITICAL ||
            level >= ComponentCallbacks2.TRIM_MEMORY_COMPLETE
        ) {
            logLifecycleEvent("warn", "trim_memory_critical", "warn", "onTrimMemory level=$level (${trimLevelName(level)})")
            releaseNonCriticalMemory(includeDisk = true)
        } else if (level == ComponentCallbacks2.TRIM_MEMORY_RUNNING_LOW) {
            android.util.Log.i("PeakExeMem", "onTrimMemory RUNNING_LOW (level=$level) — preserving WebView cache")
        }
    }

    override fun onLowMemory() {
        super.onLowMemory()
        logLifecycleEvent("warn", "low_memory", "warn", "onLowMemory triggered")
        releaseNonCriticalMemory(includeDisk = true)
    }

    private fun releaseNonCriticalMemory(includeDisk: Boolean) {
        runOnUiThread {
            try {
                if (this::webView.isInitialized) {
                    webView.clearCache(includeDisk)
                    if (includeDisk) webView.clearHistory()
                    @Suppress("DEPRECATION")
                    webView.freeMemory()
                }
            } catch (_: Exception) {}
        }
        if (includeDisk) {
            try {
                listOf("share", "shared").forEach { sub ->
                    File(cacheDir, sub).listFiles()?.forEach { f ->
                        if (f.isFile && System.currentTimeMillis() - f.lastModified() > 60_000L) {
                            f.delete()
                        }
                    }
                }
            } catch (_: Exception) {}
        }
    }

    override fun onDestroy() {
        try { unregisterReceiver(installStatusReceiver) } catch (_: Exception) {}
        if (currentRef?.get() === this) {
            currentRef = null
        }
        if (this::webView.isInitialized) {
            webView.stopLoading()
            webView.destroy()
        }
        super.onDestroy()
    }

    private fun handleWebDownload(url: String, contentDisposition: String?, mimeType: String?) {
        Toast.makeText(this, "Saving download\u2026", Toast.LENGTH_SHORT).show()
        thread(isDaemon = true) {
            var conn: HttpURLConnection? = null
            try {
                conn = (URL(url).openConnection() as HttpURLConnection).apply {
                    CookieManager.getInstance().getCookie(url)?.let { cookie ->
                        setRequestProperty("Cookie", cookie)
                    }
                    connectTimeout = 8000
                    readTimeout = 30000
                }
                val code = conn.responseCode
                if (code !in 200..299) {
                    throw RuntimeException("Server returned HTTP $code")
                }
                val cd = conn.getHeaderField("Content-Disposition") ?: contentDisposition
                val mime = (conn.contentType ?: mimeType ?: "application/octet-stream").substringBefore(';').trim()
                val guessed = URLUtil.guessFileName(url, cd, mime)
                val savedAt = java.io.BufferedInputStream(conn.inputStream, 128 * 1024).use { inp ->
                    GallerySaver.saveDownloadStream(applicationContext, inp, guessed, mime)
                }
                runOnUiThread {
                    Toast.makeText(this, "Saved to $savedAt", Toast.LENGTH_LONG).show()
                }
            } catch (e: Exception) {
                runOnUiThread {
                    Toast.makeText(
                        this,
                        "Download failed: ${formatIoError(e, e.javaClass.simpleName)}",
                        Toast.LENGTH_LONG
                    ).show()
                }
            } finally {
                try { conn?.disconnect() } catch (_: Exception) {}
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        if (intent.data?.scheme == "peakexe" && intent.data?.host == "oauth") {
            val q = (intent.data?.encodedQuery ?: "").replace("\\", "\\\\").replace("'", "\\'")
            if (this::webView.isInitialized) {
                webView.evaluateJavascript("window.__peakexeOAuthDone && window.__peakexeOAuthDone('$q');", null)
            }
            return
        }
        extractShareIntent(intent)
        pendingShareUrl?.let { shared ->
            pendingShareUrl = null
            if (this::webView.isInitialized) {
                val escaped = shared.replace("\\", "\\\\").replace("'", "\\'")
                webView.evaluateJavascript("window.__peakcutShare && window.__peakcutShare('$escaped');", null)
            }
        }
        pendingShareVideo?.let { uri ->
            pendingShareVideo = null
            uploadSharedVideo(uri)
        }
    }

    override fun onBackPressed() {
        if (this::webView.isInitialized && webView.canGoBack()) webView.goBack()
        else super.onBackPressed()
    }

    private fun extractShareIntent(intent: Intent?) {
        if (intent?.action != Intent.ACTION_SEND) return
        val type = intent.type ?: ""
        if (type == "text/plain") {
            val txt = intent.getStringExtra(Intent.EXTRA_TEXT) ?: return
            val m = Regex("https?://\\S+").find(txt)
            if (m != null) pendingShareUrl = m.value
        } else if (type.startsWith("video/")) {
            val uri = sharedStreamUri(intent) ?: return
            pendingShareVideo = uri
        }
    }

    private fun sharedStreamUri(intent: Intent): Uri? {
        @Suppress("DEPRECATION")
        intent.getParcelableExtra<Uri>(Intent.EXTRA_STREAM)?.let { return it }
        val clip = intent.clipData ?: return null
        for (i in 0 until clip.itemCount) {
            clip.getItemAt(i).uri?.let { return it }
        }
        return null
    }

    /** Copies a video shared from another app and adds it to the local server as a new job. */
    private fun uploadSharedVideo(uri: Uri) {
        Toast.makeText(this, "Adding shared video\u2026", Toast.LENGTH_SHORT).show()
        thread(isDaemon = true) {
            var file: File? = null
            var conn: HttpURLConnection? = null
            try {
                val mime = contentResolver.getType(uri) ?: "video/mp4"
                val ext = when (mime) {
                    "video/quicktime" -> ".mov"
                    "video/webm" -> ".webm"
                    "video/x-matroska" -> ".mkv"
                    else -> ".mp4"
                }
                val dir = File(cacheDir, "shared").apply { mkdirs() }
                dir.listFiles()?.forEach { f ->
                    if (System.currentTimeMillis() - f.lastModified() > 3600_000L) f.delete()
                }
                val out = File(dir, "shared_${System.currentTimeMillis()}$ext")
                file = out
                contentResolver.openInputStream(uri)?.use { inp ->
                    out.outputStream().use { o -> inp.copyTo(o) }
                } ?: throw RuntimeException("Could not read the shared video")
                val boundary = "----PeakExe${System.currentTimeMillis()}"
                conn = (URL("http://127.0.0.1:8765/api/upload").openConnection() as HttpURLConnection).apply {
                    requestMethod = "POST"
                    doOutput = true
                    connectTimeout = 10000
                    readTimeout = 300000
                    setRequestProperty("Content-Type", "multipart/form-data; boundary=$boundary")
                    setChunkedStreamingMode(256 * 1024)
                }
                conn.outputStream.use { o ->
                    fun field(name: String, value: String) {
                        o.write("--$boundary\r\nContent-Disposition: form-data; name=\"$name\"\r\n\r\n$value\r\n".toByteArray())
                    }
                    field("options", "{}")
                    field("creator", "")
                    o.write("--$boundary\r\nContent-Disposition: form-data; name=\"file\"; filename=\"${out.name}\"\r\nContent-Type: $mime\r\n\r\n".toByteArray())
                    out.inputStream().use { it.copyTo(o) }
                    o.write("\r\n--$boundary--\r\n".toByteArray())
                }
                val code = conn.responseCode
                if (code !in 200..299) {
                    val detail = conn.errorStream?.bufferedReader()?.use { it.readText() }?.take(200) ?: ""
                    throw RuntimeException("HTTP $code $detail")
                }
                out.delete()
                runOnUiThread {
                    Toast.makeText(this, "Shared video added.", Toast.LENGTH_SHORT).show()
                    if (this::webView.isInitialized) webView.loadUrl("http://127.0.0.1:8765/app")
                }
            } catch (e: Exception) {
                try { file?.delete() } catch (_: Exception) {}
                runOnUiThread {
                    Toast.makeText(
                        this,
                        "Could not add shared video: ${formatIoError(e, e.javaClass.simpleName)}",
                        Toast.LENGTH_LONG
                    ).show()
                }
            } finally {
                try { conn?.disconnect() } catch (_: Exception) {}
            }
        }
    }

    private fun waitAndLoad() {
        if (waitingForServer) return
        waitingForServer = true
        val errFile = java.io.File(filesDir, "boot_error.txt")
        thread(isDaemon = true) {
            try {
                repeat(360) {
                    if (isFinishing || isDestroyed) return@thread
                    if (errFile.exists()) {
                        val msg = errFile.readText().take(1200).replace("<", "&lt;").replace("\n", "<br>")
                        runOnUiThread {
                            if (!isFinishing && !isDestroyed) {
                                webView.loadDataWithBaseURL(
                                    null,
                                    "<html><body style='font-family:monospace;padding:16px;background:#fff;color:#b91c1c'><h3>PeakExe Startup Error</h3><div style='font-size:12px'>$msg</div></body></html>",
                                    "text/html", "utf-8", null
                                )
                            }
                        }
                        return@thread
                    }
                    var conn: HttpURLConnection? = null
                    try {
                        conn = (URL("http://127.0.0.1:8765/healthz").openConnection() as HttpURLConnection).apply {
                            connectTimeout = 500
                            readTimeout = 500
                        }
                        if (conn.responseCode == 200) {
                            runOnUiThread {
                                if (!isFinishing && !isDestroyed) {
                                    webView.loadUrl("http://127.0.0.1:8765/app")
                                }
                            }
                            return@thread
                        }
                    } catch (_: Exception) {
                    } finally {
                        try { conn?.disconnect() } catch (_: Exception) {}
                    }
                    Thread.sleep(250)
                }
                runOnUiThread {
                    if (!isFinishing && !isDestroyed) {
                        webView.loadDataWithBaseURL(
                            null,
                            "<html><body style='font-family:sans-serif;padding:24px;background:#faf8f5;color:#111'><h3>PeakExe took too long to start</h3><p>Close and reopen the app, or check notification status.</p></body></html>",
                            "text/html", "utf-8", null
                        )
                    }
                }
            } finally {
                waitingForServer = false
            }
        }
    }

    private fun canRequestPackageInstalls(): Boolean {
        return Build.VERSION.SDK_INT < Build.VERSION_CODES.O || packageManager.canRequestPackageInstalls()
    }

    private fun getInstalledCertSha256(): String {
        return try {
            val flags = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
                PackageManager.GET_SIGNING_CERTIFICATES
            } else {
                @Suppress("DEPRECATION")
                PackageManager.GET_SIGNATURES
            }
            val info = packageManager.getPackageInfo(packageName, flags)
            val sigBytes = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
                val si = info.signingInfo
                val sigs = si?.apkContentsSigners ?: si?.signingCertificateHistory
                sigs?.firstOrNull()?.toByteArray()
            } else {
                @Suppress("DEPRECATION")
                info.signatures?.firstOrNull()?.toByteArray()
            } ?: return ""
            val md = MessageDigest.getInstance("SHA-256")
            md.digest(sigBytes).joinToString("") { "%02x".format(it) }
        } catch (_: Exception) {
            ""
        }
    }

    private val installStatusAction = "com.peakcut.app.APK_INSTALL_STATUS"

    private val installStatusReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context?, intent: Intent?) {
            val status = intent?.getIntExtra(PackageInstaller.EXTRA_STATUS, PackageInstaller.STATUS_FAILURE)
                ?: PackageInstaller.STATUS_FAILURE
            when (status) {
                PackageInstaller.STATUS_PENDING_USER_ACTION -> {
                    @Suppress("DEPRECATION")
                    val confirmIntent: Intent? = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                        intent?.getParcelableExtra(Intent.EXTRA_INTENT, Intent::class.java)
                    } else {
                        intent?.getParcelableExtra(Intent.EXTRA_INTENT)
                    }
                    if (confirmIntent != null) {
                        confirmIntent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                        try { startActivity(confirmIntent) } catch (_: Exception) {}
                    }
                }
                PackageInstaller.STATUS_SUCCESS -> {
                    Toast.makeText(this@MainActivity, "PeakExe updated!", Toast.LENGTH_SHORT).show()
                    try {
                        val info = packageManager.getPackageInfo(packageName, 0)
                        val ver = info.versionName ?: ""
                        if (ver.isNotBlank()) {
                            PeakCutService.instance?.notifyDone(
                                "PeakExe Updated",
                                "PeakExe has been updated to V$ver",
                                "app_update_ok",
                                false
                            )
                        }
                    } catch (_: Exception) {}
                }
                else -> {
                    val msg = intent?.getStringExtra(PackageInstaller.EXTRA_STATUS_MESSAGE) ?: "App not installed (code $status)"
                    if (msg.contains("VERIFICATION_FAILURE", ignoreCase = true) && lastDownloadedApkPath.isNotEmpty()) {
                        val f = File(lastDownloadedApkPath)
                        if (f.exists() && f.length() > 1024 * 1024) {
                            launchSystemApkInstaller(f)
                            return
                        }
                    }
                    val savedNote = if (lastDownloadedApkPath.isNotEmpty()) " (APK kept at $lastDownloadedApkPath)" else ""
                    emitUpdateProgress("error", 0, 0, 0, "Install failed: $msg$savedNote", lastDownloadedApkPath)
                    Toast.makeText(this@MainActivity, "Install failed: $msg$savedNote", Toast.LENGTH_LONG).show()
                }
            }
        }
    }

    @Volatile
    private var installReceiverRegistered = false

    private fun launchApkInstaller(apkFile: File) {
        thread(name = "PeakExeSessionInstall", isDaemon = true) {
            try {
                if (!installReceiverRegistered) {
                    val filter = IntentFilter(installStatusAction)
                    ContextCompat.registerReceiver(this, installStatusReceiver, filter, ContextCompat.RECEIVER_NOT_EXPORTED)
                    installReceiverRegistered = true
                }
                val installer = packageManager.packageInstaller
                val params = PackageInstaller.SessionParams(PackageInstaller.SessionParams.MODE_FULL_INSTALL)
                params.setSize(apkFile.length())
                val sessionId = installer.createSession(params)
                installer.openSession(sessionId).use { session ->
                    session.openWrite("package", 0, apkFile.length()).use { out ->
                        apkFile.inputStream().use { inp -> inp.copyTo(out, 256 * 1024) }
                        session.fsync(out)
                    }
                    val statusIntent = Intent(installStatusAction).setPackage(packageName)
                    val piFlags = PendingIntent.FLAG_UPDATE_CURRENT or
                        (if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) PendingIntent.FLAG_MUTABLE else 0)
                    val callback = PendingIntent.getBroadcast(this, sessionId, statusIntent, piFlags)
                    session.commit(callback.intentSender)
                }
            } catch (_: Exception) {
                if (apkFile.exists()) launchSystemApkInstaller(apkFile)
            }
        }
    }

    private fun notifyIfAppUpdated() {
        thread(name = "PeakExeUpdateNotify", isDaemon = true) {
            try {
                val prefs = getSharedPreferences("peakexe_prefs", Context.MODE_PRIVATE)
                val info = packageManager.getPackageInfo(packageName, 0)
                val curCode = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) info.longVersionCode else @Suppress("DEPRECATION") info.versionCode.toLong()
                val verName = info.versionName ?: ""
                val prevCode = prefs.getLong("last_version_code", -1L)
                if (prevCode != curCode) {
                    if (prevCode > 0 && curCode > prevCode && verName.isNotBlank()) {
                        for (i in 0 until 40) {
                            val svc = PeakCutService.instance
                            if (svc != null) {
                                svc.notifyDone(
                                    "PeakExe Updated",
                                    "PeakExe has been updated to V$verName",
                                    "app_update_$curCode",
                                    false
                                )
                                prefs.edit().putLong("last_version_code", curCode).apply()
                                break
                            }
                            Thread.sleep(250)
                        }
                    } else {
                        prefs.edit().putLong("last_version_code", curCode).apply()
                    }
                }
            } catch (_: Exception) {}
        }
    }

    private fun launchSystemApkInstaller(apkFile: File) {
        runOnUiThread {
            try {
                val uri = FileProvider.getUriForFile(this, "${packageName}.fileprovider", apkFile)
                val installIntent = Intent(Intent.ACTION_VIEW).apply {
                    setDataAndType(uri, "application/vnd.android.package-archive")
                    addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK)
                }
                startActivity(installIntent)
            } catch (e: Exception) {
                Toast.makeText(
                    this,
                    "Could not launch APK installer: ${e.message ?: e.javaClass.simpleName}",
                    Toast.LENGTH_LONG
                ).show()
            }
        }
    }

    @Volatile
    private var lastDownloadedApkPath: String = ""

    private fun saveApkToDownloads(apkFile: File, fileName: String): String {
        val displaySubdir = "Downloads/PeakExe/$fileName"
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                val relPath = Environment.DIRECTORY_DOWNLOADS + "/PeakExe"
                val values = ContentValues().apply {
                    put(MediaStore.Downloads.DISPLAY_NAME, fileName)
                    put(MediaStore.Downloads.MIME_TYPE, "application/vnd.android.package-archive")
                    put(MediaStore.Downloads.RELATIVE_PATH, relPath)
                    put(MediaStore.Downloads.IS_PENDING, 1)
                }
                val resolver = contentResolver
                // Replace any previous copy with the same filename in Download/PeakExe
                try {
                    resolver.delete(
                        MediaStore.Downloads.EXTERNAL_CONTENT_URI,
                        "${MediaStore.Downloads.DISPLAY_NAME}=? AND ${MediaStore.Downloads.RELATIVE_PATH}=?",
                        arrayOf(fileName, "$relPath/")
                    )
                } catch (_: Exception) {}
                val uri = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values)
                if (uri != null) {
                    resolver.openOutputStream(uri)?.use { out ->
                        apkFile.inputStream().use { inp -> inp.copyTo(out, 256 * 1024) }
                    }
                    values.clear()
                    values.put(MediaStore.Downloads.IS_PENDING, 0)
                    resolver.update(uri, values, null, null)
                    return displaySubdir
                }
            } else {
                @Suppress("DEPRECATION")
                val dir = File(Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS), "PeakExe").apply { mkdirs() }
                val cutoff24h = System.currentTimeMillis() - 24L * 60L * 60L * 1000L
                dir.listFiles()?.forEach { f ->
                    if (f.name.endsWith(".apk") && f.lastModified() < cutoff24h) f.delete()
                }
                val dest = File(dir, fileName)
                apkFile.copyTo(dest, overwrite = true)
                dest.setLastModified(System.currentTimeMillis())
                return dest.absolutePath
            }
        } catch (_: Exception) {}
        return apkFile.absolutePath
    }

    private fun emitUpdateProgress(state: String, pct: Int, downloaded: Long, total: Long, message: String = "", savedPath: String = "") {
        val safeMsg = JSONObject.quote(message)
        val safePath = JSONObject.quote(savedPath)
        val js = "window.__peakexeUpdateProgress && window.__peakexeUpdateProgress({state:'$state',pct:$pct,downloaded:$downloaded,total:$total,message:$safeMsg,savedPath:$safePath});"
        runOnUiThread {
            if (this::webView.isInitialized && !isFinishing && !isDestroyed) {
                webView.evaluateJavascript(js, null)
            }
        }
    }

    private fun startPeakCutService() {
        val svc = Intent(this, PeakCutService::class.java)
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) startForegroundService(svc)
            else startService(svc)
        } catch (e: Exception) {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S && e is ForegroundServiceStartNotAllowedException) {
                android.util.Log.w("PeakCutService", "startForegroundService blocked by OS: ${e.message}")
            } else if (e is SecurityException || e is IllegalStateException) {
                android.util.Log.w("PeakCutService", "startService rejected: ${e.javaClass.simpleName}: ${e.message}")
            } else {
                android.util.Log.e("PeakCutService", "Failed to start PeakCutService: ${e.javaClass.simpleName}", e)
            }
        }
    }

    private fun requestAppPermissions() {
        val need = mutableListOf<String>()
        // Only request permissions that are actually required on startup.
        // Video picking uses the system picker (ACTION_GET_CONTENT) and share intents,
        // so READ_MEDIA_VIDEO is not prompted at launch.
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            if (ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED)
                need += Manifest.permission.POST_NOTIFICATIONS
        } else if (Build.VERSION.SDK_INT <= Build.VERSION_CODES.P) {
            if (ContextCompat.checkSelfPermission(this, Manifest.permission.WRITE_EXTERNAL_STORAGE) != PackageManager.PERMISSION_GRANTED)
                need += Manifest.permission.WRITE_EXTERNAL_STORAGE
        }
        if (need.isNotEmpty()) requestPermissions(need.toTypedArray(), 1)
    }
}
