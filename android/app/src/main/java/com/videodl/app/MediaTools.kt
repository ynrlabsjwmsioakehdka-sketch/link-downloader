package com.videodl.app

import android.content.Context
import android.net.Uri
import android.os.Handler
import android.os.Looper
import androidx.media3.common.MediaItem
import androidx.media3.common.MimeTypes
import androidx.media3.transformer.Composition
import androidx.media3.transformer.EditedMediaItem
import androidx.media3.transformer.ExportException
import androidx.media3.transformer.ExportResult
import androidx.media3.transformer.Transformer
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.job
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withContext
import java.io.File
import kotlin.coroutines.resume
import kotlin.coroutines.resumeWithException

/** Local processing only. Release the codec on the same looper that created it, before deleting the temporary file. */
internal object MediaTools {
    suspend fun save(ctx: Context, source: Uri, title: String, audioOnly: Boolean, startMs: Long, endMs: Long): Uri {
        val job = currentCoroutineContext().job
        val suffix = if (audioOnly) ".m4a" else ".mp4"
        val name = Storage.safeName(title) + (if (audioOnly) " [音频]" else " [片段]") + suffix
        val tmp = withContext(Dispatchers.IO) { File.createTempFile("export-", suffix, ctx.cacheDir) }
        try {
            withContext(Dispatchers.Main.immediate) { transcode(ctx, source, tmp, audioOnly, startMs, endMs) }
            return withContext(Dispatchers.IO) {
                check(tmp.length() > 0) { "没有可导出的轨道" }
                Storage.saveToDownloads(ctx, tmp, name, if (audioOnly) "audio/mp4" else "video/mp4", "导出") {
                    !job.isActive
                }
            }
        } finally { tmp.delete() }
    }

    @androidx.annotation.OptIn(androidx.media3.common.util.UnstableApi::class)
    private suspend fun transcode(ctx: Context, source: Uri, file: File, audioOnly: Boolean, from: Long, to: Long) =
        suspendCancellableCoroutine<Unit> { cont ->
            val clip = MediaItem.ClippingConfiguration.Builder().setStartPositionMs(from).setEndPositionMs(to).build()
            val media = MediaItem.Builder().setUri(source).setClippingConfiguration(clip).build()
            val edited = EditedMediaItem.Builder(media).setRemoveVideo(audioOnly).build()
            val builder = Transformer.Builder(ctx).setAudioMimeType(MimeTypes.AUDIO_AAC)
            if (!audioOnly) builder.setVideoMimeType(MimeTypes.VIDEO_H264)
            val transformer = builder.addListener(object : Transformer.Listener {
                override fun onCompleted(composition: Composition, exportResult: ExportResult) {
                    if (cont.isActive) cont.resume(Unit)
                }

                override fun onError(composition: Composition, exportResult: ExportResult, exportException: ExportException) {
                    if (cont.isActive) cont.resumeWithException(
                        IllegalStateException("当前设备无法导出此编码 · ${exportException.errorCodeName}"))
                }
            }).build()
            cont.invokeOnCancellation {
                if (Looper.myLooper() == Looper.getMainLooper()) transformer.cancel()
                else Handler(Looper.getMainLooper()).post { transformer.cancel() }
            }
            if (cont.isActive) transformer.start(edited, file.absolutePath)
        }
}
