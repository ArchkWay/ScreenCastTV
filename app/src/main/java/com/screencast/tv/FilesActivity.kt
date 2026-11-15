package com.screencast.tv

import android.Manifest
import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Environment
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.view.View
import android.view.ViewGroup
import android.widget.AdapterView
import android.widget.ArrayAdapter
import android.widget.Button
import android.widget.LinearLayout
import android.widget.ListView
import android.widget.TextView
import android.widget.Toast
import java.io.File

class FilesActivity : Activity() {

    private lateinit var folderBar: LinearLayout
    private lateinit var list: ListView
    private lateinit var empty: TextView
    private var selected = FilesCatalog.folders.first()
    private var items: List<TvFile> = emptyList()
    private var lastIndex = AdapterView.INVALID_POSITION
    private var resumeName: String? = null
    private var resumeSize = -1L
    private var restoring = false
    private var deleting = false
    private var deleteLabel: String? = null
    private var pendingDelete: List<File> = emptyList()
    private var lastFingerprint = ""
    private val handler = Handler(Looper.getMainLooper())
    private val watch = object : Runnable {
        override fun run() {
            if (hasStoragePermission() && !deleting) reload(force = false)
            handler.postDelayed(this, WATCH_MS)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_files)
        folderBar = findViewById(R.id.folderBar)
        list = findViewById(R.id.fileList)
        empty = findViewById(R.id.emptyText)
        ListMemory.loadTv(this)?.let { saved ->
            resumeName = saved.name
            resumeSize = saved.sizeBytes
            FilesCatalog.folders.find { it.title == saved.folder }?.let { selected = it }
        }
        buildFolderButtons()
        list.itemsCanFocus = true
        list.setOnItemSelectedListener(object : AdapterView.OnItemSelectedListener {
            override fun onItemSelected(parent: AdapterView<*>?, view: View?, position: Int, id: Long) {
                lastIndex = position
                if (!restoring) items.getOrNull(position)?.let { remember(it) }
            }

            override fun onNothingSelected(parent: AdapterView<*>?) = Unit
        })
        findViewById<Button>(R.id.searchButton).setOnClickListener { openSearch() }
        findViewById<Button>(R.id.deleteAllButton).setOnClickListener { confirmDeleteAll() }
        if (!hasStoragePermission()) {
            requestStoragePermission()
        }
    }

    override fun onResume() {
        super.onResume()
        if (hasStoragePermission()) {
            reload(force = true)
        }
        handler.removeCallbacks(watch)
        handler.postDelayed(watch, WATCH_MS)
    }

    override fun onPause() {
        handler.removeCallbacks(watch)
        super.onPause()
    }

