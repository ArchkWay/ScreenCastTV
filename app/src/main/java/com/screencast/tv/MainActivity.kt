package com.screencast.tv

import android.app.Activity
import android.content.Intent
import android.os.Bundle
import android.view.Gravity
import android.view.KeyEvent
import android.view.SurfaceView
import android.view.View
import android.view.WindowManager
import android.widget.Button
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.TextView
import androidx.media3.common.AudioAttributes
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.MimeTypes
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.common.VideoSize
import androidx.media3.datasource.DataSource
import androidx.media3.exoplayer.DefaultLoadControl
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.source.ProgressiveMediaSource
import java.net.Socket

class MainActivity : Activity() {

    private lateinit var surface: SurfaceView
    private lateinit var overlay: LinearLayout
    private lateinit var ipText: TextView
    private lateinit var hintText: TextView
    private lateinit var statusText: TextView
    private lateinit var streamButton: Button

    private var player: ExoPlayer? = null
    private var server: StreamServer? = null
    private var beacon: DiscoveryBeacon? = null
    private var listening = false
    private var streaming = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        setContentView(R.layout.activity_main)

        surface = findViewById(R.id.surface)
        overlay = findViewById(R.id.overlay)
        ipText = findViewById(R.id.ipText)
        hintText = findViewById(R.id.hintText)
        statusText = findViewById(R.id.statusText)
        streamButton = findViewById(R.id.streamButton)
        streamButton.setOnClickListener {
            if (listening) stopListening() else startListening()
        }
        findViewById<Button>(R.id.filesButton).setOnClickListener {
            startActivity(Intent(this@MainActivity, FilesActivity::class.java))
        }
        streamButton.post { streamButton.requestFocus() }

