package com.videodl.app

/** Coalesce bytes-only callbacks before they reach the main dispatcher. */
internal class ProgressGate {
    private var stage: String? = null
    private var last = 0L
    private var complete = false

    @Synchronized
    fun accept(now: Long, phase: String, finished: Boolean): Boolean {
        if (stage == phase && now - last < 125 && (!finished || complete)) return false
        stage = phase
        last = now
        complete = finished
        return true
    }
}