    override fun onRequestPermissionsResult(
        requestCode: Int,
        permissions: Array<out String>,
        grantResults: IntArray,
    ) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode == REQ_STORAGE && grantResults.any { it == PackageManager.PERMISSION_GRANTED }) {
            reload(force = true)
        } else if (requestCode == REQ_STORAGE) {
            empty.visibility = View.VISIBLE
            empty.setText(R.string.files_need_permission)
        }
    }

    private fun buildFolderButtons() {
        folderBar.removeAllViews()
        FilesCatalog.folders.forEachIndexed { index, folder ->
            val button = Button(this).apply {
                text = folder.title
                isAllCaps = false
                textSize = 18f
                setTextColor(0xFFFFFFFF.toInt())
                setBackgroundResource(R.drawable.tv_button)
                setPadding(28, 16, 28, 16)
                setOnClickListener {
                    selected = folder
                    highlightFolders()
                    reload(force = true)
                }
            }
            val lp = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT,
                ViewGroup.LayoutParams.WRAP_CONTENT,
            ).apply { marginEnd = 16 }
            folderBar.addView(button, lp)
            if (folder == selected) button.requestFocus()
        }
        highlightFolders()
    }

    private fun highlightFolders() {
        for (i in 0 until folderBar.childCount) {
            val button = folderBar.getChildAt(i) as Button
            button.alpha = if (button.text == selected.title) 1f else 0.7f
        }
    }

    private fun reload(force: Boolean = true) {
        val next = FilesCatalog.listFiles(selected, this)
        val stamp = FilesCatalog.fingerprint(next)
        if (!force && stamp == lastFingerprint) return
        lastFingerprint = stamp
        items = next
        lastIndex = indexOfResume()
        if (lastIndex >= items.size) lastIndex = items.lastIndex
        if (items.isEmpty()) lastIndex = AdapterView.INVALID_POSITION
        empty.visibility = if (items.isEmpty()) View.VISIBLE else View.GONE
        empty.setText(R.string.files_empty)
        restoring = true
        list.adapter = object : ArrayAdapter<TvFile>(this, R.layout.item_tv_file, R.id.fileName, items) {
            override fun getView(position: Int, convertView: android.view.View?, parent: ViewGroup): View {
                val view = super.getView(position, convertView, parent)
                val item = items[position]
                view.findViewById<TextView>(R.id.fileName).text = item.name
                view.findViewById<TextView>(R.id.fileMeta).text =
                    getString(R.string.files_meta, FilesCatalog.formatSize(item.sizeBytes), item.folderTitle)
                view.findViewById<View>(R.id.fileInfo).setOnClickListener {
                    lastIndex = position
                    remember(item)
                    openFile(item)
                }
                view.findViewById<Button>(R.id.deleteFileButton).setOnClickListener {
                    lastIndex = position
                    remember(item)
                    confirmDeleteOne(item)
                }
                return view
            }
        }
        if (lastIndex >= 0) {
            list.setSelection(lastIndex)
            list.post {
                list.setSelection(lastIndex)
                val row = list.getChildAt(lastIndex - list.firstVisiblePosition)
                row?.findViewById<View>(R.id.fileInfo)?.requestFocus() ?: row?.requestFocus()
                restoring = false
            }
        } else {
            list.post { restoring = false }
        }
        updateSpace()
    }

    private fun updateSpace() {
        val space = findViewById<TextView>(R.id.spaceText)
        val (free, total) = FilesCatalog.space()
        space.text = if (free < 0L || total <= 0L) {
            getString(R.string.files_space_unknown)
        } else {
            getString(R.string.files_space, FilesCatalog.formatSize(free), FilesCatalog.formatSize(total))
        }
    }

    private fun confirmDeleteOne(item: TvFile) {
        confirm(
            getString(R.string.files_delete_one_title),
            getString(R.string.files_delete_one_message, item.name),
        ) { startDelete(listOf(item.file), item.name) }
    }

    private fun confirmDeleteAll() {
        if (items.isEmpty()) {
            Toast.makeText(this, R.string.files_delete_empty, Toast.LENGTH_SHORT).show()
            return
        }
        confirm(
            getString(R.string.files_delete_all_title),
            getString(R.string.files_delete_all_message, selected.title, items.size),
        ) {
            lastIndex = AdapterView.INVALID_POSITION
            startDelete(items.map { it.file }, null)
        }
    }

    private fun confirm(title: String, message: String, onYes: () -> Unit) {
        val dialog = AlertDialog.Builder(this)
            .setTitle(title)
            .setMessage(message)
            .setPositiveButton(R.string.files_delete_yes) { _, _ -> onYes() }
            .setNegativeButton(R.string.files_delete_no, null)
            .show()
        dialog.getButton(AlertDialog.BUTTON_POSITIVE)?.requestFocus()
    }

    private fun startDelete(files: List<File>, label: String?) {
        if (files.isEmpty() || deleting) return
        deleting = true
        deleteLabel = label
        Toast.makeText(this, R.string.files_deleting, Toast.LENGTH_SHORT).show()
        Thread {
            val result = FileTrash.remove(this, files)
            runOnUiThread { onDeleteResult(files.size, result) }
        }.start()
    }

    private fun onDeleteResult(asked: Int, result: FileTrash.Result) {
        deleting = false
        when (result) {
            FileTrash.Result.Gone -> {
                reportDeleted(asked)
                reload()
            }
            is FileTrash.Result.NeedConsent -> {
                pendingDelete = result.pending
                try {
                    startIntentSenderForResult(result.sender, REQ_DELETE, null, 0, 0, 0)
                } catch (_: Exception) {
                    pendingDelete = emptyList()
                    reportFail(getString(R.string.files_delete_no_dialog))
                }
            }
            is FileTrash.Result.Failed -> reportFail(result.reason)
        }
    }

    private fun finishSystemDelete() {
        val pending = pendingDelete
        pendingDelete = emptyList()
        val gone = pending.filterNot { it.exists() }
        gone.forEach { FileTrash.reindex(this, it) }
        when {
            gone.isNotEmpty() -> reportDeleted(gone.size)
            pending.isNotEmpty() -> reportFail(getString(R.string.files_delete_declined))
        }
        reload()
    }

    private fun reportDeleted(count: Int) {
        val label = deleteLabel
        val text = if (count == 1 && label != null) {
            getString(R.string.files_deleted_one, label)
        } else {
            getString(R.string.files_deleted_all, count)
        }
        Toast.makeText(this, text, Toast.LENGTH_SHORT).show()
    }

    private fun reportFail(reason: String) {
        val needAccess = Build.VERSION.SDK_INT >= 30 && !Environment.isExternalStorageManager()
        val message = getString(R.string.files_delete_fail_reason, reason) +
            if (needAccess) "\n\n" + getString(R.string.files_delete_need_all) else ""
        val builder = AlertDialog.Builder(this)
            .setTitle(R.string.files_delete_fail)
            .setMessage(message)
            .setNegativeButton(android.R.string.ok, null)
        if (needAccess) {
            builder.setPositiveButton(R.string.files_delete_open_settings) { _, _ -> openAllFilesAccess() }
        }
        val dialog = builder.show()
        dialog.getButton(AlertDialog.BUTTON_NEGATIVE)?.requestFocus()
    }

    private fun openAllFilesAccess() {
        val self = Uri.parse("package:$packageName")
        val attempts = listOf(
            Intent(Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION, self),
            Intent(Settings.ACTION_MANAGE_ALL_FILES_ACCESS_PERMISSION),
            Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, self),
        )
        for (intent in attempts) {
            try {
                startActivity(intent)
                return
            } catch (_: Exception) {
                continue
            }
        }
        Toast.makeText(this, R.string.files_delete_no_settings, Toast.LENGTH_LONG).show()
    }

    private fun openSearch() {
        if (items.isEmpty()) {
            Toast.makeText(this, R.string.search_empty, Toast.LENGTH_SHORT).show()
            return
        }
        val hits = items.map { file ->
            FileSearchDialog.Hit(
                name = file.name,
                meta = getString(
                    R.string.files_meta,
                    FilesCatalog.formatSize(file.sizeBytes),
                    file.folderTitle,
                ),
                haystack = file.name + " " + file.folderTitle,
                payload = file,
            )
        }
        FileSearchDialog(this, hits) { hit ->
            openFile(hit.payload as TvFile)
        }.show()
    }

    private fun openFile(item: TvFile) {
        val kind = FilesCatalog.kind(item.file)
        if (kind == FilesCatalog.Kind.OTHER) {
            Toast.makeText(this, R.string.files_unsupported, Toast.LENGTH_SHORT).show()
            return
        }
        val parent = item.file.parentFile
        val siblings = if (parent == null) {
            listOf(item)
        } else {
            (parent.listFiles()?.toList() ?: emptyList())
                .filter { it.isFile && FilesCatalog.kind(it) == kind }
                .sortedWith { a, b -> FilesCatalog.compareNames(a.name, b.name) }
                .map { TvFile(it, item.folderTitle) }
                .ifEmpty { listOf(item) }
        }
        val queue = siblings.map {
            PlayQueueItem(android.net.Uri.fromFile(it.file), it.name, it.sizeBytes)
        }
        val index = siblings.indexOfFirst { it.file.absolutePath == item.file.absolutePath }.coerceAtLeast(0)
        startActivityForResult(
            FileViewActivity.putQueue(
                Intent(this, FileViewActivity::class.java)
                    .putExtra(FileViewActivity.EXTRA_PATH, item.file.absolutePath),
                queue,
                index,
            ),
            REQ_PLAY,
        )
    }

    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode == REQ_DELETE) {
            finishSystemDelete()
            return
        }
        if (requestCode != REQ_PLAY || resultCode != RESULT_OK || data == null) return
        val path = data.getStringExtra(FileViewActivity.EXTRA_PATH)
        val title = data.getStringExtra(FileViewActivity.EXTRA_TITLE)
        val found = items.indexOfFirst { file ->
            (path != null && (file.file.absolutePath == path || file.file.path == path)) ||
                (title != null && file.name == title)
        }
        if (found >= 0) {
            lastIndex = found
            remember(items[found])
        } else if (!title.isNullOrBlank()) {
            remember(title, data.getLongExtra(FileViewActivity.EXTRA_SIZE, -1L))
        }
    }

    private fun remember(item: TvFile) {
        remember(item.name, item.sizeBytes)
    }

    private fun remember(name: String, sizeBytes: Long) {
        resumeName = name
        resumeSize = sizeBytes
        ListMemory.saveTv(this, name, sizeBytes, selected.title)
    }

    private fun indexOfResume(): Int {
        val name = resumeName
        if (name.isNullOrBlank() || items.isEmpty()) return AdapterView.INVALID_POSITION
        val exact = items.indexOfFirst { it.name == name && it.sizeBytes == resumeSize }
        if (exact >= 0) return exact
        return items.indexOfFirst { it.name == name }
    }

    private fun hasStoragePermission(): Boolean {
        return if (Build.VERSION.SDK_INT >= 33) {
            checkSelfPermission(Manifest.permission.READ_MEDIA_VIDEO) == PackageManager.PERMISSION_GRANTED ||
                checkSelfPermission(Manifest.permission.READ_MEDIA_IMAGES) == PackageManager.PERMISSION_GRANTED ||
                checkSelfPermission(Manifest.permission.READ_MEDIA_AUDIO) == PackageManager.PERMISSION_GRANTED
        } else if (Build.VERSION.SDK_INT >= 23) {
            checkSelfPermission(Manifest.permission.READ_EXTERNAL_STORAGE) == PackageManager.PERMISSION_GRANTED &&
                checkSelfPermission(Manifest.permission.WRITE_EXTERNAL_STORAGE) == PackageManager.PERMISSION_GRANTED
        } else {
            true
        }
    }

    private fun requestStoragePermission() {
        if (Build.VERSION.SDK_INT >= 33) {
            requestPermissions(
                arrayOf(
                    Manifest.permission.READ_MEDIA_VIDEO,
                    Manifest.permission.READ_MEDIA_AUDIO,
                    Manifest.permission.READ_MEDIA_IMAGES,
                ),
                REQ_STORAGE,
            )
        } else if (Build.VERSION.SDK_INT >= 23) {
            requestPermissions(
                arrayOf(
                    Manifest.permission.READ_EXTERNAL_STORAGE,
                    Manifest.permission.WRITE_EXTERNAL_STORAGE,
                ),
                REQ_STORAGE,
            )
        }
    }

    companion object {
        private const val REQ_STORAGE = 41
        private const val REQ_PLAY = 17
        private const val REQ_DELETE = 18
        private const val WATCH_MS = 2500L
    }
}
