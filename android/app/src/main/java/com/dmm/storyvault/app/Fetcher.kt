package com.dmm.storyvault.app

import java.io.File
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL

/**
 * 一次后端 GET 的结果:状态 + 头 + 数据文件(已落盘,便于大文件直接喂
 * WebView 或转存缓存)。
 */
data class FetchResult(
    val status: Int,
    val mime: String,
    val headers: Map<String, String>,
    val body: File?,
)

/**
 * 到后端的 HTTP 取数(观看层代理的数据面):HttpURLConnection,连接/读取
 * 各 10s 超时,响应体一律先落到临时文件(音频视频几十 MB,不能整载内存)。
 *
 * 只做 GET:本 App 只读,写接口在后端本来就会被回环判定
 * 403 拒掉。
 */
object Fetcher {

    /** 临时目录由调用方给(通常是 cacheDir/tmp;随缓存一起被系统清理)。 */
    var tempDir: File? = null

    /**
     * GET 一个 URL。
     *
     * @param url 完整 URL。
     * @param extraHeaders 透传的请求头(如 Range)。
     * @param rangeBytes 请求 Range 时的区间(见 ProxyWebViewClient 的策略)。
     * @return 拉取结果;网络异常抛 [IOException](调用方转错误态)。
     */
    @Throws(IOException::class)
    fun get(url: String, extraHeaders: Map<String, String> = emptyMap()): FetchResult {
        val connection = URL(url).openConnection() as HttpURLConnection
        return try {
            connection.connectTimeout = 10_000
            connection.readTimeout = 10_000
            connection.instanceFollowRedirects = false
            connection.setRequestProperty("Accept-Encoding", "identity")
            for ((name, value) in extraHeaders) {
                connection.setRequestProperty(name, value)
            }
            val status = connection.responseCode
            val mime = connection.contentType ?: "application/octet-stream"
            val headers = buildMap {
                for ((key, value) in connection.headerFields) {
                    val first = value?.firstOrNull() ?: continue
                    if (key != null) put(key.lowercase(), first)
                }
            }
            val body = if (status in 200..299) {
                connection.inputStream.use { input ->
                    val file = File.createTempFile("fetch", ".tmp", tempDir)
                    file.outputStream().use { output -> input.copyTo(output) }
                    file
                }
            } else {
                connection.errorStream?.close()
                null
            }
            FetchResult(status, mime, headers, body)
        } finally {
            connection.disconnect()
        }
    }
}
