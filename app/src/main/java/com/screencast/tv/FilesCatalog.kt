package com.screencast.tv

import android.content.Context
import android.os.Environment
import android.provider.MediaStore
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
        TvFolder("Загрузки", listOf("Download", "Downloads", "Documents", "MIUI/Downloads")),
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

    fun listFiles(folder: TvFolder, context: Context? = null): List<TvFile> {
        val seen = linkedSetOf<String>()
        val files = mutableListOf<TvFile>()
        for (root in rootsFor(folder)) {
            collect(root, folder.title, files, seen, 0)
        }
        if (context != null) addFromStore(context, folder, files, seen)
        return files.sortedByDescending { it.file.lastModified() }
    }

    fun fingerprint(files: List<TvFile>): String {
        return files.joinToString("|") { keyOf(it.file) + ":" + it.sizeBytes }
    }

    private fun collect(
        dir: File,
        title: String,
        files: MutableList<TvFile>,
        seen: MutableSet<String>,
        depth: Int,
    ) {
        val children = dir.listFiles() ?: return
        for (child in children) {
            if (child.name.startsWith(".")) continue
            if (child.isFile) {
                if (incomplete(child.name)) continue
                val key = keyOf(child)
                if (seen.add(key)) files += TvFile(child, title)
            } else if (child.isDirectory && depth < MAX_DEPTH && child.name !in SKIP_DIRS) {
                collect(child, title, files, seen, depth + 1)
            }
        }
    }

    /** Браузер кладёт файл в медиатеку раньше, чем папка начинает его отдавать через listFiles. */
    private fun addFromStore(
        context: Context,
        folder: TvFolder,
        files: MutableList<TvFile>,
        seen: MutableSet<String>,
    ) {
        val prefixes = rootsFor(folder).map { it.absolutePath.trimEnd('/') }
        if (prefixes.isEmpty()) return
        val data = MediaStore.MediaColumns.DATA
        val where = prefixes.joinToString(" OR ") { "$data LIKE ?" }
        val args = prefixes.map { "$it/%" }.toTypedArray()
        try {
            context.contentResolver.query(
                MediaStore.Files.getContentUri("external"),
                arrayOf(data),
                where,
                args,
                null,
            )?.use { cursor ->
                val at = cursor.getColumnIndexOrThrow(data)
                while (cursor.moveToNext()) {
                    val path = cursor.getString(at) ?: continue
                    val file = File(path)
                    if (!file.isFile || file.name.startsWith(".") || incomplete(file.name)) continue
                    if (seen.add(keyOf(file))) files += TvFile(file, folder.title)
                }
            }
        } catch (_: Exception) {
        }
    }

    private fun keyOf(file: File): String {
        return try {
            file.canonicalPath
        } catch (_: Exception) {
            file.absolutePath
        }
    }

    private fun incomplete(name: String): Boolean {
        val lower = name.lowercase()
        return INCOMPLETE.any { lower.endsWith(it) }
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
            "mp3", "flac", "aac", "wav", "m4a", "ogg", "wma",
            "ac3", "eac3", "dts", "mka", "opus",
            -> Kind.AUDIO
            "jpg", "jpeg", "png", "gif", "webp", "bmp" -> Kind.IMAGE
            else -> Kind.OTHER
        }
    }

    enum class Kind { VIDEO, AUDIO, IMAGE, OTHER }

    /** S02E2 перед S02E10, а не после S02E10. */
    fun compareNames(left: String, right: String): Int {
        val a = left.lowercase()
        val b = right.lowercase()
        var i = 0
        var j = 0
        while (i < a.length && j < b.length) {
            if (a[i].isDigit() && b[j].isDigit()) {
                var ie = i
                while (ie < a.length && a[ie].isDigit()) ie++
                var je = j
                while (je < b.length && b[je].isDigit()) je++
                val na = a.substring(i, ie).trimStart('0').ifEmpty { "0" }.toLongOrNull() ?: 0L
                val nb = b.substring(j, je).trimStart('0').ifEmpty { "0" }.toLongOrNull() ?: 0L
                if (na != nb) return na.compareTo(nb)
                i = ie
                j = je
            } else {
                val cmp = a[i].compareTo(b[j])
                if (cmp != 0) return cmp
                i++
                j++
            }
        }
        return (a.length - i).compareTo(b.length - j)
    }

    private val SKIP_DIRS = setOf("Android", "lost+found", "thumbnails", ".thumbnails")
    private val INCOMPLETE = listOf(".crdownload", ".part", ".tmp", ".download", ".!qb", ".aria2")
    private const val MAX_DEPTH = 3
}
