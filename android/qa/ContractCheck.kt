package com.videodl.app

/** The same classes that Compose uses. No Android runtime or network required. */
fun main() {
    checkUpdate()
    fun same(a: String, b: String) = check(workKey(a) == workKey(b))
    fun different(a: String, b: String) = check(workKey(a) != workKey(b))

    val bili = "https://www.bilibili.com/video/BV1GJ411x7h7"
    same(bili, "https://m.bilibili.com/video/BV1GJ411x7h7/?p=1&share_source=mobile")
    different(bili, "$bili?p=2")
    different("$bili?p=2", "$bili?p=3")
    same("https://www.douyin.com/video/123", "https://douyin.com/note/123?share=1")
    same("https://www.xiaohongshu.com/discovery/item/abc", "https://xiaohongshu.com/explore/abc?share=1")
    same("https://mp.weixin.qq.com/s/abc", "https://mp.weixin.qq.com/s/abc?route=timeline")
    different("https://mp.weixin.qq.com/s?mid=4", "https://mp.weixin.qq.com/s?mid=3")
    different("https://example.org/video/123", "https://douyin.com/video/123")
    different("https://v.douyin.com/a", "https://v.douyin.com/b")
    val gate = ProgressGate()
    val events = (0L until 1000L).count { gate.accept(it, "download", false) }
    check(events == 8)
    check(gate.accept(999, "download", true))
    check(!gate.accept(999, "download", true))
    check(gate.accept(999, "merge", false))
    check(gate.accept(1000, "merge", true))
    println("Passed 9 work identity and 5 progress checks. 1000 byte callbacks in 1 s -> $events updates + completion")
}
