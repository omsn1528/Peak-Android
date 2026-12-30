package com.peakcut.app

import android.content.Context
import com.arthenica.ffmpegkit.FFmpegKit
import com.arthenica.ffmpegkit.FFmpegKitConfig
import com.arthenica.ffmpegkit.FFprobeKit
import com.arthenica.ffmpegkit.ReturnCode
import java.io.File

/**
 * Synchronous bridge called from Chaquopy Python worker threads to run FFmpegKit / FFprobeKit.
 */
object FFmpegBridge {
    private val ffmpegLock = Any()

    @Volatile
    private var fontDirRegistered = false

    @JvmStatic
    fun registerFonts(context: Context, fontDirPath: String) {
        if (fontDirRegistered) return
        synchronized(this) {
            if (!fontDirRegistered) {
                FFmpegKitConfig.setFontDirectory(context, fontDirPath, emptyMap())
                fontDirRegistered = true
            }
        }
    }

    private val URL_RE = Regex("""https?://\S+""")
    private val SIGNED_BLOB_RE = Regex("""(?:^|\S*[&?"'\s])(?:ui|spc|mime|vprv|rqh|svpuc|initcwndbps|lsparams|lsig|expire|bui|sig|signature|itag|clen|txp|pot)=\S*""")
    private val ERROR_LINE_RE = Regex(
        """(?i)(error|failed|forbidden|denied|invalid|not found|unable|unsupported|cannot|couldn't|no such|timeout|timed out|\b403\b|\b404\b|\b500\b|\b503\b|mediacodec|encoder|decoder|broken pipe|\beof\b|corrupt|conversion|initializ|protocol|\btls\b|\bssl\b|certificate|server returned|resource|omx|c2\.|not divisible)"""
    )

    internal fun scrubOutput(text: String): String {
        var s = URL_RE.replace(text, "[url]")
        s = SIGNED_BLOB_RE.replace(s, "[signed-url]")
        return s.replace(Regex("""(\[signed-url\]\s*)+"""), "[signed-url] ").trim()
    }

    internal fun summarizeError(raw: String, stackTrace: String? = null, maxLen: Int = 2000): String {
        val scrubbed = scrubOutput(raw)
        val lines = scrubbed.lineSequence()
            .map { it.trim() }
            .filter { it.isNotEmpty() }
            .toList()
        val dedup = ArrayList<String>(lines.size)
        for (ln in lines) {
            if (dedup.isEmpty() || dedup.last() != ln) {
                dedup.add(ln)
            }
        }
        val errLines = dedup.filter { ERROR_LINE_RE.containsMatchIn(it) && it != "[signed-url]" && it != "[url]" }
        val chosen = if (errLines.isNotEmpty()) {
            errLines.joinToString("\n")
        } else if (dedup.isNotEmpty()) {
            dedup.joinToString("\n")
        } else {
            ""
        }
        val result = when {
            chosen.isNotBlank() -> if (chosen.length > maxLen) chosen.takeLast(maxLen) else chosen
            !stackTrace.isNullOrBlank() -> scrubOutput(stackTrace).takeLast(minOf(800, maxLen))
            else -> ""
        }
        return result
    }

    @JvmStatic
    fun run(args: Array<String>): Map<String, Any> {
        synchronized(ffmpegLock) {
            try {
                val session = FFmpegKit.executeWithArguments(args)
                val rc = session.returnCode
                val ok = ReturnCode.isSuccess(rc)
                val rawOut = session.output?.takeIf { it.isNotBlank() }
                    ?: if (!ok) (session.allLogsAsString ?: "") else ""
                val out = if (ok) {
                    if (rawOut.length > 2000) rawOut.takeLast(2000) else rawOut
                } else {
                    summarizeError(rawOut, session.failStackTrace)
                }
                return mapOf(
                    "ok" to ok,
                    "code" to (rc?.value ?: -1),
                    "output" to out
                )
            } finally {
                try {
                    FFmpegKitConfig.clearSessions()
                } catch (_: Exception) {}
            }
        }
    }

    @JvmStatic
    fun probe(path: String): Map<String, Any> {
        synchronized(ffmpegLock) {
            try {
                val session = FFprobeKit.getMediaInformation(path)
                val info = session.mediaInformation
                if (info == null) {
                    return mapOf("ok" to false, "error" to (session.output ?: "ffprobe failed"))
                }
                val dur = info.duration?.toDoubleOrNull() ?: 0.0
                var width = 0
                var height = 0
                for (s in info.streams ?: emptyList()) {
                    if (s.type == "video") {
                        width = s.width?.toInt() ?: 0
                        height = s.height?.toInt() ?: 0
                        break
                    }
                }
                return mapOf(
                    "ok" to true,
                    "duration" to dur,
                    "width" to width,
                    "height" to height
                )
            } finally {
                try {
                    FFmpegKitConfig.clearSessions()
                } catch (_: Exception) {}
            }
        }
    }

    @JvmStatic
    fun mediacodecOk(cacheDir: String): Boolean {
        val testFile = File(cacheDir, "_mc_probe.mp4")
        return try {
            val args = arrayOf(
                "-y", "-loglevel", "error",
                "-f", "lavfi", "-i", "color=c=black:s=720x1280:d=0.1:r=30",
                "-c:v", "h264_mediacodec", "-pix_fmt", "yuv420p",
                testFile.absolutePath
            )
            val res = run(args)
            res["ok"] == true && testFile.exists() && testFile.length() > 100
        } catch (_: Exception) {
            false
        } finally {
            testFile.delete()
        }
    }
}
