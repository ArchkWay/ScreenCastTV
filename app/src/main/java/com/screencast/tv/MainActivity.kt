package com.screencast.tv

import android.app.Activity
import android.content.Intent
import android.os.Build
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
import java.io.InputStream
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
        findViewById<Button>(R.id.pcFilesButton).setOnClickListener {
            startActivity(Intent(this@MainActivity, PcFilesActivity::class.java))
        }
        findViewById<Button>(R.id.browserButton).setOnClickListener {
            startActivity(Intent(this@MainActivity, BrowserActivity::class.java))
        }
        streamButton.post { streamButton.requestFocus() }

        val ips = NetworkUtil.allIpv4()
        ipText.text = if (ips.isEmpty()) getString(R.string.ip_unknown) else ips.joinToString("   ")
        findViewById<TextView>(R.id.versionText).text = getString(R.string.version_label, appVersionCode().toString())
        showHome()
        showSpace()
        startBeacon()
        handleRequest(intent)
    }

    override fun onNewIntent(intent: Intent?) {
        super.onNewIntent(intent)
        setIntent(intent)
        handleRequest(intent)
    }

    override fun onResume() {
        super.onResume()
        showSpace()
    }

    /** Компьютер может через ADB попросить открыть файл или список сразу. */
    private fun handleRequest(request: Intent?) {
        if (request == null) return
        val host = request.getStringExtra(EXTRA_PC_HOST)
        if (!host.isNullOrBlank()) {
            val port = request.getIntExtra(EXTRA_PC_PORT, CastPorts.MEDIA)
            val name = request.getStringExtra(EXTRA_PC_NAME) ?: host
            PcFinder(this).remember(PcServer(host, port, name))
        }
        val url = request.getStringExtra(EXTRA_PLAY_URL)
        val title = request.getStringExtra(EXTRA_PLAY_TITLE)
        val size = request.getLongExtra(EXTRA_PLAY_SIZE, 0L)
        request.removeExtra(EXTRA_PLAY_URL)
        if (!url.isNullOrBlank()) {
            stopListening()
            startActivity(
                Intent(this, FileViewActivity::class.java)
                    .putExtra(FileViewActivity.EXTRA_URL, url)
                    .putExtra(FileViewActivity.EXTRA_TITLE, title ?: "")
                    .putExtra(FileViewActivity.EXTRA_SIZE, size),
            )
            return
        }
        if (request.getBooleanExtra(EXTRA_OPEN_PC, false)) {
            request.removeExtra(EXTRA_OPEN_PC)
            startActivity(Intent(this, PcFilesActivity::class.java))
            return
        }
        if (request.getBooleanExtra(EXTRA_START_CAST, false)) {
            request.removeExtra(EXTRA_START_CAST)
            startListening()
        }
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
        stopBeacon()
        super.onDestroy()
    }

    override fun onKeyDown(keyCode: Int, event: KeyEvent?): Boolean {
        if (streaming && overlay.visibility != View.VISIBLE) {
            showOverlay(true)
            return true
        }
        return super.onKeyDown(keyCode, event)
    }

    private fun startBeacon() {
        if (beacon != null) return
        beacon = DiscoveryBeacon(this, CastPorts.STREAM).also { it.start() }
    }

    private fun stopBeacon() {
        beacon?.stop()
        beacon = null
    }

    private fun startListening() {
        if (listening) return
        listening = true
        startBeacon()
        server = StreamServer(
            port = CastPorts.STREAM,
            onClient = { socket, input -> runOnUiThread { play(socket, input) } },
            onError = { message -> runOnUiThread { showError(message) } },
        ).also { it.start() }
        showWaiting()
    }

    private fun stopListening() {
        listening = false
        streaming = false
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

    private fun play(socket: Socket, input: InputStream) {
        val previous = player
        player = null
        previous?.release()
        val loadControl = DefaultLoadControl.Builder()
            .setBufferDurationsMs(500, 2500, 400, 500)
            .setPrioritizeTimeOverSizeThresholds(true)
            .build()
        val exo = ExoPlayer.Builder(this)
            .setLoadControl(loadControl)
            .build()
        player = exo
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
            private fun active() = player === exo
            private var ready = false

            override fun onVideoSizeChanged(videoSize: VideoSize) {
                if (!active()) return
                applyAspect(videoSize.width, videoSize.height, videoSize.pixelWidthHeightRatio)
            }

            override fun onPlaybackStateChanged(playbackState: Int) {
                if (!active()) return
                if (playbackState == Player.STATE_READY) {
                    ready = true
                    streaming = true
                    exo.volume = 1f
                    statusText.setTextColor(getColorCompat(R.color.ok))
                    statusText.text = getString(R.string.status_connected)
                    showOverlay(false)
                }
                if (playbackState == Player.STATE_ENDED) {
                    onStreamEnded()
                }
            }

            override fun onPlayerError(error: PlaybackException) {
                if (!active()) return
                releasePlayer()
                if (!ready && listening) {
                    showWaiting()
                    return
                }
                showError(error.localizedMessage ?: error.errorCodeName)
            }
        })
        val factory = DataSource.Factory { LiveSocketDataSource(socket, input) }
        val mediaItem = MediaItem.Builder()
            .setUri("screencast://live")
            .setMimeType(MimeTypes.VIDEO_MP2T)
            .build()
        exo.setMediaSource(ProgressiveMediaSource.Factory(factory).createMediaSource(mediaItem))
        exo.prepare()
        if (player !== exo) return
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
    private fun appVersionCode(): Long {
        val info = packageManager.getPackageInfo(packageName, 0)
        return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
            info.longVersionCode
        } else {
            info.versionCode.toLong()
        }
    }

    @Suppress("DEPRECATION")
    private fun getColorCompat(id: Int): Int =
        if (android.os.Build.VERSION.SDK_INT >= 23) getColor(id) else resources.getColor(id)

    companion object {
        private const val EXTRA_PLAY_URL = "sc_play_url"
        private const val EXTRA_PLAY_TITLE = "sc_play_title"
        private const val EXTRA_PLAY_SIZE = "sc_play_size"
        private const val EXTRA_PC_HOST = "sc_pc_host"
        private const val EXTRA_PC_PORT = "sc_pc_port"
        private const val EXTRA_PC_NAME = "sc_pc_name"
        private const val EXTRA_OPEN_PC = "sc_open_pc"
        private const val EXTRA_START_CAST = "sc_start_cast"
    }
}
