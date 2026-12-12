package com.videodl.app

import android.content.Context
import android.graphics.BitmapFactory
import java.io.File
import java.security.MessageDigest
import android.graphics.Bitmap
import android.graphics.ImageDecoder
import android.media.MediaMetadataRetriever
import android.net.Uri
import android.util.LruCache
import android.util.Size
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withPermit
import kotlinx.coroutines.withContext

/** Scrolling must not open a fleet of video decoders, or retain full-size photos in the grid. */
private val coverSlots = Semaphore(2)
private val covers = object : LruCache<String, Bitmap>(8 shl 20) {
    override fun sizeOf(key: String, value: Bitmap) = value.allocationByteCount
}

internal fun releaseCovers() = covers.evictAll()

/** Cache only small, local previews. No titles, account details or URLs in file names. */
internal object ThumbnailFiles {
    private const val MAX_BYTES = 32L * 1024 * 1024
    private const val MAX_FILES = 384
    private var writes = 0
    fun file(ctx: Context, key: String): File {
        val hash = MessageDigest.getInstance("SHA-256").digest(key.toByteArray())
        val name = android.util.Base64.encodeToString(hash,
            android.util.Base64.URL_SAFE or android.util.Base64.NO_WRAP or android.util.Base64.NO_PADDING)
        return File(ctx.cacheDir, "local-previews/$name.jpg")
    }

    fun read(file: File): Bitmap? {
        if (!file.isFile) return null
        val image = BitmapFactory.decodeFile(file.absolutePath) ?: return null
        file.setLastModified(System.currentTimeMillis())
        return image
    }

    @Synchronized
    fun put(file: File, image: Bitmap) {
        val dir = file.parentFile ?: return
        dir.mkdirs()
        val temp = File.createTempFile("write-", ".tmp", dir)
        try {
            val software = if (image.config == Bitmap.Config.HARDWARE)
                image.copy(Bitmap.Config.ARGB_8888, false) ?: return else image
            try {
                if (temp.outputStream().buffered().use { software.compress(Bitmap.CompressFormat.JPEG, 84, it) }) {
                    temp.renameTo(file)
                }
            } finally {
                if (software !== image) software.recycle()
            }
        } finally { temp.delete() }
        if (writes++ % 12 == 0) {
            var bytes = 0L
            dir.listFiles()?.sortedByDescending { it.lastModified() }?.forEachIndexed { i, cached ->
                bytes += cached.length()
                if (i >= MAX_FILES || bytes > MAX_BYTES || cached.extension == "tmp") cached.delete()
            }
        }
    }
}

private suspend fun localCover(ctx: Context, h: HistoryRecord): Bitmap? = withContext(Dispatchers.IO) {
    coverSlots.withPermit {
        val key = "${h.uri}/${h.ts}"
        covers.get(key)?.let { return@withPermit it }
        val uri = Uri.parse(h.uri)
        if (uri.scheme != "content" || uri.authority != "media") return@withPermit null
        val resolver = ctx.contentResolver
        val mime = resolver.getType(uri) ?: return@withPermit null
        val destination = ThumbnailFiles.file(ctx, key)
        runCatching { ThumbnailFiles.read(destination) }.getOrNull()?.let {
            covers.put(key, it)
            return@withPermit it
        }
        val bitmap = if (mime.contains("zip")) {
            val book = LocalFiles.open(ctx, h)
            val asset = book.rows.firstOrNull { it.kind == "image" } ?: book.rows.firstNotNullOfOrNull { it.poster }
                ?: return@withPermit null
            if (asset.bytes > 16L shl 20) return@withPermit null
            val file = LocalFiles.scratch(ctx, asset)
            try {
                LocalFiles.extract(ctx, book, asset, file)
                ImageDecoder.decodeBitmap(ImageDecoder.createSource(file)) { decoder, info, _ ->
                    decoder.setTargetSampleSize(((maxOf(info.size.width, info.size.height) + 383) / 384).coerceAtLeast(1))
                }
            } finally { file.delete() }
        } else runCatching { resolver.loadThumbnail(uri, Size(384, 256), null) }.getOrNull()
            ?: if (mime.startsWith("video/")) {
                val video = MediaMetadataRetriever()
                try {
                    video.setDataSource(ctx, uri)
                    video.getScaledFrameAtTime(0L, MediaMetadataRetriever.OPTION_CLOSEST_SYNC, 384, 256)
                } finally { video.release() }
            } else null
        if (bitmap != null) {
            covers.put(key, bitmap)
            runCatching { ThumbnailFiles.put(destination, bitmap) }
        }
        bitmap
    }
}

@Composable
internal fun LibraryCover(h: HistoryRecord, modifier: Modifier) {
    val ctx = LocalContext.current
    val cover by produceState<Bitmap?>(null, h.uri, h.ts) {
        value = null
        if (h.exists) value = runCatching { localCover(ctx, h) }.getOrNull()
    }
    Box(modifier.background(P.subtle), contentAlignment = Alignment.Center) {
        val icon = when (h.mediaLabel) {
            "文章" -> LineIcons.News
            "图文", "AI 生图" -> LineIcons.Image
            "音频" -> LineIcons.Music
            else -> LineIcons.Film
        }
        cover?.let { Image(it.asImageBitmap(), null, Modifier.fillMaxSize(), contentScale = ContentScale.Crop) }
            ?: LIcon(icon, P.text3, 26.dp)
    }
}

