package com.screencast.tv

import android.content.Context
import android.util.Log
import org.json.JSONObject
import java.io.InterruptedIOException
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLEncoder

internal object BrowserPrefs {
    const val NAME = "tvbrowser"
    const val LAST_URL = "last_url"
    const val TG_TOKEN = "tg_token"
    const val TG_CHAT = "tg_chat"
    const val TG_BOT = "tg_bot"
    const val TG_TARGET = "tg_target"
}

class TelegramBridge(
    context: Context,
    private val onUrl: (String) -> Unit,
    private val onState: (State) -> Unit,
) {
    data class State(
        val connected: Boolean = false,
        val username: String? = null,
        val paired: Boolean = false,
        val error: String? = null,
        val target: String? = null,
    )

    private val prefs = context.applicationContext.getSharedPreferences(BrowserPrefs.NAME, Context.MODE_PRIVATE)
    private val lock = Any()
    private var generation = 0
    private var thread: Thread? = null

    @Volatile
    private var pollConnection: HttpURLConnection? = null

    @Volatile
    var state: State = State()
        private set

    init {
        state = snapshot(false, null)
    }

    fun start() {
        synchronized(lock) {
            launchLocked()
        }
    }

    fun stop() {
        synchronized(lock) {
            generation += 1
            pollConnection?.disconnect()
            thread?.interrupt()
            thread = null
        }
    }

    fun applyToken(raw: String): String? {
        val token = raw.trim().trim('"', '\'')
        if (token.length !in 20..120 || token.any { it.isWhitespace() } || ':' !in token) {
            return "Нужен токен из @BotFather"
        }
        val name = try {
            fetchName(token)
        } catch (error: TelegramException) {
            return if (error.code == 401) "Telegram не принял токен" else friendly(error.code, error.description)
        } catch (_: Exception) {
            return "Нет связи с Telegram"
        }
        synchronized(lock) {
            prefs.edit()
                .putString(BrowserPrefs.TG_TOKEN, token)
                .putString(BrowserPrefs.TG_BOT, name)
                .remove(BrowserPrefs.TG_CHAT)
                .apply()
            publish(snapshot(true, null))
            launchLocked()
        }
        return null
    }

    private fun launchLocked() {
        generation += 1
        val gen = generation
        pollConnection?.disconnect()
        val worker = Thread({ poll(gen) }, "telegram-link")
        worker.isDaemon = true
        thread = worker
        worker.start()
    }

    private fun poll(gen: Int) {
        var pause = 3000L
        while (gen == generation && !Thread.currentThread().isInterrupted) {
            val token = prefs.getString(BrowserPrefs.TG_TOKEN, null)?.trim().orEmpty()
            if (token.isEmpty()) {
                publish(State())
                return
            }
            try {
                val name = fetchName(token)
                prefs.edit().putString(BrowserPrefs.TG_BOT, name).apply()
                rememberTarget(token)
                publish(snapshot(true, null))
                Log.i(TAG, "telegram @$name")
                var offset = drain(token, gen)
                while (gen == generation && !Thread.currentThread().isInterrupted) {
                    offset = readBatch(token, offset, longPoll = true, gen = gen)
                }
                pause = 3000L
            } catch (_: InterruptedException) {
                return
            } catch (_: InterruptedIOException) {
                if (gen != generation || Thread.currentThread().isInterrupted) return
            } catch (error: TelegramException) {
                if (gen != generation) return
                publish(snapshot(false, friendly(error.code, error.description)))
                if (error.code == 401) return
                val delay = if (error.code == 409) 15000L else pause
                if (!sleep(gen, delay)) return
                pause = (pause * 2).coerceAtMost(30000L)
            } catch (error: Exception) {
                if (gen != generation) return
                Log.w(TAG, "telegram ${error.javaClass.simpleName}")
                publish(snapshot(false, "нет связи с Telegram"))
                if (!sleep(gen, pause)) return
                pause = (pause * 2).coerceAtMost(30000L)
            }
        }
    }

    private fun drain(token: String, gen: Int): Long {
        var offset = 0L
        repeat(20) {
            if (gen != generation) return offset
            val updates = fetchUpdates(token, offset, longPoll = false)
            if (updates.length() == 0) return offset
            for (index in 0 until updates.length()) {
                offset = updates.getJSONObject(index).getLong("update_id") + 1
            }
        }
        return offset
    }

    private fun readBatch(token: String, offset: Long, longPoll: Boolean, gen: Int): Long {
        val updates = fetchUpdates(token, offset, longPoll)
        if (gen != generation) return offset
        var next = offset
        for (index in 0 until updates.length()) {
            val update = updates.getJSONObject(index)
            next = update.getLong("update_id") + 1
            val message = incoming(update) ?: continue
            handleMessage(token, message)
        }
        return next
    }

    private fun fetchUpdates(token: String, offset: Long, longPoll: Boolean): org.json.JSONArray {
        val data = request(
            token,
            "getUpdates",
            mapOf(
                "offset" to offset.toString(),
                "timeout" to if (longPoll) "25" else "0",
                "allowed_updates" to "[\"message\",\"channel_post\"]",
            ),
            if (longPoll) 40000 else 20000,
            trackPoll = true,
        )
        return data.getJSONArray("result")
    }

    private fun incoming(update: JSONObject): JSONObject? {
        return update.optJSONObject("message") ?: update.optJSONObject("channel_post")
    }

    private fun handleMessage(token: String, message: JSONObject) {
        if (message.optJSONObject("from")?.optBoolean("is_bot") == true) return
        val chat = message.optJSONObject("chat") ?: return
        val chatId = chat.optLong("id")
        val type = chat.optString("type")
        val quiet = type == "channel"
        if (type != "private" && type != "channel") return
        val text = message.optString("text", "").trim()
        val command = text.substringBefore(' ').substringBefore('@').lowercase()
        val stored = chatStored()
        if (command == "/unlink") {
            if (stored == null || stored == chatId) {
                clearChat()
                prefs.edit().remove(BrowserPrefs.TG_TARGET).apply()
                publish(snapshot(state.connected, state.error))
                if (!quiet) send(token, chatId, "Чат отвязан. Следующее сообщение привяжет этот чат снова.")
            } else if (!quiet) {
                send(token, chatId, "Этот телевизор уже привязан к другому чату.")
            }
            return
        }
        if (stored != null && stored != chatId) {
            if (!quiet) send(token, chatId, "Этот телевизор уже привязан к другому чату.")
            return
        }
        val freshlyPaired = stored == null
        if (freshlyPaired) {
            saveChat(chatId)
            rememberTarget(token)
            publish(snapshot(true, null))
        }
        val url = extractRemoteUrl(text)
        when {
            url != null -> {
                onUrl(url)
                if (!quiet) {
                    val reply = if (freshlyPaired) {
                        "Телевизор подключён, открываю ссылку."
                    } else {
                        "Открываю на телевизоре."
                    }
                    send(token, chatId, reply)
                }
            }
            !quiet && (freshlyPaired || command == "/start") ->
                send(token, chatId, "Телевизор подключён. Пришлите ссылку сообщением. /unlink отвязывает чат.")
            !quiet -> send(token, chatId, "Пришлите ссылку.")
        }
    }

    private fun rememberTarget(token: String) {
        val chatId = chatStored() ?: return
        try {
            val chat = request(
                token,
                "getChat",
                mapOf("chat_id" to chatId.toString()),
                15000,
            ).getJSONObject("result")
            val title = chat.optString("title").ifBlank { chat.optString("username") }
            if (title.isNotBlank()) {
                prefs.edit().putString(BrowserPrefs.TG_TARGET, title).apply()
            }
        } catch (error: Exception) {
            Log.w(TAG, "telegram chat ${error.javaClass.simpleName}")
        }
    }

    private fun fetchName(token: String): String {
        val user = request(token, "getMe", emptyMap(), 20000).getJSONObject("result")
        return user.optString("username").ifBlank { user.optString("first_name") }.ifBlank { "bot" }
    }

    private fun request(
        token: String,
        method: String,
        params: Map<String, String>,
        readTimeoutMs: Int,
        trackPoll: Boolean = false,
    ): JSONObject {
        val url = URL("https://api.telegram.org/bot$token/$method")
        val conn = url.openConnection() as HttpURLConnection
        if (trackPoll) pollConnection = conn
        try {
            conn.connectTimeout = 15000
            conn.readTimeout = readTimeoutMs
            conn.setRequestProperty("Accept", "application/json")
            if (params.isEmpty()) {
                conn.requestMethod = "GET"
            } else {
                conn.requestMethod = "POST"
                conn.doOutput = true
                conn.setRequestProperty("Content-Type", "application/x-www-form-urlencoded; charset=utf-8")
                val body = params.entries.joinToString("&") { (key, value) ->
                    URLEncoder.encode(key, "UTF-8") + "=" + URLEncoder.encode(value, "UTF-8")
                }
                conn.outputStream.use { stream ->
                    stream.write(body.toByteArray(Charsets.UTF_8))
                }
            }
            val code = conn.responseCode
            val stream = if (code in 200..299) conn.inputStream else conn.errorStream
            val text = stream?.bufferedReader(Charsets.UTF_8)?.use { it.readText() }.orEmpty()
            if (text.isEmpty()) throw java.io.IOException("empty")
            val json = JSONObject(text)
            if (!json.optBoolean("ok")) {
                throw TelegramException(json.optInt("error_code", code), json.optString("description"))
            }
            return json
        } finally {
            if (trackPoll && pollConnection === conn) pollConnection = null
            conn.disconnect()
        }
    }

    private fun send(token: String, chatId: Long, text: String) {
        try {
            request(
                token,
                "sendMessage",
                mapOf("chat_id" to chatId.toString(), "text" to text),
                15000,
            )
        } catch (error: Exception) {
            Log.w(TAG, "telegram reply ${error.javaClass.simpleName}")
        }
    }

    private fun chatStored(): Long? = prefs.getString(BrowserPrefs.TG_CHAT, null)?.toLongOrNull()

    private fun saveChat(chatId: Long) {
        prefs.edit().putString(BrowserPrefs.TG_CHAT, chatId.toString()).apply()
    }

    private fun clearChat() {
        prefs.edit().remove(BrowserPrefs.TG_CHAT).apply()
    }

    private fun snapshot(connected: Boolean, error: String?): State {
        val name = prefs.getString(BrowserPrefs.TG_BOT, null)?.takeIf { it.isNotBlank() }
        val target = prefs.getString(BrowserPrefs.TG_TARGET, null)?.takeIf { it.isNotBlank() }
        return State(connected, name, chatStored() != null, error, target)
    }

    private fun publish(next: State) {
        state = next
        onState(next)
    }

    private fun sleep(gen: Int, ms: Long): Boolean {
        try {
            Thread.sleep(ms)
        } catch (_: InterruptedException) {
            Thread.currentThread().interrupt()
            return false
        }
        return gen == generation && !Thread.currentThread().isInterrupted
    }

    private fun friendly(code: Int, description: String): String = when (code) {
        401 -> "неверный токен"
        409 -> "бота уже слушает другое подключение"
        else -> description.ifBlank { "ошибка Telegram" }.take(120)
    }

    private class TelegramException(val code: Int, val description: String) : Exception()

    companion object {
        private const val TAG = "TvBrowser"
    }
}

internal fun extractRemoteUrl(text: String): String? {
    val direct = URL_IN_TEXT.find(text)?.value?.trimEnd('.', ',', ';', ')', ']', '>', '"', '\'')
    if (!direct.isNullOrBlank() && direct.length <= 4000) return direct
    val single = text.trim()
    if (single.length in 4..4000 && !single.startsWith("/") && !single.contains(' ') && DOMAIN.matches(single)) {
        return single
    }
    return null
}

private val URL_IN_TEXT = Regex("""https?://[^\s<>"']+""", RegexOption.IGNORE_CASE)
private val DOMAIN = Regex("""(?i)[a-z0-9][a-z0-9.-]*\.[a-z]{2,}(?:/[^\s]*)?""")
