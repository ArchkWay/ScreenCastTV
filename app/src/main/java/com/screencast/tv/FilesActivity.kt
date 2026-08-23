package com.screencast.tv

import android.Manifest
import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.content.pm.PackageManager
import android.media.MediaScannerConnection
import android.os.Build
import android.os.Bundle
import android.provider.MediaStore
import android.view.View
import android.view.ViewGroup
import android.widget.AdapterView
import android.widget.ArrayAdapter
import android.widget.Button
import android.widget.LinearLayout
import android.widget.ListView
import android.widget.TextView
import android.widget.Toast

class FilesActivity : Activity() {

    private lateinit var folderBar: LinearLayout
    private lateinit var list: ListView
    private lateinit var empty: TextView
    private var selected = FilesCatalog.folders.first()
    private var items: List<TvFile> = emptyList()
    private var lastIndex = AdapterView.INVALID_POSITION

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_files)
        folderBar = findViewById(R.id.folderBar)
        list = findViewById(R.id.fileList)
        empty = findViewById(R.id.emptyText)
        buildFolderButtons()
        list.setOnItemClickListener { _, _, position, _ ->
            lastIndex = position
            openFile(items[position])
        }
        list.setOnItemSelectedListener(object : AdapterView.OnItemSelectedListener {
            override fun onItemSelected(parent: AdapterView<*>?, view: View?, position: Int, id: Long) {
                lastIndex = position
            }

            override fun onNothingSelected(parent: AdapterView<*>?) = Unit
        })
        list.setOnItemLongClickListener { _, _, position, _ ->
            lastIndex = position
            confirmDeleteOne()
            true
        }
        findViewById<Button>(R.id.deleteFileButton).setOnClickListener { confirmDeleteOne() }
        findViewById<Button>(R.id.deleteAllButton).setOnClickListener { confirmDeleteAll() }
        if (!hasStoragePermission()) {
            requestStoragePermission()
        }
    }

    override fun onResume() {
        super.onResume()
        if (hasStoragePermission()) {
            reload()
        }
    }

    override fun onRequestPermissionsResult(
        requestCode: Int,
        permissions: Array<out String>,
        grantResults: IntArray,
    ) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode == REQ_STORAGE && grantResults.any { it == PackageManager.PERMISSION_GRANTED }) {
            reload()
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
                    reload()
                }
            }
            val lp = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT,
                ViewGroup.LayoutParams.WRAP_CONTENT,
            ).apply { marginEnd = 16 }
            folderBar.addView(button, lp)
            if (index == 0) button.requestFocus()
        }
        highlightFolders()
    }

    private fun highlightFolders() {
        for (i in 0 until folderBar.childCount) {
            val button = folderBar.getChildAt(i) as Button
            button.alpha = if (button.text == selected.title) 1f else 0.7f
        }
    }

    private fun reload() {
        items = FilesCatalog.listFiles(selected)
        if (lastIndex >= items.size) lastIndex = items.lastIndex
        if (items.isEmpty()) lastIndex = AdapterView.INVALID_POSITION
        empty.visibility = if (items.isEmpty()) View.VISIBLE else View.GONE
        empty.setText(R.string.files_empty)
        list.adapter = object : ArrayAdapter<TvFile>(this, R.layout.item_tv_file, R.id.fileName, items) {
            override fun getView(position: Int, convertView: android.view.View?, parent: ViewGroup): View {
                val view = super.getView(position, convertView, parent)
                val item = items[position]
                view.findViewById<TextView>(R.id.fileName).text = item.name
                view.findViewById<TextView>(R.id.fileMeta).text =
                    getString(R.string.files_meta, FilesCatalog.formatSize(item.sizeBytes), item.folderTitle)
                return view
            }
        }
        if (lastIndex >= 0) {
            list.setSelection(lastIndex)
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

    private fun currentItem(): TvFile? {
        val index = when {
            lastIndex in items.indices -> lastIndex
            list.selectedItemPosition in items.indices -> list.selectedItemPosition
            else -> AdapterView.INVALID_POSITION
        }
        return items.getOrNull(index)
    }

    private fun confirmDeleteOne() {
        val item = currentItem()
        if (item == null) {
            Toast.makeText(
                this,
                if (items.isEmpty()) R.string.files_delete_empty else R.string.files_delete_pick,
                Toast.LENGTH_SHORT,
            ).show()
            return
        }
        confirm(
            getString(R.string.files_delete_one_title),
            getString(R.string.files_delete_one_message, item.name),
        ) {
            if (removeFromTv(item)) {
                Toast.makeText(this, getString(R.string.files_deleted_one, item.name), Toast.LENGTH_SHORT).show()
                reload()
            } else {
                Toast.makeText(this, R.string.files_delete_fail, Toast.LENGTH_SHORT).show()
            }
        }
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
            val gone = items.count { removeFromTv(it) }
            lastIndex = AdapterView.INVALID_POSITION
            Toast.makeText(this, getString(R.string.files_deleted_all, gone), Toast.LENGTH_SHORT).show()
            reload()
        }
    }

    private fun confirm(title: String, message: String, onYes: () -> Unit) {
        val dialog = AlertDialog.Builder(this)
            .setTitle(title)
            .setMessage(message)
            .setPositiveButton(R.string.files_delete_yes) { _, _ -> onYes() }
            .setNegativeButton(R.string.files_delete_no, null)
            .show()
        dialog.getButton(AlertDialog.BUTTON_NEGATIVE)?.requestFocus()
    }

    private fun removeFromTv(item: TvFile): Boolean {
        val file = item.file
        val path = file.absolutePath
        var deleted = false
        try {
            file.setWritable(true)
            deleted = file.delete() || !file.exists()
        } catch (_: Exception) {
            deleted = !file.exists()
        }
        if (!deleted) {
            deleted = deleteViaMediaStore(path) || !file.exists()
        }
        MediaScannerConnection.scanFile(this, arrayOf(path), null, null)
        return deleted
    }

    private fun deleteViaMediaStore(path: String): Boolean {
        return try {
            val uri = MediaStore.Files.getContentUri("external")
            val gone = contentResolver.delete(
                uri,
                MediaStore.MediaColumns.DATA + "=?",
                arrayOf(path),
            )
            gone > 0
        } catch (_: Exception) {
            false
        }
    }

    private fun openFile(item: TvFile) {
        val kind = FilesCatalog.kind(item.file)
        if (kind == FilesCatalog.Kind.OTHER) {
            Toast.makeText(this, R.string.files_unsupported, Toast.LENGTH_SHORT).show()
            return
        }
        startActivity(
            Intent(this, FileViewActivity::class.java)
                .putExtra(FileViewActivity.EXTRA_PATH, item.file.absolutePath),
        )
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
    }
}
