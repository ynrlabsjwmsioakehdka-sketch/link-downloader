package com.videodl.app

import android.content.ContentUris
import android.content.Context
import android.net.Uri
import android.provider.MediaStore
import android.provider.OpenableColumns
import com.chaquo.python.Python
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.job
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withPermit
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.security.MessageDigest

internal data class LocalAsset(
    val name: String, val kind: String, val direct: Uri? = null, val member: Int = -1,
    val bytes: Long = 0, val text: String = "", val poster: LocalAsset? = null, val offset: Long = -1,
)
internal data class LocalBook(val source: Uri, val name: String, val mime: String, val article: Boolean,
                              val rows: List<LocalAsset>, val folder: String, val caption: String = "")

private val LocalAsset.stem get() = name.substringBeforeLast('.')
internal val LocalAsset.clean get() = stem.endsWith("_clean")

internal fun LocalBook.comparisonFor(asset: LocalAsset): LocalAsset? {
    if (asset.kind != "image") return null
    val expected = if (asset.clean) asset.stem.removeSuffix("_clean") else asset.stem + "_clean"
    return rows.singleOrNull { it.kind == "image" && it.stem == expected }
}

internal fun LocalBook.livePairFor(asset: LocalAsset): Int {
    if (asset.kind != "image" && asset.kind != "video") return -1
    val opposite = if (asset.kind == "image") "video" else "image"
    return rows.indices.singleOrNull {
        rows[it].kind == opposite && rows[it].stem == asset.stem.removeSuffix("_clean")
    } ?: -1
}

class ReaderCancellation(private val job: Job) {
    fun cancelled(): Boolean = !job.isActive
}

internal val HistoryRecord.mediaLabel: String get() = when {
    label.isNotBlank() -> label
    platform.contains("公众号") || quality.contains("离线图文") -> "文章"
    quality.contains("音频") || quality.contains("音乐") ||
        listOf("M4A", "MP3", "AAC", "Opus").any { quality.startsWith(it, true) } -> "音频"
    count > 0 || quality.contains("图") || quality.contains("实况") || quality.contains("素材") ->
        if (platform == "豆包") "AI 生图" else "图文"
    else -> "视频"
}

/** Download history remains the sole index. The small sidecar retains MediaStore's exact URI order for albums. */
internal object LocalFiles {
    const val PREVIEW = "io.github.ynrlabsjwmsioakehdka.wanxiang.PREVIEW"
    private val reads = Semaphore(2)
    private val reader by lazy { Python.getInstance().getModule("local_reader") }

    private fun index(ctx: Context, uri: String): File {
        val key = MessageDigest.getInstance("SHA-256").digest(uri.toByteArray()).joinToString("") { "%02x".format(it) }
        return File(ctx.filesDir, "albums/$key.json")
    }

    fun rememberAlbum(ctx: Context, files: List<Uri>, names: List<String>) {
        require(files.size == names.size)
        val out = index(ctx, files.first().toString())
        out.parentFile?.mkdirs()
        val staging = File.createTempFile("album-", ".tmp", out.parentFile)
        try {
            // Keep logical names for live-photo and _clean pairs. MediaStore can add
            // a different "(1)" to each real filename on a repeated download.
            staging.writeText(JSONArray(files.mapIndexed { i, uri ->
                JSONObject().put("uri", uri.toString()).put("name", names[i])
            }).toString())
            check(staging.renameTo(out))
        } finally { staging.delete() }
    }

    fun forget(ctx: Context, uri: String) { index(ctx, uri).delete() }

    private fun indexed(ctx: Context, first: Uri): List<LocalAsset> {
        val index = index(ctx, first.toString())
        if (!index.isFile) return emptyList()
        val files = JSONArray(index.readText())
        return (0 until files.length()).mapNotNull { i ->
            val row = files.optJSONObject(i)
            val uri = Uri.parse(row?.optString("uri") ?: files.getString(i))
            if (uri.scheme != "content" || uri.authority != MediaStore.AUTHORITY) return@mapNotNull null
            val name = row?.optString("name") ?: display(ctx, uri)?.first ?: return@mapNotNull null
            LocalAsset(name, Storage.mimeOf(name.substringAfterLast('.')).substringBefore('/'), uri)
        }
    }

    fun remaining(ctx: Context, uri: String): Boolean = runCatching {
        indexed(ctx, Uri.parse(uri)).any { it.direct?.let { u -> display(ctx, u) } != null }
    }.getOrDefault(false)

