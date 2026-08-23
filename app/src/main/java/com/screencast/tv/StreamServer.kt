package com.screencast.tv

import android.util.Log
import java.net.ServerSocket
import java.net.Socket
import kotlin.concurrent.thread

class StreamServer(
    private val port: Int,
    private val onClient: (Socket) -> Unit,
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
                    val previous = current
                    current = socket
                    try {
                        socket.tcpNoDelay = true
                        socket.receiveBufferSize = 2 * 1024 * 1024
                    } catch (_: Exception) {
                    }
                    try {
                        previous?.close()
                    } catch (_: Exception) {
                    }
                    onClient(socket)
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
