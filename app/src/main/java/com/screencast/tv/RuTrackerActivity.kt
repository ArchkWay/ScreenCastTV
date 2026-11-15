package com.screencast.tv

import android.annotation.SuppressLint
import android.app.Activity
import android.app.AlertDialog
import android.net.Uri
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.view.KeyEvent
import android.view.MotionEvent
import android.view.View
import android.webkit.CookieManager
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.ImageView
import android.widget.TextView
import android.widget.Toast
import androidx.webkit.ProxyConfig
import androidx.webkit.ProxyController
import androidx.webkit.WebViewFeature
import java.net.HttpURLConnection
import java.net.URL
import java.util.concurrent.Executor
import kotlin.concurrent.thread

/**
 * RuTracker во встроенном браузере. Трафик идёт через прокси программы на ПК,
 * то есть через интернет (и VPN) компьютера — телевизору блокировки не страшны.
 * Пульт управляет виртуальным курсором, клик по «Скачать .torrent» или
 * magnet-ссылке уходит на компьютер, где закачку подхватывает торрент-клиент.
 */
class RuTrackerActivity : Activity() {

    private lateinit var web: WebView
    private lateinit var status: TextView
    private lateinit var cursor: ImageView
    private val handler = Handler(Looper.getMainLooper())
    private val direct: Executor = Executor { it.run() }
    private var loginOffered = false
    private var proxied = false
    private var cursorX = 0f
    private var cursorY = 0f

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_rutracker)
        web = findViewById(R.id.rtWeb)
        status = findViewById(R.id.rtStatus)
        cursor = findViewById(R.id.rtCursor)
        with(web.settings) {
            javaScriptEnabled = true
            domStorageEnabled = true
            useWideViewPort = true
            loadWithOverviewMode = true
            textZoom = 115
            setNeedInitialFocus(false)
        }
        CookieManager.getInstance().setAcceptCookie(true)
        web.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(
                view: WebView?,
                request: WebResourceRequest?,
            ): Boolean {
                val url = request?.url?.toString() ?: return false
                if (url.startsWith("magnet:")) {
                    sendToPc(magnet = url)
                    return true
                }
                if (url.contains("/forum/dl.php")) {
                    sendToPc(torrentUrl = url)
                    return true
                }
                // Наружу (реклама, сторонние хостинги) не уходим.
                return !url.contains("rutracker.")
            }

            override fun onPageFinished(view: WebView?, url: String?) {
                showTitle(view?.title)
                // Автофокус поля поиска вызывает системную клавиатуру, а она отбирает пульт.
                view?.evaluateJavascript(
                    "if (document.activeElement) document.activeElement.blur();",
                    null,
                )
                maybeOfferLogin(url ?: "")
            }
        }
        web.setDownloadListener { url, _, _, _, _ ->
            if (url.contains("/forum/dl.php")) sendToPc(torrentUrl = url)
        }
        proxied = routeThroughPc()
        showTitle(null)
        web.loadUrl(HOME)
        web.requestFocus()
        web.post { placeCursor(web.width / 2f, web.height / 2f) }
    }

    override fun onDestroy() {
        if (proxied && WebViewFeature.isFeatureSupported(WebViewFeature.PROXY_OVERRIDE)) {
            try {
                ProxyController.getInstance().clearProxyOverride(direct) {}
            } catch (_: Exception) {
            }
        }
        super.onDestroy()
    }

    /** Весь трафик WebView — через прокси в программе на компьютере. */
    private fun routeThroughPc(): Boolean {
        val pc = PcFinder(this).remembered() ?: return false
        if (!WebViewFeature.isFeatureSupported(WebViewFeature.PROXY_OVERRIDE)) return false
        return try {
            val config = ProxyConfig.Builder()
                .addProxyRule("${pc.host}:${CastPorts.PROXY}")
                .addDirect()
                .build()
            ProxyController.getInstance().setProxyOverride(config, direct) {}
            true
        } catch (_: Exception) {
            false
        }
    }

    private fun showTitle(title: String?) {
        val page = title?.takeIf { it.isNotBlank() } ?: getString(R.string.rt_title)
        status.text = if (proxied) {
            getString(R.string.rt_status_proxied, page)
        } else {
            getString(R.string.rt_status_direct, page)
        }
    }

    // --- виртуальный курсор ---

    override fun dispatchKeyEvent(event: KeyEvent): Boolean {
        if (event.action == KeyEvent.ACTION_DOWN) {
            val step = 18f + minOf(64, event.repeatCount * 6)
            when (event.keyCode) {
                KeyEvent.KEYCODE_DPAD_LEFT -> return moveCursor(-step, 0f)
                KeyEvent.KEYCODE_DPAD_RIGHT -> return moveCursor(step, 0f)
                KeyEvent.KEYCODE_DPAD_UP -> return moveCursor(0f, -step)
                KeyEvent.KEYCODE_DPAD_DOWN -> return moveCursor(0f, step)
                KeyEvent.KEYCODE_DPAD_CENTER, KeyEvent.KEYCODE_ENTER -> {
                    if (event.repeatCount == 0) clickAtCursor()
                    return true
                }
            }
        }
        return super.dispatchKeyEvent(event)
    }

    override fun onKeyDown(keyCode: Int, event: KeyEvent?): Boolean {
        if (keyCode == KeyEvent.KEYCODE_BACK && web.canGoBack()) {
            web.goBack()
            return true
        }
        return super.onKeyDown(keyCode, event)
    }

    private fun moveCursor(dx: Float, dy: Float): Boolean {
        // У края экрана двигаем не курсор, а страницу.
        if (dy > 0 && cursorY + dy > web.height - SCROLL_ZONE) {
            web.scrollBy(0, dy.toInt() * 3)
        } else if (dy < 0 && cursorY + dy < SCROLL_ZONE) {
            if (web.scrollY > 0) web.scrollBy(0, dy.toInt() * 3) else placeCursor(cursorX, cursorY + dy)
        } else {
            placeCursor(cursorX + dx, cursorY + dy)
        }
        return true
    }

    private fun placeCursor(x: Float, y: Float) {
        cursorX = x.coerceIn(0f, (web.width - 1).coerceAtLeast(1).toFloat())
        cursorY = y.coerceIn(0f, (web.height - 1).coerceAtLeast(1).toFloat())
        cursor.translationX = cursorX - cursor.width / 2f
        cursor.translationY = web.top + cursorY - cursor.height / 2f
    }

    private fun clickAtCursor() {
        val now = SystemClock.uptimeMillis()
        val down = MotionEvent.obtain(now, now, MotionEvent.ACTION_DOWN, cursorX, cursorY, 0)
        val up = MotionEvent.obtain(now, now + 50, MotionEvent.ACTION_UP, cursorX, cursorY, 0)
        // Без пометки «тачскрин» Chromium не считает событие настоящим касанием.
        down.source = android.view.InputDevice.SOURCE_TOUCHSCREEN
        up.source = android.view.InputDevice.SOURCE_TOUCHSCREEN
        web.dispatchTouchEvent(down)
        web.dispatchTouchEvent(up)
        down.recycle()
        up.recycle()
        cursor.animate().scaleX(0.6f).scaleY(0.6f).setDuration(80).withEndAction {
            cursor.animate().scaleX(1f).scaleY(1f).setDuration(80).start()
        }.start()
    }

    // --- вход ---

    /** Первый заход упирается в форму входа — предлагаем выбор один раз. */
    private fun maybeOfferLogin(url: String) {
        if (loginOffered || !url.contains("login.php")) return
        val cookies = CookieManager.getInstance().getCookie(HOME) ?: ""
        if (cookies.contains("bb_session=")) return
        loginOffered = true
        val dialog = AlertDialog.Builder(this)
            .setTitle(R.string.rt_login_title)
            .setMessage(R.string.rt_login_message)
            .setPositiveButton(R.string.rt_login_guest) { _, _ -> guestLogin() }
            .setNegativeButton(R.string.rt_login_self, null)
            .setOnCancelListener { guestLogin() }
            .create()
        dialog.show()
        dialog.getButton(AlertDialog.BUTTON_POSITIVE)?.requestFocus()
    }

    /** Тихий вход встроенным аккаунтом: логин не светится на экране. */
    private fun guestLogin() {
        val js = """
            fetch('/forum/login.php', {
                method: 'POST',
                credentials: 'include',
                headers: {'Content-Type': 'application/x-www-form-urlencoded'},
                body: 'login_username=$GUEST_USER&login_password=$GUEST_PASS&login=%C2%F5%EE%E4'
            }).then(function () { location.replace('/forum/tracker.php'); });
        """.trimIndent()
        web.evaluateJavascript(js, null)
    }

    // --- передача на компьютер ---

    private fun sendToPc(torrentUrl: String? = null, magnet: String? = null) {
        val pc = PcFinder(this).remembered()
        if (pc == null) {
            toast(getString(R.string.rt_no_pc))
            return
        }
        val builder = Uri.Builder()
            .scheme("http")
            .encodedAuthority("${pc.host}:${pc.port}")
        if (magnet != null) {
            builder.path("/rt/magnet").appendQueryParameter("uri", magnet)
        } else {
            builder.path("/rt/grab")
                .appendQueryParameter("url", torrentUrl)
                .appendQueryParameter("cookie", CookieManager.getInstance().getCookie(torrentUrl) ?: "")
                .appendQueryParameter("ua", web.settings.userAgentString)
                .appendQueryParameter("title", web.title ?: "")
        }
        toast(getString(R.string.rt_sending, pc.name))
        thread(isDaemon = true) {
            val reply = try {
                val connection = URL(builder.build().toString()).openConnection() as HttpURLConnection
                connection.connectTimeout = 5000
                connection.readTimeout = 40000
                try {
                    connection.inputStream.bufferedReader(Charsets.UTF_8).use { it.readText() }
                } finally {
                    connection.disconnect()
                }
            } catch (_: Exception) {
                null
            }
            handler.post { reportPcReply(reply, pc.name) }
        }
    }

    private fun reportPcReply(reply: String?, pcName: String) {
        if (reply == null) {
            toast(getString(R.string.rt_no_pc))
            return
        }
        val ok = reply.contains("\"ok\": true") || reply.contains("\"ok\":true")
        if (ok) {
            toast(getString(R.string.rt_sent, pcName))
            return
        }
        val error = Regex("\"error\":\\s*\"([^\"]*)\"").find(reply)?.groupValues?.get(1)
        toast(error ?: getString(R.string.rt_failed))
    }

    private fun toast(text: String) {
        Toast.makeText(this, text, Toast.LENGTH_LONG).show()
    }

    companion object {
        private const val HOME = "https://rutracker.org/forum/tracker.php"
        private const val GUEST_USER = "test_akk26"
        private const val GUEST_PASS = "9skpf3wt"
        private const val SCROLL_ZONE = 70f
    }
}
