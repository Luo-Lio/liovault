package com.dmm.storyvault.app

import android.content.Context
import android.net.nsd.NsdManager
import android.net.nsd.NsdServiceInfo

/**
 * mDNS 发现:浏览 ``_dsv._tcp`` 并解析出地址与端口。
 *
 * NsdManager 是系统 API,无需第三方库;解析(拿到 IP)必须显式
 * resolveService —— 发现回调只给服务名。同名服务重新出现时
 * (后端重启)会再走一遍发现 → 解析,列表按 (name) 去重覆盖。
 */
class NsdFinder(context: Context) {

    /** 一个已解析的服务。 */
    data class Found(val name: String, val host: String, val port: Int) {
        val base: String get() = "http://$host:$port"
    }

    private val nsd = context.getSystemService(Context.NSD_SERVICE) as NsdManager
    private val found = linkedMapOf<String, Found>()
    private var listener: ((List<Found>) -> Unit)? = null

    /** 服务类型(与后端 host/mdns.py 的广播一致)。 */
    private val serviceType = "_dsv._tcp"

    private val discoveryListener = object : NsdManager.DiscoveryListener {
        override fun onDiscoveryStarted(regType: String) {}
        override fun onDiscoveryStopped(serviceType: String) {}

        override fun onStartDiscoveryFailed(serviceType: String, errorCode: Int) {
            // 发现失败不致命:手动地址永远可用。
        }

        override fun onStopDiscoveryFailed(serviceType: String, errorCode: Int) {}

        override fun onServiceFound(serviceInfo: NsdServiceInfo) {
            nsd.resolveService(serviceInfo, object : NsdManager.ResolveListener {
                override fun onResolveFailed(info: NsdServiceInfo, errorCode: Int) {}
                override fun onServiceResolved(info: NsdServiceInfo) {
                    val host = info.host?.hostAddress ?: return
                    synchronized(found) {
                        found[info.serviceName] = Found(info.serviceName, host, info.port)
                    }
                    publish()
                }
            })
        }

        override fun onServiceLost(serviceInfo: NsdServiceInfo) {
            synchronized(found) {
                found.remove(serviceInfo.serviceName)
            }
            publish()
        }
    }

    /** 开始发现;每次列表变化都会回调(主线程不保证,UI 侧自己切)。 */
    fun start(onChange: (List<Found>) -> Unit) {
        listener = onChange
        nsd.discoverServices(serviceType, NsdManager.PROTOCOL_DNS_SD, discoveryListener)
    }

    /** 停止发现(幂等)。 */
    fun stop() {
        listener = null
        runCatching { nsd.stopServiceDiscovery(discoveryListener) }
    }

    private fun publish() {
        val snapshot = synchronized(found) { found.values.toList() }
        listener?.invoke(snapshot)
    }
}
