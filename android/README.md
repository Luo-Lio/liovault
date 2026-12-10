# Android 客户端

Android 客户端通过内置 WebView 观看局域网主机上的资源库。不保存整库，App 自身不提供采集和资源库管理界面。

当前主程序发布树已移除游戏页面与 `/play` 页，Android 的 assets 拷贝尚未接入插件；本文的路由与映射描述对应 Android 代码能力，构建产物暂时没有这些页面。

主机现在要求凭证：未认证的页面请求 302 跳转 `/login`，`/api/library/*` 返回 403，其余 `/api/**` 返回 401。代理层目前不转发 `Cookie`，也不处理 `Set-Cookie`，所以浏览器里能用的密码登录与配对码在 APK 内还换不到会话。用 APK 连接已开启访问控制的局域网主机时，需要先补这层透传（或改用 `Authorization: Bearer` 设备令牌），否则接口请求仍会被挡在上面这些状态码上。该适配未实现，也未在真机验证。

## 请求分派

`ProxyWebViewClient` 把页面请求分为三类：

| 路径 | 来源 |
| --- | --- |
| `/`、`/index.html`、`/play`、`/play.html`、任意合法游戏 id（含 `.html` 与尾斜杠）、`/app/**`、`/vendor/**` | APK assets 中的 viewer |
| `/lib/generations/**`（旧布局） | 局域网主机，完整响应进入磁盘缓存 |
| `/lib/<game>/**`、`/lib/manifest.json`、`/lib/derived/**`、配置文档和 `/api/**` | 局域网主机直通 |
| 其他路径 | 404 |

`/stats.json` 当前不在代理直通名单里：首页统计请求在 APK 内会 404，主机端的 `/stats.json` 本身存在。

页面路由判定集中在纯 Kotlin 的 `ViewerRoutes` 中。`/tskx`、`/dotabyss`、`/aoharu` 以及任意符合 `[a-z0-9][a-z0-9_-]*` 的游戏 id，都接受原样、尾斜杠与 `.html` 三种写法；`/play` 只接受 `/play` 与 `/play.html`，`/play/` 为 404。路径大小写敏感。

viewer 在 WebView 中使用 `http://dsv.local/` 作为同源地址。代理层拦截请求，因此页面不需要 CORS，也不把局域网主机暴露为页面的跨域来源。当前布局的 `/lib/<game>/` 尚未接入磁盘缓存，离线时只能命中旧布局缓存。

游戏入口按 id 自动映射到 `app/games/<id>/index.html`，新增游戏不必修改 `ViewerRoutes`；进入后地址改写为 `/app/games/<id>/index.html`，页面相对引用因此可以正常解析。

## 权限边界

观看层页面与浏览器同源，但 APK 代理只发 GET；下载、卸载、存储位置管理等写操作在 APK 内不可用，`/api/library/*` 也只允许本机访问。App 自身不实现这些逻辑，只负责代理与缓存。主机要求凭证后，APK 内暂时无法登录（代理不透传 `Cookie`），见文首说明；库文件只在播放需要时缓存，缓存由应用私有目录管理。

## 构建

本目录是标准 Gradle 工程。构建需要 Android SDK、Android Studio 和 JDK 17 或更高版本：

1. 用 Android Studio 打开 `android/`。
2. 完成 Gradle 同步后运行 `app`。
3. 从 Android Studio 的 Gradle 面板运行 app 模块的 JVM 单元测试。

viewer 目录通过 Gradle assets 指向项目中的 `../viewer`，不会复制一套独立前端。

已知限制：`app/build.gradle.kts` 只声明了 `com.android.application`，没有 Kotlin Gradle 插件，仓库里也没有 Gradle Wrapper。在补齐这两项之前，Android Studio 同步不会编译 `.kt` 源码。

## 发现主机

- mDNS：发现 `_dsv._tcp` 服务。
- 手动地址：输入主机提供的 HTTP 地址。
- 已保存主机：使用 SharedPreferences 保存最近使用的地址，最多保留 8 台。

二维码扫描尚未实现，手动地址是备用入口。

## 缓存和错误

默认缓存预算为 512 MB，可在连接页关闭或调整。完整的 HTTP 200 响应才进入缓存，媒体 Range 请求命中缓存后在本地切片。后端不可达时返回 502，由页面显示重试状态；缓存超预算时按最近使用时间淘汰。
