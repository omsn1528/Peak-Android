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

    @JvmStatic
    fun run(args: Array<String>): Map<String, Any> {
        val session = FFmpegKit.executeWithArguments(args)
        val rc = session.returnCode
        val ok = ReturnCode.isSuccess(rc)
        val out = session.output ?: ""
        return mapOf(
            "ok" to ok,
            "code" to (rc?.value ?: -1),
            "output" to if (out.length > 2000) out.takeLast(2000) else out
        )
    }

    @JvmStatic
    fun probe(path: String): Map<String, Any> {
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
