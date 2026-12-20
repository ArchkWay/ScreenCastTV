package com.screencast.tv

import android.content.Context
import android.net.ConnectivityManager
import android.os.Build
import java.net.Inet4Address
import java.net.NetworkInterface

object LanAddress {
    fun ipv4(context: Context): String? {
        val candidates = candidates()
        val active = activeIpv4(context)
        if (active != null && (candidates.isEmpty() || active in candidates)) return active
        return candidates.firstOrNull()
    }

    private fun activeIpv4(context: Context): String? {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.M) return null
        val manager = context.getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager
            ?: return null
        val properties = manager.getLinkProperties(manager.activeNetwork ?: return null) ?: return null
        for (link in properties.linkAddresses) {
            val address = link.address as? Inet4Address ?: continue
            if (usable(address)) return address.hostAddress
        }
        return null
    }

    private fun candidates(): List<String> {
        val ranked = mutableListOf<Pair<Int, String>>()
        val interfaces = try {
            NetworkInterface.getNetworkInterfaces()
        } catch (_: Exception) {
            null
        } ?: return emptyList()
        for (nif in interfaces) {
            if (!nif.isUp || nif.isLoopback) continue
            val name = nif.name.lowercase()
            if (name.startsWith("tun") || name.startsWith("ppp") || name.startsWith("dummy")) continue
            val rank = when {
                name.startsWith("wlan") || name.startsWith("wifi") -> 0
                name.startsWith("eth") -> 1
                else -> 2
            }
            for (address in nif.inetAddresses) {
                val ipv4 = address as? Inet4Address ?: continue
                val host = ipv4.hostAddress ?: continue
                if (usable(ipv4)) ranked.add(rank to host)
            }
        }
        return ranked.sortedBy { it.first }.map { it.second }.distinct()
    }

    private fun usable(address: Inet4Address): Boolean {
        val host = address.hostAddress ?: return false
        return !address.isLoopbackAddress && !address.isLinkLocalAddress && host != "0.0.0.0"
    }
}
