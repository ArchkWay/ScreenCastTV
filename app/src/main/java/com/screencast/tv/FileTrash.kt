package com.screencast.tv

import android.app.RecoverableSecurityException
import android.content.ContentResolver
import android.content.ContentUris
import android.content.Context
import android.content.IntentSender
import android.media.MediaScannerConnection
import android.net.Uri
import android.os.Build
import android.os.Environment
import android.provider.MediaStore
import android.util.Log
import java.io.File
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/**
 * Удаление файлов с ТВ.
 *
 * На Android 11+ обычный File.delete() работает только для своих файлов или при
 * «Доступе ко всем файлам». Всё остальное сносится через MediaStore, а если и там
 * прав нет — системным диалогом подтверждения, для которого файл обязан быть
 * проиндексирован, поэтому при промахе запускаем сканирование вручную.
 */
object FileTrash {

    private const val TAG = "FileTrash"
    private const val SCAN_TIMEOUT_MS = 4000L

    sealed class Result {
        object Gone : Result()
        class NeedConsent(val sender: IntentSender, val pending: List<File>) : Result()
        class Failed(val reason: String) : Result()
    }

    fun fullAccess(): Boolean = Build.VERSION.SDK_INT < 30 || Environment.isExternalStorageManager()

    /** Блокирует поток: сканирование MediaStore нельзя дёргать из главного. */
    fun remove(context: Context, files: List<File>): Result {
        if (files.isEmpty()) return Result.Gone
        val stubborn = files.filterNot { direct(it) }
        if (stubborn.isEmpty()) {
            files.forEach { reindex(context, it) }
            return Result.Gone
        }
        val uris = linkedSetOf<Uri>()
        val problems = linkedSetOf<String>()
        var recoverable: IntentSender? = null
        for (file in stubborn) {
            val known = locate(context, file)
            if (known.isEmpty()) {
                Log.w(TAG, "нет записи в MediaStore: ${file.absolutePath}")
                problems += "нет в медиатеке"
                continue
            }
            uris += known
            for (uri in known) {
                try {
                    context.contentResolver.delete(uri, null, null)
                } catch (error: SecurityException) {
                    if (recoverable == null) recoverable = consent(error)
                    problems += "нет прав на запись"
                } catch (error: Exception) {
                    Log.w(TAG, "delete $uri", error)
                    problems += error.javaClass.simpleName
                }
            }
        }
        val left = stubborn.filter { it.exists() }
        if (left.isEmpty()) {
            files.forEach { reindex(context, it) }
            return Result.Gone
        }
        val sender = request(context.contentResolver, uris.toList()) ?: recoverable
        if (sender != null) return Result.NeedConsent(sender, left)
        Log.w(TAG, "нечем удалить ${left.size} файл(ов), полный доступ: ${fullAccess()}, причины: $problems")
        return Result.Failed(problems.joinToString(", ").ifBlank { "система запретила" })
    }

    /** Сообщаем медиатеке, что файла больше нет (или что он появился). */
    fun reindex(context: Context, file: File) {
        try {
            MediaScannerConnection.scanFile(context, arrayOf(file.absolutePath), null, null)
        } catch (error: Exception) {
            Log.w(TAG, "reindex ${file.absolutePath}", error)
        }
    }

    private fun direct(file: File): Boolean {
        return try {
            if (!file.exists()) return true
            file.setWritable(true)
            file.delete()
            !file.exists()
        } catch (error: Exception) {
            Log.w(TAG, "direct ${file.absolutePath}", error)
            !file.exists()
        }
    }

    private fun locate(context: Context, file: File): List<Uri> {
        val known = query(context.contentResolver, file)
        if (known.isNotEmpty()) return known
        scan(context, file)?.let { return listOf(it) }
        return query(context.contentResolver, file)
    }

    /** Файлы, залитые через adb, могут быть ещё не в медиатеке — загоняем их туда. */
    private fun scan(context: Context, file: File): Uri? {
        if (!file.exists()) return null
        val found = arrayOfNulls<Uri>(1)
        val done = CountDownLatch(1)
        try {
            MediaScannerConnection.scanFile(context, arrayOf(file.absolutePath), null) { _, uri ->
                found[0] = uri
                done.countDown()
            }
            done.await(SCAN_TIMEOUT_MS, TimeUnit.MILLISECONDS)
        } catch (error: Exception) {
            Log.w(TAG, "scan ${file.absolutePath}", error)
        }
        return found[0]
    }

    private fun query(resolver: ContentResolver, file: File): List<Uri> {
        val columns = arrayOf(MediaStore.MediaColumns._ID, MediaStore.Files.FileColumns.MEDIA_TYPE)
        val found = linkedSetOf<Uri>()
        for (path in aliases(file)) {
            try {
                resolver.query(
                    files(),
                    columns,
                    MediaStore.MediaColumns.DATA + "=?",
                    arrayOf(path),
                    null,
                )?.use { cursor ->
                    val idAt = cursor.getColumnIndexOrThrow(MediaStore.MediaColumns._ID)
                    val typeAt = cursor.getColumnIndex(MediaStore.Files.FileColumns.MEDIA_TYPE)
                    while (cursor.moveToNext()) {
                        val type = if (typeAt >= 0) cursor.getInt(typeAt) else 0
                        found += ContentUris.withAppendedId(collection(type), cursor.getLong(idAt))
                    }
                }
            } catch (error: Exception) {
                Log.w(TAG, "query $path", error)
            }
            if (found.isNotEmpty()) break
        }
        return found.toList()
    }

    private fun files(): Uri = MediaStore.Files.getContentUri("external")

    private fun collection(mediaType: Int): Uri = when (mediaType) {
        MediaStore.Files.FileColumns.MEDIA_TYPE_IMAGE -> MediaStore.Images.Media.EXTERNAL_CONTENT_URI
        MediaStore.Files.FileColumns.MEDIA_TYPE_AUDIO -> MediaStore.Audio.Media.EXTERNAL_CONTENT_URI
        MediaStore.Files.FileColumns.MEDIA_TYPE_VIDEO -> MediaStore.Video.Media.EXTERNAL_CONTENT_URI
        else -> files()
    }

    /** Один путь может быть записан в медиатеке и через /sdcard, и через /storage/emulated/0. */
    private fun aliases(file: File): List<String> {
        val raw = try {
            listOf(file.absolutePath, file.canonicalPath)
        } catch (_: Exception) {
            listOf(file.absolutePath)
        }
        return raw.flatMap { path ->
            listOf(
                path,
                path.replace("/sdcard", "/storage/emulated/0"),
                path.replace("/storage/emulated/0", "/sdcard"),
            )
        }.distinct()
    }

    private fun consent(error: SecurityException): IntentSender? {
        if (Build.VERSION.SDK_INT < 29) return null
        val recoverable = error as? RecoverableSecurityException ?: return null
        return recoverable.userAction.actionIntent.intentSender
    }

    private fun request(resolver: ContentResolver, uris: List<Uri>): IntentSender? {
        if (Build.VERSION.SDK_INT < 30 || uris.isEmpty()) return null
        return try {
            MediaStore.createDeleteRequest(resolver, uris).intentSender
        } catch (error: Exception) {
            Log.w(TAG, "createDeleteRequest", error)
            null
        }
    }
}
