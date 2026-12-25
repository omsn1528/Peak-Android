package com.peakcut.app

import android.content.ContentValues
import android.content.Context
import android.media.MediaScannerConnection
import android.os.Build
import android.os.Environment
import android.provider.MediaStore
import java.io.File
import java.io.InputStream

/**
 * Saves finished clips into Movies/PeakExe/ and user downloads into Downloads/PeakExe/.
 */
object GallerySaver {
    @JvmStatic
    fun saveClip(context: Context, srcPath: String, displayName: String): String {
        val src = File(srcPath)
        if (!src.exists()) throw IllegalArgumentException("Clip file not found: $srcPath")
        val cleanName = sanitizeName(displayName, ".mp4")

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            val values = ContentValues().apply {
                put(MediaStore.Video.Media.DISPLAY_NAME, cleanName)
                put(MediaStore.Video.Media.MIME_TYPE, "video/mp4")
                put(MediaStore.Video.Media.RELATIVE_PATH, "${Environment.DIRECTORY_MOVIES}/PeakExe")
                put(MediaStore.Video.Media.IS_PENDING, 1)
            }
            val resolver = context.contentResolver
            val uri = resolver.insert(MediaStore.Video.Media.EXTERNAL_CONTENT_URI, values)
                ?: throw IllegalStateException("Could not create MediaStore entry")
            resolver.openOutputStream(uri)?.use { out ->
                src.inputStream().use { inp -> inp.copyTo(out) }
            }
            values.clear()
            values.put(MediaStore.Video.Media.IS_PENDING, 0)
            resolver.update(uri, values, null, null)
            return uri.toString()
        } else {
            @Suppress("DEPRECATION")
            val dir = File(Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_MOVIES), "PeakExe")
            dir.mkdirs()
            val dst = uniqueFile(dir, cleanName)
            src.copyTo(dst, overwrite = true)
            MediaScannerConnection.scanFile(context, arrayOf(dst.absolutePath), arrayOf("video/mp4"), null)
            return dst.absolutePath
        }
    }

    @JvmStatic
    fun saveDownloadStream(context: Context, input: InputStream, filename: String, mimeType: String): String {
        val ext = when {
            filename.contains('.') -> "." + filename.substringAfterLast('.')
            mimeType.contains("zip") -> ".zip"
            mimeType.contains("text") -> ".txt"
            else -> ".mp4"
        }
        val cleanName = sanitizeName(filename, ext)
        val mime = mimeType.ifBlank {
            when (ext.lowercase()) {
                ".mp4" -> "video/mp4"
                ".zip" -> "application/zip"
                ".txt" -> "text/plain"
                else -> "application/octet-stream"
            }
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            val values = ContentValues().apply {
                put(MediaStore.Downloads.DISPLAY_NAME, cleanName)
                put(MediaStore.Downloads.MIME_TYPE, mime)
                put(MediaStore.Downloads.RELATIVE_PATH, "${Environment.DIRECTORY_DOWNLOADS}/PeakExe")
                put(MediaStore.Downloads.IS_PENDING, 1)
            }
            val resolver = context.contentResolver
            val uri = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values)
                ?: throw IllegalStateException("Could not create download entry")
            resolver.openOutputStream(uri)?.use { out -> input.copyTo(out) }
            values.clear()
            values.put(MediaStore.Downloads.IS_PENDING, 0)
            resolver.update(uri, values, null, null)
            return "Downloads/PeakExe/$cleanName"
        } else {
            @Suppress("DEPRECATION")
            val dir = File(Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS), "PeakExe")
            dir.mkdirs()
            val dst = uniqueFile(dir, cleanName)
            dst.outputStream().use { out -> input.copyTo(out) }
            MediaScannerConnection.scanFile(context, arrayOf(dst.absolutePath), arrayOf(mime), null)
            return dst.absolutePath
        }
    }

    private fun sanitizeName(raw: String, requiredExt: String): String {
        val base = raw.replace(Regex("[^a-zA-Z0-9._\\- ]"), "_").trim().ifBlank { "PeakExe_file" }
        return if (base.lowercase().endsWith(requiredExt.lowercase())) base else "$base$requiredExt"
    }

    private fun uniqueFile(dir: File, name: String): File {
        var f = File(dir, name)
        if (!f.exists()) return f
        val dot = name.lastIndexOf('.')
        val stem = if (dot > 0) name.substring(0, dot) else name
        val ext = if (dot > 0) name.substring(dot) else ""
        var n = 2
        while (f.exists()) {
            f = File(dir, "$stem ($n)$ext")
            n++
        }
        return f
    }
}
