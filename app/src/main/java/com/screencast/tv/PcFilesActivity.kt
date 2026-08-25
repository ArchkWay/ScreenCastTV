package com.screencast.tv

import android.app.Activity
import android.content.Intent
import android.os.Bundle
import android.os.Handler
import android.os.Looper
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
    private lateinit var hideAudioToggle: View
    private lateinit var hideAudioKnob: ImageView
    private lateinit var finder: PcFinder
    private val handler = Handler(Looper.getMainLooper())
    private var pc: PcServer? = null
    private var allFiles: List<PcFile> = emptyList()
    private var items: List<PcFile> = emptyList()
    private var hideAudio = true
    private var loading = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_pc_files)
        scroll = findViewById(R.id.pcFileScroll)
        column = findViewById(R.id.pcFileColumn)
        empty = findViewById(R.id.pcEmptyText)
        pcText = findViewById(R.id.pcText)
        hideAudioToggle = findViewById(R.id.hideAudioToggle)
        hideAudioKnob = findViewById(R.id.hideAudioKnob)
        hideAudioToggle.setOnClickListener { setHideAudio(!hideAudio) }
        findViewById<Button>(R.id.pcRefreshButton).setOnClickListener { load(force = true) }
        finder = PcFinder(this)
        pc = finder.remembered()
        drawToggle()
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
    }

    override fun onPause() {
        finder.stop()
        super.onPause()
    }

    private fun setHideAudio(hide: Boolean) {
        hideAudio = hide
        drawToggle()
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
                    column.removeAllViews()
                    showEmpty(R.string.pc_files_offline)
                    return@post
                }
                pcText.text = getString(R.string.pc_files_pc, listing.pcName, server.host)
                allFiles = listing.files.filter {
                    it.kind == FilesCatalog.Kind.VIDEO || it.kind == FilesCatalog.Kind.AUDIO
                }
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
        if (items.isEmpty()) {
            column.removeAllViews()
            showEmpty(
                if (hideAudio) R.string.pc_files_empty else R.string.pc_files_empty_audio,
            )
            hideAudioToggle.requestFocus()
            return
        }
        empty.visibility = View.GONE
        fill()
        column.post { column.getChildAt(0)?.requestFocus() }
    }

    private fun fill() {
        column.removeAllViews()
        val inflater = LayoutInflater.from(this)
        items.forEach { item ->
            val row = inflater.inflate(R.layout.item_pc_file, column, false)
            row.findViewById<TextView>(R.id.fileName).text = item.name
            row.findViewById<TextView>(R.id.fileMeta).text = getString(
                if (item.kind == FilesCatalog.Kind.AUDIO) {
                    R.string.pc_files_meta_audio
                } else {
                    R.string.pc_files_meta
                },
                FilesCatalog.formatSize(item.sizeBytes),
            )
            row.setOnClickListener { open(item) }
            column.addView(row)
        }
    }

    private fun open(item: PcFile) {
        val server = pc ?: return
        if (item.kind == FilesCatalog.Kind.OTHER) {
            Toast.makeText(this, R.string.files_unsupported, Toast.LENGTH_SHORT).show()
            return
        }
        startActivity(
            Intent(this, FileViewActivity::class.java)
                .putExtra(FileViewActivity.EXTRA_URL, server.fileUrl(item.id))
                .putExtra(FileViewActivity.EXTRA_TITLE, item.name)
                .putExtra(FileViewActivity.EXTRA_SIZE, item.sizeBytes),
        )
    }

    private fun showEmpty(textId: Int) {
        empty.visibility = View.VISIBLE
        empty.setText(textId)
    }
}
