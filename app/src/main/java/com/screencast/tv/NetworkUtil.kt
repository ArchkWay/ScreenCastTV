package com.screencast.tv

import java.net.Inet4Address
import java.net.NetworkInterface

object NetworkUtil {
    fun preferredIpv4(): String? = ipv4WithInterface().firstOrNull()?.second

    fun allIpv4(): List<String> = ipv4WithInterface().map { it.second }.distinct()

    private fun ipv4WithInterface(): List<Pair<String, String>> {
        val found = mutableListOf<Pair<String, String>>()
        val interfaces = NetworkInterface.getNetworkInterfaces() ?: return found
        for (ni in interfaces) {
            if (!ni.isUp || ni.isLoopback) continue
            val name = ni.name.lowercase()
            if (name.startsWith("rmnet") || name.startsWith("dummy") ||
                name.startsWith("tun") || name.startsWith("lo")
            ) {
                continue
            }
            for (addr in ni.inetAddresses) {
                if (addr is Inet4Address && !addr.isLoopbackAddress) {
                    val host = addr.hostAddress ?: continue
                    found += name to host
                }
            }
        }
        return found.sortedBy { (name, _) ->
            when {
                name.startsWith("wlan") || name.startsWith("ap") -> 0
                name.startsWith("eth") || name.startsWith("en") -> 1
                else -> 2
            }
        }
    }
}
