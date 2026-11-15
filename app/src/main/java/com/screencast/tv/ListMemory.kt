package com.screencast.tv

import android.content.Context

/** Последний файл в списках: чтобы при следующем заходе сразу проскроллить к нему. */
object ListMemory {

    data class Cursor(
        val name: String,
        val sizeBytes: Long,
        val folder: String = "",
        val folderRow: Boolean = false,
    )

    fun savePc(
        context: Context,
        name: String,
        sizeBytes: Long,
        folder: String = "",
        folderRow: Boolean = false,
    ) {
        save(
            context,
            KEY_PC_NAME,
            KEY_PC_SIZE,
            KEY_PC_FOLDER,
            name,
            sizeBytes,
            folder,
            folderRow,
            KEY_PC_FOLDER_ROW,
        )
    }

    fun loadPc(context: Context): Cursor? =
        load(context, KEY_PC_NAME, KEY_PC_SIZE, KEY_PC_FOLDER, KEY_PC_FOLDER_ROW)

    fun saveTv(context: Context, name: String, sizeBytes: Long, folder: String) {
        save(context, KEY_TV_NAME, KEY_TV_SIZE, KEY_TV_FOLDER, name, sizeBytes, folder)
    }

    fun loadTv(context: Context): Cursor? = load(context, KEY_TV_NAME, KEY_TV_SIZE, KEY_TV_FOLDER)

    private fun save(
        context: Context,
        nameKey: String,
        sizeKey: String,
        folderKey: String?,
        name: String,
        sizeBytes: Long,
        folder: String,
        folderRow: Boolean = false,
        folderRowKey: String? = null,
    ) {
        val trimmed = name.trim()
        if (trimmed.isEmpty()) return
        val editor = prefs(context).edit()
            .putString(nameKey, trimmed)
            .putLong(sizeKey, sizeBytes)
        if (folderKey != null) editor.putString(folderKey, folder)
        if (folderRowKey != null) editor.putBoolean(folderRowKey, folderRow)
        editor.apply()
    }

    private fun load(
        context: Context,
        nameKey: String,
        sizeKey: String,
        folderKey: String?,
        folderRowKey: String? = null,
    ): Cursor? {
        val name = prefs(context).getString(nameKey, null)?.trim().orEmpty()
        if (name.isEmpty()) return null
        return Cursor(
            name = name,
            sizeBytes = prefs(context).getLong(sizeKey, -1L),
            folder = folderKey?.let { prefs(context).getString(it, "") }.orEmpty(),
            folderRow = folderRowKey?.let { prefs(context).getBoolean(it, false) } ?: false,
        )
    }

    private fun prefs(context: Context) =
        context.applicationContext.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    private const val PREFS = "list_cursor"
    private const val KEY_PC_NAME = "pc_name"
    private const val KEY_PC_SIZE = "pc_size"
    private const val KEY_PC_FOLDER = "pc_folder"
    private const val KEY_PC_FOLDER_ROW = "pc_folder_row"
    private const val KEY_TV_NAME = "tv_name"
    private const val KEY_TV_SIZE = "tv_size"
    private const val KEY_TV_FOLDER = "tv_folder"
}
