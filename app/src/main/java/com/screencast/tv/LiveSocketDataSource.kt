package com.screencast.tv

import android.net.Uri
import androidx.media3.common.C
import androidx.media3.datasource.BaseDataSource
import androidx.media3.datasource.DataSpec
import java.io.InputStream
import java.net.Socket
import java.util.concurrent.atomic.AtomicBoolean

class LiveSocketDataSource(
    private val socket: Socket,
    private val stream: InputStream,
) : BaseDataSource(/* isNetwork = */ true) {

    private val closed = AtomicBoolean(false)
    private var started = false

    override fun open(dataSpec: DataSpec): Long {
        transferInitializing(dataSpec)
        transferStarted(dataSpec)
        started = true
        return C.LENGTH_UNSET.toLong()
    }

    override fun read(buffer: ByteArray, offset: Int, length: Int): Int {
        val n = stream.read(buffer, offset, length)
        if (n == -1) return C.RESULT_END_OF_INPUT
        bytesTransferred(n)
        return n
    }

    override fun getUri(): Uri = Uri.parse("screencast://live")

    override fun close() {
        if (!closed.compareAndSet(false, true)) return
        if (started) {
            try {
                transferEnded()
            } catch (_: RuntimeException) {
            }
        }
        try {
            socket.close()
        } catch (_: Exception) {
        }
    }
}
