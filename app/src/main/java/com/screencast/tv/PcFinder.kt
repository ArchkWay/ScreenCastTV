package com.screencast.tv

import android.content.Context
import android.net.wifi.WifiManager
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetSocketAddress
import kotlin.concurrent.thread

data class PcServer(
    val host: String,
    val port: Int,
    val name: String,
) {
    val listUrl: String get() = "http://$host:$port/list"

    fun fileUrl(id: String): String = "http://$host:$port/file/$id"
}

/**
 * Компьютер сам объявляет себя пакетом "SCPC|ip|порт|имя" на том же порту,
 * куда телевизор рассылает свой маячок.
 */
class PcFinder(context: Context) {

    private val appContext = context.applicationContext
    private val prefs = appContext.getSharedPreferences("screencast", Context.MODE_PRIVATE)

    /** Без него Wi-Fi отбрасывает широковещательные пакеты. */
    private val multicastLock: WifiManager.MulticastLock? =
        (appContext.getSystemService(Context.WIFI_SERVICE) as? WifiManager)
            ?.createMulticastLock("screencast-pc")
            ?.apply { setReferenceCounted(true) }

    @Volatile
    private var running = false
    private var socket: DatagramSocket? = null
    private var worker: Thread? = null

    fun remembered(): PcServer? {
        val host = prefs.getString(KEY_HOST, null) ?: return null
        val port = prefs.getInt(KEY_PORT, CastPorts.MEDIA)
        val name = prefs.getString(KEY_NAME, null) ?: host
        return PcServer(host, port, name)
    }

    fun remember(pc: PcServer) {
        prefs.edit()
            .putString(KEY_HOST, pc.host)
            .putInt(KEY_PORT, pc.port)
            .putString(KEY_NAME, pc.name)
            .apply()
    }

    fun start(onFound: (PcServer) -> Unit) {
        if (running) return
        running = true
        try {
            multicastLock?.acquire()
        } catch (_: Exception) {
        }
        worker = thread(name = "screencast-pc-finder", isDaemon = true) {
            val sock = try {
                DatagramSocket(null).apply {
                    reuseAddress = true
                    broadcast = true
                    bind(InetSocketAddress(CastPorts.DISCOVERY))
                    soTimeout = 1000
                }
            } catch (_: Exception) {
                running = false
                return@thread
            }
            socket = sock
            val buffer = ByteArray(1024)
            while (running) {
                val packet = DatagramPacket(buffer, buffer.size)
                try {
                    sock.receive(packet)
                } catch (_: Exception) {
                    continue
                }
                val pc = parse(
                    String(packet.data, 0, packet.length, Charsets.UTF_8),
                    packet.address?.hostAddress,
                ) ?: continue
                remember(pc)
                onFound(pc)
            }
            sock.close()
        }
    }

    fun stop() {
        running = false
        socket?.close()
        socket = null
        worker?.interrupt()
        worker = null
        try {
            if (multicastLock?.isHeld == true) multicastLock.release()
        } catch (_: Exception) {
        }
    }

    private fun parse(text: String, sender: String?): PcServer? {
        if (!text.startsWith(CastPorts.MAGIC_PC + "|")) return null
        val parts = text.split("|")
        if (parts.size < 4) return null
        val host = parts[1].trim().ifEmpty { sender ?: return null }
        val port = parts[2].trim().toIntOrNull() ?: return null
        val name = parts[3].trim().ifEmpty { host }
        return PcServer(host, port, name)
    }

    companion object {
        private const val KEY_HOST = "pc_host"
        private const val KEY_PORT = "pc_port"
        private const val KEY_NAME = "pc_name"
    }
}
