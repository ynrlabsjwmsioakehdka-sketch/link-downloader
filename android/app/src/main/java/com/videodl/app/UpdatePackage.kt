package com.videodl.app

import java.io.File
import java.security.MessageDigest

/** Release notes and the immutable metadata of the one APK selected by the update check. */
data class AppRelease(val version: String, val page: String, val download: String, val notes: String,
                      val sections: List<Pair<String, List<String>>> = emptyList(), val published: String = "", val size: Long = 0,
                      val tag: String = "", val name: String = "", val digest: String = "") {
    fun officialApk(repo: String): Boolean =
        tag.matches(Regex("""v[0-9]+\.[0-9]+\.[0-9]+""")) &&
            version.matches(Regex("""[0-9]+\.[0-9]+\.[0-9]+""")) &&
            name == "WanxiangDownloader-$version-android.apk" &&
            page == "$repo/releases/tag/$tag" && download == "$repo/releases/download/$tag/$name" &&
            size in 1L..(1024L * 1024 * 1024) && digest.matches(Regex("[0-9a-f]{64}"))
}

internal data class ApkIdentity(val id: String, val version: String?, val code: Long, val signers: Set<String>)

/** Read the file again after returning from system settings. Never trust the previous verification. */
internal class VerifiedUpdate private constructor(val release: AppRelease, private val file: File) {
    companion object {
        fun verify(
            release: AppRelease, folder: File, path: File, installed: ApkIdentity,
            cancelled: () -> Boolean, inspect: (File) -> ApkIdentity,
        ): VerifiedUpdate {
            val file = path.canonicalFile
            check(file.parentFile == folder.canonicalFile && file.name == release.name) { "安装包路径无效" }
            try {
                check(file.isFile && file.length() == release.size) { "安装包已失效，请重新下载" }
                val sha = MessageDigest.getInstance("SHA-256")
                file.inputStream().use { input ->
                    val buffer = ByteArray(256 * 1024)
                    while (true) {
                        if (cancelled()) throw InterruptedException()
                        val count = input.read(buffer)
                        if (count < 0) break
                        sha.update(buffer, 0, count)
                    }
                }
                check(sha.digest().joinToString("") { "%02x".format(it) } == release.digest) {
                    "安装包 SHA-256 校验失败，请重新下载"
                }
                val next = inspect(file)
                check(next.id == installed.id && next.version == release.version && next.code > installed.code &&
                    installed.signers.isNotEmpty() && next.signers == installed.signers) {
                    "应用标识、版本或签名不匹配，已停止安装"
                }
                return VerifiedUpdate(release, file)
            } catch (e: Exception) {
                if (e !is InterruptedException) file.delete()
                throw e
            }
        }
    }

    /** Recheck live tasks at the last possible point, including after a trip to Settings. */
    fun handOff(current: AppRelease, idle: Boolean, allowed: Boolean, settings: () -> Unit, install: (File) -> Unit) {
        check(current == release && file.isFile && file.length() == release.size) { "安装包已失效，请重试" }
        check(idle) { ACTIVE_TASKS }
        if (allowed) install(file) else settings()
    }
}

internal const val ACTIVE_TASKS = "还有任务正在运行或排队。为避免丢失进度，请等任务完成后再更新。"