@Composable
private fun LibraryFilter(label: String, choices: List<String>, active: String, choose: (String) -> Unit) {
    LazyRow(contentPadding = PaddingValues(horizontal = 16.dp, vertical = 4.dp),
        horizontalArrangement = Arrangement.spacedBy(6.dp)) {
        items(listOf("") + choices) { value ->
            Text(value.ifEmpty { label }, color = if (active == value) P.onPrimary else P.text2,
                modifier = Modifier.clip(RoundedCornerShape(18.dp)).background(if (active == value) P.primary else P.subtle)
                    .clickable { choose(value) }.padding(horizontal = 13.dp, vertical = 7.dp), fontSize = 13.sp)
        }
    }
}

internal const val LIBRARY_PAGE_SIZE = 48
internal data class LibraryPage(val rows: List<HistoryRecord> = emptyList(),
                                val platforms: List<String> = emptyList(),
                                val types: List<String> = emptyList(), val total: Int = 0)

@Composable
internal fun LibraryScreen(vm: MainViewModel, back: () -> Unit, goHome: () -> Unit) {
    var query by rememberSaveable { mutableStateOf("") }
    var platform by rememberSaveable { mutableStateOf("") }
    var type by rememberSaveable { mutableStateOf("") }
    var page by rememberSaveable { mutableIntStateOf(0) }
    var data by remember { mutableStateOf(LibraryPage()) }
    var busy by remember { mutableStateOf(true) }
    var failed by remember { mutableStateOf(false) }
    LaunchedEffect(query, platform, type, page, vm.libraryRevision) {
        busy = true
        failed = false
        try {
            if (query.isNotEmpty()) delay(180)
            val fresh = vm.libraryPage(query, platform, type, page)
            page = minOf(page, (fresh.total - 1).coerceAtLeast(0) / LIBRARY_PAGE_SIZE)
            data = fresh
        } catch (e: CancellationException) { throw e }
        catch (_: Exception) { failed = true }
        finally { busy = false }
    }
    val pages = (data.total + LIBRARY_PAGE_SIZE - 1) / LIBRARY_PAGE_SIZE
    val rows = data.rows
    val filtered = platform.isNotEmpty() || type.isNotEmpty() || query.isNotEmpty()
    Column(Modifier.fillMaxSize().statusBarsPadding().navigationBarsPadding().imePadding()) {
        TopBar("素材库", back) {
            if (filtered) Text("清除筛选", color = P.accent, fontSize = 13.sp,
                modifier = Modifier.clickable {
                    platform = ""; type = ""; query = ""; page = 0
                }.padding(9.dp))
            RoundIcon(LineIcons.Refresh, vm::refreshLibrary, enabled = !busy)
        }
        SearchField(query, { query = it; page = 0 }, "搜索标题、作者或文案", Modifier.padding(horizontal = 16.dp, vertical = 6.dp).fillMaxWidth())
        LibraryFilter("全部平台", data.platforms, platform) { platform = it; page = 0 }
        LibraryFilter("全部类型", data.types, type) { type = it; page = 0 }
        Row(Modifier.padding(horizontal = 18.dp).heightIn(min = 34.dp), verticalAlignment = Alignment.CenterVertically) {
            Text(if (busy) "正在读取本地记录…" else if (failed) "请刷新重试" else "${data.total} 项素材", color = P.text3,
                modifier = Modifier.weight(1f), fontSize = 13.sp)
            if (pages > 1) {
                RoundIcon(LineIcons.ChevronLeft, { page-- }, enabled = page > 0 && !busy)
                Text("${page + 1} / $pages", color = P.text2, fontSize = 13.sp)
                RoundIcon(LineIcons.ChevronRight, { page++ }, enabled = page + 1 < pages && !busy)
            }
        }
        if (failed || (rows.isEmpty() && !busy)) Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
            Text(when {
                failed -> "读取本地素材库失败"
                filtered -> "没有匹配的素材"
                else -> "下载完成的素材会出现在这里"
            }, color = P.text3)
        }
        key(platform, type, query, page) {
            LazyVerticalGrid(GridCells.Adaptive(146.dp), Modifier.fillMaxSize(), contentPadding = PaddingValues(14.dp),
                horizontalArrangement = Arrangement.spacedBy(12.dp), verticalArrangement = Arrangement.spacedBy(14.dp)) {
                items(rows, key = { it.id }) { h ->
                    var menu by remember { mutableStateOf(false) }
                    CardBox(modifier = Modifier.clip(RoundedCornerShape(16.dp))
                        .combinedClickable(onClick = { vm.viewer = h }, onLongClick = { menu = true }), padding = 0.dp) {
                        Box {
                            LibraryCover(h, Modifier.fillMaxWidth().aspectRatio(1.44f))
                            Text(h.mediaLabel, fontSize = 11.sp, color = Color.White, modifier = Modifier
                                .align(Alignment.BottomStart).padding(8.dp).clip(RoundedCornerShape(6.dp))
                                .background(Color.Black.copy(alpha = .6f)).padding(horizontal = 7.dp, vertical = 3.dp))
                        }
                        Column(Modifier.padding(start = 10.dp, top = 8.dp, end = 8.dp, bottom = 5.dp)) {
                            Text(h.title, color = P.text, fontSize = 14.sp, lineHeight = 19.sp, fontWeight = FontWeight.Medium,
                                maxLines = 2, minLines = 2, overflow = TextOverflow.Ellipsis)
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                Text(listOf(h.platform, h.uploader).filter { it.isNotBlank() }.joinToString(" · "),
                                    modifier = Modifier.weight(1f), color = P.text3, fontSize = 12.sp, maxLines = 1,
                                    overflow = TextOverflow.Ellipsis)
                                Box {
                                    RoundIcon(LineIcons.More, { menu = true }, size = 32.dp, iconSize = 18.dp)
                                    RecordMenu(h, vm, menu, { menu = false }, goHome)
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}
