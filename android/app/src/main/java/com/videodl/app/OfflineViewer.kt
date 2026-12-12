package com.videodl.app

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.provider.DocumentsContract
import android.widget.Toast
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.gestures.rememberTransformableState
import androidx.compose.foundation.gestures.transformable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.pager.HorizontalPager
import androidx.compose.foundation.pager.rememberPagerState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Text
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.clipToBounds
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import coil3.compose.AsyncImage
import coil3.request.ImageRequest
import kotlinx.coroutines.*
import java.io.File

private fun Context.notice(message: String) = Toast.makeText(this, message, Toast.LENGTH_SHORT).show()

private fun showLocation(ctx: Context, book: LocalBook) {
    val doc = DocumentsContract.buildDocumentUri("com.android.externalstorage.documents",
        "primary:" + book.folder.trimEnd('/'))
    runCatching {
        ctx.startActivity(Intent(Intent.ACTION_VIEW).setDataAndType(doc, DocumentsContract.Document.MIME_TYPE_DIR))
    }.onFailure {
        runCatching { ctx.startActivity(Intent(android.app.DownloadManager.ACTION_VIEW_DOWNLOADS)) }
        ctx.notice("文件位置 · ${book.folder}")
    }
}

private fun shareSource(ctx: Context, book: LocalBook) {
    val files = book.rows.mapNotNull { it.direct }.ifEmpty { listOf(book.source) }
    val many = files.size > 1
    val intent = Intent(if (many) Intent.ACTION_SEND_MULTIPLE else Intent.ACTION_SEND).apply {
        type = if (many) "*/*" else book.mime
        if (many) putParcelableArrayListExtra(Intent.EXTRA_STREAM, ArrayList(files)) else putExtra(Intent.EXTRA_STREAM, files[0])
        clipData = ClipData.newUri(ctx.contentResolver, book.name, files[0]).also { clip ->
            files.drop(1).forEach { clip.addItem(ClipData.Item(it)) }
        }
        addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
    }
    runCatching { ctx.startActivity(Intent.createChooser(intent, "分享素材")) }.onFailure { ctx.notice("没有可分享的应用") }
}

