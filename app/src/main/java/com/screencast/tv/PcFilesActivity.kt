package com.screencast.tv

import android.app.Activity
import android.content.Intent
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.view.KeyEvent
import android.view.LayoutInflater
import android.view.View
import android.widget.Button
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import kotlin.concurrent.thread

class PcFilesActivity : Activity() {

    private lateinit var scroll: ScrollView
    private lateinit var column: LinearLayout
    private lateinit var empty: TextView
    private lateinit var pcText: TextView
    private lateinit var pcPath: TextView
    private lateinit var hideAudioToggle: View
    private lateinit var hideAudioKnob: ImageView
    private lateinit var searchButton: Button
    private lateinit var refreshButton: Button
    private lateinit var finder: PcFinder
    private val handler = Handler(Looper.getMainLooper())
    private var pc: PcServer? = null
    private var allFiles: List<PcFile> = emptyList()
    private var items: List<PcFile> = emptyList()
    private var rows: List<Row> = emptyList()
    private var path = ""
    private var hideAudio = true
    private var loading = false
    private var placed = false
    private var resumeName: String? = null
    private var resumeSize = -1L
    private var resumeFolderRow = false
    private var lastStamp = ""
    private var pinList = true
    private val watch = object : Runnable {
        override fun run() {
            load(force = false)
            handler.postDelayed(this, WATCH_MS)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_pc_files)
        scroll = findViewById(R.id.pcFileScroll)
        column = findViewById(R.id.pcFileColumn)
        empty = findViewById(R.id.pcEmptyText)
        pcText = findViewById(R.id.pcText)
        pcPath = findViewById(R.id.pcPath)
        hideAudioToggle = findViewById(R.id.hideAudioToggle)
        hideAudioKnob = findViewById(R.id.hideAudioKnob)
        hideAudioToggle.setOnClickListener { setHideAudio(!hideAudio) }
        searchButton = findViewById(R.id.pcSearchButton)
        refreshButton = findViewById(R.id.pcRefreshButton)
        searchButton.setOnClickListener { openSearch() }
        refreshButton.setOnClickListener { load(force = true) }
        finder = PcFinder(this)
        pc = finder.remembered()
        ListMemory.loadPc(this)?.let { saved ->
            resumeName = saved.name
            resumeSize = saved.sizeBytes
            path = PcLibrary.normalizeDir(saved.folder)
            resumeFolderRow = saved.folderRow
        }
        drawToggle()
        showPath()
        showEmpty(R.string.pc_files_searching)
    }

    override fun onResume() {
        super.onResume()
        finder.start { found ->
            val changed = pc?.host != found.host || pc?.port != found.port
            pc = found
            if (changed || allFiles.isEmpty()) {
                handler.post { load(force = false) }
            } else {
                handler.post { showPcName() }
            }
        }
        load(force = false)
        handler.removeCallbacks(watch)
        handler.postDelayed(watch, WATCH_MS)
    }

    override fun onPause() {
        handler.removeCallbacks(watch)
        finder.stop()
        persistPlace()
        super.onPause()
    }

    override fun dispatchKeyEvent(event: KeyEvent): Boolean {
        if (event.keyCode == KeyEvent.KEYCODE_BACK && path.isNotEmpty()) {
            if (event.action == KeyEvent.ACTION_DOWN && event.repeatCount == 0) goUp()
            return true
        }
        return super.dispatchKeyEvent(event)
    }

    private fun setHideAudio(hide: Boolean) {
        hideAudio = hide
        drawToggle()
        pinList = true
        showFiltered()
    }

    private fun drawToggle() {
        hideAudioKnob.setImageResource(if (hideAudio) R.drawable.toggle_on else R.drawable.toggle_off)
    }

    private fun showPcName() {
        val server = pc
        pcText.text = if (server == null) {
            getString(R.string.pc_files_no_pc_short)
        } else {
            getString(R.string.pc_files_pc, server.name, server.host)
        }
    }

    private fun showPath() {
        pcPath.text = if (path.isEmpty()) {
            getString(R.string.pc_files_root)
        } else {
            path.replace("/", "  /  ")
        }
    }