    private fun display(ctx: Context, uri: Uri): Pair<String, String>? =
        ctx.contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME, MediaStore.MediaColumns.RELATIVE_PATH),
            null, null, null)?.use { c ->
            if (c.moveToFirst()) c.getString(0) to (c.getString(1) ?: "") else null
        }

    private fun album(ctx: Context, first: Uri, folder: String): List<Uri> {
        // Older versions kept only the first URI. Restrict recovery to the app-owned named album.
        if (!folder.startsWith("Pictures/${Storage.FOLDER}/") ||
            folder.trimEnd('/') == "Pictures/${Storage.FOLDER}") return listOf(first)
        val recovered = mutableListOf<Pair<String, Uri>>()
        for (table in listOf(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, MediaStore.Video.Media.EXTERNAL_CONTENT_URI)) {
            ctx.contentResolver.query(table, arrayOf("_id", "_display_name"),
                "relative_path = ? AND owner_package_name = ?", arrayOf(folder, ctx.packageName), null)?.use { cursor ->
                while (cursor.moveToNext()) recovered += cursor.getString(1) to ContentUris.withAppendedId(table, cursor.getLong(0))
            }
        }
        return recovered.sortedBy { it.first }.map { it.second }.takeIf { first in it } ?: listOf(first)
    }

    private fun member(data: JSONObject): LocalAsset = LocalAsset(
        data.optString("name"), data.getString("kind"), member = data.optInt("id", -1),
        bytes = data.optLong("size"), text = data.optString("text"),
        poster = data.optJSONObject("poster")?.let { member(it) }, offset = data.optLong("offset", -1)
    )

    fun open(ctx: Context, record: HistoryRecord): LocalBook {
        val uri = Uri.parse(record.uri)
        require(uri.scheme == "content" && uri.authority == MediaStore.AUTHORITY) { "记录不属于本机媒体库" }
        val resolver = ctx.contentResolver
        val group = runCatching { indexed(ctx, uri) }.getOrDefault(emptyList())
        val head = display(ctx, uri)
        if (group.isNotEmpty()) {
            // New sidecars need only one provider query even for a 100-photo album.
            // Losing the first image should not also make every other item inaccessible.
            val rows = if (head != null) group else group.dropWhile { display(ctx, checkNotNull(it.direct)) == null }
            val first = rows.firstOrNull() ?: error("组图已被删除")
            val source = checkNotNull(first.direct)
            val folder = (head ?: display(ctx, source))?.second.orEmpty()
            return LocalBook(source, first.name, Storage.mimeOf(first.name.substringAfterLast('.')), false, rows, folder)
        }
        val (name, folder) = head ?: error("文件已移动或删除，可从历史记录重新解析")
        fun mime(u: Uri, file: String) = resolver.getType(u)?.takeUnless { it == "application/octet-stream" }
            ?: Storage.mimeOf(file.substringAfterLast('.'))
        val type = mime(uri, name)
        if (type == "application/zip" || name.endsWith(".zip", true)) {
            val data = resolver.openFileDescriptor(uri, "r")?.use {
                JSONObject(reader.callAttr("catalog", it.fd).toString())
            } ?: error("无法读取离线包")
            val rows = data.getJSONArray("rows")
            return LocalBook(uri, name, "application/zip", data.getBoolean("article"),
                List(rows.length()) { member(rows.getJSONObject(it)) }, folder)
        }
        val parts = runCatching { album(ctx, uri, folder) }.getOrDefault(listOf(uri))
        val rows = parts.map { u ->
            val display = if (u == uri) name else runCatching {
                resolver.query(u, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { c ->
                    if (c.moveToFirst()) c.getString(0) else null
                }
            }.getOrNull() ?: "素材"
            val kind = runCatching {
                if (display.substringAfterLast('.').lowercase() in setOf("srt", "ass", "vtt", "json", "xml", "csv", "lrc"))
                    "text" else mime(u, display).substringBefore('/')
            }.getOrDefault("unknown")
            LocalAsset(display, kind, u)
        }
        return LocalBook(uri, name, type, false, rows, folder)
    }

    /** No extraction at open. A temporary member belongs to the visible Compose item and is released with it. */
    suspend fun extract(ctx: Context, book: LocalBook, asset: LocalAsset, out: File) {
        reads.withPermit {
            withContext(Dispatchers.IO) {
                val task = currentCoroutineContext()
                task.ensureActive()
                require(asset.bytes in 1..(out.usableSpace - (32L shl 20))) { "存储空间不足，无法读取这项素材" }
                ctx.contentResolver.openFileDescriptor(book.source, "r")?.use { file ->
                    reader.callAttr("materialize", file.fd, asset.member, asset.bytes, out.absolutePath,
                        ReaderCancellation(task.job))
                } ?: error("无法读取离线文件")
            }
        }
    }

    fun scratch(ctx: Context, asset: LocalAsset): File {
        val dir = File(ctx.cacheDir, "reader").apply { mkdirs() }
        val ext = asset.name.substringAfterLast('.', "bin").takeIf { it.matches(Regex("[a-zA-Z0-9]{1,8}")) } ?: "bin"
        return File.createTempFile("preview-", ".$ext", dir)
    }

    fun sweep(ctx: Context) {
        val old = System.currentTimeMillis() - 86_400_000L
        File(ctx.cacheDir, "reader").listFiles()?.filter { it.isFile && it.lastModified() < old }?.forEach { it.delete() }
    }
}
