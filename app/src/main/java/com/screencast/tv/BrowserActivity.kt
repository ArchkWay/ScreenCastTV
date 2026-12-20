package com.screencast.tv

import android.annotation.SuppressLint
import android.content.Context
import android.content.Intent
import android.graphics.Color
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.util.AttributeSet
import android.util.Log
import android.view.InputDevice
import android.view.KeyEvent
import android.view.MotionEvent
import android.view.View
import android.view.WindowInsets
import android.view.WindowInsetsController
import android.view.WindowManager
import android.webkit.CookieManager
import android.webkit.PermissionRequest
import android.webkit.RenderProcessGoneDetail
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.FrameLayout
import android.widget.ImageView
import android.widget.ProgressBar
import android.widget.TextView
import android.app.Activity

class BrowserActivity : Activity() {

    private val mainHandler = Handler(Looper.getMainLooper())
    private lateinit var root: FrameLayout
    private lateinit var webContainer: FrameLayout
    private lateinit var videoContainer: FrameLayout
    private lateinit var progress: ProgressBar
    private lateinit var hint: TextView
    private lateinit var errorView: TextView
    private lateinit var cursorView: ImageView
    private lateinit var webView: WebView

    private var cursorX = -1f
    private var cursorY = -1f
    private var mouseDownTime = 0L
    private var mouseHovering = false
    private var centerLongFired = false
    private var autoplayGeneration = 0
    private var customCallback: WebChromeClient.CustomViewCallback? = null
    private lateinit var linkPanel: View
    private lateinit var linkQr: ImageView
    private lateinit var linkStatus: TextView
    private lateinit var linkServer: LinkServer
    private lateinit var telegram: TelegramBridge
    private var telegramState = TelegramBridge.State()
    private var linkOffline = false

    private val longPressRunnable = Runnable {
        centerLongFired = true
        showLinkPanel()
    }

    private val hideCursorRunnable = Runnable {
        cursorView.animate().alpha(0f).setDuration(350).start()
        if (mouseHovering && cursorX >= 0f) {
            dispatchMouse(MotionEvent.ACTION_HOVER_EXIT, webCursor(), 0)
            mouseHovering = false
        }
    }

    private val hideHintRunnable = Runnable {
        hint.animate().alpha(0f).setDuration(400).withEndAction {
            hint.visibility = View.GONE
        }.start()
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_browser)
        root = findViewById(R.id.browserRoot)
        webContainer = findViewById(R.id.browserWeb)
        videoContainer = findViewById(R.id.browserVideo)
        progress = findViewById(R.id.browserProgress)
        hint = findViewById(R.id.browserHint)
        errorView = findViewById(R.id.browserError)
        cursorView = findViewById(R.id.browserCursor)
        linkPanel = findViewById(R.id.browserLinkPanel)
        linkQr = findViewById(R.id.browserLinkQr)
        linkStatus = findViewById(R.id.browserLinkStatus)

        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        hideSystemUi()

        if ((applicationInfo.flags and android.content.pm.ApplicationInfo.FLAG_DEBUGGABLE) != 0) {
            WebView.setWebContentsDebuggingEnabled(true)
        }

        val cookies = CookieManager.getInstance()
        cookies.setAcceptCookie(true)