    private fun load(force: Boolean) {
        showPcName()
        val server = pc
        if (server == null) {
            showEmpty(R.string.pc_files_searching)
            return
        }
        if (loading && !force) return
        loading = true
        if (allFiles.isEmpty()) showEmpty(R.string.pc_files_loading)
        thread(isDaemon = true) {
            val listing = try {
                PcLibrary.fetch(server)
            } catch (_: Exception) {
                null
            }
            handler.post {
                loading = false
                if (listing == null) {
                    allFiles = emptyList()
                    items = emptyList()
                    rows = emptyList()
                    column.removeAllViews()
                    showEmpty(R.string.pc_files_offline)
                    return@post
                }
                pcText.text = getString(R.string.pc_files_pc, listing.pcName, server.host)
                val next = listing.files.filter {
                    it.kind == FilesCatalog.Kind.VIDEO || it.kind == FilesCatalog.Kind.AUDIO
                }
                val stamp = next.joinToString("|") { it.id + ":" + it.sizeBytes }
                if (stamp == lastStamp && allFiles.isNotEmpty()) return@post
                lastStamp = stamp
                allFiles = next
                showFiltered()
            }
        }
    }

    private fun showFiltered() {
        items = if (hideAudio) {
            allFiles.filter { it.kind == FilesCatalog.Kind.VIDEO }
        } else {
            allFiles
        }
        if (path.isNotEmpty() && !pathVisible(allFiles, path)) {
            path = ""
            resumeFolderRow = false
        }
        if (items.isEmpty()) {
            rows = emptyList()
            column.removeAllViews()
            showPath()
            showEmpty(
                when {
                    path.isNotEmpty() -> R.string.pc_files_folder_empty
                    hideAudio -> R.string.pc_files_empty
                    else -> R.string.pc_files_empty_audio
                },
            )
            hideAudioToggle.requestFocus()
            if (allFiles.isNotEmpty()) placed = true
            return
        }
        settlePath()
        rows = browse(items, path)
        showPath()
        if (rows.isEmpty()) {
            column.removeAllViews()
            showEmpty(R.string.pc_files_folder_empty)
            hideAudioToggle.requestFocus()
            return
        }
        empty.visibility = View.GONE
        fill()
        if (pinList) {
            scrollToResume()
            pinList = false
        } else {
            val index = resumeIndex()
            column.post { column.getChildAt(index)?.requestFocus() }
        }
    }

    /** Не проваливаться в серию: в корне остаются папки, курсор — на папке последнего файла. */
    private fun settlePath() {
        if (placed || allFiles.isEmpty()) {
            if (allFiles.isNotEmpty()) placed = true
            return
        }
        placed = true
        if (path.isNotEmpty() || resumeFolderRow) return
        val name = resumeName ?: return
        val file = allFiles.firstOrNull { it.name == name && it.sizeBytes == resumeSize }
            ?: allFiles.firstOrNull { it.name == name }
            ?: return
        val top = PcLibrary.normalizeDir(file.dir).substringBefore('/').trim()
        if (top.isEmpty()) return
        resumeName = top
        resumeSize = -1L
        resumeFolderRow = true
        pinList = true
    }

    private fun fill() {
        column.removeAllViews()
        val inflater = LayoutInflater.from(this)
        rows.forEach { entry ->
            val row = inflater.inflate(R.layout.item_pc_file, column, false)
            row.id = View.generateViewId()
            row.nextFocusLeftId = R.id.pcSearchButton
            row.nextFocusRightId = R.id.pcSearchButton
            val nameView = row.findViewById<TextView>(R.id.fileName)
            val metaView = row.findViewById<TextView>(R.id.fileMeta)
            when (entry) {
                is Row.Folder -> {
                    nameView.text = entry.name
                    nameView.setTextColor(color(R.color.accent))
                    metaView.text = folderMeta(entry.videos, entry.audios)
                    row.setOnClickListener { enter(entry) }
                    row.setOnFocusChangeListener { _, hasFocus ->
                        if (!hasFocus) return@setOnFocusChangeListener
                        stickSide(row)
                        remember(entry.name, -1L, folderRow = true, persist = false)
                    }
                }
                is Row.Media -> {
                    nameView.text = entry.file.name
                    nameView.setTextColor(color(R.color.text))
                    metaView.text = sizeLabel(entry.file)
                    row.setOnClickListener { open(entry.file) }
                    row.setOnFocusChangeListener { _, hasFocus ->
                        if (!hasFocus) return@setOnFocusChangeListener
                        stickSide(row)
                        remember(entry.file.name, entry.file.sizeBytes, folderRow = false, persist = false)
                    }
                }
            }
            column.addView(row)
        }
        column.getChildAt(resumeIndex())?.let { stickSide(it) }
    }

