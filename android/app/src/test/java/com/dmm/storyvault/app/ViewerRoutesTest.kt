package com.dmm.storyvault.app

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** ViewerRoutes 的 JVM 单测(纯字符串判定,不依赖 Android)。 */
class ViewerRoutesTest {

    @Test
    fun `主页两种写法都映射到 index`() {
        assertEquals("index.html", ViewerRoutes.assetFor("/"))
        assertEquals("index.html", ViewerRoutes.assetFor("/index.html"))
    }

    @Test
    fun `tskx 三种写法都映射到 tskx 页面`() {
        assertEquals("app/games/tskx/index.html", ViewerRoutes.assetFor("/tskx"))
        assertEquals("app/games/tskx/index.html", ViewerRoutes.assetFor("/tskx/"))
        assertEquals("app/games/tskx/index.html", ViewerRoutes.assetFor("/tskx.html"))
    }

    @Test
    fun `play 两种写法都映射到 play 页面`() {
        assertEquals("app/pages/play/index.html", ViewerRoutes.assetFor("/play"))
        assertEquals("app/pages/play/index.html", ViewerRoutes.assetFor("/play.html"))
    }

    @Test
    fun `dotabyss 三种写法都映射到 dotabyss 页面`() {
        assertEquals("app/games/dotabyss/index.html", ViewerRoutes.assetFor("/dotabyss"))
        assertEquals("app/games/dotabyss/index.html", ViewerRoutes.assetFor("/dotabyss/"))
        assertEquals("app/games/dotabyss/index.html", ViewerRoutes.assetFor("/dotabyss.html"))
    }

    @Test
    fun `aoharu 三种写法都映射到 aoharu 页面`() {
        assertEquals("app/games/aoharu/index.html", ViewerRoutes.assetFor("/aoharu"))
        assertEquals("app/games/aoharu/index.html", ViewerRoutes.assetFor("/aoharu/"))
        assertEquals("app/games/aoharu/index.html", ViewerRoutes.assetFor("/aoharu.html"))
    }

    @Test
    fun `新游戏别名按 id 自动映射`() {
        // 意图：新增游戏不需要修改 ViewerRoutes，只要 id 符合约定即可。
        for (path in listOf("/newgame", "/newgame/", "/newgame.html")) {
            assertEquals("app/games/newgame/index.html", ViewerRoutes.assetFor(path))
        }
        assertEquals("app/games/newgame/index.html", ViewerRoutes.canonicalPagePath("/newgame"))
    }

    @Test
    fun `游戏 id 按受限字符规则匹配`() {
        assertEquals("app/games/9game/index.html", ViewerRoutes.assetFor("/9game"))
        assertEquals("app/games/new_game-2/index.html", ViewerRoutes.assetFor("/new_game-2.html"))
        for (path in listOf("/_newgame", "/-newgame", "/new.game")) {
            assertNull(path, ViewerRoutes.assetFor(path))
        }
    }

    @Test
    fun `游戏别名在 WebView 中使用归档页面 URL`() {
        assertEquals("/app/games/tskx/index.html", ViewerRoutes.canonicalPagePath("/tskx"))
        assertEquals("/app/games/aoharu/index.html", ViewerRoutes.canonicalPagePath("/aoharu/"))
        assertEquals("/app/games/dotabyss/index.html", ViewerRoutes.canonicalPagePath("/dotabyss.html"))
        assertNull(ViewerRoutes.canonicalPagePath("/play"))
        assertNull(ViewerRoutes.canonicalPagePath("/play.html"))
        assertNull(ViewerRoutes.canonicalPagePath("/app/games/tskx/index.html"))
    }

    @Test
    fun `app 与 vendor 前缀原样映射`() {
        assertEquals("app/", ViewerRoutes.assetFor("/app/"))
        assertEquals("vendor/", ViewerRoutes.assetFor("/vendor/"))
    }

    @Test
    fun `app 与 vendor 目录去掉前导斜杠后原样返回`() {
        assertEquals("app/home.js", ViewerRoutes.assetFor("/app/home.js"))
        assertEquals("app/core/adv-player.js", ViewerRoutes.assetFor("/app/core/adv-player.js"))
        assertEquals("app/games/dotabyss/player.js", ViewerRoutes.assetFor("/app/games/dotabyss/player.js"))
        assertEquals("vendor/three/build/three.module.js", ViewerRoutes.assetFor("/vendor/three/build/three.module.js"))
        assertEquals("vendor/x.css", ViewerRoutes.assetFor("/vendor/x.css"))
    }

    @Test
    fun `尾斜杠只对页面别名生效`() {
        assertEquals("app/games/tskx/index.html", ViewerRoutes.assetFor("/tskx/"))
        assertEquals("app/games/dotabyss/index.html", ViewerRoutes.assetFor("/dotabyss/"))
        assertEquals("app/games/aoharu/index.html", ViewerRoutes.assetFor("/aoharu/"))
        assertNull(ViewerRoutes.assetFor("/play/"))
        assertNull(ViewerRoutes.assetFor("/index.html/"))
        assertNull(ViewerRoutes.assetFor("/tskx//"))
    }

    @Test
    fun `路径大小写敏感`() {
        for (path in listOf("/TSKX", "/Tskx/", "/PLAY", "/DotAbyss", "/AOHARU.html", "/APP/home.js", "/Vendor/x.js")) {
            assertNull(path, ViewerRoutes.assetFor(path))
        }
    }

    @Test
    fun `合法的未知游戏别名自动映射`() {
        assertEquals("app/games/nope/index.html", ViewerRoutes.assetFor("/nope"))
        assertEquals("app/games/tskxx/index.html", ViewerRoutes.assetFor("/tskxx"))
    }

    @Test
    fun `保留路径与代理分支都返回 null`() {
        // 库数据与实时数据由 ProxyWebViewClient 的后续分支处理,观看层路由不认领。
        for (path in listOf(
            "/tskx/extra",
            "/dotabyss/extra",
            "/aoharu.html/extra",
            "/app",
            "/vendor",
            "/appx/home.js",
            "/lib",
            "/lib/",
            "/lib/generations/g0001/a.png",
            "/lib/manifest.json",
            "/lib/derived/index.json",
            "/api",
            "/config.json",
            "/registry.json",
            "/home.json",
            "/stats.json",
            "/api/session",
            "/play/",
            "/newgame//",
            "//newgame",
            "",
        )) {
            assertNull(path, ViewerRoutes.assetFor(path))
        }
    }

    @Test
    fun `带查询串的输入不会被页面别名匹配`() {
        // route 收到的是 Uri.path,不含查询串;页面别名按完整字符串精确匹配。
        assertNull(ViewerRoutes.assetFor("/tskx?debug=1"))
        assertNull(ViewerRoutes.assetFor("/dotabyss?debug=1"))
        assertNull(ViewerRoutes.assetFor("/newgame?debug=1"))
    }
}