@Composable
internal fun OfflineViewer(record: HistoryRecord, close: () -> Unit) {
    val ctx = LocalContext.current
    var book by remember { mutableStateOf<LocalBook?>(null) }
    var failure by remember { mutableStateOf("") }
    var zoom by remember { mutableStateOf<LocalAsset?>(null) }
    var hidden by remember { mutableStateOf(false) }
    LaunchedEffect(record.uri) {
        try { book = withContext(Dispatchers.IO) {
            val opened = LocalFiles.open(ctx, record)
            val caption = if (opened.article) {
                opened.rows.asSequence().map { it.text }.filter { it.isNotBlank() }.joinToString("\n\n")
            } else if (record.caption.isBlank() && record.id >= 0) {
                runCatching { PyBridge.libraryItem(record.uri).optJSONObject(0)?.optString("caption") }.getOrNull()
            } else record.caption
            opened.copy(caption = caption.orEmpty())
        } }
        catch (e: CancellationException) { throw e }
        catch (e: Exception) { failure = e.message?.lineSequence()?.firstOrNull()?.take(150) ?: "文件暂时无法打开" }
    }
    val back = {
        when {
            zoom != null -> zoom = null
            hidden -> hidden = false
            else -> close()
        }
    }
    Dialog(onDismissRequest = back, properties = DialogProperties(usePlatformDefaultWidth = false, decorFitsSystemWindows = false)) {
        Column(Modifier.fillMaxSize().background(P.bg).systemBarsPadding()) {
            val current = book
            if (!hidden) Row(Modifier.fillMaxWidth().padding(horizontal = 6.dp, vertical = 6.dp),
                verticalAlignment = Alignment.CenterVertically) {
                RoundIcon(LineIcons.ArrowLeft, back, size = 44.dp, tint = P.text)
                Column(Modifier.weight(1f)) {
                    Text(record.title, color = P.text, fontSize = 16.sp, fontWeight = FontWeight.SemiBold,
                        maxLines = 1, overflow = TextOverflow.Ellipsis)
                    Text(listOf(record.platform, record.uploader, record.quality).filter { it.isNotBlank() }.joinToString(" · "),
                        color = P.text3, fontSize = 12.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
                }
                if (current != null) {
                    RoundIcon(LineIcons.Folder, { showLocation(ctx, current) })
                    RoundIcon(LineIcons.External, { shareSource(ctx, current) })
                }
            } else RoundIcon(LineIcons.ArrowLeft, back, size = 36.dp)
            Box(Modifier.weight(1f).fillMaxWidth(), contentAlignment = Alignment.Center) {
                when {
                    failure.isNotEmpty() -> Text(failure, Modifier.padding(20.dp), color = P.err)
                    current == null -> CircularProgressIndicator(color = P.accent)
                    current.article -> Article(record, current) { zoom = it }
                    else -> Gallery(record, current, hidden, { hidden = !hidden })
                }
                zoom?.let { image ->
                    if (current != null) Box(Modifier.fillMaxSize().background(P.bg), contentAlignment = Alignment.Center) {
                        LocalItem(current, image) { uri ->
                            ZoomPhoto(uri, image.name, { zoom = null })
                            Box(Modifier.align(Alignment.BottomCenter).padding(12.dp)
                                .clip(RoundedCornerShape(22.dp)).background(P.surface)) {
                                ExportButton(uri, image.name, Storage.mimeOf(image.name.substringAfterLast('.')), "导出图片")
                            }
                        }
                        RoundIcon(LineIcons.X, { zoom = null }, style = "primary", modifier = Modifier.align(Alignment.TopEnd).padding(10.dp))
                    }
                }
            }
            if (current != null && !hidden) {
                val copy = current.caption.ifBlank { record.caption }.ifBlank { record.origTitle }.ifBlank { record.title }
                LazyRow(contentPadding = PaddingValues(horizontal = 14.dp, vertical = 10.dp),
                    horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    item {
                        OutlineButton("复制文案", icon = LineIcons.Copy) {
                            val clip = ctx.getSystemService(ClipboardManager::class.java)
                            runCatching { clip.setPrimaryClip(ClipData.newPlainText(record.title, copy)) }
                                .onSuccess { ctx.notice("文案已复制") }.onFailure { ctx.notice("文案过长，请选取正文复制") }
                        }
                    }
                    item {
                        val multi = current.article || current.mime.contains("zip")
                        if (multi) ExportButton(current.source, current.name, current.mime, "导出整包")
                    }
                    item { OutlineButton("分享", icon = LineIcons.External) { shareSource(ctx, current) } }
                    item { OutlineButton("所在目录", icon = LineIcons.Folder) { showLocation(ctx, current) } }
                }
            }
        }
    }
}

@Composable
private fun ExportButton(uri: Uri, file: String, mime: String, label: String = "另存") {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    var busy by remember(uri) { mutableStateOf(false) }
    OutlineButton(if (busy) "正在导出…" else label, icon = LineIcons.Download) {
        if (!busy) {
            busy = true
            scope.launch {
                try {
                    val job = currentCoroutineContext().job
                    withContext(Dispatchers.IO) {
                        val clean = Storage.safeName(file.substringBeforeLast('.'))
                        val suffix = file.substringAfterLast('.', "").takeIf { it.isNotEmpty() }?.let { ".$it" } ?: ""
                        Storage.export(ctx, uri, "$clean$suffix", mime) { !job.isActive }
                    }
                    ctx.notice("已保存到下载/${Storage.FOLDER}/导出")
                } catch (e: CancellationException) { throw e }
                catch (e: Exception) { ctx.notice("导出失败 · ${e.message.orEmpty()}") }
                finally { busy = false }
            }
        }
    }
}

/** File and read job are scoped to one visible item. Cancellation also interrupts a Python ZIP copy. */
@Composable
private fun LocalItem(book: LocalBook, asset: LocalAsset, content: @Composable (Uri) -> Unit) {
    val ctx = LocalContext.current
    var source by remember(book, asset) { mutableStateOf(asset.direct) }
    var error by remember(book, asset) { mutableStateOf("") }
    if (asset.direct == null) LaunchedEffect(book, asset) {
        var tmp: File? = null
        var slice: Uri? = null
        try {
            if (asset.offset >= 0) {
                slice = ArchiveProvider.register(book, asset)
                source = slice
            } else {
                withContext(Dispatchers.IO) {
                    val out = LocalFiles.scratch(ctx, asset)
                    tmp = out
                    LocalFiles.extract(ctx, book, asset, out)
                }
                source = Uri.fromFile(checkNotNull(tmp))
            }
            awaitCancellation()
        } catch (e: CancellationException) { throw e }
        catch (e: Exception) { error = e.message?.take(110) ?: "无法读取离线内容" }
        finally {
            slice?.let(ArchiveProvider::forget)
            tmp?.let { file -> withContext(NonCancellable + Dispatchers.IO) { file.delete() } }
        }
    }
    val uri = source
    when {
        uri != null -> content(uri)
        error.isNotEmpty() -> Text(error, color = P.err)
        else -> Box(Modifier.fillMaxWidth().height(100.dp), contentAlignment = Alignment.Center) { Spark(24.dp, busy = true) }
    }
}

@Composable
private fun Gallery(record: HistoryRecord, book: LocalBook, hidden: Boolean, toggle: () -> Unit) {
    val pager = rememberPagerState { book.rows.size }
    val scope = rememberCoroutineScope()
    val page = pager.currentPage
    val points = remember(book) { mutableMapOf<Int, PlaybackPoint>() }
    Column(Modifier.fillMaxSize(), horizontalAlignment = Alignment.CenterHorizontally) {
        HorizontalPager(pager, Modifier.fillMaxWidth().weight(1f)) { index ->
            val asset = book.rows[index]
            if (page == index) Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                val compare = remember(asset) { book.comparisonFor(asset) }
                val live = remember(asset) { book.livePairFor(asset) }
                var comparing by remember(asset) { mutableStateOf(false) }
                val selected = if (comparing && compare != null) compare else asset
                LocalItem(book, selected) { uri ->
                    Column(Modifier.fillMaxSize(), horizontalAlignment = Alignment.CenterHorizontally) {
                        Box(Modifier.weight(1f).fillMaxWidth(), contentAlignment = Alignment.Center) {
                            when (asset.kind) {
                                "image" -> ZoomPhoto(uri, selected.name, toggle)
                                "audio", "video" -> OfflinePlayer(uri, record.title, asset.kind == "video", Modifier.fillMaxSize(),
                                    points.getOrPut(index) { PlaybackPoint() })
                                "text" -> LocalText(uri)
                                else -> Text("当前格式暂不支持预览", color = P.text3)
                            }
                        }
                        if (!hidden) LazyRow(contentPadding = PaddingValues(horizontal = 12.dp, vertical = 6.dp),
                            horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                            if (book.rows.size > 1) item {
                                Row(verticalAlignment = Alignment.CenterVertically) {
                                    RoundIcon(LineIcons.ChevronLeft, { scope.launch { pager.animateScrollToPage(page - 1) } },
                                        enabled = page > 0)
                                    Text("${page + 1} / ${book.rows.size}", color = P.text2, fontSize = 13.sp)
                                    RoundIcon(LineIcons.ChevronRight, { scope.launch { pager.animateScrollToPage(page + 1) } },
                                        enabled = page < book.rows.lastIndex)
                                }
                            }
                            if (live >= 0) item {
                                OutlineButton(if (asset.kind == "video") "看静态图" else "播放实况", icon = LineIcons.PlayCircle) {
                                    points[live]?.autoplay = true
                                    scope.launch { pager.scrollToPage(live) }
                                }
                            }
                            if (compare != null) item {
                                OutlineButton(if (selected.clean) "看原图" else "看去水印图") { comparing = !comparing }
                            }
                            item { ExportButton(uri, selected.name, Storage.mimeOf(selected.name.substringAfterLast('.')), "导出此项") }
                            item { OutlineButton("沉浸", icon = LineIcons.EyeOff, onClick = toggle) }
                        }
                    }
                }
            }
        }
        if (!hidden && book.caption.isNotBlank() && book.caption != record.title)
            SelectionContainer { Text(book.caption, color = P.text2, fontSize = 14.sp, lineHeight = 20.sp,
                modifier = Modifier.fillMaxWidth().heightIn(max = 100.dp).verticalScroll(rememberScrollState())
                    .padding(horizontal = 16.dp)) }
    }
}

