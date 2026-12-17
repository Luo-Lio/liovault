# 数据流

## 采集到资源库

```text
游戏模块发现版本和清单
    -> 解析 catalog
    -> 分类 location key
    -> 计算 bundle 依赖闭包
    -> 生成下载清单
    -> 下载并校验 bundle
    -> UnityPy 导出库文件
    -> 写入并校验资产与版本化索引
    -> 更新 manifest 指针
```

`core.paths` 按游戏区分缓存与下载清单（`collector.paths` 保留同名转发）：缓存落在 `<存储根>/data/cache/<game>/`，清单落在 `<存储根>/data/index/<game>/<game>.download.json`，省略 `--cache`/`--index` 时由 `--game` 推导；bundle 缓存再按包名摘要前两位分片成 `bundle/<两位>/<包名>`，避免 FAT32 单目录 65,534 个目录项的上限（长文件名每 13 个字符占一项）；旧版平铺缓存读取时就地迁移；未设置存储根时仍按旧行为落在冻结态启动目录或源码态仓库根下的 `data/`。资源库本体使用独立的库根目录，一个库根可以同时容纳多个游戏的活树与索引。源码态未设置存储根时，仓库中的 `data/` 仍用于本机缓存、资源库和报告，它不是发布输入，发布树内不得出现 `data/`。

声明 `stream_bundles` 的模块边下边导出：下载线程继续取包，采集线程解包并写入暂存，在途窗口限制为并发数的两倍；全部包处理完后一次性上报导出进度，不再等下载结束再重读缓存。未声明该能力的模块仍按下载完成后统一导出。

## 观看层读取

```text
浏览器或 Android WebView
    -> /config.json
    -> /registry.json 与 /home.json
    -> /lib/manifest.json
    -> /api/games/<game>/view 获取播放分片清单
    -> /lib/derived/<game>/view/<shard>.json
    -> /lib/derived/<game>/index.json
    -> /lib/<game>/<asset-path> 下的图片、音频、视频和剧情数据
```

`/config.json` 当前只包含 `schema`、`libraryRoot` 和可选的 `libraryId`。观看层根据注册清单和 manifest 合并已安装状态，再校验索引的版本身份。播放 API 不可用时，客户端会尝试读取稳定的分片清单；清单形状不匹配时再读取完整索引。客户端用稳定路径请求索引与素材，服务端把路径解析到当前游戏树；索引版本号和物理目录不进入这些资源 URL。

## 任务 API

各游戏页的更新坞提交更新请求，任务 payload 由服务端按游戏与范围统一构造，再进入同源 `/api/tasks`。各游戏的更新范围、轻量 payload 与官方版本检查由插件清单的 `update` provider 提供，服务端按插件注册表分派。主服务负责参数校验、队列状态、协作式取消和资源库发布。任务 API 不把资源文件写回仓库，也不把本地库目录暴露为可写路径。程序更新走独立的 `/api/update/app`，不进入任务队列。

`action` 决定任务类型：缺省为采集，`refresh_index` 只刷新官方下载清单，`update` 走游戏更新，`import` 从本地资源包导入，`delete` 按插件选择器删除角色或剧情并发布新代际，`repair` 把活树派生 JSON 的代际与来源身份改写为当前激活代际。修复 payload 只接受 `game` 与 `action`，在游戏采集锁内逐份检查 `derived/` 下的 JSON：顶层对象且 `source` 是对象时才改写，已是当前身份的跳过，坏 JSON 计数跳过后继续，可协作取消；它不加载游戏插件，也不发布新代际，完成后返回当前代际。删除 payload 使用 `delete_characters` 与 `delete_stories`，至少一项非空，允许同时提交；主程序校验字段与插件能力，插件生成删除计划并过滤派生产物和 overlay。更新任务另带 `update_mode`，可选值由插件的 update provider 声明（常见 `light` 与 `full`，部分插件另有 `batch`）；`light` 与 `full` 的范围由服务端按插件契约统一构造，`batch` 的 `selection` 由游戏页按角色与分类构造。`light` 是基础资料，具体资源段由插件决定，通常包括角色头像、剧情脚本或文本与缩略图；服务启动发现更新后自动提交 `light` 任务。`full` 是全范围采集，是否同时重建派生目录由插件决定。更新任务的下载阶段允许单个包失败，失败条目沿用上一代数据，其余条目继续发布；首次采集与整代重建仍要求全部成功。需要按剧情批量下载的插件可以提交 `story_keys`，由服务端从本机派生文档展开引用素材，不把全部资源键交给前端。导入任务带 `package_path`、`import_selection` 与可选的 `delete_package`，`POST /api/import/scan` 只读扫描包并返回可选角色、分类与剧情分组。导入分类由各插件的 `import_profile` 提供，主程序只定义 `ImportProfile` 结构并校验选择；具体分类与分组见各插件文档。清单陈旧的游戏可以单独起 `refresh_index` 任务补清单，不下载资源。进度事件的线上形状是 `{phase, done, total, message, percent, bytesDone, bytesTotal}`，`percent` 为整条任务的折算进度，`bytesDone` 与 `bytesTotal` 只在下载阶段出现；导入任务复用同一形状，`phase=import`。