        webView = createWebView()
        webContainer.addView(
            webView,
            FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT
            )
        )
        cookies.setAcceptThirdPartyCookies(webView, true)

        root.post { ensureCursor() }

        val explicit = urlFromIntent(intent)
        val restored = if (savedInstanceState != null && explicit == null) {
            webView.restoreState(savedInstanceState)
        } else {
            null
        }
        if (restored == null) {
            openUrl(explicit ?: defaultUrl())
        }

        telegram = TelegramBridge(applicationContext, ::acceptRemoteUrl) { state ->
            mainHandler.post {
                telegramState = state
                refreshLinkStatus()
            }
        }
        telegramState = telegram.state
        linkServer = LinkServer(
            onUrl = ::acceptRemoteUrl,
            onTelegramToken = { token -> telegram.applyToken(token) },
            status = { telegram.state },
        )
        if (!linkServer.start()) {
            Log.e(TAG, "link server did not start")
        }
        telegram.start()

        mainHandler.postDelayed(hideHintRunnable, HINT_VISIBLE_MS)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        urlFromIntent(intent)?.let { openUrl(it) }
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        if (::webView.isInitialized) {
            webView.saveState(outState)
        }
    }

    override fun onResume() {
        super.onResume()
        hideSystemUi()
        if (::webView.isInitialized) {
            webView.onResume()
        }
    }

    override fun onPause() {
        mainHandler.removeCallbacks(longPressRunnable)
        if (::webView.isInitialized) {
            webView.onPause()
            CookieManager.getInstance().flush()
        }
        super.onPause()
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        if (hasFocus) {
            hideSystemUi()
        }
    }

    @Suppress("DEPRECATION")
    override fun onBackPressed() {
        handleBack()
    }

    override fun onDestroy() {
        mainHandler.removeCallbacksAndMessages(null)
        if (::linkServer.isInitialized) linkServer.stop()
        if (::telegram.isInitialized) telegram.stop()
        if (::webView.isInitialized) {
            webContainer.removeView(webView)
            webView.destroy()
        }
        super.onDestroy()
    }

    override fun dispatchKeyEvent(event: KeyEvent): Boolean {
        if (::linkPanel.isInitialized && linkPanel.visibility == View.VISIBLE) {
            val back = event.keyCode == KeyEvent.KEYCODE_BACK ||
                event.keyCode == KeyEvent.KEYCODE_ESCAPE ||
                event.keyCode == KeyEvent.KEYCODE_BUTTON_B
            if (back && event.action == KeyEvent.ACTION_UP && event.repeatCount == 0) {
                hideLinkPanel()
            }
            return true
        }
        if (handleRemote(event)) {
            dismissHint()
            return true
        }
        return super.dispatchKeyEvent(event)
    }

    private fun handleRemote(event: KeyEvent): Boolean {
        val step = cursorStep(event.repeatCount)
        when (event.keyCode) {
            KeyEvent.KEYCODE_DPAD_LEFT -> {
                if (event.action == KeyEvent.ACTION_DOWN) moveCursor(-step, 0f)
                return true
            }
            KeyEvent.KEYCODE_DPAD_RIGHT -> {
                if (event.action == KeyEvent.ACTION_DOWN) moveCursor(step, 0f)
                return true
            }
            KeyEvent.KEYCODE_DPAD_UP -> {
                if (event.action == KeyEvent.ACTION_DOWN) moveCursor(0f, -step)
                return true
            }
            KeyEvent.KEYCODE_DPAD_DOWN -> {
                if (event.action == KeyEvent.ACTION_DOWN) moveCursor(0f, step)
                return true
            }
            KeyEvent.KEYCODE_DPAD_UP_LEFT -> {
                if (event.action == KeyEvent.ACTION_DOWN) moveCursor(-step, -step)
                return true
            }
            KeyEvent.KEYCODE_DPAD_UP_RIGHT -> {
                if (event.action == KeyEvent.ACTION_DOWN) moveCursor(step, -step)
                return true
            }
            KeyEvent.KEYCODE_DPAD_DOWN_LEFT -> {
                if (event.action == KeyEvent.ACTION_DOWN) moveCursor(-step, step)
                return true
            }
            KeyEvent.KEYCODE_DPAD_DOWN_RIGHT -> {
                if (event.action == KeyEvent.ACTION_DOWN) moveCursor(step, step)
                return true
            }
            KeyEvent.KEYCODE_DPAD_CENTER,
            KeyEvent.KEYCODE_ENTER,
            KeyEvent.KEYCODE_NUMPAD_ENTER,
            KeyEvent.KEYCODE_BUTTON_A,
            KeyEvent.KEYCODE_BUTTON_SELECT -> {
                if (event.action == KeyEvent.ACTION_DOWN && event.repeatCount == 0) {
                    centerLongFired = false
                    mainHandler.removeCallbacks(longPressRunnable)
                    mainHandler.postDelayed(longPressRunnable, LONG_PRESS_MS)
                } else if (event.action == KeyEvent.ACTION_UP) {
                    mainHandler.removeCallbacks(longPressRunnable)
                    if (!centerLongFired) {
                        confirmClick()
                    }
                }
                return true
            }
            KeyEvent.KEYCODE_MENU,
            KeyEvent.KEYCODE_SEARCH,
            KeyEvent.KEYCODE_INFO -> {
                if (event.action == KeyEvent.ACTION_UP) showLinkPanel()
                return true
            }
            KeyEvent.KEYCODE_CHANNEL_UP,
            KeyEvent.KEYCODE_PAGE_UP -> {
                if (event.action == KeyEvent.ACTION_DOWN) {
                    scrollPage(0, -(root.height * 0.8f).toInt())
                }
                return true
            }
            KeyEvent.KEYCODE_CHANNEL_DOWN,
            KeyEvent.KEYCODE_PAGE_DOWN -> {
                if (event.action == KeyEvent.ACTION_DOWN) {
                    scrollPage(0, (root.height * 0.8f).toInt())
                }
                return true
            }
            KeyEvent.KEYCODE_MEDIA_PLAY_PAUSE,
            KeyEvent.KEYCODE_MEDIA_PLAY,
            KeyEvent.KEYCODE_MEDIA_PAUSE -> {
                if (event.action == KeyEvent.ACTION_UP) toggleVideo()
                return true
            }
        }
        return false
    }

    private fun confirmClick() {
        if (errorView.visibility == View.VISIBLE) {
            errorView.visibility = View.GONE
            webView.reload()
            return
        }
        ensureCursor()
        if (cursorX < 0f) return
        showCursor()
        pulseCursor()
        val point = webCursor()
        moveMouse(point)
        val viewW = webView.width.coerceAtLeast(1)
        val viewH = webView.height.coerceAtLeast(1)
        webView.evaluateJavascript(hitTestJs(point.first, point.second, viewW, viewH)) { raw ->
            val value = raw?.trim()?.removeSurrounding("\"") ?: "click"
            Log.i(TAG, "ok $value")
            when {
                value == "video" -> toggleVideo()
                value == "none" -> Unit
                value.startsWith("at:") -> {
                    val parts = value.split(':')
                    val x = parts.getOrNull(1)?.toFloatOrNull()
                    val y = parts.getOrNull(2)?.toFloatOrNull()
                    if (x != null && y != null) touchClick(x to y) else touchClick(point)
                }
                else -> touchClick(point)
            }
            mainHandler.postDelayed({ clearPinnedControls() }, PIN_RELEASE_MS)
        }
    }

    private fun handleBack() {
        if (::linkPanel.isInitialized && linkPanel.visibility == View.VISIBLE) {
            hideLinkPanel()
            return
        }
        if (videoContainer.visibility == View.VISIBLE) {
            exitFullscreen()
            return
        }
        if (::webView.isInitialized && webView.canGoBack()) {
            errorView.visibility = View.GONE
            webView.goBack()
            return
        }
        finish()
    }

    private fun cursorStep(repeatCount: Int): Float {
        val density = resources.displayMetrics.density
        val accelerated = 12f + repeatCount.coerceAtMost(22) * 2.4f
        return accelerated * density
    }

    private fun ensureCursor() {
        if (cursorX >= 0f && root.width > 0 && root.height > 0) return
        val width = root.width.toFloat()
        val height = root.height.toFloat()
        if (width <= 0f || height <= 0f) return
        placeCursor(width / 2f, height / 2f)
    }

    private fun placeCursor(x: Float, y: Float) {
        val width = root.width.toFloat()
        val height = root.height.toFloat()
        if (width <= 0f || height <= 0f) return
        val margin = minOf(4f * resources.displayMetrics.density, width / 4f, height / 4f)
        cursorX = x.coerceIn(margin, width - margin)
        cursorY = y.coerceIn(margin, height - margin)
        val cursorWidth = cursorView.width.toFloat().takeIf { it > 0f }
            ?: 36f * resources.displayMetrics.density
        val cursorHeight = cursorView.height.toFloat().takeIf { it > 0f } ?: cursorWidth
        cursorView.translationX = cursorX - cursorWidth / 2f
        cursorView.translationY = cursorY - cursorHeight / 2f
    }

    private fun moveCursor(dx: Float, dy: Float) {
        ensureCursor()
        if (cursorX < 0f) return
        val width = root.width.toFloat()
        val height = root.height.toFloat()
        val margin = 12f * resources.displayMetrics.density
        val atLeft = dx < 0f && cursorX <= margin
        val atRight = dx > 0f && cursorX >= width - margin
        val atTop = dy < 0f && cursorY <= margin
        val atBottom = dy > 0f && cursorY >= height - margin
        placeCursor(cursorX + dx, cursorY + dy)
        showCursor()
        moveMouse(webCursor())
        if (atLeft || atRight || atTop || atBottom) {
            val scroll = (72f * resources.displayMetrics.density).toInt()
            scrollPage(
                when {
                    atLeft -> -scroll
                    atRight -> scroll
                    else -> 0
                },
                when {
                    atTop -> -scroll
                    atBottom -> scroll
                    else -> 0
                }
            )
        }
    }

    private fun showCursor() {
        cursorView.animate().cancel()
        cursorView.alpha = 1f
        mainHandler.removeCallbacks(hideCursorRunnable)
        mainHandler.postDelayed(hideCursorRunnable, CURSOR_VISIBLE_MS)
    }

    private fun webCursor(): Pair<Float, Float> {
        val web = IntArray(2)
        val base = IntArray(2)
        webView.getLocationOnScreen(web)
        root.getLocationOnScreen(base)
        return cursorX - (web[0] - base[0]) to cursorY - (web[1] - base[1])
    }

    private fun moveMouse(point: Pair<Float, Float>) {
        if (!mouseHovering) {
            dispatchMouse(MotionEvent.ACTION_HOVER_ENTER, point, 0)
            mouseHovering = true
        }
        dispatchMouse(MotionEvent.ACTION_HOVER_MOVE, point, 0)
    }

    private var pendingClick: Runnable? = null

    private fun touchClick(point: Pair<Float, Float>) {
        pendingClick?.let { mainHandler.removeCallbacks(it) }
        val downTime = SystemClock.uptimeMillis()
        val target = eventTarget()
        dispatchTouch(target, MotionEvent.ACTION_DOWN, point, downTime, downTime)
        val up = Runnable {
            dispatchTouch(eventTarget(), MotionEvent.ACTION_UP, point, downTime, SystemClock.uptimeMillis())
        }
        pendingClick = up
        mainHandler.postDelayed(up, CLICK_HOLD_MS)
    }

    private fun dispatchTouch(
        target: View,
        action: Int,
        point: Pair<Float, Float>,
        downTime: Long,
        eventTime: Long
    ) {
        val properties = arrayOf(MotionEvent.PointerProperties().apply {
            id = 0
            toolType = MotionEvent.TOOL_TYPE_FINGER
        })
        val coords = arrayOf(MotionEvent.PointerCoords().apply {
            x = point.first
            y = point.second
            pressure = if (action == MotionEvent.ACTION_UP) 0f else 1f
            size = 1f
        })
        val event = MotionEvent.obtain(
            downTime,
            eventTime,
            action,
            1,
            properties,
            coords,
            0,
            0,
            1f,
            1f,
            0,
            0,
            InputDevice.SOURCE_TOUCHSCREEN,
            0
        )
        target.dispatchTouchEvent(event)
        event.recycle()
    }

    private fun clearPinnedControls() {
        evalJs(
            """
            (function(){
              var list=document.querySelectorAll('[data-tv-pin]');
              for(var i=0;i<list.length;i++){
                var n=list[i];
                n.style.removeProperty('display');
                n.style.removeProperty('visibility');
                n.style.removeProperty('pointer-events');
                n.removeAttribute('data-tv-pin');
              }
            })();
            """.trimIndent()
        )
    }

    private fun dispatchMouse(action: Int, point: Pair<Float, Float>, buttonState: Int) {
        if (mouseDownTime == 0L) mouseDownTime = SystemClock.uptimeMillis()
        val properties = arrayOf(MotionEvent.PointerProperties().apply {
            id = 0
            toolType = MotionEvent.TOOL_TYPE_MOUSE
        })
        val coords = arrayOf(MotionEvent.PointerCoords().apply {
            x = point.first
            y = point.second
            pressure = 1f
            size = 1f
        })
        val event = MotionEvent.obtain(
            mouseDownTime,
            SystemClock.uptimeMillis(),
            action,
            1,
            properties,
            coords,
            0,
            buttonState,
            1f,
            1f,
            0,
            0,
            InputDevice.SOURCE_MOUSE,
            0
        )
        val target = eventTarget()
        val hover = action == MotionEvent.ACTION_HOVER_ENTER ||
            action == MotionEvent.ACTION_HOVER_MOVE ||
            action == MotionEvent.ACTION_HOVER_EXIT
        if (hover) {
            if (!target.dispatchGenericMotionEvent(event)) {
                target.onGenericMotionEvent(event)
            }
        } else if (!target.dispatchTouchEvent(event)) {
            target.onTouchEvent(event)
        }
        event.recycle()
    }

    private fun hitTestJs(x: Float, y: Float, viewW: Int, viewH: Int): String {
        val px = x.toInt()
        val py = y.toInt()
        return """
            (function(){
              var iw=window.innerWidth||$viewW;
              var ih=window.innerHeight||$viewH;
              var x=$px*iw/$viewW;
              var y=$py*ih/$viewH;
              var slop=20;
              function shown(el){
                if(!el||!el.getBoundingClientRect) return false;
                if(el.disabled||el.getAttribute('aria-disabled')==='true') return false;
                var s=getComputedStyle(el);
                if(s.display==='none'||s.visibility==='hidden'||s.pointerEvents==='none') return false;
                if(parseFloat(s.opacity)===0) return false;
                var r=el.getBoundingClientRect();
                return r.width>2&&r.height>2;
              }
              function pin(el){
                var n=el;
                for(var i=0;i<8&&n&&n!==document.body;i++){
                  var s=getComputedStyle(n);
                  n.setAttribute('data-tv-pin','1');
                  n.style.setProperty('display',s.display,'important');
                  n.style.setProperty('visibility','visible','important');
                  n.style.setProperty('pointer-events','auto','important');
                  n=n.parentElement;
                }
              }
              function atCenter(el){
                var r=el.getBoundingClientRect();
                var vx=Math.round((r.left+r.width/2)*$viewW/iw);
                var vy=Math.round((r.top+r.height/2)*$viewH/ih);
                pin(el);
                return 'at:'+vx+':'+vy;
              }
              function videoAction(){
                var list=document.querySelectorAll("[data-testid='player-play-button'],[data-testid='player-play-button-mobile']");
                for(var n=0;n<list.length;n++) if(shown(list[n])) return atCenter(list[n]);
                return 'video';
              }
              var nodes=document.querySelectorAll('a,button,input,textarea,select,label,[role="button"]');
              var best=null,bestD=slop*slop+1;
              for(var i=0;i<nodes.length;i++){
                var node=nodes[i];
                if(!shown(node)) continue;
                var r=node.getBoundingClientRect();
                var cx=Math.max(r.left,Math.min(x,r.right));
                var cy=Math.max(r.top,Math.min(y,r.bottom));
                var dx=x-cx,dy=y-cy,d=dx*dx+dy*dy;
                var small=r.width<=64&&r.height<=64;
                if(small&&d<bestD){bestD=d;best=node;}
              }
              if(best) return atCenter(best);
              var stack=document.elementsFromPoint(x,y);
              if(!stack||!stack.length) return 'none';
              function clickable(el){
                if(!el||!el.closest) return false;
                var node=el.closest('a,button,input,textarea,select,label,[role="button"]');
                return !!(node&&shown(node));
              }
              if(clickable(stack[0])) return 'click';
              if(stack[0].tagName==='VIDEO'||(stack[0].closest&&stack[0].closest('video'))) return videoAction();
              var videoAt=-1;
              for(var k=0;k<stack.length&&k<6;k++){
                if(stack[k].tagName==='VIDEO'){videoAt=k;break;}
              }
              if(videoAt>0){
                var overlay=true;
                for(var j=0;j<videoAt;j++){
                  if(clickable(stack[j])){overlay=false;break;}
                  var own='';
                  for(var c=stack[j].firstChild;c;c=c.nextSibling){
                    if(c.nodeType===3) own+=c.textContent||'';
                  }
                  if(own.trim().length>0){overlay=false;break;}
                }
                if(overlay) return videoAction();
              }
              return 'click';
            })()
        """.trimIndent()
    }

    private fun pulseCursor() {
        cursorView.scaleX = 0.72f
        cursorView.scaleY = 0.72f
        cursorView.animate().scaleX(1f).scaleY(1f).setDuration(110).start()
    }

    private fun eventTarget(): View {
        return if (videoContainer.visibility == View.VISIBLE && videoContainer.childCount > 0) {
            videoContainer
        } else {
            webView
        }
    }

    private fun scrollPage(dx: Int, dy: Int) {
        if (dx == 0 && dy == 0) return
        webView.scrollBy(dx, dy)
        val x = cursorX.toInt()
        val y = cursorY.toInt()
        evalJs(
            """
            (function(){
              var x=$x,y=$y,dx=$dx,dy=$dy;
              var el=document.elementFromPoint(x,y);
              while(el&&el!==document.body&&el!==document.documentElement){
                var s=getComputedStyle(el);
                var canY=dy!==0&&(s.overflowY==='auto'||s.overflowY==='scroll'||s.overflowY==='overlay')&&el.scrollHeight>el.clientHeight+2;
                var canX=dx!==0&&(s.overflowX==='auto'||s.overflowX==='scroll'||s.overflowX==='overlay')&&el.scrollWidth>el.clientWidth+2;
                if(canX||canY){el.scrollBy(dx,dy);return;}
                el=el.parentElement;
              }
              window.scrollBy(dx,dy);
            })();
            """.trimIndent()
        )
    }

    private fun toggleVideo() {
        evalJs(
            """
            (function(){
              var list=document.querySelectorAll("[data-testid='player-play-button'],[data-testid='player-play-button-mobile']");
              var fallback=null;
              for(var i=0;i<list.length;i++){
                var b=list[i];
                if(!fallback) fallback=b;
                var r=b.getBoundingClientRect();
                var s=getComputedStyle(b);
                if(r.width>2&&r.height>2&&s.display!=='none'&&s.visibility!=='hidden'){
                  b.click();
                  return;
                }
              }
              if(fallback){fallback.click();return;}
              var v=document.querySelector('video');
              if(!v) return;
              if(v.paused){var p=v.play(); if(p&&p.catch)p.catch(function(){});}
              else v.pause();
            })();
            """.trimIndent()
        )
    }

    private fun tryPlayVideos() {
        evalJs(
            """
            (function(){
              var list=document.querySelectorAll('video');
              for(var i=0;i<list.length;i++){
                var v=list[i];
                v.playsInline=true;
                var p=v.play();
                if(p&&p.catch)p.catch(function(){});
              }
            })();
            """.trimIndent()
        )
    }

    private fun scheduleAutoplay() {
        val generation = autoplayGeneration
        mainHandler.postDelayed({
            if (generation == autoplayGeneration) tryPlayVideos()
        }, AUTOPLAY_DELAY_MS)
    }

    private fun evalJs(script: String) {
        if (!::webView.isInitialized) return
        try {
            webView.evaluateJavascript(script, null)
        } catch (error: Throwable) {
            Log.w(TAG, "js failed", error)
        }
    }

    private fun dismissHint() {
        if (hint.visibility != View.VISIBLE) return
        mainHandler.removeCallbacks(hideHintRunnable)
        hint.visibility = View.GONE
    }

    @SuppressLint("SetJavaScriptEnabled")
    private fun createWebView(): WebView {
        val web = WebView(this).apply {
            setBackgroundColor(Color.BLACK)
            isFocusable = true
            isFocusableInTouchMode = true
            overScrollMode = View.OVER_SCROLL_NEVER
            isVerticalScrollBarEnabled = false
            isHorizontalScrollBarEnabled = false
            settings.javaScriptEnabled = true
            settings.domStorageEnabled = true
            settings.mediaPlaybackRequiresUserGesture = false
            settings.useWideViewPort = true
            settings.loadWithOverviewMode = true
            settings.setSupportZoom(false)
            settings.builtInZoomControls = false
            settings.displayZoomControls = false
            settings.loadsImagesAutomatically = true
            settings.javaScriptCanOpenWindowsAutomatically = true
            settings.setSupportMultipleWindows(false)
            settings.mixedContentMode = WebSettings.MIXED_CONTENT_COMPATIBILITY_MODE
            settings.cacheMode = WebSettings.LOAD_DEFAULT
            settings.allowFileAccess = false
            settings.userAgentString = settings.userAgentString
                .replace("; wv", "")
                .replace("Version/4.0 ", "")
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
                settings.offscreenPreRaster = true
            }
        }

        web.webViewClient = object : WebViewClient() {
                override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
                    val scheme = request.url?.scheme ?: return true
                    return scheme != "http" && scheme != "https"
                }

                override fun onPageStarted(view: WebView, url: String?, favicon: android.graphics.Bitmap?) {
                    autoplayGeneration++
                    mouseHovering = false
                    errorView.visibility = View.GONE
                    progress.visibility = View.VISIBLE
                    Log.i(TAG, "open $url")
                }

                override fun onPageFinished(view: WebView, url: String?) {
                    progress.visibility = View.GONE
                    scheduleAutoplay()
                }

                @Suppress("DEPRECATION")
                override fun onReceivedError(
                    view: WebView,
                    errorCode: Int,
                    description: String?,
                    failingUrl: String?
                ) {
                    if (Build.VERSION.SDK_INT < Build.VERSION_CODES.M) {
                        showError(description)
                    }
                }

                override fun onReceivedError(
                    view: WebView,
                    request: WebResourceRequest,
                    error: WebResourceError
                ) {
                    if (request.isForMainFrame) {
                        val description = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
                            error.description?.toString()
                        } else {
                            null
                        }
                        showError(description)
                    }
                }

                override fun onRenderProcessGone(view: WebView, detail: RenderProcessGoneDetail): Boolean {
                    val url = view.url ?: defaultUrl()
                    mainHandler.post { replaceWebView(url) }
                    return true
                }
            }

        web.webChromeClient = object : WebChromeClient() {
                override fun onProgressChanged(view: WebView, newProgress: Int) {
                    progress.progress = newProgress
                    progress.visibility = if (newProgress in 1..99) View.VISIBLE else View.GONE
                }

                override fun onShowCustomView(view: View?, callback: CustomViewCallback?) {
                    if (view == null) {
                        callback?.onCustomViewHidden()
                        return
                    }
                    if (videoContainer.childCount > 0) {
                        callback?.onCustomViewHidden()
                        return
                    }
                    customCallback = callback
                    videoContainer.addView(
                        view,
                        FrameLayout.LayoutParams(
                            FrameLayout.LayoutParams.MATCH_PARENT,
                            FrameLayout.LayoutParams.MATCH_PARENT
                        )
                    )
                    videoContainer.visibility = View.VISIBLE
                    webContainer.visibility = View.GONE
                }

                override fun onHideCustomView() {
                    exitFullscreen()
                }

                override fun onPermissionRequest(request: PermissionRequest) {
                    val allowed = request.resources.filter { resource ->
                        resource == PermissionRequest.RESOURCE_PROTECTED_MEDIA_ID
                    }.toTypedArray()
                    if (allowed.isNotEmpty()) {
                        request.grant(allowed)
                    } else {
                        request.deny()
                    }
                }
            }
        return web
    }

    private fun replaceWebView(url: String) {
        if (!::webView.isInitialized) return
        val old = webView
        webContainer.removeView(old)
        old.destroy()
        webView = createWebView()
        webContainer.addView(
            webView,
            FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT
            )
        )
        CookieManager.getInstance().setAcceptThirdPartyCookies(webView, true)
        openUrl(url)
    }

    private fun exitFullscreen() {
        if (videoContainer.childCount == 0 && videoContainer.visibility != View.VISIBLE) return
        videoContainer.removeAllViews()
        videoContainer.visibility = View.GONE
        webContainer.visibility = View.VISIBLE
        val callback = customCallback
        customCallback = null
        callback?.onCustomViewHidden()
    }

    private fun showError(description: CharSequence?) {
        val base = getString(R.string.browser_error_load)
        errorView.text = if (description.isNullOrBlank()) base else "$base\n$description"
        errorView.visibility = View.VISIBLE
        progress.visibility = View.GONE
    }

    private fun acceptRemoteUrl(raw: String) {
        mainHandler.post {
            if (isDestroyed || !::webView.isInitialized) return@post
            hideLinkPanel()
            openUrl(raw)
        }
    }

    private fun showLinkPanel() {
        if (linkPanel.visibility == View.VISIBLE && !linkOffline) return
        mainHandler.removeCallbacks(longPressRunnable)
        dismissHint()
        cursorView.animate().cancel()
        cursorView.alpha = 0f
        val ip = LanAddress.ipv4(this)
        if (!::linkServer.isInitialized || !linkServer.running || ip == null) {
            val message = if (ip == null) getString(R.string.browser_link_offline) else getString(R.string.browser_link_port)
            showLinkProblem(message)
            return
        }
        linkOffline = false
        linkServer.rotateToken()
        val size = (280 * resources.displayMetrics.density).toInt().coerceIn(280, 900)
        try {
            linkQr.setImageBitmap(QrImages.bitmap(linkServer.pageUrl(ip), size))
        } catch (error: Exception) {
            Log.e(TAG, "qr", error)
            showLinkProblem(getString(R.string.browser_link_port))
            return
        }
        linkQr.visibility = View.VISIBLE
        refreshLinkStatus()
        linkPanel.visibility = View.VISIBLE
        Log.i(TAG, "link page ${linkServer.pageUrl(ip)}")
    }

    private fun showLinkProblem(message: String) {
        linkOffline = true
        linkQr.setImageDrawable(null)
        linkQr.visibility = View.GONE
        linkStatus.text = message
        linkPanel.visibility = View.VISIBLE
    }

    private fun hideLinkPanel() {
        if (!::linkPanel.isInitialized || linkPanel.visibility != View.VISIBLE) return
        linkPanel.visibility = View.GONE
        linkOffline = false
        linkQr.setImageDrawable(null)
    }

    private fun refreshLinkStatus() {
        if (!::linkStatus.isInitialized || linkOffline) return
        val name = telegramState.username
        val line = when {
            !telegramState.error.isNullOrBlank() -> "Telegram: ${telegramState.error}"
            !name.isNullOrBlank() && telegramState.paired ->
                getString(R.string.browser_link_telegram_on, telegramState.target ?: "@$name")
            !name.isNullOrBlank() -> getString(R.string.browser_link_telegram_wait, name)
            else -> getString(R.string.browser_link_telegram_off)
        }
        linkStatus.text = getString(R.string.browser_link_scan) + "\n" + line
    }

    private fun openUrl(raw: String) {
        val url = normalizeUrl(raw)
        getSharedPreferences(BrowserPrefs.NAME, MODE_PRIVATE)
            .edit()
            .putString(BrowserPrefs.LAST_URL, url)
            .apply()
        errorView.visibility = View.GONE
        Log.i(TAG, "load $url")
        webView.loadUrl(url)
    }

    private fun normalizeUrl(raw: String): String {
        val text = raw.trim()
        if (text.isEmpty()) return defaultUrl()
        val withScheme = if (
            text.startsWith("http://", ignoreCase = true) ||
            text.startsWith("https://", ignoreCase = true)
        ) {
            text
        } else {
            "https://$text"
        }
        return upgradeWtv(withScheme)
    }

    private fun upgradeWtv(url: String): String {
        val marker = "://"
        val schemeEnd = url.indexOf(marker)
        if (schemeEnd <= 0) return url
        val scheme = url.substring(0, schemeEnd)
        if (!scheme.equals("http", ignoreCase = true)) return url
        val rest = url.substring(schemeEnd + marker.length)
        val host = rest.substringBefore('/').substringBefore(':')
        if (!host.equals("w.tv", ignoreCase = true) &&
            !host.equals("www.w.tv", ignoreCase = true)
        ) {
            return url
        }
        return "https://$rest"
    }

    private fun urlFromIntent(source: Intent?): String? {
        if (source == null) return null
        val data = source.data
        if (data != null && (data.scheme == "http" || data.scheme == "https")) {
            return data.toString()
        }
        val extra = source.getStringExtra(EXTRA_URL)?.trim()
        if (!extra.isNullOrEmpty()) return normalizeUrl(extra)
        return null
    }

    private fun defaultUrl(): String {
        val saved = getSharedPreferences(BrowserPrefs.NAME, MODE_PRIVATE)
            .getString(BrowserPrefs.LAST_URL, null)
            ?.trim()
        if (!saved.isNullOrEmpty()) return saved
        return getString(R.string.browser_default_url)
    }

    private fun hideSystemUi() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            window.setDecorFitsSystemWindows(false)
            window.insetsController?.let { controller ->
                controller.hide(WindowInsets.Type.statusBars() or WindowInsets.Type.navigationBars())
                controller.systemBarsBehavior =
                    WindowInsetsController.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
            }
        } else {
            @Suppress("DEPRECATION")
            window.decorView.systemUiVisibility = (
                View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY
                    or View.SYSTEM_UI_FLAG_FULLSCREEN
                    or View.SYSTEM_UI_FLAG_HIDE_NAVIGATION
                    or View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN
                    or View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION
                    or View.SYSTEM_UI_FLAG_LAYOUT_STABLE
                )
        }
    }

    companion object {
        private const val TAG = "TvBrowser"
        const val EXTRA_URL = "url"
        private const val LONG_PRESS_MS = 550L
        private const val CLICK_HOLD_MS = 50L
        private const val PIN_RELEASE_MS = 320L
        private const val CURSOR_VISIBLE_MS = 6000L
        private const val HINT_VISIBLE_MS = 8000L
        private const val AUTOPLAY_DELAY_MS = 1500L
    }
}

class PassThroughLayout @JvmOverloads constructor(
    context: Context,
    attrs: AttributeSet? = null
) : FrameLayout(context, attrs) {

    override fun dispatchTouchEvent(ev: MotionEvent): Boolean {
        val cursor = findViewById<View>(R.id.browserCursor) ?: return super.dispatchTouchEvent(ev)
        val previous = cursor.visibility
        cursor.visibility = View.INVISIBLE
        return try {
            super.dispatchTouchEvent(ev)
        } finally {
            cursor.visibility = previous
        }
    }
}
