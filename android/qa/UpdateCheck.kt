package com.videodl.app

import java.io.File
import java.nio.file.Files
import java.security.MessageDigest

/** Simulate an older install, a permission round trip and the two real hand-off callbacks. */
internal fun checkUpdate() {
    val repo = "https://github.com/example/project"
    val name = "WanxiangDownloader-2.13.0-android.apk"
    val tag = "v2.13.0"
    val bytes = ByteArray(600_000) { (it * 17).toByte() }
    val digest = MessageDigest.getInstance("SHA-256").digest(bytes).joinToString("") { "%02x".format(it) }
    val release = AppRelease("2.13.0", "$repo/releases/tag/$tag", "$repo/releases/download/$tag/$name", "",
        size = bytes.size.toLong(), tag = tag, name = name, digest = digest)
    check(release.officialApk(repo))
    listOf(release.copy(download = "https://example.org/$name"), release.copy(page = "$repo/releases/latest"),
        release.copy(name = "debug.apk"), release.copy(size = 0), release.copy(digest = "invalid"),
        release.copy(version = "2.12.1")).forEach { check(!it.officialApk(repo)) }

    val folder = Files.createTempDirectory("update-check").toFile()
    val apk = File(folder, name)
    val current = ApkIdentity("example.app", "2.12.1", 25, setOf("A"))
    val target = current.copy(version = release.version, code = 26)
    fun verify(candidate: ApkIdentity = target, cancelled: () -> Boolean = { false }) =
        VerifiedUpdate.verify(release, folder, apk, current, cancelled) { candidate }
    val calls = mutableListOf<String>()
    fun dispatch(verified: VerifiedUpdate, idle: Boolean, allowed: Boolean) {
        verified.handOff(release, idle, allowed, { calls.add("settings") }) {
            check(it == apk.canonicalFile)
            calls.add("installer")
        }
    }
    try {
        apk.writeBytes(bytes)
        val initial = verify()
        check(runCatching { dispatch(initial, idle = false, allowed = true) }.exceptionOrNull()?.message == ACTIVE_TASKS)
        check(calls.isEmpty())
        dispatch(initial, idle = true, allowed = false)
        check(calls == listOf("settings"))
        apk.writeBytes(bytes.reversedArray())
        check(runCatching { dispatch(verify(), true, true) }.isFailure && !apk.exists())
        apk.writeBytes(bytes.copyOf(bytes.size - 1))
        check(runCatching { verify() }.isFailure && !apk.exists())
        for (bad in listOf(target.copy(id = "other"), target.copy(signers = setOf("B")), target.copy(signers = emptySet()),
            target.copy(version = "2.13.1"), target.copy(code = current.code), target.copy(code = current.code - 1))) {
            apk.writeBytes(bytes)
            check(runCatching { dispatch(verify(bad), true, true) }.isFailure && !apk.exists())
        }
        apk.writeBytes(bytes)
        var checks = 0
        check(runCatching { verify { ++checks == 2 } }.exceptionOrNull() is InterruptedException)
        check(calls == listOf("settings"))
        dispatch(verify(), idle = true, allowed = true)
        check(calls == listOf("settings", "installer"))
        println("Passed Android update checks: origin, active jobs, cancellation, package, recheck and installer hand-off")
    } finally {
        folder.deleteRecursively()
    }
}
