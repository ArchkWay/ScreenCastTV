package com.screencast.tv

import org.json.JSONObject
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL

data class PcFile(
    val id: String,
    val name: String,
    val sizeBytes: Long,
    val kind: FilesCatalog.Kind,
    val dir: String = "",
)

data class PcListing(
    val pcName: String,
    val files: List<PcFile>,
)

object PcLibrary {

    fun fetch(pc: PcServer): PcListing {
        val json = get(pc.listUrl)
        val root = JSONObject(json)
        val array = root.optJSONArray("files")
        val files = mutableListOf<PcFile>()
        for (i in 0 until (array?.length() ?: 0)) {
            val item = array?.optJSONObject(i) ?: continue
            val id = item.optString("id")
            val name = item.optString("name")
            if (id.isEmpty() || name.isEmpty()) continue
            files += PcFile(
                id = id,
                name = name,
                sizeBytes = item.optLong("size", -1L),
                kind = kindOf(item.optString("kind"), name),
                dir = normalizeDir(item.optString("dir")),
            )
        }
        return PcListing(root.optString("name").ifEmpty { pc.name }, files)
    }

    fun normalizeDir(dir: String): String {
        return dir.trim().replace('\\', '/').trim('/').replace(Regex("/+"), "/")
    }

    private fun kindOf(raw: String, name: String): FilesCatalog.Kind {
        return when (raw.lowercase()) {
            "video" -> FilesCatalog.Kind.VIDEO
            "audio" -> FilesCatalog.Kind.AUDIO
            "image" -> FilesCatalog.Kind.IMAGE
            else -> FilesCatalog.kind(java.io.File(name))
        }
    }

    private fun get(url: String): String {
        val connection = (URL(url).openConnection() as HttpURLConnection).apply {
            connectTimeout = 4000
            readTimeout = 6000
            requestMethod = "GET"
        }
        try {
            if (connection.responseCode != 200) {
                throw IOException("HTTP ${connection.responseCode}")
            }
            return connection.inputStream.bufferedReader(Charsets.UTF_8).use { it.readText() }
        } finally {
            connection.disconnect()
        }
    }
}
