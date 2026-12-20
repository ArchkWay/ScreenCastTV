package com.screencast.tv

import android.util.Log
import java.io.ByteArrayOutputStream
import java.io.InputStream
import java.net.InetSocketAddress
import java.net.ServerSocket
import java.net.Socket
import java.net.URLDecoder
import java.security.SecureRandom

class LinkServer(
    private val onUrl: (String) -> Unit,
    private val onTelegramToken: (String) -> String?,
    private val status: () -> TelegramBridge.State,
) {
    private val random = SecureRandom()
    private var thread: Thread? = null
    private var server: ServerSocket? = null

    @Volatile
    private var sessionToken: String = newToken()

    var port: Int = 0
        private set

    val running: Boolean
        get() = server?.isClosed == false

    fun start(): Boolean {
        if (running) return true
        for (candidate in PORT_FIRST..PORT_LAST) {
            val socket = ServerSocket()
            try {
                socket.reuseAddress = true
                socket.bind(InetSocketAddress(candidate), 8)
                port = candidate
                server = socket
                val worker = Thread({ loop(socket) }, "link-server")
                worker.isDaemon = true
                thread = worker
                worker.start()
                Log.i(TAG, "link server port $port")
                return true
            } catch (_: Exception) {
                try {
                    socket.close()
                } catch (_: Exception) {
                }
            }
        }
        Log.e(TAG, "link server did not bind")
        return false
    }

    fun stop() {
        try {
            server?.close()
        } catch (_: Exception) {
        }
        thread?.interrupt()
        thread = null
        server = null
    }

    fun rotateToken() {
        sessionToken = newToken()
    }

    fun pageUrl(ip: String): String = "http://$ip:$port/s/$sessionToken"

    private fun loop(socket: ServerSocket) {
        while (!Thread.currentThread().isInterrupted) {
            val client = try {
                socket.accept()
            } catch (_: Exception) {
                break
            }
            serve(client)
        }
    }

    private fun serve(client: Socket) {
        try {
            client.soTimeout = 8000
            client.tcpNoDelay = true
            val request = readRequest(client) ?: return
            route(client, request)
        } catch (error: Exception) {
            Log.w(TAG, "link request ${error.javaClass.simpleName}")
        } finally {
            try {
                client.close()
            } catch (_: Exception) {
            }
        }
    }

    private fun route(socket: Socket, request: HttpRequest) {
        val path = pathOf(request.target)
        val token = sessionToken
        val base = "/s/$token"
        when {
            request.method == "GET" && path == base ->
                respond(socket, 200, page(token, null, false, null))
            request.method == "POST" && path == base -> {
                val url = formValue(request.body, "url").trim()
                if (url.isEmpty()) {
                    respond(socket, 200, page(token, "Сначала вставьте ссылку", false, null))
                } else {
                    onUrl(url)
                    respond(socket, 200, page(token, null, true, null))
                }
            }
            request.method == "POST" && path == "$base/telegram" -> {
                val error = onTelegramToken(formValue(request.body, "token"))
                respond(socket, 200, page(token, null, false, error))
            }
            path == "/favicon.ico" -> respond(socket, 404, "")
            path.startsWith("/s/") -> respond(socket, 200, closedPage())
            else -> respond(
                socket,
                200,
                document("<label>Откройте QR на телевизоре</label><p>Удержите OK на пульте. Камера телефона откроет поле для ссылки.</p>"),
            )
        }
    }

    private fun page(token: String, linkWarning: String?, opened: Boolean, tokenWarning: String?): String {
        val banner = when {
            opened -> "<p class=\"ok\">Ссылка открыта на телевизоре</p>"
            !linkWarning.isNullOrBlank() -> "<p class=\"warn\">${esc(linkWarning)}</p>"
            else -> ""
        }
        return document(banner + linkForm(token) + telegramBlock(token, tokenWarning))
    }

    private fun linkForm(token: String): String {
        return """
            <form method="post" action="/s/$token">
              <label for="url">Вставьте ссылку</label>
              <input id="url" name="url" type="text" inputmode="url" enterkeyhint="go" autocomplete="off" autocapitalize="off" autocorrect="off" spellcheck="false" placeholder="https://" autofocus>
              <button type="submit">Открыть на телевизоре</button>
            </form>
        """.trimIndent()
    }

    private fun telegramBlock(token: String, tokenWarning: String?): String {
        val state = status()
        val name = state.username
        val statusHtml = when {
            !tokenWarning.isNullOrBlank() -> "<p class=\"warn\">${esc(tokenWarning)}</p>"
            !state.error.isNullOrBlank() && !state.connected -> "<p class=\"warn\">${esc(state.error)}</p>"
            !name.isNullOrBlank() && state.paired ->
                "<p class=\"ok\">Telegram подключён: ${esc(state.target ?: "@$name")}. Пришлите туда ссылку.</p>"
            !name.isNullOrBlank() ->
                "<p class=\"ok\">Бот @${esc(name)} подключён. Напишите ему в личный чат, чтобы привязать, и присылайте ссылки.</p>"
            else ->
                "<p>Создайте бота у <a href=\"https://t.me/BotFather\">@BotFather</a> командой /newbot и вставьте токен. При следующем включении телевизор подключится сам.</p>"
        }
        val tokenError = state.error?.contains("токен", ignoreCase = true) == true
        val broken = !tokenWarning.isNullOrBlank() || name.isNullOrBlank() || tokenError
        val form = tokenForm(token)
        val formHtml = if (broken) form else "<details><summary>Заменить токен</summary>$form</details>"
        return "<section><h2>Telegram</h2>$statusHtml$formHtml</section>"
    }

    private fun tokenForm(token: String): String {
        return """
            <form method="post" action="/s/$token/telegram">
              <input name="token" type="text" autocomplete="off" autocapitalize="off" autocorrect="off" spellcheck="false" placeholder="123456:ABC...">
              <button type="submit">Подключить</button>
            </form>
        """.trimIndent()
    }

    private fun closedPage(): String {
        return document(
            "<label>Код уже не действует</label><p>Откройте QR на телевизоре ещё раз и наведите камеру заново.</p>",
        )
    }

    private fun document(body: String): String {
        val shell = """
            <!DOCTYPE html>
            <html lang="ru">
            <head>
            <meta charset="utf-8">
            <meta name="viewport" content="width=device-width, initial-scale=1">
            <meta name="theme-color" content="#111111">
            <title>Вставьте ссылку</title>
            <style>
              body{margin:0;background:#111;color:#fff;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}
              main{max-width:34rem;margin:0 auto;padding:32px 20px 64px}
              label{display:block;font-size:1.5rem;font-weight:700;margin:0 0 14px}
              input{width:100%;box-sizing:border-box;font-size:1.15rem;padding:16px;border:0;border-radius:12px;background:#2a2a2a;color:#fff}
              input:focus{outline:2px solid #4FC3F7}
              button{width:100%;margin-top:12px;font-size:1.1rem;font-weight:700;padding:16px;border:0;border-radius:12px;background:#4FC3F7;color:#06202b}
              .ok{color:#b6f2c4}
              .warn{color:#ffd59a}
              section{margin-top:40px;padding-top:22px;border-top:1px solid #333}
              h2{font-size:1.05rem;margin:0 0 8px}
              p{line-height:1.45;color:#c8c8c8}
              a{color:#9bd8f5}
              summary{color:#c8c8c8;margin:12px 0}
            </style>
            </head>
            <body><main>
            <!--CONTENT-->
            </main></body></html>
        """.trimIndent()
        return shell.replace("<!--CONTENT-->", body.trim())
    }

    private fun esc(text: String): String = buildString(text.length) {
        for (char in text) {
            when (char) {
                '&' -> append("&amp;")
                '<' -> append("&lt;")
                '>' -> append("&gt;")
                '"' -> append("&quot;")
                else -> append(char)
            }
        }
    }

    private fun formValue(body: String, key: String): String {
        for (part in body.split('&')) {
            if (part.isEmpty()) continue
            val separator = part.indexOf('=')
            val rawName = if (separator >= 0) part.substring(0, separator) else part
            val name = URLDecoder.decode(rawName, "UTF-8")
            if (name != key) continue
            val rawValue = if (separator >= 0) part.substring(separator + 1) else ""
            return URLDecoder.decode(rawValue, "UTF-8")
        }
        return ""
    }

    private fun pathOf(target: String): String {
        val clean = target.substringBefore('?')
        val scheme = clean.indexOf("://")
        if (scheme < 0) return if (clean.startsWith("/")) clean else "/$clean"
        val slash = clean.indexOf('/', scheme + 3)
        return if (slash < 0) "/" else clean.substring(slash)
    }

    private fun readRequest(socket: Socket): HttpRequest? {
        val reader = HttpReader(socket.getInputStream())
        val head = reader.readHeader() ?: return null
        val lines = head.split("\r\n")
        val parts = lines.firstOrNull()?.split(" ") ?: return null
        if (parts.size < 2) return null
        var length = 0
        for (line in lines.drop(1)) {
            val separator = line.indexOf(':')
            if (separator <= 0) continue
            if (line.substring(0, separator).trim().equals("Content-Length", true)) {
                length = line.substring(separator + 1).trim().toIntOrNull()?.coerceIn(0, 8192) ?: 0
            }
        }
        return HttpRequest(parts[0].uppercase(), parts[1], reader.readBody(length))
    }

    private fun respond(socket: Socket, code: Int, body: String) {
        val payload = body.toByteArray(Charsets.UTF_8)
        val reason = when (code) {
            200 -> "OK"
            404 -> "Not Found"
            else -> "Error"
        }
        val header = buildString {
            append("HTTP/1.1 ").append(code).append(' ').append(reason).append("\r\n")
            append("Content-Type: text/html; charset=utf-8\r\n")
            append("Content-Length: ").append(payload.size).append("\r\n")
            append("Connection: close\r\n")
            append("Cache-Control: no-store\r\n")
            append("\r\n")
        }
        val output = socket.getOutputStream()
        output.write(header.toByteArray(Charsets.US_ASCII))
        output.write(payload)
        output.flush()
    }

    private fun newToken(): String {
        val bytes = ByteArray(16)
        random.nextBytes(bytes)
        val chars = "0123456789abcdef"
        val out = CharArray(bytes.size * 2)
        for (index in bytes.indices) {
            val value = bytes[index].toInt() and 0xff
            out[index * 2] = chars[value ushr 4]
            out[index * 2 + 1] = chars[value and 0x0f]
        }
        return String(out)
    }

    private class HttpReader(private val input: InputStream) {
        fun readHeader(): String? {
            val out = ByteArrayOutputStream()
            var mark1 = 0
            var mark2 = 0
            var mark3 = 0
            var mark4 = 0
            while (out.size() < 8192) {
                val value = input.read()
                if (value < 0) break
                out.write(value)
                mark1 = mark2
                mark2 = mark3
                mark3 = mark4
                mark4 = value
                if (out.size() >= 4 && mark1 == 13 && mark2 == 10 && mark3 == 13 && mark4 == 10) {
                    return String(out.toByteArray(), Charsets.ISO_8859_1)
                }
            }
            return null
        }

        fun readBody(length: Int): String {
            if (length <= 0) return ""
            val data = ByteArray(length)
            var read = 0
            while (read < length) {
                val count = input.read(data, read, length - read)
                if (count < 0) break
                read += count
            }
            return String(data, 0, read, Charsets.UTF_8)
        }
    }

    private data class HttpRequest(val method: String, val target: String, val body: String)

    companion object {
        private const val TAG = "TvBrowser"
        private const val PORT_FIRST = 8787
        private const val PORT_LAST = 8796
    }
}
