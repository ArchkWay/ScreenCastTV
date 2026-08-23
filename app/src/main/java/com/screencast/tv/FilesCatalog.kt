package com.screencast.tv

import android.os.Environment
import java.io.File

data class TvFolder(
    val title: String,
    val dirNames: List<String>,
)

data class TvFile(
    val file: File,
    val folderTitle: String,
) {
    val name: String get() = file.name
    val sizeBytes: Long get() = file.length()
}

object FilesCatalog {
    val folders = listOf(
        TvFolder("Загрузки", listOf("Download", "Downloads")),
        TvFolder("Фильмы", listOf("Movies", "Video", "Videos")),
        TvFolder("Музыка", listOf("Music")),
        TvFolder("Фото", listOf("Pictures", "DCIM")),
    )

    fun rootsFor(folder: TvFolder): List<File> {
        val seen = linkedSetOf<String>()
        val result = mutableListOf<File>()
        val bases = mutableListOf<File>()
        @Suppress("DEPRECATION")
        Environment.getExternalStorageDirectory()?.let { bases += it }
        bases += File("/sdcard")
        bases += File("/storage/emulated/0")
        for (base in bases) {
            for (name in folder.dirNames) {
                val dir = File(base, name)
                val key = try {
                    dir.canonicalPath
                } catch (_: Exception) {
                    dir.absolutePath
                }
                if (seen.add(key) && dir.isDirectory) {
                    result += dir
                }
            }
        }
        return result
    }

    fun listFiles(folder: TvFolder): List<TvFile> {
        val seen = linkedSetOf<String>()
        val files = mutableListOf<TvFile>()
        for (root in rootsFor(folder)) {
            val children = root.listFiles() ?: continue
            for (child in children) {
                if (!child.isFile || child.name.startsWith(".")) continue
                val key = try {
                    child.canonicalPath
                } catch (_: Exception) {
                    child.absolutePath
                }
                if (seen.add(key)) {
                    files += TvFile(child, folder.title)
                }
            }
        }
        return files.sortedByDescending { it.file.lastModified() }
    }

    fun formatSize(bytes: Long): String {
        if (bytes < 0L) return "?"
        if (bytes < 1024) return "$bytes Б"
        val kb = bytes / 1024.0
        if (kb < 1024) return String.format("%.0f КБ", kb)
        val mb = kb / 1024.0
        if (mb < 1024) return String.format("%.1f МБ", mb)
        return String.format("%.2f ГБ", mb / 1024.0)
    }

    fun space(): Pair<Long, Long> {
        val dir = Environment.getExternalStorageDirectory() ?: File("/sdcard")
        return try {
            val stat = android.os.StatFs(dir.absolutePath)
            stat.availableBytes to stat.totalBytes
        } catch (_: Exception) {
            -1L to -1L
        }
    }

    fun kind(file: File): Kind {
        val ext = file.extension.lowercase()
        return when (ext) {
            "mp4", "mkv", "avi", "mov", "webm", "ts", "m4v", "3gp" -> Kind.VIDEO
            "mp3", "flac", "aac", "wav", "m4a", "ogg", "wma" -> Kind.AUDIO
            "jpg", "jpeg", "png", "gif", "webp", "bmp" -> Kind.IMAGE
            else -> Kind.OTHER
        }
    }

    enum class Kind { VIDEO, AUDIO, IMAGE, OTHER }
}
