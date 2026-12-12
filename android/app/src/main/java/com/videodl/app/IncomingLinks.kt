package com.videodl.app

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Intent
import android.os.PersistableBundle
import androidx.compose.runtime.*
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalWindowInfo
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext

/** A bounded plain-text copy. Never dereference a clipboard URI or open an external provider. */
internal fun ClipData?.plainText(): String = if (this == null) "" else buildString {
    for (i in 0 until minOf(itemCount, 16)) {
        val item = getItemAt(i)
        val part = item.text?.takeIf { it.isNotBlank() } ?: item.uri?.takeIf {
            it.scheme?.lowercase() in setOf("https", "http", "magnet")
        }?.toString() ?: continue
        if (isNotEmpty()) append('\n')
        append(part, 0, minOf(part.length, 64 * 1024 - length))
        if (length >= 64 * 1024 - 1) break
    }
}

internal fun Intent.sharedText(): String = listOfNotNull(
    getCharSequenceExtra(Intent.EXTRA_TEXT)?.take(64 * 1024)?.toString(),
    clipData.plainText(),
    getCharSequenceExtra(Intent.EXTRA_SUBJECT)?.take(1024)?.toString(),
    getStringExtra(Intent.EXTRA_HTML_TEXT)?.take(64 * 1024)?.let { html ->
        android.text.Html.fromHtml(html, android.text.Html.FROM_HTML_MODE_COMPACT).let { styled ->
            (listOf(styled.toString()) + styled.getSpans(0, styled.length, android.text.style.URLSpan::class.java)
                .take(16).map { it.url }).joinToString("\n")
        }
    },
    data?.takeIf { it.scheme?.lowercase() in setOf("https", "http", "magnet") }?.toString()
).map { it.trim() }.filter { it.isNotEmpty() }.distinct().joinToString("\n").take(128 * 1024)

private fun PersistableBundle?.sensitive() = this?.getBoolean("android.content.extra.IS_SENSITIVE", false) == true

/** The UI only retains a clipboard timestamp. Only a tap can send the text to a parser. */
@Composable
internal fun ForegroundClipboard(vm: MainViewModel, offer: @Composable (parse: () -> Unit, hide: () -> Unit) -> Unit) {
    val ctx = LocalContext.current
    val owner = LocalLifecycleOwner.current
    var lifecycle by remember(owner) { mutableStateOf(owner.lifecycle.currentState) }
    DisposableEffect(owner) {
        val observer = androidx.lifecycle.LifecycleEventObserver { _, _ -> lifecycle = owner.lifecycle.currentState }
        owner.lifecycle.addObserver(observer)
        onDispose { owner.lifecycle.removeObserver(observer) }
    }
    if (!vm.detectClipboard || lifecycle != Lifecycle.State.RESUMED ||
        !LocalWindowInfo.current.isWindowFocused || vm.viewer != null) return
    val manager = remember(ctx) { ctx.getSystemService(ClipboardManager::class.java) } ?: return
    var change by remember { mutableIntStateOf(0) }
    var suggestion by remember { mutableLongStateOf(-1L) }
    DisposableEffect(manager) {
        val listener = ClipboardManager.OnPrimaryClipChangedListener { suggestion = -1L; change++ }
        manager.addPrimaryClipChangedListener(listener)
        onDispose { manager.removePrimaryClipChangedListener(listener) }
    }
    LaunchedEffect(change, vm.shareSequence) {
        suggestion = -1L
        delay(180)
        val description = runCatching { manager.primaryClipDescription }.getOrNull() ?: return@LaunchedEffect
        if (vm.suppressClipboardOnce) {
            vm.suppressClipboardOnce = false
            vm.dismissedClipboard = description.timestamp
            return@LaunchedEffect
        }
        if (description.timestamp == vm.dismissedClipboard || description.extras.sensitive()) return@LaunchedEffect
        if (!description.hasMimeType("text/*")) return@LaunchedEffect
        vm.awaitReady()
        val clip = runCatching { manager.primaryClip }.getOrNull() ?: return@LaunchedEffect
        if (clip.description.timestamp != description.timestamp || clip.description.extras.sensitive()) return@LaunchedEffect
        val text = clip.plainText()
        if (text.isBlank()) return@LaunchedEffect
        val keys = withContext(Dispatchers.IO) {
            runCatching { PyBridge.extractUrls(text).mapTo(HashSet(), ::workKey) }.getOrDefault(emptySet())
        }
        val known = vm.items.mapTo(HashSet()) { workKey(it.url) }
        if (keys.any { it !in known } || PanModel.hasPanLink(text) || TgModel.hasTgLink(text)) {
            suggestion = description.timestamp
        }
    }
    if (suggestion >= 0L) {
        val dismiss = { vm.dismissedClipboard = suggestion; suggestion = -1L }
        offer({
            val clip = runCatching { manager.primaryClip }.getOrNull()
            val text = clip?.takeIf { it.description.timestamp == suggestion && !it.description.extras.sensitive() }
                .plainText()
            dismiss()
            if (text.isNotBlank()) vm.submit(text) else vm.toast("剪贴板已变化，请重新粘贴")
        }, dismiss)
    }
}
