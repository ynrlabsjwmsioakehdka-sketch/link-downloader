package com.videodl.app

import android.net.Uri
import android.view.TextureView
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.semantics.onClick
import androidx.compose.ui.semantics.semantics
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.media3.common.AudioAttributes
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.common.VideoSize
import androidx.media3.exoplayer.DefaultLoadControl
import androidx.media3.exoplayer.DefaultRenderersFactory
import androidx.media3.exoplayer.ExoPlayer
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import java.util.Locale

private fun markTime(ms: Long): String {
    val s = ms.coerceAtLeast(0) / 1000
    return if (s < 3600) String.format(Locale.ROOT, "%d:%02d", s / 60, s % 60)
        else String.format(Locale.ROOT, "%d:%02d:%02d", s / 3600, s / 60 % 60, s % 60)
}

/** Kept only until the viewer closes, never retains a player or a file descriptor. */
internal class PlaybackPoint(var position: Long = 0, var speed: Float = 1f, var autoplay: Boolean = true)

/** The caller composes this for only the active item. No playback while the screen is backgrounded. */
@androidx.annotation.OptIn(androidx.media3.common.util.UnstableApi::class)
@Composable
internal fun OfflinePlayer(uri: Uri, title: String, video: Boolean, modifier: Modifier, point: PlaybackPoint,
                           inline: Boolean = false) {
    val ctx = LocalContext.current
    val owner = LocalLifecycleOwner.current
    // Release the codec and surface when the screen stops. Returning restores position, never sound.
    var foreground by remember(owner) { mutableStateOf(owner.lifecycle.currentState.isAtLeast(Lifecycle.State.STARTED)) }
    DisposableEffect(owner) {
        val lifecycle = LifecycleEventObserver { _, _ ->
            foreground = owner.lifecycle.currentState.isAtLeast(Lifecycle.State.STARTED)
        }
        owner.lifecycle.addObserver(lifecycle)
        onDispose { owner.lifecycle.removeObserver(lifecycle) }
    }
    if (!foreground) return
    val player = remember(uri, owner) {
        val lowRam = ctx.getSystemService(android.app.ActivityManager::class.java)?.isLowRamDevice == true
        val localBuffer = DefaultLoadControl.Builder()
            .setBufferDurationsMs(1500, if (lowRam) 6000 else 12_000, 400, 800)
            .setTargetBufferBytes((if (lowRam) 12 else 24) shl 20)
            .build()
        ExoPlayer.Builder(ctx, DefaultRenderersFactory(ctx).setEnableDecoderFallback(true))
            .setLoadControl(localBuffer)
            .setAudioAttributes(AudioAttributes.DEFAULT, true).setHandleAudioBecomingNoisy(true).build()
    }
    var playing by remember(uri) { mutableStateOf(false) }
    var loading by remember(uri) { mutableStateOf(true) }
    var error by remember(uri) { mutableStateOf("") }
    var seconds by remember(uri) { mutableLongStateOf(0L) }
    var duration by remember(uri) { mutableLongStateOf(0L) }
    var speed by remember(uri) { mutableFloatStateOf(point.speed) }
    var ratio by remember(uri) { mutableFloatStateOf(16f / 9) }
    var seeking by remember(uri) { mutableStateOf<Float?>(null) }
    var clip by remember(uri) { mutableStateOf<Boolean?>(null) }
    var awake by remember(owner) { mutableStateOf(owner.lifecycle.currentState.isAtLeast(Lifecycle.State.RESUMED)) }

    DisposableEffect(player, owner) {
        val observer = LifecycleEventObserver { _, event ->
            if (event == Lifecycle.Event.ON_PAUSE || event == Lifecycle.Event.ON_STOP) {
                awake = false
                player.pause()
            }
            if (event == Lifecycle.Event.ON_RESUME) awake = true
        }
        owner.lifecycle.addObserver(observer)
        player.addListener(object : Player.Listener {
            override fun onVideoSizeChanged(videoSize: VideoSize) {
                if (videoSize.width > 0 && videoSize.height > 0) {
                    ratio = (videoSize.width * videoSize.pixelWidthHeightRatio / videoSize.height).coerceIn(.1f, 12f)
                }
            }
            override fun onIsPlayingChanged(isPlaying: Boolean) { playing = isPlaying }
            override fun onPlaybackStateChanged(playbackState: Int) {
                loading = playbackState == Player.STATE_BUFFERING
                if (playbackState == Player.STATE_READY) {
                    duration = player.duration.coerceAtLeast(0L)
                    if (video && !player.currentTracks.isTypeSelected(C.TRACK_TYPE_VIDEO)) {
                        player.pause()
                        error = if (player.currentTracks.containsType(C.TRACK_TYPE_VIDEO))
                            "设备无法解码此视频，请尝试兼容编码" else "此文件没有可用视频轨道"
                    }
                }
            }
            override fun onPlayerError(e: PlaybackException) {
                loading = false
                error = "播放失败 · ${e.errorCodeName}"
            }
        })
        player.setMediaItem(MediaItem.fromUri(uri), point.position)
        player.setPlaybackSpeed(point.speed)
        player.prepare()
        player.playWhenReady = awake && point.autoplay
        point.autoplay = false
        onDispose {
            point.position = if (player.playbackState == Player.STATE_ENDED) 0L else player.currentPosition.coerceAtLeast(0)
            point.speed = player.playbackParameters.speed
            owner.lifecycle.removeObserver(observer)
            player.clearVideoSurface()
            player.release()
        }
    }
    LaunchedEffect(player, awake, playing) {
        while (awake) {
            seconds = player.currentPosition.coerceAtLeast(0L)
            if (!playing) break
            delay(250)
        }
    }
    val toggle = {
        if (!awake || player.playWhenReady && player.playbackState != Player.STATE_ENDED) player.pause() else {
            if (player.playbackState == Player.STATE_ENDED) player.seekTo(0)
            player.play()
        }
    }
    Column(modifier, horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.Center) {
        val display = if (inline) Modifier.fillMaxWidth().aspectRatio(ratio.coerceIn(.85f, 2.4f))
                      else Modifier.fillMaxWidth().weight(1f)
        if (video) {
            Box(display.clip(RoundedCornerShape(if (inline) 10.dp else 0.dp)).background(Color.Black)
                .semantics { onClick("播放或暂停") { if (error.isBlank()) toggle(); error.isBlank() } }
                .pointerInput(player, error, duration) {
                    if (error.isNotBlank()) return@pointerInput
                    detectTapGestures(onTap = { if (awake) toggle() }, onDoubleTap = { tap ->
                        if (awake && duration > 0) {
                            val step = if (tap.x < size.width / 2f) -10_000L else 10_000L
                            seconds = (player.currentPosition + step).coerceIn(0L, duration)
                            player.seekTo(seconds)
                        }
                    })
                }, contentAlignment = Alignment.Center) {
                AndroidView(factory = { TextureView(it).also(player::setVideoTextureView) },
                    modifier = Modifier.aspectRatio(ratio), update = { it.keepScreenOn = playing })
                if (loading) CircularProgressIndicator(color = Color.White, strokeWidth = 2.dp)
                if (!loading && !playing && error.isEmpty()) LIcon(LineIcons.PlayCircle, Color.White, 48.dp)
                if (error.isNotEmpty()) Text(error, Modifier.padding(18.dp), fontSize = 13.sp, color = Color.White)
            }
        } else if (!inline) {
            Box(Modifier.weight(1f).fillMaxWidth().background(P.subtle), contentAlignment = Alignment.Center) {
                LIcon(LineIcons.Music, P.accent, 64.dp)
            }
        }
        if (!video && error.isNotEmpty()) Text(error, color = P.err, fontSize = 13.sp)
        Row(Modifier.fillMaxWidth().padding(horizontal = 6.dp), verticalAlignment = Alignment.CenterVertically) {
            RoundIcon(if (playing) LineIcons.Pause else LineIcons.Play, toggle, tint = P.text,
                enabled = error.isEmpty())
            val position = seeking?.toLong() ?: seconds
            Text(markTime(position), color = P.text2, fontSize = 12.sp)
            Slider(value = position.coerceIn(0L, duration).toFloat(), onValueChange = { seeking = it },
                valueRange = 0f..duration.coerceAtLeast(1L).toFloat(), enabled = duration > 0 && error.isEmpty(),
                modifier = Modifier.weight(1f).padding(horizontal = 4.dp), onValueChangeFinished = {
                    seeking?.toLong()?.let { seconds = it; player.seekTo(it) }
                    seeking = null
                })
            Text(markTime(duration), color = P.text3, fontSize = 12.sp)
            var menu by remember { mutableStateOf(false) }
            Box {
                Text("${speed.toString().removeSuffix(".0")}×", color = P.accent, fontSize = 14.sp,
                    modifier = Modifier.clickable { menu = true }.padding(11.dp))
                DropdownMenu(menu, { menu = false }, containerColor = P.surface) {
                    for (rate in listOf(.5f, .75f, 1f, 1.25f, 1.5f, 2f)) DropdownMenuItem(
                        text = { Text("${rate}×", color = if (speed == rate) P.accent else P.text) },
                        onClick = { speed = rate; player.setPlaybackSpeed(rate); menu = false })
                }
            }
        }
        if (video && duration > 0 && error.isEmpty()) Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            OutlineButton("截取片段", icon = LineIcons.Scissors) { player.pause(); clip = false }
            OutlineButton("提取音频", icon = LineIcons.Music) { player.pause(); clip = true }
        }
        clip?.let { audioOnly ->
            ClipDialog(uri, title, audioOnly, duration, seconds, { player.seekTo(it); seconds = it }) { clip = null }
        }
    }
}

