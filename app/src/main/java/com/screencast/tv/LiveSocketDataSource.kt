package com.screencast.tv

import android.net.Uri
import androidx.media3.common.C
import androidx.media3.datasource.BaseDataSource
import androidx.media3.datasource.DataSpec
import java.io.InputStream
import java.net.Socket

class LiveSocketDataSource(
    private val socket: Socket,
) : BaseDataSource(/* isNetwork = */ true) {

    private var input: InputStream? = null

    override fun open(dataSpec: DataSpec): Long {
        transferInitializing(dataSpec)
        input = socket.getInputStream()
        transferStarted(dataSpec)
        return C.LENGTH_UNSET.toLong()
    }

    override fun read(buffer: ByteArray, offset: Int, length: Int): Int {
        val n = input?.read(buffer, offset, length) ?: return C.RESULT_END_OF_INPUT
        if (n == -1) return C.RESULT_END_OF_INPUT
        bytesTransferred(n)
        return n
    }

    override fun getUri(): Uri = Uri.parse("screencast://live")

    override fun close() {
        try {
            socket.close()
        } catch (_: Exception) {
        }
        input = null
        transferEnded()
    }
}
