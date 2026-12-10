package com.dmm.storyvault.app

import android.content.Context
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebView
import android.webkit.WebViewClient
import java.io.ByteArrayInputStream
import java.io.File
import java.io.IOException
import java.io.InputStream

/**
 * 观看层的同源代理:WebView 发出的每个请求都拦下来,按路径分派 ——
 *
 * 1. 观看层本体(`/`、`/tskx`、`/play`、`/dotabyss`、`/aoharu`,以及 `/app/`
 *    与 `/vendor/` 下的静态资源):从 APK assets 直接给(内置 viewer,
 *    不加载后端页面;路径判定在 [ViewerRoutes]);
 * 2. 库数据(`/lib/generations/` 下):经磁盘缓存到后端取(代际不可变 +
 *    URL 带代际 id,可安全长缓存);
 * 3. 实时数据(`/lib/manifest.json`、`/lib/derived/` 下、`/config.json`、
 *    `/registry.json`、`/home.json`、`/api/` 下):直通后端,不缓存;
 * 4. 其余路径:404(fail-closed,和后端口径一致)。
 *
 * 页面的主 URL 是 `http://dsv.local/`,因此所有请求天然同源 —— 没有
 * CORS、没有混合内容(HTTPS 页面引用 HTTP 资源)问题。`dsv.local`
 * 这个名字不会发起 DNS:所有请求都在这里被拦截,从不落网。
 *
 * 权限:主机要求凭证,未认证的局域网请求一律 401。这个代理目前只
 * 转发请求头,不保存也不回传 `Cookie`,所以 APK 内的密码登录与配对码还
 * 换不到会话;补上透传前,连已开启访问控制的主机会看到 401 空态。
 */
