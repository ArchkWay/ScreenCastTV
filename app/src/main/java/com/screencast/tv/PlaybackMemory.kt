package com.screencast.tv

import android.content.Context

/** Таймкод по файлу: ключ — название + размер, чтобы один и тот же фильм узнавался с ПК и с ТВ. */
object PlaybackMemory {

    fun id(name: String, sizeBytes: Long): String {
        return name.trim().lowercase() + "|" + sizeBytes
    }

    fun load(context: Context, id: String): Long {
        if (id.isBlank()) return 0L
        return prefs(context).getLong(id, 0L).coerceAtLeast(0L)
    }

    fun save(context: Context, id: String, positionMs: Long, durationMs: Long) {
        if (id.isBlank()) return
        val finished = durationMs > 0L && positionMs >= durationMs - END_GAP_MS
        if (positionMs < MIN_SAVE_MS || finished) {
            clear(context, id)
            return
        }
        prefs(context).edit().putLong(id, positionMs).apply()
    }

    fun clear(context: Context, id: String) {
        if (id.isBlank()) return
        prefs(context).edit().remove(id).apply()
    }

    private fun prefs(context: Context) =
        context.applicationContext.getSharedPreferences("playback", Context.MODE_PRIVATE)

    private const val MIN_SAVE_MS = 5_000L
    private const val END_GAP_MS = 10_000L
}
