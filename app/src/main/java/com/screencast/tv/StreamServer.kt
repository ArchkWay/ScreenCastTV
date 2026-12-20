package com.screencast.tv

import android.util.Log
import java.io.InputStream
import java.net.ServerSocket
import java.net.Socket
import kotlin.concurrent.thread

class StreamServer(
    private val port: Int,
    private val onClient: (Socket, InputStream) -> Unit,
    private val onError: (String) -> Unit,
) {
    @Volatile
    private var running = false
    private var server: ServerSocket? = null
    private var current: Socket? = null

    fun start() {
        if (running) return
        running = true
        thread(name = "screencast-server", isDaemon = true) {
            try {
                val ss = ServerSocket(port).apply { reuseAddress = true }
                server = ss
                while (running) {
                    val socket = try {
                        ss.accept()
                    } catch (e: Exception) {
                        if (running) onError(e.message ?: e.toString())
                        break
                    }
                    try {
                        socket.tcpNoDelay = true
                        socket.receiveBufferSize = 2 * 1024 * 1024
                        socket.soTimeout = 0
                    } catch (_: Exception) {
                    }
                    // Сокет отдаём сразу. Проверка «порт открыт» тоже попадает сюда,
                    // но плеер её отбрасывает сам: ошибка чужого подключения
                    // не закрывает уже начатую трансляцию. Ждать первый байт нельзя —
                    // кадр 1080p со звуком часто выходит позже пары секунд, и приём
                    // обрывал настоящую трансляцию.
                    val previous = current
                    current = socket
                    try {
                        previous?.close()
                    } catch (_: Exception) {
                    }
                    onClient(socket, socket.getInputStream())
                }
            } catch (e: Exception) {
                if (running) {
                    Log.e(TAG, "server failed", e)
                    onError(e.message ?: e.toString())
                }
            }
        }
    }

    fun stop() {
        running = false
        try {
            current?.close()
        } catch (_: Exception) {
        }
        try {
            server?.close()
        } catch (_: Exception) {
        }
    }

    companion object {
        private const val TAG = "StreamServer"
    }
}