        val ips = NetworkUtil.allIpv4()
        ipText.text = if (ips.isEmpty()) getString(R.string.ip_unknown) else ips.joinToString("   ")
        showHome()
        showSpace()
    }

    override fun onResume() {
        super.onResume()
        showSpace()
    }

    private fun showSpace() {
        val view = findViewById<TextView>(R.id.spaceText) ?: return
        val (free, total) = FilesCatalog.space()
        view.text = if (free < 0L || total <= 0L) {
            getString(R.string.files_space_unknown)
        } else {
            getString(R.string.files_space, FilesCatalog.formatSize(free), FilesCatalog.formatSize(total))
        }
    }

    override fun onDestroy() {
        stopListening()
        super.onDestroy()
    }

    override fun onKeyDown(keyCode: Int, event: KeyEvent?): Boolean {
        if (streaming && overlay.visibility != View.VISIBLE) {
            showOverlay(true)
            return true
        }
        return super.onKeyDown(keyCode, event)
    }

    private fun startListening() {
        if (listening) return
        listening = true
        beacon = DiscoveryBeacon(this, CastPorts.STREAM).also { it.start() }
        server = StreamServer(
            port = CastPorts.STREAM,
            onClient = { socket -> runOnUiThread { play(socket) } },
            onError = { message -> runOnUiThread { showError(message) } },
        ).also { it.start() }
        showWaiting()
    }

    private fun stopListening() {
        listening = false
        streaming = false
        beacon?.stop()
        beacon = null
        server?.stop()
        server = null
        releasePlayer()
        showHome()
    }

    private fun showHome() {
        showOverlay(true)
        hintText.setText(R.string.hint_home)
        statusText.visibility = View.GONE
        streamButton.setText(R.string.start_cast)
        streamButton.post { streamButton.requestFocus() }
    }

    private fun showWaiting() {
        showOverlay(true)
        hintText.setText(R.string.hint)
        statusText.visibility = View.VISIBLE
        statusText.setTextColor(getColorCompat(R.color.ok))
        statusText.text = getString(R.string.status_waiting)
        streamButton.setText(R.string.stop_cast)
    }

    private fun play(socket: Socket) {
        releasePlayer()
        val loadControl = DefaultLoadControl.Builder()
            .setBufferDurationsMs(500, 2500, 400, 500)
            .setPrioritizeTimeOverSizeThresholds(true)
            .build()
        val exo = ExoPlayer.Builder(this)
            .setLoadControl(loadControl)
            .build()
        exo.setVideoSurfaceView(surface)
        exo.setVideoScalingMode(C.VIDEO_SCALING_MODE_SCALE_TO_FIT)
        exo.volume = 1f
        exo.setAudioAttributes(
            AudioAttributes.Builder()
                .setUsage(C.USAGE_MEDIA)
                .setContentType(C.AUDIO_CONTENT_TYPE_MOVIE)
                .build(),
            true,
        )
        exo.playWhenReady = true
        exo.addListener(object : Player.Listener {
            override fun onVideoSizeChanged(videoSize: VideoSize) {
                applyAspect(videoSize.width, videoSize.height, videoSize.pixelWidthHeightRatio)
            }

            override fun onPlaybackStateChanged(playbackState: Int) {
                if (playbackState == Player.STATE_READY) {
                    streaming = true
                    statusText.setTextColor(getColorCompat(R.color.ok))
                    statusText.text = getString(R.string.status_connected)
                    showOverlay(false)
                }
                if (playbackState == Player.STATE_ENDED) {
                    onStreamEnded()
                }
            }

            override fun onPlayerError(error: PlaybackException) {
                releasePlayer()
                showError(error.localizedMessage ?: error.errorCodeName)
            }
        })
        val factory = DataSource.Factory { LiveSocketDataSource(socket) }
        val mediaItem = MediaItem.Builder()
            .setUri("screencast://live")
            .setMimeType(MimeTypes.VIDEO_MP2T)
            .build()
        exo.setMediaSource(ProgressiveMediaSource.Factory(factory).createMediaSource(mediaItem))
        exo.prepare()
        player = exo
        streaming = true
        statusText.text = getString(R.string.status_connected)
        showOverlay(false)
    }

    private fun applyAspect(width: Int, height: Int, pixelRatio: Float) {
        if (width <= 0 || height <= 0) return
        val parent = surface.parent as? View ?: return
        val pw = parent.width
        val ph = parent.height
        if (pw <= 0 || ph <= 0) {
            surface.post { applyAspect(width, height, pixelRatio) }
            return
        }
        val videoAr = width * (if (pixelRatio > 0f) pixelRatio else 1f) / height
        val parentAr = pw.toFloat() / ph
        val lp = (surface.layoutParams as FrameLayout.LayoutParams).apply {
            gravity = Gravity.CENTER
        }
        if (videoAr > parentAr) {
            lp.width = pw
            lp.height = (pw / videoAr).toInt().coerceAtLeast(1)
        } else {
            lp.height = ph
            lp.width = (ph * videoAr).toInt().coerceAtLeast(1)
        }
        surface.layoutParams = lp
    }

    private fun onStreamEnded() {
        streaming = false
        releasePlayer()
        val lp = surface.layoutParams as FrameLayout.LayoutParams
        lp.width = FrameLayout.LayoutParams.MATCH_PARENT
        lp.height = FrameLayout.LayoutParams.MATCH_PARENT
        surface.layoutParams = lp
        if (listening) showWaiting() else showHome()
    }

    private fun showError(message: String) {
        streaming = false
        showOverlay(true)
        hintText.setText(R.string.hint)
        statusText.visibility = View.VISIBLE
        statusText.setTextColor(getColorCompat(R.color.error))
        statusText.text = getString(R.string.status_error, message)
        streamButton.setText(if (listening) R.string.stop_cast else R.string.start_cast)
    }

    private fun showOverlay(visible: Boolean) {
        overlay.animate().cancel()
        overlay.visibility = View.VISIBLE
        overlay.animate()
            .alpha(if (visible) 1f else 0f)
            .setDuration(250)
            .withEndAction {
                if (!visible) overlay.visibility = View.GONE
            }
            .start()
    }

    private fun releasePlayer() {
        player?.release()
        player = null
    }

    @Suppress("DEPRECATION")
    private fun getColorCompat(id: Int): Int =
        if (android.os.Build.VERSION.SDK_INT >= 23) getColor(id) else resources.getColor(id)
}
