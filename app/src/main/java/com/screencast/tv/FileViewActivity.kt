package com.screencast.tv

import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.graphics.BitmapFactory
import android.net.Uri
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.view.KeyEvent
import android.view.View
import android.view.WindowManager
import android.widget.Button
import android.widget.ImageView
import android.widget.ProgressBar
import android.widget.SeekBar
import android.widget.TextView
import android.widget.Toast
import androidx.media3.common.AudioAttributes
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.MimeTypes
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.exoplayer.DefaultLoadControl
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.SeekParameters
import androidx.media3.exoplayer.source.DefaultMediaSourceFactory
import androidx.media3.exoplayer.source.FilteringMediaSource
import androidx.media3.exoplayer.source.MergingMediaSource
import androidx.media3.ui.PlayerView
import java.io.File
import java.net.HttpURLConnection
import java.net.URL
import java.util.Locale
import kotlin.concurrent.thread
import kotlin.math.abs
import org.json.JSONObject

data class PlayQueueItem(val uri: Uri, val title: String, val size: Long)

private data class PlayInfo(
    val fix: Boolean,
    val ready: Boolean,
    val progress: Int,
    val error: String,
    val bufferedMs: Long,
)

class FileViewActivity : Activity() {

    private var player: ExoPlayer? = null
    private lateinit var playerView: PlayerView
    private lateinit var chrome: View
    private lateinit var titleText: TextView
    private lateinit var centerPlay: ImageView
    private lateinit var centerSeek: TextView
    private lateinit var seekBar: SeekBar
    private lateinit var positionText: TextView
    private lateinit var durationText: TextView
    private lateinit var prepare: View
    private lateinit var prepareBar: ProgressBar
    private lateinit var prepareText: TextView
    private lateinit var hintText: TextView
    private lateinit var voiceButton: Button
    private val handler = Handler(Looper.getMainLooper())
    private var scrubDirection = 0
    private var scrubStartedAt = 0L
    private var seekTargetMs = NO_SEEK
    private var memoryId = ""
    private var remote = false
    private var queue: List<PlayQueueItem> = emptyList()
    private var queueIndex = 0
    private var switching = false
    private var playbackUri: Uri? = null
    private var voiceOvers: List<VoiceOver> = emptyList()
    /** -1 — встроенная дорожка, иначе индекс в [voiceOvers]. */
    private var selectedVoice = EMBEDDED_VOICE
    private var voiceDialog: AlertDialog? = null
    private var prepareVoice = false
    @Volatile private var playToken = 0
    @Volatile private var voiceGen = 0
    private val hideSeek = Runnable {
        centerSeek.visibility = View.GONE
        updateCenter()
    }
    private val hideChrome = Runnable { hideChromeIfPlaying() }
    private val tick = object : Runnable {
        override fun run() {
            updateChrome()
            if (chrome.visibility == View.VISIBLE) {
                handler.postDelayed(this, 250)
            }
        }
    }
    private val scrubTick = object : Runnable {
        override fun run() {
            if (scrubDirection == 0) return
            val duration = durationMs()
            if (duration <= 0L) return
            val step = SCRUB_TICK_MS * scrubSpeed()
            seekTargetMs = (seekTargetMs + scrubDirection * step).coerceIn(0L, duration)
            showSeekPreview()
            handler.postDelayed(this, SCRUB_TICK_MS)
        }
    }
    private val commitSeek = Runnable { applySeek() }