class ProxyWebViewClient(
    context: Context,
    private val backendBase: String,
    private val cache: DiskCache,
) : WebViewClient() {

    private val assets = context.assets
    private val upstreamCacheDir = File(context.cacheDir, "upstream").apply { mkdirs() }

    override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
        val canonicalPath = ViewerRoutes.canonicalPagePath(request.url.path ?: return false) ?: return false
        val target = request.url.buildUpon().path(canonicalPath).build()
        view.loadUrl(target.toString())
        return true
    }

    override fun shouldInterceptRequest(
        view: WebView,
        request: WebResourceRequest,
    ): WebResourceResponse? {
        val path = request.url.path ?: return null
        return try {
            route(path, request)
        } catch (error: IOException) {
            // 后端不可达/网络错误:错误态由页面层呈现,这里给 502 文本。
            textResponse(502, "后端不可达:${error.message ?: error.javaClass.simpleName}")
        } catch (error: Exception) {
            textResponse(500, "代理内部错误:${error.javaClass.simpleName}")
        }
    }

    /** 按路径分派(见类 docstring 的四类);观看层页面判定交给 [ViewerRoutes]。 */
    private fun route(path: String, request: WebResourceRequest): WebResourceResponse {
        val viewerAsset = ViewerRoutes.assetFor(path)
        if (viewerAsset != null) {
            return asset(viewerAsset, guessMime(viewerAsset))
        }
        return when {
            path.startsWith("/lib/generations/") -> cachedUpstream(path, request)
            path.startsWith("/lib/") || path == "/config.json" ||
                path == "/registry.json" || path == "/home.json" || path.startsWith("/api/") ->
                passthrough(path, request)
            else -> textResponse(404, "未找到该路径")
        }
    }

    // --- assets(观看层本体) ---------------------------------------------------

    private fun asset(path: String, mime: String): WebResourceResponse {
        val stream = try {
            assets.open(path)
        } catch (_: IOException) {
            return textResponse(404, "APK 缺少素材:$path")
        }
        return WebResourceResponse(mime, charsetOf(mime), stream)
    }

    // --- 库数据(带缓存) -------------------------------------------------------

    /**
     * generations 的取数策略(只缓存完整响应):
     * - 无 Range 的 GET:取全量 200 → 入缓存 → 本地返回;
     * - 带 Range 的 GET(媒体拖动):命中缓存就在本地切片(206);
     *   未命中则向后端要全量入缓存后返回 200(播放器会自行重对齐)。
     */
    private fun cachedUpstream(path: String, request: WebResourceRequest): WebResourceResponse {
        val url = backendBase + path
        val rangeHeader = request.requestHeaders?.get("Range")

        if (rangeHeader != null) {
            cache.lookup(url)?.let { (meta, file) ->
                sliceLocally(meta.mime, file, rangeHeader)?.let { return it }
            }
            // 缓存没有:走全量拉取 + 入缓存(200 让播放器重对齐)。
            val fetched = Fetcher.get(url)
            if (fetched.status == 200 && fetched.body != null) {
                cache.put(url, fetched.mime, fetched.body.length(), fetched.body)
                    ?.let { stored ->
                        cache.lookup(url)?.let { (meta, _) ->
                            return streamOf(meta.mime, mapOf(
                                "Content-Length" to stored.length().toString(),
                            ), stored.inputStream())
                        }
                    }
            }
            return passthrough(path, request)
        }

        cache.lookup(url)?.let { (meta, file) ->
            return streamOf(meta.mime, mapOf("Content-Length" to file.length().toString()), file.inputStream())
        }

        val fetched = Fetcher.get(url)
        if (fetched.status != 200 || fetched.body == null) {
            return textResponse(fetched.status, "后端返回 " + fetched.status)
        }
        val stored = cache.put(url, fetched.mime, fetched.body.length(), fetched.body)
        val file = stored ?: fetched.body
        return streamOf(fetched.mime, mapOf("Content-Length" to file.length().toString()), file.inputStream())
    }

    /** 本地缓存文件按 Range 切片(仅支持单段 bytes=start-end / start- / -suffix)。 */
    private fun sliceLocally(mime: String, file: File, range: String): WebResourceResponse? {
        val match = Regex("^bytes=(\\d*)-(\\d*)$").find(range.trim()) ?: return null
        val (first, last) = match.destructured
        val size = file.length()
        val start: Long
        val stopExclusive: Long
        when {
            first.isEmpty() && last.isNotEmpty() -> {
                val suffix = minOf(last.toLong(), size)
                start = size - suffix
                stopExclusive = size
            }
            first.isNotEmpty() -> {
                start = first.toLong()
                if (start >= size) return null
                stopExclusive = if (last.isEmpty()) size else minOf(last.toLong() + 1, size)
            }
            else -> return null
        }
        if (stopExclusive <= start) return null
        val length = stopExclusive - start
        val headers = mapOf(
            "Content-Range" to "bytes $start-${stopExclusive - 1}/$size",
            "Content-Length" to length.toString(),
            "Accept-Ranges" to "bytes",
        )
        // 流式切片(跳过 start、限长 length):几十 MB 的音频也只占常数内存。
        val stream = SliceInputStream(file, start, length)
        return WebResourceResponse(mime, charsetOf(mime), 206, "Partial Content", headers, stream)
    }

    // --- 实时数据(直通) -------------------------------------------------------

    private fun passthrough(path: String, request: WebResourceRequest): WebResourceResponse {
        val url = backendBase + path
        val fetched = try {
            Fetcher.get(url)
        } catch (error: IOException) {
            throw error
        }
        val body = fetched.body
        if (body == null) {
            return textResponse(fetched.status, "后端返回 " + fetched.status)
        }
        val headers = fetched.headers.filterKeys { it != "transfer-encoding" && it != "content-length" }
        return streamOf(fetched.mime, headers, body.inputStream())
    }

    // --- 响应构造 ---------------------------------------------------------------

    private fun streamOf(
        mime: String,
        headers: Map<String, String>,
        stream: java.io.InputStream,
    ): WebResourceResponse =
        WebResourceResponse(mime, charsetOf(mime), 200, "OK", headers, stream)

    private fun textResponse(status: Int, message: String): WebResourceResponse {
        val bytes = "$status $message\n".toByteArray(Charsets.UTF_8)
        return WebResourceResponse(
            "text/plain; charset=utf-8", "utf-8", status, message,
            mapOf("Cache-Control" to "no-store"),
            ByteArrayInputStream(bytes),
        )
    }

    private fun charsetOf(mime: String): String? =
        if (mime.startsWith("text/") || mime.contains("json")) "utf-8" else null

    private fun guessMime(path: String): String = when {
        path.endsWith(".js") -> "text/javascript"
        path.endsWith(".css") -> "text/css"
        path.endsWith(".html") -> "text/html"
        path.endsWith(".json") -> "application/json"
        path.endsWith(".png") -> "image/png"
        path.endsWith(".jpg") || path.endsWith(".jpeg") -> "image/jpeg"
        path.endsWith(".svg") -> "image/svg+xml"
        path.endsWith(".woff2") -> "font/woff2"
        else -> "application/octet-stream"
    }
}

/** 从文件流式取 `[start, start+limit)` 一段(不整载内存;Range 切片用)。 */
private class SliceInputStream(file: File, start: Long, private var remaining: Long) : InputStream() {

    private val delegate = file.inputStream()

    init {
        var toSkip = start
        while (toSkip > 0) {
            val skipped = delegate.skip(toSkip)
            if (skipped <= 0) break
            toSkip -= skipped
        }
    }

    override fun read(): Int {
        if (remaining <= 0) return -1
        val value = delegate.read()
        if (value >= 0) remaining -= 1
        return value
    }

    override fun read(buffer: ByteArray, offset: Int, length: Int): Int {
        if (remaining <= 0) return -1
        val chunk = delegate.read(buffer, offset, minOf(length.toLong(), remaining).toInt())
        if (chunk > 0) remaining -= chunk
        return chunk
    }

    override fun close() = delegate.close()
}
