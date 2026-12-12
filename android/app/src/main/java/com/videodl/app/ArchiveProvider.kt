package com.videodl.app

import android.content.ContentProvider
import android.content.ContentValues
import android.content.res.AssetFileDescriptor
import android.database.Cursor
import android.net.Uri
import android.provider.MediaStore
import java.io.FileNotFoundException
import java.util.UUID
import java.util.concurrent.ConcurrentHashMap

/**
 * Only an active viewer can register a stored ZIP member. Each seek receives
 * its own fresh descriptor. Media3 and ContentResolver both honor the byte
 * range in an AssetFileDescriptor. No Binder payload contains media bytes.
 */
class ArchiveProvider : ContentProvider() {
    private data class Slice(val archive: Uri, val offset: Long, val size: Long, val mime: String)
    companion object {
        private val active = ConcurrentHashMap<Uri, Slice>()

        internal fun register(book: LocalBook, item: LocalAsset): Uri {
            require(book.source.scheme == "content" && book.source.authority == MediaStore.AUTHORITY)
            require(item.offset >= 0 && item.bytes > 0 && item.kind in setOf("audio", "video"))
            val extension = item.name.substringAfterLast('.')
            val uri = Uri.Builder().scheme("content").authority(BuildConfig.APPLICATION_ID + ".offline")
                .appendPath(UUID.randomUUID().toString() + "." + extension).build()
            active[uri] = Slice(book.source, item.offset, item.bytes, Storage.mimeOf(extension))
            return uri
        }

        internal fun forget(uri: Uri) { active.remove(uri) }
    }

    override fun openAssetFile(uri: Uri, mode: String): AssetFileDescriptor {
        val slice = active[uri]?.takeIf { mode == "r" } ?: throw FileNotFoundException("素材已关闭")
        val fd = context?.contentResolver?.openFileDescriptor(slice.archive, "r")
            ?: throw FileNotFoundException("无法打开离线包")
        if (slice.offset > fd.statSize - slice.size) {
            fd.close()
            throw FileNotFoundException("离线包已改变")
        }
        return AssetFileDescriptor(fd, slice.offset, slice.size)
    }

    override fun onCreate() = true
    override fun getType(uri: Uri): String? = active[uri]?.mime
    override fun query(uri: Uri, projection: Array<out String>?, selection: String?,
                       selectionArgs: Array<out String>?, sortOrder: String?): Cursor? = null
    override fun insert(uri: Uri, values: ContentValues?): Uri? = null
    override fun delete(uri: Uri, selection: String?, selectionArgs: Array<out String>?) = 0
    override fun update(uri: Uri, values: ContentValues?, selection: String?, selectionArgs: Array<out String>?) = 0
}