@Composable
private fun ZoomPhoto(uri: Uri, name: String, toggle: () -> Unit) {
    val ctx = LocalContext.current
    var scale by remember(uri) { mutableFloatStateOf(1f) }
    var offset by remember(uri) { mutableStateOf(Offset.Zero) }
    var failed by remember(uri) { mutableStateOf(false) }
    val request = remember(uri) {
        val lowRam = ctx.getSystemService(android.app.ActivityManager::class.java)?.isLowRamDevice == true
        val edge = if (lowRam) 1536 else 2304
        ImageRequest.Builder(ctx).data(uri).size(edge, edge)
            .memoryCachePolicy(coil3.request.CachePolicy.DISABLED).build()
    }
    BoxWithConstraints(Modifier.fillMaxSize().clipToBounds(), contentAlignment = Alignment.Center) {
        val maxX = constraints.maxWidth / 2f
        val maxY = constraints.maxHeight / 2f
        val gesture = rememberTransformableState { centroid, zoom, move, _ ->
            val old = scale
            scale = (old * zoom).coerceIn(1f, 6f)
            val limitX = maxX * (scale - 1)
            val limitY = maxY * (scale - 1)
            val focus = centroid - Offset(maxX, maxY)
            val next = focus + (offset - focus) * (scale / old) + move
            offset = Offset(next.x.coerceIn(-limitX, limitX), next.y.coerceIn(-limitY, limitY))
        }
        AsyncImage(request, name, contentScale = ContentScale.Fit, onError = { failed = true },
            modifier = Modifier.fillMaxSize().pointerInput(uri) {
                detectTapGestures(onTap = { toggle() }, onDoubleTap = {
                    scale = if (scale == 1f) 2.5f else 1f
                    offset = Offset.Zero
                })
            }.transformable(gesture, canPan = { scale > 1f }).graphicsLayer {
                scaleX = scale; scaleY = scale; translationX = offset.x; translationY = offset.y
            })
        if (failed) Text("图片已移除或当前格式无法解码", color = P.err)
    }
}