普通采集还可以带 `repair_missing: true`。旧代际校验若**只**报缺文件，且每条失败记录都能在索引里逐条对上，主程序把这些记录裁掉后继续，范围内的资源会被重新导出；报告对不上索引或混有其它失败时仍按坏索引拒绝，不借这个开关掩盖数据损坏。它用于恢复「索引说已下载、文件却不在」的库，插件在播放遇到 404 后随重下任务一起提交。

按需下载可以在普通采集 payload 上加 `overlay: true`。任务只下载并导出本次范围，把条目写进 `<game>/derived/view/overlay.json`，不发布新代际；插件可以用 `build_overlay_artifacts` 只编译本次章节或语音，并把相对基础目录的补丁一并写进清单的 `catalog` 字段。观看层读取精简索引后再合并这份清单，并把目录补丁叠加到基础目录。该选项不能与 `action` 同用，且要求已有活动代际。代际跟随、删除与回收规则见[资源库格式](library-format.md)。

同游戏、同范围（payload 归一化后指纹相同）已有 `pending` 或 `running` 任务时，`POST /api/tasks` 返回 409 并带已有任务 id。终态任务按保留时长与每游戏条数惰性清理，成功、失败、取消一视同仁；清理后压缩 `tasks.jsonl`，`pending` 与 `running` 不清理。

## 控制面板与日志

```text
/panel
    -> /api/panel/info 状态、端口、访问地址、局域网客户端数、运行时长
    -> /api/panel/qr.svg?target=<已公布地址> 二维码
    -> /api/logs/tail?limit=<1..1000> 最近日志
    -> /api/tasks 与 /api/tasks/<id>/log 任务与时间线
    -> /stats.json 库统计
    -> POST /api/settings 局域网开关
    -> POST /api/diagnostics 诊断包 zip
    -> /api/auth/* 访问密码、配对码、设备与登录状态
```

`/panel` 与其调用的面板状态、二维码、日志、任务、设置和诊断接口仅限本机。非本机即使已认证也不能读取管理接口；未认证 API 返回 401，登录后被统一门禁拒绝的 API 返回 403。非本机只可登录、兑换配对码、退出，并查看资源及 `/api/session`、`/api/auth/status`、`/api/apps`、`/api/games`、`/api/games/<id>/view`。`/api/session` 带本次进程的 `startedAt`，页面提示据此做到每次启动只显示一次，刷新不重复。访问地址由 `host/netinfo.py` 统一排序：当前连接实际使用的网卡排最前，其次默认路由所在网卡与其他非公网地址，过滤回环与链路本地地址；二维码目标必须落在 `urls` 或 `panelUrl` 内。2026-11-17 起，主页设置的「连接」页调用 `/api/panel/info`、`/api/panel/qr.svg`、`POST /api/settings` 与 `/api/auth/*`（`viewer/app/settings-connection.js`），这些管理入口仅限本机。日志由 `host/logs.py` 写入 `<用户数据>/logs/liovault.log`，按 2 MiB 轮转并保留 3 份，同时在内存保留最近若干行供高频轮询。任务时间线由 `collector/task_logs.py` 保存在内存，每任务最多 300 行、最多 50 个任务，不跨进程；历史任务仍会列出，但日志端点对它们返回空列表。任务快照落盘在 `<用户数据>/tasks.jsonl`，服务启动时裁到最近 120 条并重写，运行中清理终态任务后同步压缩。

## 跨端登录与配对

```text
未认证的浏览器
    -> GET /            302 /login?next=/
    -> GET /login       登录页（密码或配对码两个表单）
    -> POST /api/auth/login            密码换 12 小时会话 cookie
    -> POST /api/auth/pairing/redeem   一次性配对码换长期设备令牌
    -> GET /api/auth/status 本机/局域网、是否已认证、是否设了密码
```

配对码由本机已认证用户在主页设置的「连接」或 `/panel` 生成，有效期 10 分钟且只能使用一次；非本机可兑换配对码。设备令牌在兑换响应里下发并写入 cookie，`auth.json` 只保存摘要与设备名、创建时间、最近使用时间；撤销一台设备不影响其它设备，设备管理仅限本机。密码修改后清除其它会话，发起修改的当前会话保留，密码管理仅限本机。

## Android 请求路径

Android 将 viewer 静态文件从 APK assets 提供。页面别名（`/`、`/index.html`、`/play`、`/play.html`，以及任意合法游戏 id 的 `/<id>`、`/<id>/`、`/<id>.html`）由 `ViewerRoutes` 统一映射，`/play/` 不匹配；旧布局的 `/lib/generations/` 走磁盘缓存；当前布局的稳定路径 `/lib/<game>/`、`/lib/derived/`、配置、注册清单、主页和 `/api/` 请求直通局域网主机，`/stats.json` 当前不在直通名单。未知路径返回 404。页面来自 assets、接口直通主机，但 APK 代理只发 GET，下载、卸载、存储位置管理等写操作不可用；代理还没透传 `Cookie`，主机要求凭证后 APK 内的登录暂不可用，见 `android/README.md`。Android 暂不读取桌面插件目录，主程序发布树也已移除游戏页面与 `/play` 页；APK 端游戏页与独立播放页的插件化打包尚未完成，不计入当前发布范围。
