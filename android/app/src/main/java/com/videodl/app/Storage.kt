package com.videodl.app

import android.content.ContentValues
import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.net.Uri
import android.os.Environment
import android.provider.MediaStore
import java.io.File

/** 保存到手机的「下载/WanxiangDownloader」文件夹（Android 10+ 不需要存储权限）。网盘文件在里面的「网盘」文件夹。 */
object Storage {
    const val FOLDER = "WanxiangDownloader"
    const val DANMAKU_FOLDER = "弹幕数据"
    const val SUBS_FOLDER = "字幕"          // 主文件夹里只放视频（用户要求）

    fun safeName(name: String, limit: Int = 80): String =
        name.replace('|', '｜').replace(':', '：').replace('?', '？')      // 和电脑版一致：换成全角
            .replace(Regex("[\\\\/*\"<>\\r\\n\\t]+"), " ").replace(Regex("\\s{2,}"), " ")
            .trim().trim('.').take(limit).ifBlank { "video" }

    /** content:// 地址对应的真实文件路径（App 自己保存的文件可以按路径读，上传谷歌云盘用）；找不到返回 null */
    fun pathOf(ctx: Context, uri: Uri): String? = runCatching {
        if (uri.scheme == "file") return uri.path
        ctx.contentResolver.query(uri, arrayOf(MediaStore.MediaColumns.DATA), null, null, null)?.use {
            if (it.moveToFirst()) it.getString(0) else null
        }
    }.getOrNull()?.takeIf { java.io.File(it).isFile }

    /** subfolder：在「下载/WanxiangDownloader」下再建一层（如「弹幕数据」）。 */
    /** isCancelled：大文件复制中途点了「取消」就停下，写了一半的文件删掉（抛 CancellationException） */
    fun saveToDownloads(ctx: Context, src: File, displayName: String, mime: String, subfolder: String = "",
                        isCancelled: () -> Boolean = { false }): Uri {
        val dir = "${Environment.DIRECTORY_DOWNLOADS}/$FOLDER" + if (subfolder.isNotEmpty()) "/$subfolder" else ""
        return save(ctx, MediaStore.Downloads.EXTERNAL_CONTENT_URI, dir, displayName, mime) { out ->
            copyChecked(src.inputStream(), out, isCancelled)
        }
    }

    private fun copyChecked(input: java.io.InputStream, stream: java.io.OutputStream, cancel: () -> Boolean) {
        input.use {
            val buffer = ByteArray(256 shl 10)
            var total = 0L
            while (true) {
                if (cancel()) throw java.util.concurrent.CancellationException("已取消")
                val n = it.read(buffer)
                if (n < 0) break
                stream.write(buffer, 0, n)
                total += n
            }
            if (cancel()) throw java.util.concurrent.CancellationException("已取消")
            require(total > 0L) { "未写入有效文件" }
        }
    }

    fun export(ctx: Context, src: Uri, name: String, mime: String, cancel: () -> Boolean): Uri =
        save(ctx, MediaStore.Downloads.EXTERNAL_CONTENT_URI, Environment.DIRECTORY_DOWNLOADS + "/" + FOLDER + "/导出", name, mime) { stream ->
            val input = ctx.contentResolver.openInputStream(src) ?: error("原文件无法读取")
            copyChecked(input, stream, cancel)
        }

    /** 图文帖的图片（和实况视频）存到相册：「图片/WanxiangDownloader/<标题>/」。视频走视频库（同一个文件夹，相册里一起显示）。 */
    fun saveToPictures(ctx: Context, src: File, folder: String, displayName: String, mime: String,
                       isCancelled: () -> Boolean = { false }): Uri {
        val dir = "${Environment.DIRECTORY_PICTURES}/$FOLDER" + if (folder.isNotEmpty()) "/$folder" else ""
        val collection = if (mime.startsWith("video/")) MediaStore.Video.Media.EXTERNAL_CONTENT_URI
                         else MediaStore.Images.Media.EXTERNAL_CONTENT_URI
        return save(ctx, collection, dir, displayName, mime) { out ->
            copyChecked(src.inputStream(), out, isCancelled)
        }
    }

    /** 封面存到相册（「图片/WanxiangDownloader」），统一转成 JPG，相册和各种 App 都能直接看。 */
    fun saveCover(ctx: Context, src: File, displayName: String): Uri {
        val dir = "${Environment.DIRECTORY_PICTURES}/$FOLDER"
        val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        BitmapFactory.decodeFile(src.absolutePath, bounds)
        require(bounds.outWidth > 0 && bounds.outHeight > 0) { "封面格式无法解码" }
        return save(ctx, MediaStore.Images.Media.EXTERNAL_CONTENT_URI, dir, "$displayName.jpg", "image/jpeg") { out ->
            if (bounds.outMimeType == "image/jpeg") {
                copyChecked(src.inputStream(), out) { false }
            } else {
                val options = BitmapFactory.Options()
                while (maxOf(bounds.outWidth, bounds.outHeight) / options.inSampleSize > 2560)
                    options.inSampleSize *= 2
                val bmp = BitmapFactory.decodeFile(src.absolutePath, options) ?: error("无法解码封面")
                try {
                    check(bmp.compress(Bitmap.CompressFormat.JPEG, 95, out)) { "封面编码失败" }
                } finally { bmp.recycle() }
            }
        }
    }

    private fun save(ctx: Context, collection: Uri, relativePath: String, displayName: String, mime: String,
                     write: (java.io.OutputStream) -> Unit): Uri {
        val resolver = ctx.contentResolver
        val values = ContentValues().apply {
            put(MediaStore.MediaColumns.DISPLAY_NAME, displayName)
            put(MediaStore.MediaColumns.MIME_TYPE, mime)
            put(MediaStore.MediaColumns.RELATIVE_PATH, relativePath)
            put(MediaStore.MediaColumns.IS_PENDING, 1)
        }
        val uri = resolver.insert(collection, values) ?: error("无法在「$relativePath」创建文件")
        try {
            (resolver.openOutputStream(uri) ?: error("无法写入目标")).use(write)
            values.clear()
            values.put(MediaStore.MediaColumns.IS_PENDING, 0)
            check(resolver.update(uri, values, null, null) == 1) { "系统未确认文件已保存" }
            return uri
        } catch (e: Throwable) {
            runCatching { resolver.delete(uri, null, null) }
            throw e
        }
    }

    fun mimeOf(ext: String): String = when (ext.lowercase()) {
        "mp4", "m4v" -> "video/mp4"
        "webm" -> "video/webm"
        "mkv" -> "video/x-matroska"
        "aac" -> "audio/aac"
        "flac" -> "audio/flac"
        "oga", "ogg", "opus" -> "audio/ogg"
        "wav" -> "audio/wav"
        "amr" -> "audio/amr"
        "bmp" -> "image/bmp"
        "txt", "md", "srt", "ass", "lrc", "log" -> "text/plain"
        "csv" -> "text/csv"
        "vtt" -> "text/vtt"
        "json" -> "application/json"
        "ts" -> "video/mp2t"
        "m4a" -> "audio/mp4"
        "mp3" -> "audio/mpeg"
        "jpg", "jpeg", "jfif" -> "image/jpeg"
        "3gp" -> "video/3gpp"
        "heif" -> "image/heif"
        "webp" -> "image/webp"
        "png" -> "image/png"
        "gif" -> "image/gif"
        "heic" -> "image/heic"
        "avif" -> "image/avif"
        "mov" -> "video/quicktime"
        "zip" -> "application/zip"
        "xml" -> "text/xml"
        else -> "application/octet-stream"
    }
}
