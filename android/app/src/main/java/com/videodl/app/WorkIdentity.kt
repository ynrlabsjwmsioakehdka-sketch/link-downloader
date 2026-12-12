package com.videodl.app

import java.net.URI

/** Identify only canonical single works. Preserve the original URL for the parser. */
internal fun workKey(url: String): String {
    val uri = runCatching { URI(url) }.getOrNull() ?: return url
    val host = uri.host?.lowercase()?.removePrefix("www.") ?: return url
    val parts = uri.path.orEmpty().trim('/').split('/')
    fun query(key: String) = uri.rawQuery?.split('&')?.firstOrNull { it.startsWith("$key=") }?.substringAfter('=')
    if (parts.size == 2) {
        val (type, id) = parts
        if (id.isEmpty()) return url
        when (host) {
            "bilibili.com", "m.bilibili.com" -> if (type == "video" && id.startsWith("BV")) {
                val part = query("p")?.toIntOrNull()?.takeIf { it > 0 } ?: 1
                return "bili/$id/$part"
            }
            "douyin.com" -> if (type in setOf("note", "video") && id.all { it.isDigit() }) return "douyin/$id"
            "mp.weixin.qq.com" -> if (type == "s") return "wechat/$id"
            "xiaohongshu.com" -> if (type == "explore") return "xhs/$id"
        }
    }
    if (host == "xiaohongshu.com" && parts.size == 3 && parts[0] == "discovery" && parts[1] == "item") {
        return "xhs/" + parts[2]
    }
    return url
}