    /** Таймкод пишем на ходу: выдернутый шнур или убитый процесс не дают шанса сохранить его в onStop. */
    private val autoSave = object : Runnable {
        override fun run() {
            rememberPosition()
            handler.postDelayed(this, AUTO_SAVE_MS)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        setContentView(R.layout.activity_file_view)
        playerView = findViewById(R.id.playerView)
        chrome = findViewById(R.id.chrome)
        titleText = findViewById(R.id.titleText)
        centerPlay = findViewById(R.id.centerPlay)
        centerSeek = findViewById(R.id.centerSeek)
        seekBar = findViewById(R.id.seekBar)
        positionText = findViewById(R.id.positionText)
        durationText = findViewById(R.id.durationText)
        prepare = findViewById(R.id.prepare)
        prepareBar = findViewById(R.id.prepareBar)
        prepareText = findViewById(R.id.prepareText)
        hintText = findViewById(R.id.hintText)
        voiceButton = findViewById(R.id.voiceButton)
        voiceButton.setOnClickListener { showVoiceMenu() }
        val path = intent.getStringExtra(EXTRA_PATH)
        val url = intent.getStringExtra(EXTRA_URL)
        val file = path?.let { File(it) }
        if (url == null && (file == null || !file.isFile)) {
            finish()
            return
        }
        val name = intent.getStringExtra(EXTRA_TITLE) ?: file?.name ?: ""
        titleText.text = name
        val size = intent.getLongExtra(EXTRA_SIZE, file?.length() ?: 0L)
        memoryId = PlaybackMemory.id(name, size)
        remote = url != null
        val image = findViewById<ImageView>(R.id.image)
        val kind = FilesCatalog.kind(File(name))
        if (kind == FilesCatalog.Kind.IMAGE) {
            playerView.visibility = View.GONE
            image.visibility = View.VISIBLE
            if (url != null) loadRemoteImage(url, image) else image.setImageBitmap(decodeImage(file!!))
            return
        }
        image.visibility = View.GONE
        playerView.visibility = View.VISIBLE
        queue = readQueue()
        if (queue.isEmpty()) {
            val uri = if (url != null) Uri.parse(url) else Uri.fromFile(file)
            queue = listOf(PlayQueueItem(uri, name, size))
        }
        queueIndex = intent.getIntExtra(EXTRA_QUEUE_INDEX, 0).coerceIn(0, queue.lastIndex)
        playAt(queueIndex, rememberCurrent = false)
        if (queue.size == 1 && remote) loadPcSiblings()
    }

    private fun readQueue(): List<PlayQueueItem> {
        val uris = intent.getStringArrayListExtra(EXTRA_QUEUE_URIS) ?: return emptyList()
        val titles = intent.getStringArrayListExtra(EXTRA_QUEUE_TITLES) ?: return emptyList()
        val sizes = intent.getLongArrayExtra(EXTRA_QUEUE_SIZES) ?: return emptyList()
        if (uris.size != titles.size || uris.size != sizes.size) return emptyList()
        return uris.indices.map { PlayQueueItem(Uri.parse(uris[it]), titles[it], sizes[it]) }
    }

    private fun loadPcSiblings() {
        val current = queue.getOrNull(queueIndex) ?: return
        thread(isDaemon = true) {
            val server = PcFinder(this).remembered() ?: return@thread
            val listing = try {
                PcLibrary.fetch(server)
            } catch (_: Exception) {
                return@thread
            }
            val here = listing.files.firstOrNull {
                it.name.equals(current.title, ignoreCase = true) && it.sizeBytes == current.size
            } ?: return@thread
            val siblings = listing.files
                .filter { it.dir == here.dir && it.kind == here.kind }
                .sortedWith { a, b -> FilesCatalog.compareNames(a.name, b.name) }
            if (siblings.size <= 1) return@thread
            val built = siblings.map { PlayQueueItem(Uri.parse(server.fileUrl(it.id)), it.name, it.sizeBytes) }
            val idx = built.indexOfFirst { it.title == current.title && it.size == current.size }
            handler.post {
                queue = built
                queueIndex = idx.coerceAtLeast(0)
            }
        }
    }

    private fun playAt(index: Int, rememberCurrent: Boolean) {
        if (index !in queue.indices) return
        if (rememberCurrent) rememberPosition()
        val token = ++playToken
        switching = true
        hidePrepare()
        voiceDialog?.dismiss()
        voiceDialog = null
        playerView.player = null
        player?.release()
        player = null
        playbackUri = null
        queueIndex = index
        val item = queue[index]
        titleText.text = item.title
        memoryId = PlaybackMemory.id(item.title, item.size)
        remote = item.uri.scheme == "http" || item.uri.scheme == "https"
        voiceOvers = emptyList()
        selectedVoice = EMBEDDED_VOICE
        updateHint()
        discoverVoices(item, token)
        val raw = item.uri
        thread(isDaemon = true) {
            val uri = resolvePlayback(raw, token)
            handler.post {
                if (isFinishing || token != playToken || queueIndex != index) return@post
                hidePrepare()
                if (uri == null) {
                    Toast.makeText(this, R.string.player_prepare_failed, Toast.LENGTH_LONG).show()
                    switching = false
                    finish()
                    return@post
                }
                startPlayer(uri, resume = true)
                switching = false
            }
        }
    }

    private fun discoverVoices(item: PlayQueueItem, token: Int) {
        thread(isDaemon = true) {
            val found = if (remote) {
                discoverRemoteVoices(item)
            } else {
                val file = item.uri.path?.let(::File)
                if (file != null && file.isFile) ExternalAudio.findLocal(file) else emptyList()
            }
            handler.post {
                if (isFinishing || token != playToken) return@post
                voiceOvers = found
                updateHint()
                if (found.isNotEmpty()) {
                    Toast.makeText(
                        this,
                        getString(R.string.player_voice_found, found.size),
                        Toast.LENGTH_SHORT,
                    ).show()
                }
            }
        }
    }

    private fun discoverRemoteVoices(item: PlayQueueItem): List<VoiceOver> {
        val server = PcFinder(this).remembered() ?: return emptyList()
        val listing = try {
            PcLibrary.fetch(server)
        } catch (_: Exception) {
            return emptyList()
        }
        val here = listing.files.firstOrNull {
            it.name.equals(item.title, ignoreCase = true) && it.sizeBytes == item.size
        } ?: return emptyList()
        return ExternalAudio.findRemote(here.name, here.dir, listing.files, server)
    }

    private fun voiceNeedsFix(uri: Uri): Boolean {
        if (uri.scheme != "http" && uri.scheme != "https") return false
        val name = uri.lastPathSegment?.lowercase(Locale.US) ?: return false
        return name.endsWith(".ac3") || name.endsWith(".eac3") || name.endsWith(".dts") ||
            name.endsWith(".mka") || name.endsWith(".wma") || name.endsWith(".opus")
    }

    /** AC3 с компьютера сначала становится стерео AAC. Пока файла нет — на экране подготовка. */
    private fun resolveVoice(uri: Uri, token: Int, generation: Int): Uri? {
        val infoUrl = uri.toString().replace("/file/", "/voiceinfo/")
        var misses = 0
        while (token == playToken && generation == voiceGen) {
            val info = fetchPlayInfo(infoUrl)
            if (info == null) {
                misses++
                if (misses >= 5) return null
                if (!sleepPrepare()) return null
                continue
            }
            misses = 0
            if (!info.fix) return null
            if (info.error.isNotEmpty() && !info.ready) return null
            if (info.ready) {
                val id = uri.lastPathSegment ?: return null
                val base = uri.toString().substringBefore("/file/")
                return Uri.parse("$base/voice/$id/audio.m4a")
            }
            val progress = info.progress
            handler.post {
                if (token == playToken && generation == voiceGen) showPrepare(progress)
            }
            if (!sleepPrepare()) return null
        }
        return null
    }

    private fun updateHint() {
        val hasVoice = voiceOvers.isNotEmpty()
        hintText.setText(if (hasVoice) R.string.player_hint_voice else R.string.player_hint)
        if (!hasVoice) blurVoiceButton()
        voiceButton.visibility = if (hasVoice) View.VISIBLE else View.GONE
        if (hasVoice) {
            voiceButton.isFocusable = true
            voiceButton.isFocusableInTouchMode = true
        }
    }

    /** Сброс фокуса без немедленного возврата на ту же кнопку. */
    private fun blurVoiceButton() {
        if (!::voiceButton.isInitialized || !voiceButton.isFocused) return
        voiceButton.isFocusable = false
        voiceButton.isFocusableInTouchMode = false
        voiceButton.clearFocus()
        val allow = voiceButton.visibility == View.VISIBLE
        voiceButton.isFocusable = allow
        voiceButton.isFocusableInTouchMode = allow
    }

    private fun showVoiceMenu() {
        if (voiceOvers.isEmpty()) {
            showChrome()
            return
        }
        stopScrub()
        val labels = Array(voiceOvers.size + 1) { i ->
            if (i == 0) getString(R.string.player_voice_embedded) else voiceOvers[i - 1].label
        }
        val checked = (selectedVoice + 1).coerceIn(0, labels.lastIndex)
        voiceDialog?.dismiss()
        val dialog = AlertDialog.Builder(this)
            .setTitle(R.string.player_voice_title)
            .setSingleChoiceItems(labels, checked) { d, which ->
                d.dismiss()
                selectVoice(which - 1)
            }
            .setNegativeButton(android.R.string.cancel, null)
            .show()
        voiceDialog = dialog
        dialog.listView?.post {
            dialog.listView?.requestFocus()
            dialog.listView?.setSelection(checked)
        }
    }

    private fun selectVoice(index: Int) {
        val next = if (index < 0) EMBEDDED_VOICE else index.coerceIn(0, voiceOvers.lastIndex)
        if (next == selectedVoice) return
        val uri = playbackUri ?: return
        val voice = voiceOvers.getOrNull(next)
        if (voice != null && voiceNeedsFix(voice.uri)) {
            val token = playToken
            val generation = ++voiceGen
            prepareVoice = true
            showPrepare(0)
            thread(isDaemon = true) {
                val resolved = resolveVoice(voice.uri, token, generation)
                handler.post {
                    if (isFinishing || generation != voiceGen || token != playToken) return@post
                    prepareVoice = false
                    hidePrepare()
                    if (resolved == null) {
                        Toast.makeText(this, R.string.player_voice_failed, Toast.LENGTH_LONG).show()
                        return@post
                    }
                    switchPlayback(uri, next, resolved)
                }
            }
            return
        }
        switchPlayback(uri, next, null)
    }

    private fun switchPlayback(uri: Uri, voiceIndex: Int, audioUri: Uri?) {
        val position = player?.currentPosition?.coerceAtLeast(0L) ?: 0L
        val wantPlay = player?.playWhenReady != false
        rememberPosition()
        selectedVoice = voiceIndex
        playerView.player = null
        player?.release()
        player = null
        startPlayer(uri, resume = false, startAt = position, play = wantPlay, audioUri = audioUri)
    }

    /**
     * AVI/Xvid телевизор не тянет своим декодером. Компьютер собирает H.264,
     * и плеер стартует с уже готового начала, не дожидаясь всего фильма.
     * Сохранённое место ждёт, пока перекодирование до него дойдёт.
     */
    private fun resolvePlayback(uri: Uri, token: Int): Uri? {
        val name = uri.lastPathSegment?.lowercase(Locale.US) ?: return uri
        val soft = name.endsWith(".avi") || name.endsWith(".divx") || name.endsWith(".xvid")
            || name.endsWith(".wmv") || name.endsWith(".asf") || name.endsWith(".flv")
        if (!soft || (uri.scheme != "http" && uri.scheme != "https")) return uri
        handler.post { if (token == playToken) showPrepare(0) }
        val infoUrl = uri.toString().replace("/file/", "/playinfo/")
        val resumeAt = PlaybackMemory.load(this, memoryId)
        var misses = 0
        var sawFix = false
        while (token == playToken) {
            val info = fetchPlayInfo(infoUrl)
            if (info == null) {
                misses++
                if (!sawFix && misses >= 5) return uri
                if (!sleepPrepare()) return uri
                continue
            }
            misses = 0
            if (!info.fix) return uri
            sawFix = true
            if (info.error.isNotEmpty() && !info.ready) return null
            val caughtUp = info.bufferedMs >= START_BUFFER_MS && resumeAt <= info.bufferedMs - 4_000L
            if (info.ready || caughtUp) {
                val id = uri.lastPathSegment ?: return uri
                val base = uri.toString().substringBefore("/file/")
                return Uri.parse("$base/play/$id/index.m3u8")
            }
            val progress = info.progress
            handler.post { if (token == playToken) showPrepare(progress) }
            if (!sleepPrepare()) return uri
        }
        return uri
    }

    private fun fetchPlayInfo(url: String): PlayInfo? {
        return try {
            val connection = (URL(url).openConnection() as HttpURLConnection).apply {
                connectTimeout = 4000
                readTimeout = 8000
            }
            val text = try {
                connection.inputStream.bufferedReader().use { it.readText() }
            } finally {
                connection.disconnect()
            }
            val json = JSONObject(text)
            PlayInfo(
                json.optBoolean("fix"),
                json.optBoolean("ready"),
                json.optInt("progress"),
                json.optString("error"),
                (json.optDouble("buffered", 0.0) * 1000.0).toLong(),
            )
        } catch (_: Exception) {
            null
        }
    }

    private fun sleepPrepare(): Boolean {
        return try {
            Thread.sleep(600)
            true
        } catch (_: InterruptedException) {
            false
        }
    }

    private fun showPrepare(progress: Int) {
        chrome.visibility = View.GONE
        prepare.visibility = View.VISIBLE
        val idle = if (prepareVoice) R.string.player_voice_prepare else R.string.player_prepare
        val busy = if (prepareVoice) R.string.player_voice_prepare_progress else R.string.player_prepare_progress
        if (progress <= 0) {
            prepareBar.isIndeterminate = true
            prepareText.setText(idle)
        } else {
            prepareBar.isIndeterminate = false
            prepareBar.progress = progress.coerceIn(0, 100)
            prepareText.text = getString(busy, progress.coerceIn(0, 100))
        }
    }

    private fun hidePrepare() {
        prepare.visibility = View.GONE
    }

    private fun playNext(): Boolean {
        if (queueIndex + 1 >= queue.size) return false
        PlaybackMemory.clear(this, memoryId)
        playAt(queueIndex + 1, rememberCurrent = false)
        return true
    }

    private fun loadRemoteImage(url: String, image: ImageView) {
        thread(isDaemon = true) {
            val bytes = try {
                URL(url).openStream().use { it.readBytes() }
            } catch (_: Exception) {
                null
            }
            handler.post {
                if (bytes == null) {
                    Toast.makeText(this, R.string.pc_files_offline, Toast.LENGTH_SHORT).show()
                    finish()
                } else {
                    image.setImageBitmap(decodeImage(bytes))
                }
            }
        }
    }

    private fun startPlayer(
        uri: Uri,
        resume: Boolean = true,
        startAt: Long? = null,
        play: Boolean = true,
        audioUri: Uri? = null,
    ) {
        val voice = if (audioUri == null) voiceOvers.getOrNull(selectedVoice) else null
        if (voice != null && voiceNeedsFix(voice.uri)) {
            val token = playToken
            val generation = ++voiceGen
            prepareVoice = true
            val startMs = startAt ?: if (resume) PlaybackMemory.load(this, memoryId) else 0L
            thread(isDaemon = true) {
                val resolved = resolveVoice(voice.uri, token, generation)
                handler.post {
                    if (isFinishing || generation != voiceGen || token != playToken) return@post
                    prepareVoice = false
                    hidePrepare()
                    if (resolved == null) {
                        Toast.makeText(this, R.string.player_voice_failed, Toast.LENGTH_LONG).show()
                        selectedVoice = EMBEDDED_VOICE
                        startPlayer(uri, resume = false, startAt = startMs, play = play)
                        return@post
                    }
                    startPlayer(uri, resume = false, startAt = startMs, play = play, audioUri = resolved)
                }
            }
            return
        }
        prepareVoice = false
        val builder = ExoPlayer.Builder(this)
        if (remote) {
            builder.setLoadControl(
                DefaultLoadControl.Builder()
                    .setBufferDurationsMs(BUFFER_MIN_MS, BUFFER_MAX_MS, 2_500, 5_000)
                    .setTargetBufferBytes(BUFFER_BYTES)
                    .build(),
            )
        }
        val exo = builder.build()
        exo.setAudioAttributes(
            AudioAttributes.Builder()
                .setUsage(C.USAGE_MEDIA)
                .setContentType(C.AUDIO_CONTENT_TYPE_MOVIE)
                .build(),
            true,
        )
        exo.volume = 1f
        exo.playWhenReady = play
        // Точный кадр при перемотке стоит долгой раскодировки: ближайший опорный кадр честнее.
        exo.setSeekParameters(SeekParameters.CLOSEST_SYNC)
        val startMs = startAt ?: if (resume) PlaybackMemory.load(this, memoryId) else 0L
        var applyStart = startMs > 0L
        playbackUri = uri
        val factory = DefaultMediaSourceFactory(this)
        val videoItem = MediaItem.Builder().setUri(uri).also { item ->
            if (uri.lastPathSegment?.lowercase(Locale.US)?.endsWith(".m3u8") == true) {
                item.setMimeType(MimeTypes.APPLICATION_M3U8)
            }
        }.build()
        val videoSource = factory.createMediaSource(videoItem)
        val externalAudio = audioUri ?: voice?.uri
        val source = if (externalAudio != null) {
            val videoOnly = FilteringMediaSource(videoSource, setOf(C.TRACK_TYPE_VIDEO))
            val audioItem = MediaItem.Builder().setUri(externalAudio).also { item ->
                val leaf = externalAudio.lastPathSegment?.lowercase(Locale.US)
                if (leaf?.endsWith(".m4a") == true) item.setMimeType(MimeTypes.AUDIO_MP4)
            }.build()
            val audioSource = factory.createMediaSource(audioItem)
            // Длительность берём у видео: у файла озвучки она часто на пару секунд короче.
            MergingMediaSource(true, false, videoOnly, audioSource)
        } else {
            videoSource
        }
        exo.setMediaSource(source, startMs)
        exo.prepare()
        exo.addListener(object : Player.Listener {
            override fun onIsPlayingChanged(isPlaying: Boolean) {
                updateCenter()
                if (isPlaying) {
                    scheduleHide()
                } else {
                    rememberPosition()
                    keepChrome()
                }
            }

            override fun onPlayerError(error: PlaybackException) {
                rememberPosition()
                val message = if (selectedVoice != EMBEDDED_VOICE) {
                    R.string.player_voice_failed
                } else {
                    R.string.player_error
                }
                Toast.makeText(this@FileViewActivity, message, Toast.LENGTH_LONG).show()
                showChrome()
            }

            override fun onPlaybackStateChanged(playbackState: Int) {
                if (playbackState == Player.STATE_READY) {
                    val duration = exo.duration
                    if (applyStart) {
                        applyStart = false
                        if (duration != C.TIME_UNSET && duration in 1 until startMs) {
                            exo.seekTo(0L)
                        } else if (abs(exo.currentPosition - startMs) > 3_000L) {
                            val cap = if (duration == C.TIME_UNSET) startMs else duration
                            exo.seekTo(startMs.coerceAtMost(cap))
                        }
                    }
                    showChrome()
                }
                if (playbackState == Player.STATE_ENDED) {
                    PlaybackMemory.clear(this@FileViewActivity, memoryId)
                    handler.post {
                        if (!playNext()) {
                            val current = player ?: return@post
                            current.seekTo(current.duration.coerceAtLeast(0L))
                            current.pause()
                            showChrome()
                        }
                    }
                }
                updateChrome()
                updateCenter()
            }
        })
        playerView.player = exo
        player = exo
        handler.removeCallbacks(autoSave)
        handler.postDelayed(autoSave, AUTO_SAVE_MS)
        showChrome()
    }

    override fun onKeyDown(keyCode: Int, event: KeyEvent?): Boolean {
        val exo = player ?: return super.onKeyDown(keyCode, event)
        return when (keyCode) {
            KeyEvent.KEYCODE_DPAD_CENTER,
            KeyEvent.KEYCODE_ENTER,
            KeyEvent.KEYCODE_MEDIA_PLAY_PAUSE,
            -> {
                if (keyCode != KeyEvent.KEYCODE_MEDIA_PLAY_PAUSE && voiceButton.isFocused) {
                    if ((event?.repeatCount ?: 0) > 0 || voiceDialog?.isShowing == true) return true
                    showVoiceMenu()
                    true
                } else {
                    stopScrub()
                    blurVoiceButton()
                    togglePlay()
                    true
                }
            }
            KeyEvent.KEYCODE_MEDIA_PLAY -> {
                stopScrub()
                blurVoiceButton()
                if (exo.playbackState == Player.STATE_ENDED) exo.seekTo(0)
                exo.play()
                showChrome()
                true
            }
            KeyEvent.KEYCODE_MEDIA_PAUSE -> {
                stopScrub()
                blurVoiceButton()
                exo.pause()
                showChrome()
                true
            }
            KeyEvent.KEYCODE_DPAD_LEFT,
            KeyEvent.KEYCODE_MEDIA_REWIND,
            KeyEvent.KEYCODE_MEDIA_PREVIOUS,
            KeyEvent.KEYCODE_MEDIA_SKIP_BACKWARD,
            -> {
                startScrub(-1, (event?.repeatCount ?: 0) > 0)
                true
            }
            KeyEvent.KEYCODE_DPAD_RIGHT,
            KeyEvent.KEYCODE_MEDIA_FAST_FORWARD,
            KeyEvent.KEYCODE_MEDIA_NEXT,
            KeyEvent.KEYCODE_MEDIA_SKIP_FORWARD,
            -> {
                startScrub(1, (event?.repeatCount ?: 0) > 0)
                true
            }
            KeyEvent.KEYCODE_DPAD_UP,
            KeyEvent.KEYCODE_MENU,
            KeyEvent.KEYCODE_INFO,
            -> {
                if ((event?.repeatCount ?: 0) > 0 || voiceDialog?.isShowing == true) return true
                if (voiceOvers.isNotEmpty()) showVoiceMenu() else showChrome()
                true
            }
            KeyEvent.KEYCODE_DPAD_DOWN -> {
                if (voiceDialog?.isShowing == true) return true
                val chromeWasVisible = chrome.visibility == View.VISIBLE
                showChrome()
                if (chromeWasVisible && voiceButton.visibility == View.VISIBLE && !voiceButton.isFocused) {
                    voiceButton.post {
                        if (!isFinishing && chrome.visibility == View.VISIBLE && voiceButton.visibility == View.VISIBLE) {
                            voiceButton.requestFocus()
                        }
                    }
                }
                true
            }
            KeyEvent.KEYCODE_BACK -> {
                if (!voiceButton.isFocused) return super.onKeyDown(keyCode, event)
                blurVoiceButton()
                showChrome()
                true
            }
            else -> super.onKeyDown(keyCode, event)
        }
    }

    override fun onKeyUp(keyCode: Int, event: KeyEvent?): Boolean {
        if (player != null && isSeekKey(keyCode)) {
            endScrub()
            return true
        }
        return super.onKeyUp(keyCode, event)
    }

    private fun isSeekKey(keyCode: Int): Boolean {
        return keyCode == KeyEvent.KEYCODE_DPAD_LEFT ||
            keyCode == KeyEvent.KEYCODE_DPAD_RIGHT ||
            keyCode == KeyEvent.KEYCODE_MEDIA_REWIND ||
            keyCode == KeyEvent.KEYCODE_MEDIA_FAST_FORWARD ||
            keyCode == KeyEvent.KEYCODE_MEDIA_PREVIOUS ||
            keyCode == KeyEvent.KEYCODE_MEDIA_NEXT ||
            keyCode == KeyEvent.KEYCODE_MEDIA_SKIP_BACKWARD ||
            keyCode == KeyEvent.KEYCODE_MEDIA_SKIP_FORWARD
    }

    /**
     * Перемотка идёт по «призрачной» позиции: пока жмут кнопку, двигается только метка на полосе,
     * а плеер получает единственный seekTo в конце. Иначе каждое нажатие било по декодеру и сети.
     */
    private fun startScrub(direction: Int, repeat: Boolean) {
        if (repeat) return
        blurVoiceButton()
        val duration = durationMs()
        if (duration <= 0L) return
        val exo = player ?: return
        if (seekTargetMs == NO_SEEK) seekTargetMs = exo.currentPosition.coerceIn(0L, duration)
        scrubDirection = direction
        scrubStartedAt = SystemClock.uptimeMillis()
        seekTargetMs = (seekTargetMs + direction * TAP_STEP_MS).coerceIn(0L, duration)
        showSeekPreview()
        handler.removeCallbacks(commitSeek)
        handler.removeCallbacks(scrubTick)
        handler.postDelayed(scrubTick, SCRUB_START_MS)
    }

    /** Небольшая пауза перед seekTo склеивает серию быстрых нажатий в один прыжок. */
    private fun endScrub() {
        scrubDirection = 0
        handler.removeCallbacks(scrubTick)
        if (seekTargetMs == NO_SEEK) return
        handler.removeCallbacks(commitSeek)
        handler.postDelayed(commitSeek, COMMIT_DELAY_MS)
    }

    private fun applySeek() {
        handler.removeCallbacks(commitSeek)
        val target = seekTargetMs
        seekTargetMs = NO_SEEK
        val exo = player ?: return
        if (target == NO_SEEK) return
        exo.seekTo(target)
        if (exo.playbackState == Player.STATE_ENDED && target < durationMs()) exo.play()
        rememberPosition()
        handler.removeCallbacks(hideSeek)
        handler.postDelayed(hideSeek, SEEK_BADGE_MS)
        updateChrome()
        scheduleHide()
    }

    private fun stopScrub() {
        scrubDirection = 0
        handler.removeCallbacks(scrubTick)
        applySeek()
    }

    private fun scrubbing(): Boolean = scrubDirection != 0 || seekTargetMs != NO_SEEK

    /** Чем дольше держат кнопку, тем больше секунд видео проходит за один тик. */
    private fun scrubSpeed(): Long {
        val held = SystemClock.uptimeMillis() - scrubStartedAt
        return when {
            held < SPEED_MID_AFTER_MS -> SPEED_SLOW
            held < SPEED_FAST_AFTER_MS -> SPEED_MID
            held < SPEED_RUSH_AFTER_MS -> SPEED_FAST
            else -> SPEED_RUSH
        }
    }

    private fun durationMs(): Long {
        val duration = player?.duration ?: return 0L
        return if (duration == C.TIME_UNSET) 0L else duration
    }

    private fun showSeekPreview() {
        val exo = player ?: return
        centerSeek.text = seekLabelFor(seekTargetMs - exo.currentPosition)
        centerSeek.visibility = View.VISIBLE
        centerPlay.visibility = View.GONE
        handler.removeCallbacks(hideSeek)
        showChrome(keepSeek = true)
    }

    private fun togglePlay() {
        val exo = player ?: return
        when {
            exo.playbackState == Player.STATE_ENDED -> {
                exo.seekTo(0)
                exo.play()
            }
            exo.isPlaying -> exo.pause()
            else -> exo.play()
        }
        showChrome()
    }

    private fun seekLabelFor(deltaMs: Long): String {
        val sign = if (deltaMs < 0L) "−" else "+"
        return sign + " " + formatTime(kotlin.math.abs(deltaMs))
    }

    private fun showChrome(keepSeek: Boolean = false) {
        if (player == null) return
        chrome.visibility = View.VISIBLE
        if (!keepSeek) centerSeek.visibility = View.GONE
        updateChrome()
        updateCenter()
        handler.removeCallbacks(tick)
        handler.postDelayed(tick, 250)
        if (player?.isPlaying == true && !scrubbing()) {
            scheduleHide()
        } else {
            keepChrome()
        }
    }

    private fun keepChrome() {
        handler.removeCallbacks(hideChrome)
    }

    private fun scheduleHide() {
        handler.removeCallbacks(hideChrome)
        handler.postDelayed(hideChrome, CONTROLS_MS)
    }

    private fun hideChromeIfPlaying() {
        if (scrubbing() || voiceButton.isFocused) return
        if (player?.isPlaying != true) return
        chrome.visibility = View.GONE
        centerSeek.visibility = View.GONE
    }

    private fun updateCenter() {
        val exo = player ?: return
        if (scrubbing() || centerSeek.visibility == View.VISIBLE) {
            centerPlay.visibility = View.GONE
            return
        }
        val paused = !exo.isPlaying
        centerPlay.visibility = if (paused && chrome.visibility == View.VISIBLE) {
            View.VISIBLE
        } else {
            View.GONE
        }
        centerPlay.setImageResource(if (paused) R.drawable.ic_play else R.drawable.ic_pause)
    }

    private fun updateChrome() {
        val exo = player ?: return
        val duration = exo.duration
        val position = if (seekTargetMs == NO_SEEK) exo.currentPosition.coerceAtLeast(0L) else seekTargetMs
        val known = duration != C.TIME_UNSET && duration > 0L
        seekBar.progress = if (known) {
            ((position * seekBar.max) / duration).toInt().coerceIn(0, seekBar.max)
        } else {
            0
        }
        positionText.text = formatTime(position)
        durationText.text = if (known) formatTime(duration) else "--:--"
    }

    private fun formatTime(ms: Long): String {
        val total = (ms / 1000L).coerceAtLeast(0L)
        val hours = total / 3600L
        val minutes = (total % 3600L) / 60L
        val seconds = total % 60L
        return if (hours > 0L) {
            String.format(Locale.getDefault(), "%d:%02d:%02d", hours, minutes, seconds)
        } else {
            String.format(Locale.getDefault(), "%d:%02d", minutes, seconds)
        }
    }

    private fun decodeImage(file: File) = BitmapFactory.Options().run {
        inJustDecodeBounds = true
        BitmapFactory.decodeFile(file.absolutePath, this)
        applySampleSize()
        BitmapFactory.decodeFile(file.absolutePath, this)
    }

    private fun decodeImage(bytes: ByteArray) = BitmapFactory.Options().run {
        inJustDecodeBounds = true
        BitmapFactory.decodeByteArray(bytes, 0, bytes.size, this)
        applySampleSize()
        BitmapFactory.decodeByteArray(bytes, 0, bytes.size, this)
    }

    private fun BitmapFactory.Options.applySampleSize() {
        inJustDecodeBounds = false
        inSampleSize = 1
        val max = 1920
        if (outWidth > max || outHeight > max) {
            inSampleSize = maxOf(outWidth / max, outHeight / max).coerceAtLeast(1)
        }
    }

    private fun rememberPosition() {
        if (switching) return
        val exo = player ?: return
        if (memoryId.isBlank()) return
        if (exo.playbackState == Player.STATE_ENDED) {
            PlaybackMemory.clear(this, memoryId)
            return
        }
        val duration = exo.duration
        val position = if (seekTargetMs == NO_SEEK) exo.currentPosition else seekTargetMs
        PlaybackMemory.save(
            this,
            memoryId,
            position.coerceAtLeast(0L),
            if (duration == C.TIME_UNSET) 0L else duration,
        )
    }

    override fun finish() {
        val item = queue.getOrNull(queueIndex)
        if (item != null) {
            setResult(
                RESULT_OK,
                Intent()
                    .putExtra(EXTRA_TITLE, item.title)
                    .putExtra(EXTRA_SIZE, item.size)
                    .putExtra(EXTRA_URL, item.uri.toString())
                    .putExtra(EXTRA_PATH, item.uri.path),
            )
        }
        super.finish()
    }

    override fun onStop() {
        if (isFinishing) playToken++
        rememberPosition()
        scrubDirection = 0
        seekTargetMs = NO_SEEK
        voiceDialog?.dismiss()
        voiceDialog = null
        handler.removeCallbacks(autoSave)
        handler.removeCallbacks(scrubTick)
        handler.removeCallbacks(commitSeek)
        handler.removeCallbacks(hideChrome)
        handler.removeCallbacks(hideSeek)
        handler.removeCallbacks(tick)
        playerView.player = null
        player?.release()
        player = null
        super.onStop()
    }

    companion object {
        const val EXTRA_PATH = "path"
        const val EXTRA_URL = "url"
        const val EXTRA_TITLE = "title"
        const val EXTRA_SIZE = "size"
        const val EXTRA_QUEUE_URIS = "queue_uris"
        const val EXTRA_QUEUE_TITLES = "queue_titles"
        const val EXTRA_QUEUE_SIZES = "queue_sizes"
        const val EXTRA_QUEUE_INDEX = "queue_index"
        private const val EMBEDDED_VOICE = -1

        fun putQueue(intent: Intent, items: List<PlayQueueItem>, index: Int): Intent {
            intent.putStringArrayListExtra(EXTRA_QUEUE_URIS, ArrayList(items.map { it.uri.toString() }))
            intent.putStringArrayListExtra(EXTRA_QUEUE_TITLES, ArrayList(items.map { it.title }))
            intent.putExtra(EXTRA_QUEUE_SIZES, items.map { it.size }.toLongArray())
            intent.putExtra(EXTRA_QUEUE_INDEX, index)
            return intent
        }
        private const val BUFFER_MIN_MS = 60_000
        private const val BUFFER_MAX_MS = 180_000
        private const val BUFFER_BYTES = 64 * 1024 * 1024
        private const val AUTO_SAVE_MS = 5_000L
        private const val NO_SEEK = -1L
        private const val TAP_STEP_MS = 10_000L
        private const val SCRUB_START_MS = 400L
        private const val SCRUB_TICK_MS = 60L
        private const val COMMIT_DELAY_MS = 350L
        private const val SEEK_BADGE_MS = 900L
        private const val SPEED_SLOW = 20L
        private const val SPEED_MID = 60L
        private const val SPEED_FAST = 150L
        private const val SPEED_RUSH = 300L
        private const val SPEED_MID_AFTER_MS = 1_500L
        private const val SPEED_FAST_AFTER_MS = 4_000L
        private const val SPEED_RUSH_AFTER_MS = 8_000L
        private const val CONTROLS_MS = 2800L
        private const val START_BUFFER_MS = 8_000L
    }
}
