package com.screencast.tv

import android.content.Context
import android.net.wifi.WifiManager
import android.os.Build
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetAddress
import kotlin.concurrent.thread

class DiscoveryBeacon(
    context: Context,
    private val streamPort: Int,
) {
    private val appContext = context.applicationContext
    private val multicastLock: WifiManager.MulticastLock? =
        (appContext.getSystemService(Context.WIFI_SERVICE) as? WifiManager)
            ?.createMulticastLock("screencast-tv")
            ?.apply { setReferenceCounted(true) }

    @Volatile
    private var running = false
    private var worker: Thread? = null
    private var socket: DatagramSocket? = null

    fun start() {
        if (running) return
        running = true
        try {
            multicastLock?.acquire()
        } catch (_: Exception) {
        }
        worker = thread(name = "screencast-beacon", isDaemon = true) {
            val sock = DatagramSocket().apply {
                broadcast = true
                reuseAddress = true
            }
            socket = sock
            val broadcast = InetAddress.getByName("255.255.255.255")
            while (running) {
                try {
                    val ip = NetworkUtil.preferredIpv4() ?: continue
                    val payload = "${CastPorts.MAGIC}|$ip|$streamPort|${Build.MODEL}".toByteArray(Charsets.UTF_8)
                    sock.send(DatagramPacket(payload, payload.size, broadcast, CastPorts.DISCOVERY))
                } catch (_: Exception) {
                }
                try {
                    Thread.sleep(1500)
                } catch (_: InterruptedException) {
                    break
                }
            }
            sock.close()
        }
    }

    fun stop() {
        running = false
        worker?.interrupt()
        socket?.close()
        try {
            if (multicastLock?.isHeld == true) multicastLock.release()
        } catch (_: Exception) {
        }
    }
}