    private fun stickSide(row: View) {
        searchButton.nextFocusLeftId = row.id
        searchButton.nextFocusRightId = row.id
        refreshButton.nextFocusLeftId = row.id
        refreshButton.nextFocusRightId = row.id
        hideAudioToggle.nextFocusDownId = row.id
    }

    private fun enter(folder: Row.Folder) {
        path = folder.path
        resumeName = null
        resumeSize = -1L
        resumeFolderRow = false
        remember(folder.name, -1L, folderRow = false, persist = true)
        pinList = true
        showFiltered()
    }

    private fun goUp() {
        val left = path.substringAfterLast('/')
        path = path.substringBeforeLast('/', "")
        remember(left, -1L, folderRow = true, persist = true)
        pinList = true
        showFiltered()
    }

    private fun openSearch() {
        if (items.isEmpty()) {
            Toast.makeText(this, R.string.search_empty, Toast.LENGTH_SHORT).show()
            return
        }
        val hits = items.map { file ->
            FileSearchDialog.Hit(
                name = file.name,
                meta = searchMeta(file),
                haystack = file.name + " " + file.dir,
                payload = file,
            )
        }
        FileSearchDialog(this, hits) { hit ->
            open(hit.payload as PcFile)
        }.show()
    }

    private fun open(item: PcFile) {
        val server = pc ?: return
        if (item.kind == FilesCatalog.Kind.OTHER) {
            Toast.makeText(this, R.string.files_unsupported, Toast.LENGTH_SHORT).show()
            return
        }
        path = PcLibrary.normalizeDir(item.dir)
        val siblings = items
            .filter { PcLibrary.normalizeDir(it.dir) == path && it.kind == item.kind }
            .sortedWith { a, b -> FilesCatalog.compareNames(a.name, b.name) }
        val queue = siblings.map {
            PlayQueueItem(android.net.Uri.parse(server.fileUrl(it.id)), it.name, it.sizeBytes)
        }
        val index = siblings.indexOfFirst { it.id == item.id }.coerceAtLeast(0)
        remember(item.name, item.sizeBytes, folderRow = false, persist = true)
        startActivityForResult(
            FileViewActivity.putQueue(
                Intent(this, FileViewActivity::class.java)
                    .putExtra(FileViewActivity.EXTRA_URL, server.fileUrl(item.id))
                    .putExtra(FileViewActivity.EXTRA_TITLE, item.name)
                    .putExtra(FileViewActivity.EXTRA_SIZE, item.sizeBytes),
                queue,
                index,
            ),
            REQ_PLAY,
        )
    }

    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode != REQ_PLAY || resultCode != RESULT_OK || data == null) return
        val name = data.getStringExtra(FileViewActivity.EXTRA_TITLE)
        val size = data.getLongExtra(FileViewActivity.EXTRA_SIZE, -1L)
        if (!name.isNullOrBlank()) remember(name, size, folderRow = false, persist = true)
        if (allFiles.isNotEmpty()) {
            pinList = true
            showFiltered()
        }
    }

    private fun remember(name: String, sizeBytes: Long, folderRow: Boolean, persist: Boolean) {
        resumeName = name
        resumeSize = sizeBytes
        resumeFolderRow = folderRow
        if (persist) persistPlace()
    }

    private fun persistPlace() {
        val name = resumeName?.trim().orEmpty()
        if (name.isEmpty()) return
        ListMemory.savePc(this, name, resumeSize, path, resumeFolderRow)
    }

    private fun scrollToResume() {
        val index = resumeIndex()
        column.post {
            val row = column.getChildAt(index) ?: return@post
            val y = (row.top + row.height / 2 - scroll.height / 2).coerceAtLeast(0)
            scroll.smoothScrollTo(0, y)
            row.requestFocus()
        }
    }

    private fun resumeIndex(): Int {
        val name = resumeName
        if (name.isNullOrBlank() || rows.isEmpty()) return 0
        if (resumeFolderRow) {
            val folder = rows.indexOfFirst { it is Row.Folder && it.name == name }
            if (folder >= 0) return folder
        }
        val exact = rows.indexOfFirst {
            it is Row.Media && it.file.name == name && it.file.sizeBytes == resumeSize
        }
        if (exact >= 0) return exact
        val byName = rows.indexOfFirst {
            (it is Row.Folder && it.name == name) || (it is Row.Media && it.file.name == name)
        }
        return byName.coerceAtLeast(0)
    }

    private fun sizeLabel(file: PcFile): String {
        return getString(
            if (file.kind == FilesCatalog.Kind.AUDIO) R.string.pc_files_meta_audio else R.string.pc_files_meta,
            FilesCatalog.formatSize(file.sizeBytes),
        )
    }

    private fun searchMeta(file: PcFile): String {
        val size = sizeLabel(file)
        val dir = PcLibrary.normalizeDir(file.dir)
        return if (dir.isEmpty()) size else dir.replace("/", " / ") + " · " + size
    }

    private fun folderMeta(videos: Int, audios: Int): String {
        return when {
            videos > 0 && audios > 0 -> getString(R.string.pc_files_folder_both, videos, audios)
            audios > 0 -> getString(R.string.pc_files_folder_audios, audios)
            else -> getString(R.string.pc_files_folder_videos, videos)
        }
    }

    private fun pathVisible(files: List<PcFile>, dir: String): Boolean {
        if (dir.isEmpty()) return true
        val prefix = "$dir/"
        return files.any {
            val current = PcLibrary.normalizeDir(it.dir)
            current == dir || current.startsWith(prefix)
        }
    }

    private fun browse(files: List<PcFile>, folder: String): List<Row> {
        val here = PcLibrary.normalizeDir(folder)
        val prefix = if (here.isEmpty()) "" else "$here/"
        val folders = linkedMapOf<String, IntArray>()
        val direct = mutableListOf<PcFile>()
        for (file in files) {
            val dir = PcLibrary.normalizeDir(file.dir)
            if (dir == here) {
                direct += file
                continue
            }
            if (here.isNotEmpty() && !dir.startsWith(prefix)) continue
            val rest = if (here.isEmpty()) dir else dir.removePrefix(prefix)
            val name = rest.substringBefore('/')
            if (name.isEmpty()) continue
            val counts = folders.getOrPut(name) { intArrayOf(0, 0) }
            if (file.kind == FilesCatalog.Kind.AUDIO) counts[1]++ else counts[0]++
        }
        val folderRows = folders.entries
            .sortedWith { a, b -> FilesCatalog.compareNames(a.key, b.key) }
            .map { (name, counts) ->
                val child = if (here.isEmpty()) name else "$here/$name"
                Row.Folder(name, child, counts[0], counts[1])
            }
        val fileRows = direct
            .sortedWith { a, b -> FilesCatalog.compareNames(a.name, b.name) }
            .map { Row.Media(it) }
        return folderRows + fileRows
    }

    private fun showEmpty(textId: Int) {
        empty.visibility = View.VISIBLE
        empty.setText(textId)
    }

    @Suppress("DEPRECATION")
    private fun color(id: Int): Int = resources.getColor(id)

    private sealed class Row {
        data class Folder(
            val name: String,
            val path: String,
            val videos: Int,
            val audios: Int,
        ) : Row()

        data class Media(val file: PcFile) : Row()
    }

    companion object {
        private const val REQ_PLAY = 17
        private const val WATCH_MS = 4000L
    }
}
