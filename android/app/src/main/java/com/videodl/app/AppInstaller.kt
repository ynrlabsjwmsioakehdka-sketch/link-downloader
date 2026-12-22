package com.videodl.app

import android.app.Activity
import android.app.Application
import android.content.ClipData
import android.content.Intent
import android.content.pm.PackageInfo
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Bundle
import android.provider.Settings
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.core.content.FileProvider
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.io.File
import java.util.concurrent.atomic.AtomicBoolean

/** Only the APK subdirectory can be shared. The URI grant lasts for the installer activity. */
class UpdateFileProvider : FileProvider()

/** Methods called by the Python transport on Dispatchers.IO. */
class UpdateObserver(private val job: Job, private val onProgress: (Int) -> Unit) {
    val stop = AtomicBoolean()
    fun cancelled() = stop.get() || !job.isActive
    fun progress(value: Int) {
        if (!cancelled()) onProgress(value.coerceIn(0, 100))
    }
}

private fun PackageInfo.identity() = ApkIdentity(packageName, versionName, longVersionCode,
    signingInfo?.apkContentsSigners?.map { it.toCharsString() }?.toSet().orEmpty())

private fun AppRelease.metadata() = JSONObject().put("version", version).put("tag", tag).put("page", page)
    .put("name", name).put("digest", digest).put("size", size).put("download", download)

/** Owned by the ViewModel. Never retains an Activity or starts UI from a background callback. */
class AppInstaller(private val app: Application, private val scope: CoroutineScope, private val idle: () -> Boolean) {
    var sourceAllowed by mutableStateOf(false)
        private set
    var busy by mutableStateOf(false)
        private set
    var percent by mutableStateOf(0)
        private set
    var status by mutableStateOf("")
        private set
    internal var ready by mutableStateOf<VerifiedUpdate?>(null)
        private set
    private var observer: UpdateObserver? = null
    private var awaitingPermission: AppRelease? = null
    private val home get() = File(app.cacheDir, "app-updates/ready")

    fun cancel() {
        ready = null
        awaitingPermission = null
        observer?.let {
            it.stop.set(true)
            status = "正在取消更新…"
        }
    }

    fun prepare(rel: AppRelease, cachedOnly: Boolean = false) {
        if (busy || BuildConfig.DEBUG || !rel.officialApk(BuildConfig.GITHUB_URL)) return
        if (!cachedOnly && !idle()) {
            status = ACTIVE_TASKS
            return
        }
        busy = true
        ready = null
        percent = if (cachedOnly) 100 else 0
        status = if (cachedOnly) "正在重新核对安装包" else "正在下载安装包"
        scope.launch {
            lateinit var monitor: UpdateObserver
            monitor = UpdateObserver(coroutineContext[Job]!!) { value ->
                launch {
                    if (busy && observer === monitor && !monitor.cancelled()) {
                        percent = value
                        if (value == 100) status = "正在核对文件和应用签名"
                    }
                }
            }
            observer = monitor
            try {
                val verified = withContext(Dispatchers.IO) {
                    val apk = if (cachedOnly) File(home, rel.name) else {
                        val result = PyBridge.prepareAppUpdate(rel.metadata().toString(), home.absolutePath, monitor)
                        check(result.optBoolean("ok")) { result.optString("error", "下载失败，请重试") }
                        File(result.getString("path"))
                    }
                    val pm = app.packageManager
                    val flags = PackageManager.GET_SIGNING_CERTIFICATES
                    val installed = pm.getPackageInfo(app.packageName, flags).identity()
                    val update = VerifiedUpdate.verify(rel, home, apk, installed, monitor::cancelled) { file ->
                        pm.getPackageArchiveInfo(file.absolutePath, flags)?.identity() ?: error("系统未能读取安装包")
                    }
                    home.listFiles()?.filter { it.name != rel.name && it.extension == "apk" }?.forEach { it.delete() }
                    update
                }
                ensureActive()
                if (!monitor.cancelled()) {
                    status = "已核对文件、版本和应用签名"
                    ready = verified
                } else status = "已取消更新"
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                status = if (monitor.cancelled()) "已取消更新" else e.message ?: "无法更新，请稍后重试"
            } finally {
                observer = null
                busy = false
            }
        }
    }

    /** Save only trusted metadata, never an arbitrary path or a previous verification result. */
    fun savePermission(out: Bundle) {
        awaitingPermission?.let { out.putString("update.permission", it.metadata().toString()) }
    }

    fun restorePermission(saved: Bundle): AppRelease? {
        if (BuildConfig.DEBUG) return null
        val json = saved.getString("update.permission") ?: return null
        return runCatching {
            val r = JSONObject(json)
            AppRelease(r.getString("version"), r.getString("page"), r.getString("download"), "",
                size = r.getLong("size"), tag = r.getString("tag"), name = r.getString("name"),
                digest = r.getString("digest"))
        }.getOrNull()?.takeIf { it.officialApk(BuildConfig.GITHUB_URL) }?.also { awaitingPermission = it }
    }

    fun permissionReturned() {
        sourceAllowed = canInstall()
        val rel = awaitingPermission ?: return
        awaitingPermission = null
        if (sourceAllowed) prepare(rel, cachedOnly = true)
        else status = "未允许安装更新。再次点击「下载并安装」可重新授权。"
    }

    private fun canInstall() = runCatching { app.packageManager.canRequestPackageInstalls() }.getOrDefault(false)

    /** Called once from the resumed activity. Only Android can approve the final installation. */
    fun requestInstall(activity: Activity, rel: AppRelease) {
        val update = ready ?: return
        ready = null
        try {
            update.handOff(rel, idle(), canInstall(), settings = {
                awaitingPermission = rel
                status = "请开启「允许来自此来源的应用」，返回后会重新核对安装包。"
                activity.startActivity(Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                    Uri.parse("package:" + app.packageName)))
            }, install = { file ->
                val uri = FileProvider.getUriForFile(app, app.packageName + ".updates", file)
                val intent = Intent(Intent.ACTION_VIEW).apply {
                    setDataAndType(uri, "application/vnd.android.package-archive")
                    clipData = ClipData.newRawUri("apk", uri)
                    addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                }
                activity.startActivity(intent)
                status = "已交给系统安装器。若已取消，可再次点击「下载并安装」。"
            })
        } catch (e: Exception) {
            status = when {
                awaitingPermission != null -> "请在系统设置中允许万象下载器安装未知来源应用，然后重试。"
                e is IllegalStateException -> e.message ?: "无法继续安装，请重试"
                else -> "未能打开系统安装器，请检查安装权限后重试"
            }
            awaitingPermission = null
        }
    }
}
