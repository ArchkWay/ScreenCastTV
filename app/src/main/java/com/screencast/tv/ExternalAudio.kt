package com.screencast.tv

import android.net.Uri
import java.io.File
import java.util.Locale

data class VoiceOver(val uri: Uri, val label: String)

/**
 * Внешние дорожки рядом с фильмом: то же имя или префикс + « AVO (Goblin).ac3».
 */
object ExternalAudio {

    fun isSidecar(videoName: String, audioName: String): Boolean {
        if (videoName.equals(audioName, ignoreCase = true)) return false
        if (FilesCatalog.kind(File(audioName)) != FilesCatalog.Kind.AUDIO) return false
        val stem = stemOf(videoName)
        val audioStem = stemOf(audioName)
        if (!audioStem.startsWith(stem, ignoreCase = true)) return false
        if (audioStem.length == stem.length) return true
        val next = audioStem[stem.length]
        return !next.isLetterOrDigit()
    }

    fun label(videoName: String, audioName: String): String {
        val stem = stemOf(videoName)
        val audioStem = stemOf(audioName)
        var extra = if (audioStem.length > stem.length) {
            audioStem.substring(stem.length).trim(' ', '.', '-', '_', '[', ']')
        } else {
            ""
        }
        if (extra.isEmpty()) {
            val ext = File(audioName).extension.uppercase(Locale.US)
            return if (ext.isEmpty()) "Озвучка" else "Озвучка · $ext"
        }
        val paren = PAREN.findAll(extra).lastOrNull()
        if (paren != null) {
            val inside = paren.groupValues[1].trim()
            if (inside.isNotEmpty()) return inside
        }
        extra = extra.replace(Regex("""(?i)\bAVO\b"""), "").trim(' ', '.', '-', '_', '[', ']')
        return extra.ifEmpty { "Озвучка" }
    }

    fun findLocal(video: File): List<VoiceOver> {
        val dir = video.parentFile ?: return emptyList()
        val children = dir.listFiles() ?: return emptyList()
        val videos = children
            .filter { it.isFile && FilesCatalog.kind(it) == FilesCatalog.Kind.VIDEO }
            .map { it.name }
        return children
            .filter { it.isFile && ownedBy(video.name, it.name, videos) }
            .sortedWith { a, b -> FilesCatalog.compareNames(a.name, b.name) }
            .map { VoiceOver(Uri.fromFile(it), label(video.name, it.name)) }
    }

    fun findRemote(videoName: String, dir: String, files: List<PcFile>, server: PcServer): List<VoiceOver> {
        val videos = files
            .filter { it.dir == dir && it.kind == FilesCatalog.Kind.VIDEO }
            .map { it.name }
        return files
            .filter {
                it.dir == dir &&
                    it.kind == FilesCatalog.Kind.AUDIO &&
                    ownedBy(videoName, it.name, videos)
            }
            .sortedWith { a, b -> FilesCatalog.compareNames(a.name, b.name) }
            .map { VoiceOver(Uri.parse(server.fileUrl(it.id)), label(videoName, it.name)) }
    }

    /** «Film.ac3» не забирает озвучку «Film Part 2.ac3», если рядом лежит более длинное имя. */
    private fun ownedBy(videoName: String, audioName: String, videoNames: List<String>): Boolean {
        if (!isSidecar(videoName, audioName)) return false
        val stemLen = stemOf(videoName).length
        return videoNames.none { other ->
            !other.equals(videoName, ignoreCase = true) &&
                isSidecar(other, audioName) &&
                stemOf(other).length > stemLen
        }
    }

    private fun stemOf(name: String): String {
        val dot = name.lastIndexOf('.')
        return if (dot > 0) name.substring(0, dot) else name
    }

    private val PAREN = Regex("""\(([^)]+)\)""")
}