@Composable
private fun LocalText(uri: Uri) {
    val ctx = LocalContext.current
    val text by produceState("正在读取…", uri) {
        value = withContext(Dispatchers.IO) {
            runCatching {
                ctx.contentResolver.openInputStream(uri)?.bufferedReader()?.use { reader ->
                    val chars = CharArray(256 * 1024)
                    var total = 0
                    while (total < chars.size) {
                        val read = reader.read(chars, total, chars.size - total)
                        if (read <= 0) break
                        total += read
                    }
                    String(chars, 0, total) + if (reader.read() >= 0) "\n\n已显示前 256K 字符" else ""
                } ?: "无法读取文件"
            }.getOrDefault("无法读取文件")
        }
    }
    SelectionContainer { Text(text, Modifier.padding(16.dp).verticalScroll(rememberScrollState()), color = P.text) }
}

@Composable
private fun Article(record: HistoryRecord, book: LocalBook, zoom: (LocalAsset) -> Unit) {
    var active by remember { mutableIntStateOf(-1) }
    val points = remember(book) { mutableMapOf<Int, PlaybackPoint>() }
    LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(horizontal = 20.dp, vertical = 12.dp),
        verticalArrangement = Arrangement.spacedBy(14.dp)) {
        item {
            Text(record.title, color = P.text, fontSize = 25.sp, lineHeight = 35.sp, fontFamily = Serif,
                fontWeight = FontWeight.SemiBold)
        }
        itemsIndexed(book.rows) { idx, asset ->
            when (asset.kind) {
                "heading", "text" -> SelectionContainer {
                    Text(asset.text, color = P.text, fontSize = if (asset.kind == "heading") 21.sp else 17.sp,
                        fontWeight = if (asset.kind == "heading") FontWeight.SemiBold else FontWeight.Normal, lineHeight = 29.sp)
                }
                "image" -> LocalItem(book, asset) { uri ->
                    AsyncImage(uri, asset.name, modifier = Modifier.fillMaxWidth().heightIn(min = 60.dp, max = 900.dp)
                        .clip(RoundedCornerShape(10.dp)).clickable { active = -1; zoom(asset) }, contentScale = ContentScale.Fit)
                }
                else -> if (active == idx) {
                    LocalItem(book, asset) { uri ->
                        Column {
                            OfflinePlayer(uri, record.title, asset.kind == "video", Modifier.fillMaxWidth(),
                                points.getOrPut(idx) { PlaybackPoint() }, inline = true)
                            Row(Modifier.padding(top = 6.dp), verticalAlignment = Alignment.CenterVertically) {
                                ExportButton(uri, asset.name, Storage.mimeOf(asset.name.substringAfterLast('.')), "导出此项")
                                Spacer(Modifier.weight(1f))
                                RoundIcon(LineIcons.X, { active = -1 })
                            }
                        }
                    }
                } else {
                    val video = asset.kind == "video"
                    Box(Modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp))
                        .background(if (video) Color.Black else P.subtle).clickable {
                            points[idx]?.autoplay = true
                            active = idx
                        }
                        .then(if (video) Modifier.aspectRatio(16f / 9) else Modifier.height(64.dp)),
                        contentAlignment = Alignment.Center) {
                        asset.poster?.let { poster ->
                            LocalItem(book, poster) { uri ->
                                AsyncImage(uri, null, modifier = Modifier.fillMaxSize(), contentScale = ContentScale.Crop)
                            }
                        }
                        Row(Modifier.clip(RoundedCornerShape(22.dp)).background(Color.Black.copy(.65f))
                            .padding(horizontal = 14.dp, vertical = 8.dp), verticalAlignment = Alignment.CenterVertically) {
                            LIcon(if (video) LineIcons.Play else LineIcons.Music, Color.White, 16.dp)
                            Text(if (video) "  播放视频" else "  播放音频", fontSize = 14.sp, color = Color.White)
                        }
                    }
                }
            }
        }
    }
}
