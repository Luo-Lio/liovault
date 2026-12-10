package com.dmm.storyvault.app

/**
 * 观看层页面路由:把 WebView 的请求路径映射到 APK assets 里的文件。
 *
 * 纯字符串判定,不依赖 Android 类,JVM 单测可以直接跑。输入是
 * `Uri.path` 这样的裸路径:不含查询串,不做 URL 解码,大小写敏感
 * (与后端静态文件口径一致)。
 */
object ViewerRoutes {

    /** 固定页面别名 → assets 文件。 */
    private val pages: Map<String, String> = mapOf(
        "/" to "index.html",
        "/index.html" to "index.html",
        "/play" to "app/pages/play/index.html",
        "/play.html" to "app/pages/play/index.html",
    )

    private val gameIdPattern = Regex("^[a-z0-9][a-z0-9_-]*$")
    private val reservedSegments = setOf(
        "lib", "api", "app", "vendor", "play",
        "config.json", "registry.json", "home.json", "stats.json",
    )

    /**
     * 观看层请求路径 → assets 相对路径。
     *
     * @param path 请求路径,如 `/tskx`、`/app/home.js`;不含查询串。
     * @return 页面别名返回对应 HTML;`/app/` 与 `/vendor/` 下的资源返回去掉
     *   前导斜杠的原路径;其余返回 null(库数据、实时数据与 404 由调用方处理)。
     */
    fun assetFor(path: String): String? {
        pages[path]?.let { return it }
        gameIdForAlias(path)?.let { return "app/games/$it/index.html" }
        if (path.startsWith("/app/") || path.startsWith("/vendor/")) {
            return path.removePrefix("/")
        }
        return null
    }

    /** 游戏入口在 WebView 中改用真实归档 URL,使页面相对引用正常解析。 */
    fun canonicalPagePath(path: String): String? = gameIdForAlias(path)
        ?.let { "/app/games/$it/index.html" }

    private fun gameIdForAlias(path: String): String? {
        if (!path.startsWith("/") || path == "/") return null
        val segment = path.removePrefix("/")
        val id = when {
            segment.endsWith("/") -> segment.dropLast(1)
            segment.endsWith(".html") -> segment.removeSuffix(".html")
            else -> segment
        }
        return id.takeIf { gameIdPattern.matches(it) && it !in reservedSegments }
    }
}