@Composable
private fun ClipDialog(uri: Uri, title: String, audioOnly: Boolean, duration: Long, position: Long,
                       seek: (Long) -> Unit, dismiss: () -> Unit) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val initial = if (audioOnly) 0f else position.coerceAtMost((duration - 1000).coerceAtLeast(0)).toFloat()
    var range by remember { mutableStateOf(initial..duration.toFloat()) }
    var busy by remember { mutableStateOf(false) }
    var failure by remember { mutableStateOf("") }
    AlertDialog(onDismissRequest = dismiss, containerColor = P.surface,
        title = { Text(if (audioOnly) "提取音频" else "截取视频", color = P.text) },
        text = {
            Column {
                Text("${markTime(range.start.toLong())}  –  ${markTime(range.endInclusive.toLong())}", color = P.text)
                RangeSlider(range, { range = it }, enabled = !busy, valueRange = 0f..duration.toFloat(),
                    onValueChangeFinished = { seek(range.start.toLong()) })
                Text(if (busy) "正在导出，请保留当前页面" else "另存为 ${if (audioOnly) "M4A" else "MP4"} 到下载目录的「导出」文件夹",
                    fontSize = 13.sp, color = P.text3)
                if (failure.isNotEmpty()) Text(failure, color = P.err)
            }
        },
        confirmButton = {
            TextButton(enabled = !busy && range.endInclusive - range.start >= 100f, onClick = {
                busy = true
                failure = ""
                scope.launch {
                    try {
                        MediaTools.save(ctx, uri, title, audioOnly, range.start.toLong(), range.endInclusive.toLong())
                        android.widget.Toast.makeText(ctx, "已保存到下载/${Storage.FOLDER}/导出", android.widget.Toast.LENGTH_SHORT).show()
                        dismiss()
                    } catch (e: CancellationException) { throw e }
                    catch (e: Exception) { failure = e.message ?: "导出失败" }
                    finally { busy = false }
                }
            }) { Text("导出") }
        },
        dismissButton = { TextButton(onClick = dismiss) { Text("取消") } })
}
