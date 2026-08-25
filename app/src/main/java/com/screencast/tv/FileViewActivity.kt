package com.screencast.tv

import android.app.Activity
import android.graphics.BitmapFactory
import android.net.Uri
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.view.KeyEvent
import android.view.View
import android.view.WindowManager
import android.widget.ImageView
import android.widget.SeekBar
import android.widget.TextView
import android.widget.Toast
import androidx.media3.common.AudioAttributes
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.Player
import androidx.media3.exoplayer.DefaultLoadControl
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.ui.PlayerView
import java.io.File
import java.net.URL
import java.util.Locale
import kotlin.concurrent.thread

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
    private val handler = Handler(Looper.getMainLooper())
    private var holdDirection = 0
    private var holdStartedAt = 0L
    private var memoryId = ""
    private var remote = false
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
    private val holdJump = object : Runnable {
        override fun run() {
            if (holdDirection == 0) return
            seekBy(holdDirection * currentStepMs())
            handler.postDelayed(this, HOLD_JUMP_MS)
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
        startPlayer(if (url != null) Uri.parse(url) else Uri.fromFile(file))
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

    private fun startPlayer(uri: Uri) {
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
        exo.playWhenReady = true
        val startMs = PlaybackMemory.load(this, memoryId)
        exo.setMediaItem(MediaItem.fromUri(uri), startMs)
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

            override fun onPlaybackStateChanged(playbackState: Int) {
                if (playbackState == Player.STATE_READY) {
                    val duration = exo.duration
                    if (startMs > 0L && duration != C.TIME_UNSET && duration in 1 until startMs) {
                        exo.seekTo(0L)
                    }
                    showChrome()
                }
                if (playbackState == Player.STATE_ENDED) {
                    PlaybackMemory.clear(this@FileViewActivity, memoryId)
                    exo.seekTo(exo.duration.coerceAtLeast(0L))
                    exo.pause()
                    showChrome()
                }
                updateChrome()
                updateCenter()
            }
        })
        playerView.player = exo
        player = exo
        showChrome()
    }

    override fun onKeyDown(keyCode: Int, event: KeyEvent?): Boolean {
        val exo = player ?: return super.onKeyDown(keyCode, event)
        if ((event?.repeatCount ?: 0) > 0 && isSeekKey(keyCode)) return true
        return when (keyCode) {
            KeyEvent.KEYCODE_DPAD_CENTER,
            KeyEvent.KEYCODE_ENTER,
            KeyEvent.KEYCODE_MEDIA_PLAY_PAUSE,
            -> {
                stopHold()
                togglePlay()
                true
            }
            KeyEvent.KEYCODE_MEDIA_PLAY -> {
                stopHold()
                if (exo.playbackState == Player.STATE_ENDED) exo.seekTo(0)
                exo.play()
                showChrome()
                true
            }
            KeyEvent.KEYCODE_MEDIA_PAUSE -> {
                stopHold()
                exo.pause()
                showChrome()
                true
            }
            KeyEvent.KEYCODE_DPAD_LEFT,
            KeyEvent.KEYCODE_MEDIA_REWIND,
            KeyEvent.KEYCODE_MEDIA_PREVIOUS,
            KeyEvent.KEYCODE_MEDIA_SKIP_BACKWARD,
            -> {
                startHoldKey(-1)
                true
            }
            KeyEvent.KEYCODE_DPAD_RIGHT,
            KeyEvent.KEYCODE_MEDIA_FAST_FORWARD,
            KeyEvent.KEYCODE_MEDIA_NEXT,
            KeyEvent.KEYCODE_MEDIA_SKIP_FORWARD,
            -> {
                startHoldKey(1)
                true
            }
            KeyEvent.KEYCODE_DPAD_UP,
            KeyEvent.KEYCODE_DPAD_DOWN,
            -> {
                showChrome()
                true
            }
            else -> super.onKeyDown(keyCode, event)
        }
    }

    override fun onKeyUp(keyCode: Int, event: KeyEvent?): Boolean {
        if (player != null && isSeekKey(keyCode)) {
            finishHoldKey()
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

    private fun startHoldKey(direction: Int) {
        if (holdDirection == direction) return
        stopHold()
        holdDirection = direction
        holdStartedAt = SystemClock.uptimeMillis()
        seekBy(direction * STEP_15_MS)
        handler.removeCallbacks(holdJump)
        handler.postDelayed(holdJump, HOLD_JUMP_MS)
    }

    private fun finishHoldKey() {
        if (holdDirection == 0) return
        stopHold()
        handler.removeCallbacks(hideSeek)
        updateCenter()
        scheduleHide()
    }

    private fun currentStepMs(): Long {
        val held = SystemClock.uptimeMillis() - holdStartedAt
        return when {
            held < STEP_30_AFTER_MS -> STEP_15_MS
            held < STEP_60_AFTER_MS -> STEP_30_MS
            else -> STEP_60_MS
        }
    }

    private fun stopHold() {
        handler.removeCallbacks(holdJump)
        holdDirection = 0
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

    private fun seekBy(deltaMs: Long) {
        val exo = player ?: return
        val duration = exo.duration
        if (duration == C.TIME_UNSET || duration <= 0L) return
        val target = (exo.currentPosition + deltaMs).coerceIn(0L, duration)
        exo.seekTo(target)
        if (exo.playbackState == Player.STATE_ENDED && target < duration) {
            exo.play()
        }
        centerSeek.text = seekLabelFor(deltaMs)
        centerSeek.visibility = View.VISIBLE
        centerPlay.visibility = View.GONE
        handler.removeCallbacks(hideSeek)
        handler.postDelayed(hideSeek, 800)
        showChrome(keepSeek = true)
    }

    private fun seekLabelFor(deltaMs: Long): String {
        val absMs = kotlin.math.abs(deltaMs)
        return if (absMs >= 60_000L) {
            val minutes = (absMs / 60_000L).toInt()
            if (deltaMs < 0) {
                getString(R.string.player_seek_back_min, minutes)
            } else {
                getString(R.string.player_seek_forward_min, minutes)
            }
        } else {
            val seconds = (absMs / 1000L).toInt()
            if (deltaMs < 0) {
                getString(R.string.player_seek_back, seconds)
            } else {
                getString(R.string.player_seek_forward, seconds)
            }
        }
    }

    private fun showChrome(keepSeek: Boolean = false) {
        if (player == null) return
        chrome.visibility = View.VISIBLE
        if (!keepSeek) centerSeek.visibility = View.GONE
        updateChrome()
        updateCenter()
        handler.removeCallbacks(tick)
        handler.postDelayed(tick, 250)
        if (player?.isPlaying == true && holdDirection == 0) {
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
        if (holdDirection != 0) return
        if (player?.isPlaying != true) return
        chrome.visibility = View.GONE
        centerSeek.visibility = View.GONE
    }

    private fun updateCenter() {
        val exo = player ?: return
        if (holdDirection != 0 || centerSeek.visibility == View.VISIBLE) {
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
        val position = exo.currentPosition.coerceAtLeast(0L)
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
        val exo = player ?: return
        if (memoryId.isBlank()) return
        if (exo.playbackState == Player.STATE_ENDED) {
            PlaybackMemory.clear(this, memoryId)
            return
        }
        val duration = exo.duration
        PlaybackMemory.save(
            this,
            memoryId,
            exo.currentPosition.coerceAtLeast(0L),
            if (duration == C.TIME_UNSET) 0L else duration,
        )
    }

    override fun onStop() {
        rememberPosition()
        stopHold()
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
        private const val BUFFER_MIN_MS = 60_000
        private const val BUFFER_MAX_MS = 180_000
        private const val BUFFER_BYTES = 64 * 1024 * 1024
        private const val STEP_15_MS = 15_000L
        private const val STEP_30_MS = 30_000L
        private const val STEP_60_MS = 60_000L
        private const val STEP_30_AFTER_MS = 3_000L
        private const val STEP_60_AFTER_MS = 6_000L
        private const val HOLD_JUMP_MS = 800L
        private const val CONTROLS_MS = 2800L
    }
}
