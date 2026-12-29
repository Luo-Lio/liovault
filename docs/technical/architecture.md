# 当前架构

本项目由采集层、资源库、观看服务和客户端组成。它们通过资源库格式通信，不共享本地运行时状态。

## 模块职责

| 模块 | 职责 |
| --- | --- |
| `games/` | 按游戏实现 `GameModule`，负责发现清单、解析 catalog、分类资源和规划依赖，并可声明更新 provider |
| `collector/` | 读取下载清单，下载 bundle，调用 UnityPy 导出文件，并以事务方式写入活树资产、发布版本化索引 |
| `core/` | 定义跨游戏契约、catalog 解析和资源库字段格式，并提供共享的路径、JSON、时间与原子写工具 |
| `host/` | 提供 HTTP 观看服务、库索引、同源任务 API、存储位置迁移与跨端访问控制，并负责轮转日志、单实例互斥与控制面板接口 |
| `viewer/` | 读取服务端合成文档和资源库索引，渲染主页、游戏页、控制面板与剧情播放器；播放器内置可选的调试侧栏与流畅模式 |
| `android/` | 以 WebView 加载内置 viewer，`ViewerRoutes` 把单段路径 `/<id>` 自动映射到 `app/games/<id>/index.html`，并把库请求代理到局域网主机 |
| `tools/` | 提供索引构建、资源导入、快照生成、打包和发布审计工具 |

## 共享基础

`core/paths.py` 统一默认路径与可写根，兼容源码运行与冻结包；`collector/paths.py` 只保留旧导入名的转发。`core/jsonutil.py` 固化四种已有的 JSON 字节格式（紧凑、紧凑无换行、两格缩进、默认分隔符），`core/timeutil.py` 提供秒精度 UTC 时间戳，`core/fsutil.py` 提供同目录原子写。

`core/module.py` 把 `GameModule` 的七个必选方法与可选能力分开登记，`core/registry.py` 在载入时校验可选能力的类型；可选能力缺失按各能力的缺省行为处理，未登记的名称直接报错。

`core/game_update_contract.py` 定义更新 provider 的中立契约，`games/index.json` 的 `update` 字段按 `"module:attr"` 声明入口；`core/registry.py` 的 `load_update_providers` 只载入并校验这些入口，没声明 `update` 的游戏不参与更新检查。

## 游戏插件

`core/plugins.py` 负责插件发现、清单校验、签名与逐文件哈希校验、版本选择，以及把插件代码根加入 `games.__path__`。发布树不带内置插件；可写插件从 `<可写根>/plugins/<id>/plugin.json` 读取，必须带 `files.json` 与 `files.json.sig`；`--plugin-dir` 的开发插件从 `<repo>/<id>/plugin.json` 读取，不要求签名。同一 id 的选择顺序是：开发插件优先，其次使用已安装插件；如果本地 `games/<id>/` 还留着调试用插件，它只作为回退参与版本比较。

`host/plugin_repository.py` 读取在线 schema 1 清单，校验 id、版本、`apiVersion`、`minAppVersion`、HTTPS zip 地址、大小与 SHA-256，缓存 5 分钟，网络失败时保留上次有效快照并把失败结果缓存 30 秒。在线安装下载 zip 后核对包根清单，再交给 `host/plugin_install.py` 做签名与逐文件哈希校验；离线导入走同一个安装器与同一把官方公钥。在线安装由 `host/plugin_jobs.py` 放进 daemon 线程执行，`POST /api/plugins/install` 立即返回 202 与任务快照，`GET /api/plugins/jobs` 查询分块下载字节与阶段；不同插件可并行，同一插件同时只允许一个任务，终态保留最近 20 条，发布阶段串行刷新插件注册表、游戏白名单、更新缓存与 seed。

`Launcher` 在启动时构造一个 `PluginManager`，并把它传给注册表、应用列表、更新中心、任务 runner 与 `LibraryHost`；`--plugin-dir` 通过 `dev_plugin_dirs` 进入管理器。`load_game_modules` 与 `load_update_providers` 接受可选的 `plugins`，插件清单会覆盖同 id 的 `games/index.json` 声明。采集 runner 把解析出的模块注入流水线，避免流水线再按固定目录查找插件。`LibraryHost` 在 `/app/games/<id>/` 与 `/app/assets/games/<id>/` 路由上优先使用插件自带的 `viewer/`，没有时才回退主观看层。

插件入口只能指向 `games.<id>.*`，加载器不会执行清单里指向 `core`、`host` 或 `collector` 的对象。插件拥有与主程序相同的运行时权限，签名是唯一准入门槛。开发目录只用于本机自测，不进入发布包。安装包格式、在线仓库、开发加载、应用内安装接口、CLI、构建与校验流程见[游戏插件](game-plugins.md)。

服务端把路径解析与静态路由放在 `host/routes.py`，游戏页入口按 `allowed_games` 生成；游戏专属的更新检查、更新范围与轻量 payload 放在插件内的 update provider，`host/update_checks.py` 只保留清单版本读取与旧调用转发，`host/game_update.py` 负责检查缓存、注册表分派、任务启动与回滚。更新任务与采集 opener 等游戏差异通过插件入口的可选能力提供，主程序不按游戏 id 写分支。采集流水线的下载清单读取、包引用映射与测量合并拆到 `collector/download_index.py`；`collector/pipeline/` 保留旧私有名转发，内部按异常、进度、范围、源身份、模块解析、代际读取、下载、导出、复用、派生文档、准备、获取、发布与事务编排分模块。`/api` 的传输骨架留在 `host/server/_api.py`，认证、任务、目录、插件、更新、存储与设置处理器按领域放在 `host/server/api/`。

## 观看层静态资源

主页入口保留在 `viewer/index.html`；登录与控制面板分别收在 `viewer/app/pages/<页面>/`，每个目录使用 `index.html`、`style.css` 与 `page.js`。游戏页的页面壳、控制器和游戏专属样式由各插件提供，安装后从插件的 `viewer/app/games/<id>/` 读取。首页卡片与游戏切换菜单读 `/registry.json`：卡片按 `game.json` 的 `catalog` 为每款游戏生成，菜单只列 `installed` 里的其他游戏，新增游戏不需要回改已有页面。`catalog` 的字段与缺省值见[新增游戏](adding-a-game.md)。页面入口可直接打开以预览静态 CSS；剧情数据、模块脚本和 API 功能仍需通过服务运行。服务端将 `/login`、`/panel` 等公开别名映射到归档页面；游戏页入口按 `<id>` 路由，页面资源与 `/app/assets/games/<id>/` 品牌图都优先取插件观看层。共享模块留在 `viewer/app/core/`，共享样式留在 `viewer/app/`。每款游戏把自己的品牌图放在插件观看层 `viewer/app/assets/games/<id>/`，由 `game.json` 引用，文件名固定为 `icon.*`、`logo.*`、`cover.*`、`hero-icon.*`，按页面实际需要选用，不要求每款游戏都有全部四种文件。

观看层的跨页面状态集中在 `viewer/app/core/`。`r18-early.js` 在首屏脚本前读取 `localStorage` 的 `cg-r18`，把 `data-r18` 挂到根节点；`r18-mask.css` 按 `data-r18-cover` 统一遮罩封面，`content-mask.js` 供主页开关使用。开关只在主页设置里修改，游戏插件页只读。`media-session.js` 统一处理窗口失焦与页面隐藏：页面注册可暂停的媒体或自动推进，回前台只恢复被它暂停的部分。`notice.js` 与 `notice.css` 提供右下角启动提示，`disclaimer.js` 负责首次免责声明。

`viewer/app/assets/` 下是页面壳的装饰资源（品牌标记、字体等），不是游戏素材。角色、背景、语音与剧情素材在库根的 `<game>/assets/` 下，由服务端 `/lib/` 按索引提供；游戏品牌图在插件的 `viewer/app/assets/games/<id>/` 下。这三类资源不要混放，也不要把 logo 与图标写回样式表或页面模板。

## 依赖方向

```text
games  -> core
collector -> games, core
host -> collector, core
viewer -> host 提供的 HTTP 契约
android -> viewer 静态文件和 host HTTP 契约
```

游戏模块不依赖观看层。观看层不直接访问游戏网络接口，只读取 host 暴露的同源数据。

## 采集事务

一次采集先生成范围和下载计划，再下载并导出。下载与导出都按 `downloadWorkers` 并发：导出线程只负责读包与解码，素材写入、进度事件和索引顺序仍由采集线程串行完成，失败与取消语义不变。并发线程是守护线程，不参与解释器退出等待；取消或失败立即停止等待在途请求，任务收尾并释放该游戏的采集锁，在途请求由后台线程自行收尾。缓存包先写同目录临时文件再整文件替换，替换失败回退直接覆盖，收尾线程与新任务并发读写同一包时不会读到半截文件。声明 `stream_bundles` 的模块边下边导出，在途窗口限制为并发数的两倍；下载线程继续取包，采集线程解包写文件，最后一次性上报导出进度，不再等全部包下完再重读缓存。资产与新的版本化索引直写游戏活树，派生文件先写入 `<game>/.next/`。全部就位并通过发布前校验后，`GenerationWriter` 才原子切换 manifest 指针。取消、导出失败、版本漂移或重复键都会终止当前事务，不切换指针；残留由暂存恢复与后续回收处理，不进入新的代际。

## 资源删除

选择性删除通过任务 payload `action="delete"` 提交，`delete_characters` 传角色 ID，`delete_stories` 传剧情键，至少一项非空。插件提供 `validate_delete_selection`、`plan_delete`、`filter_delete_artifacts`、`filter_delete_overlay` 四项删除能力，并实现已有的 `build_derived` 能力。`plan_delete` 返回 `keys`、`story_keys`、`character_ids` 与 `art_ids`：其中 `keys` 标识要从索引和增量清单移除的条目，其他字段供插件按角色、剧情和美术对象过滤派生数据。共享资源按存活条目与剧情程序的引用关系做减法；主程序再移除依赖已删除条目的使用方，并只清理不再有存活依赖者的依赖。计划中的 overlay-only key 不要求存在于基础索引，但仍传给插件过滤器。

主程序按计划构造新索引并重建派生数据，再调用两个过滤能力处理派生产物与 overlay；通过校验后原子发布新代际，并在物化时移除不再被新派生数据或存活 overlay 引用的旧派生文件。派生删除路径与新文件路径一起记录在 `.next/.transaction.json`，manifest 提交后崩溃时恢复会幂等重放，提交前失败或取消则保留原 manifest 指针并清理本次暂存。旧代际回收照常执行，并把存活 overlay 条目引用的 `assets/` 文件与 `derived/` 文档列为额外保留引用，避免删掉仍可播放的按需内容或留下悬空条目。整游戏删除不走选择性删除任务，而走卸载链：主页游戏卡片与设置页入口调用 `POST /api/games/<id>/uninstall`，由卸载流程摘除 manifest 条目并清理游戏目录。

## HTTP 服务边界

`LibraryHost` 暴露观看层静态文件、配置文档、注册清单、主页文档和库根白名单。库根只允许 `manifest.json`、旧布局的 `generations/`、稳定派生路径 `derived/`，以及当前游戏树的公开段（`assets`、`story`、`view`、`viewer-ext`、`native-ui`、`derived`、`index`、`overrides`）下的文件。未知路径、目录列表、越界路径和不允许的方法默认拒绝。

采集任务通过同源 `/api` 接口进入主服务。旧的独立向导服务和令牌深链不属于当前观看层协议。

应用列表由 `host/apps.py` 组装：`GET /api/apps` 汇总注册游戏、安装状态、条目数、体积估算与库所在磁盘的可用空间，`POST /api/apps/<id>/install` 先做空间预检与状态检查，再把「全部内容、不限条数」的采集任务交给既有任务队列。体积估算只对未安装的游戏计算，来源写在 `estimateSource` 里；已安装的游戏不遍历缓存，硬链接文件按 `(dev, inode)` 只算一次。条目带 `installable` 与 `installableReason`：未安装游戏都可从列表安装，首次安装任务用 `action="install"` 自己刷新官方下载清单。安装任务的清单刷新带 `fresh_install` 标记，声明了该参数的插件可以据此忽略本机旧 catalog，只按当前公开目录建首份清单；没有该参数的插件仍按原签名调用。首次安装范围、采集模块与更新 opener 等差异由插件入口的可选能力声明，主程序不按游戏 id 写分支。

索引统计由 `host/stats.py` 产出，除布尔 `complete` 外还给 `kindProgress`（每个 kind 的 `total` 与 `done`）。`done` 与 `complete` 同一口径：metadata 条目算完成，非 dict 条目归入 `other`。这些字段保留给接口与诊断；资源改为按需下载后，首页与游戏页不再展示完整性面板、缺口清单或「资源完整」徽标，未下载的资源不应被持续报成未完成。

`complete` 在库里的两套口径要分清。`manifest.json` 指针的 `complete` 是发布快照，要求该代际每个索引条目都 `complete`；Unity 编辑期数据（`.mat`、`.asset` 等）按设计不产出文件，条目 `complete` 恒为 false，所以含这类条目的代际指针会写 false，即使按 `/stats.json` 口径没有可播内容缺口。`/stats.json` 的 `complete` 是接口口径「没有可导出条目缺文件」，metadata 不计缺口，同代际为 true。这两项都不再驱动界面文案；`/api/apps` 的 `complete` 仍是指针快照，应用列表不拿它判断能否打开。

任务进度的事件阶段由 `collector/pipeline/` 发出，固定为 `select`、`download`、`export`、`merge`、`publish`、`prune` 六个；`viewer/app/core/task-phases.js` 维护同一顺序与中文标签，测试会读流水线包源码核对，避免两边各写一份后漂移。导入任务不经过采集流水线，单独使用 `import` 阶段，界面只显示标签、不折算成第几阶段。事件另带整体 `percent`（按阶段权重折算，任务内单调不减）与下载字节数 `bytesDone`、`bytesTotal`，界面据此显示真实进度。

任务管理器按 payload 指纹去重：同游戏、同范围已有活动任务时拒绝新建，并在错误里带已有任务 id。同游戏的任务按创建顺序排队，后提交的任务保持 `pending`，前一个进入终态后才转为 `running`；排队中的任务可以直接取消，不同游戏仍并行。终态任务按 `taskRetentionDays` 保留（缺省 7 天，允许 3-365 天），严格按结束时间清理过期记录，成功、失败、取消一视同仁；清理后压缩 `tasks.jsonl`。服务启动读回历史时按同一规则清理并重写日志，再把历史裁到最近 120 条；运行期间启动器每小时后台清理一次。设置页改保留天数立即作用于运行中的任务管理器与历史记录，不必重启。

## 存储位置

`host/first_run.py` 负责首次启动的存储根选择。冻结 exe 双击启动且设置里没有 `storageRoot`、环境变量也没有 `DSV_STORAGE_ROOT` 时，先弹出目录选择窗口；选定后在目标目录下建立 `library-root/`、`data/`、`plugins/` 与 `updates/`，并把路径写进 `settings.json` 的 `storageRoot`。取消选择直接退出，下次启动重新询问。源码态和带控制台启动不弹向导，保持原来的默认路径。检测到旧库或旧的 `data/`、`plugins/`、`updates/` 时，向导提供迁移到新目录、继续使用旧位置与退出三个选项：迁移先复制到目标布局的暂存位置，全部复制并校验通过后才登记新存储根，旧数据保留；迁移期间显示进度，失败或校验不通过时继续使用旧位置，`storageRoot` 不写入。

存储根下的目录固定为 `library-root/`（资源库）、`data/`（下载清单、缓存与报告）、`plugins/`（已安装插件）、`updates/`（程序更新下载与状态）。`%LOCALAPPDATA%\dmm-story-vault` 只保留 `settings.json`、`logs/`、`auth.json`、任务记录与统计缓存等用户数据。`DSV_STORAGE_ROOT` 可覆盖存储根，`DSV_DATA_ROOT` 只在未设置存储根时作为可写根。

`host/library_location.py` 负责查询、迁移与接管。接口只在运行服务的本机开放，局域网来源一律 403：

- `GET /api/library/location`：当前库路径、占用、可用空间、可写状态与 `libraryId`。占用统计在进程内缓存 60 秒，设置页反复打开不重复遍历。
- `GET /api/library/job`：迁移/接管任务状态（`idle`、`running`、`verifying`、`done`、`failed`）、进度、错误与时间戳。
- `POST /api/library/migrate`：请求体 `{"target": "<绝对路径>"}`。同步校验目标后返回 202，复制与校验在后台线程，不占用请求线程。
- `POST /api/library/adopt`：请求体 `{"path": "<已有库目录>"}`，只校验 `manifest.json` 或 `library.json` 并切换，不复制目录。
- `POST /api/library/storage-migrate`：请求体 `{"target": "<绝对路径>"}`，把存储根下的 `data/`、`plugins/`、`updates/`（库根位于存储根之下时一并带上 `library-root/`）复制校验到新位置。成功后只把新 `storageRoot`（及必要时的新 `libraryRoot`）写进设置，当前进程不切根并保持任务冻结，`job.restartRequired` 为真，重启程序后才生效；失败不写设置并解冻。`GET /api/library/location` 同时返回当前 `storageRoot` 与按同一范围统计的 `storageBytes`。
- `POST /api/library/open`：用系统文件管理器打开当前库目录。
- `GET /api/library/cleanup/job`：读取残留资源清理或扫描任务快照，含状态、进度、最近扫描预览与清理结果；页面刷新后据此恢复展示。
- `POST /api/library/cleanup/scan`：启动后台扫描残留资源，请求体为空或 `{}`，返回 202 与运行中快照。扫描只生成各游戏与库级的待清理文件数、目录数、可释放字节和明细，不改动文件。
- `POST /api/library/cleanup/run`：请求体 `{"confirm": "cleanup"}`，消费最近一次有工作项的扫描结果并启动后台清理，返回 202 与运行中快照；未扫描、无工作项或已有任务时为 409，确认值不符为 400。
- `GET /api/repair/status` 与 `POST /api/repair/run`（请求体 `{"confirm": "repair"}`）：安全修复的诊断与执行。诊断只读检查存储根、库根、布局目录、已安装插件与迁移残存；执行按顺序补齐布局、清掉迁移暂存、把结构损坏的已安装插件目录改名隔离（内容保留，可从插件页重新安装）并刷新插件列表，坏掉的存储或库指针回退到默认值。资源库与已下载文件不删除；指针有变更时同样保持冻结并要求重启生效。

迁移目标必须是绝对路径，不能是当前库、其父目录或子目录，必须不存在或为空目录。复制前拒绝链接与 reparse point，并要求目标剩余空间不少于源库字节加 512 MiB，不足返回 507。复制后核对相对路径集合、文件数与总字节数，再解析目标里的库标记。失败时旧库继续服务，设置不变，任务状态落成 `failed`。同一时刻只允许一个迁移或接管任务，再提交返回 409。

迁移或接管登记后先冻结任务队列，避免复制途中还有写入落进旧库：有 `pending` / `running` 下载任务时直接返回 409，让用户先完成或取消；冻结期间新建采集、安装与更新任务返回 409（`TaskManager` 抛 `TaskBlocked`）。任务完成或失败后自动解冻，不需要重启。

迁移或接管成功后由 `host/launcher.py` 的 `Launcher.switch_library` 做活切换：先落盘新的 `libraryRoot`，再停旧 `LibraryHost`，在同一端口启动新实例；新实例起不来时恢复旧实例与旧设置。设置、凭证、任务日志、任务历史与 CLI 回调由 Launcher 跨实例持有，切换后 `/config.json`、`/api/apps`、`/stats.json` 与 `/api/games/*` 读新库，托盘 URL 不变。`libraryRoot` 只能由存储位置迁移、接管与首次启动的存储根布局写入，`POST /api/settings` 会拒绝该键（400）；`storageRoot` 同样只能由首次启动向导、`--storage`、存储根迁移与安全修复写入，接口一并拒绝。便携模式通过环境变量覆盖存储根，不写设置。`GET /api/settings` 仍返回当前值。

前端选择目录沿用 `POST /api/import/pick` 的 `kind=directory`，拿到路径后再提交迁移或接管。路径选择器本身只在本机可用。

残留资源清理由 `core/library/cleanup.py` 规划与执行、`host/library_cleanup.py` 在后台线程运行，接口同样只允许本机调用，未装配时返回 503，局域网来源返回 403。设置 → 存储页先手动扫描并展示每个游戏与库级的待清理文件、目录和预计释放空间，确认后才开始删除；扫描结果只能消费一次，库位置切换或重新扫描后旧预览失效。每个游戏保留当前索引与编号低于当前索引的最近 3 个旧版本，清理更旧的索引、孤儿索引、不再被保留索引或增量观看清单引用的资产、恢复或删除 `.next` 派生暂存，并清理库根 `.staging` 与已知命名的临时文件；下载缓存不在清理范围。保留索引引用的资产必须存在且字节数一致，符号链接、重解析点、非普通文件或无法解析、格式无效的索引、清单与增量观看清单会让对应游戏报错并拒绝清理。扫描与清理期间冻结任务队列的新任务创建，活动任务继续运行，其所在游戏标为占用并在清理时跳过；存在任何活动任务或有游戏被跳过或占用时库级清理也跳过。执行前在游戏采集锁内重新计算当前计划，不信任扫描时保存的路径；完成后丢弃受影响游戏的统计缓存并使库占用缓存失效。任务状态由服务保留，页面刷新后恢复进度或结果，清理完成只在页面观察到本次运行转为终态时提示一次。

## 游戏更新

游戏更新由各插件的 update provider 与 host 分派组成：插件清单的 `update` 字段声明 update provider 入口，provider 提供 `light` / `full` 范围、轻量 payload、清单规则版本与官方版本检查；provider 只依赖 `core/game_update_contract.py`、标准库与自己的插件代码，不反向导入 `host`。`host/game_update.py` 只负责检查缓存、注册表分派、任务启动与回滚，`host/update_checks.py` 保留清单版本读取和旧调用转发。插件按自己的 update provider 声明范围；当前示例都提供 `light`（基础资料）与 `full`（完整资源）两种范围。`light` 在服务启动检查发现更新后自动执行，只取角色头像、名字与剧情列表所需资源；`full` 由用户手动启动。检查结果带 `modes`，应用时按游戏与范围构造唯一 payload 交给任务队列。例如 Aoharu 另有 `batch` 范围，由游戏页按角色与分类直接向 `/api/tasks` 提交，不经过 `/api/update/games/<id>/apply`。例如 DOTABYSS 的批量下载按角色选择立绘、语音、剧情与剧情下的仅 R18，剧情以 `story_keys` 提交，由服务端展开引用素材。资源包导入是另一条入口：插件在 `game.json` 的 `catalog.import` 声明支持，路径可由本机文件对话框选择，`POST /api/import/scan` 只读扫描本地 ZIP 或解压目录，导入任务走 `tools/library_import.py`。导入选择把剧情分组、界面素材与角色分开；分类、包内必需派生文档与导入后的重建口径由插件的 `import_profile` 与 `import_*` 能力提供，主程序只保留包读取、选择校验、复制与发布。资源展开与派生重建都在各插件的 `import_package.py`；导入器按选择复制文件、合并索引并发布新代际，技术细节见[资源包导入](resource-import.md)。程序更新与游戏资源更新分开：设置 → 更新、侧栏图标与更新弹窗只处理程序版本，游戏资源更新在各游戏页的更新坞处理，任务按 `game` 字段分组。服务启动后在守护线程里检查已安装插件的官方版本，发现更新时自动启动 `light` 基础资料任务；检查有进程内互斥，不阻塞启动。资源库与下载清单分别落盘，检查项带 `manifestVersion`、`manifestStale` 与 `canRefreshManifest`，清单落后时可以只起 `refresh_index` 任务补清单，不下载资源。走通用采集流水线的插件由主程序采集；声明 `run_update_task` 的插件由自己的 runner 执行增量取回与合并建库，例如 Aoharu。主程序不再直接导入任何游戏的工具。下载并发存 `downloadWorkers`，默认 16。

## 跨端访问

回环来源直接放行，不需要凭证。局域网来源必须带有效凭证，否则 `/api/**` 返回 401、页面返回 302 跳到 `/login`；登录页和它用到的 `/app/pages/login/style.css`、`/app/pages/login/page.js` 是唯一未认证可读的静态文件。登录页的标记与暖色沿用主页品牌，但样式和内联 SVG 自带，不引用 `home.css` 或品牌图片路径。凭证通过 cookie 携带，名称带监听端口（`liovault_auth_<端口>`），同机多实例不会互相覆盖。

服务按 TCP 对端地址判断来源。通过非回环地址接入的局域网设备和反向代理均按非本机处理，转发头不参与判断。非本机可登录、兑换配对码、退出，以及读取会话与认证状态、应用与游戏目录、游戏观看分片、汉化取词（`/api/translations/fetch`）和认证后的静态资源。访问 `/panel` 时，未登录请求跳转到 `/login`，已登录请求返回 403。设置、任务、更新、插件、日志、诊断、导入、卸载、校验、安装与存储位置操作仅限本机。`/api/library/*` 在认证前直接返回 403，其余需要凭证的 API 在未登录时返回 401。

- 访问密码：在主页设置的「连接」里设置，`host/auth.py` 用 scrypt 加随机盐存进用户数据目录的 `auth.json`；登录成功后签发 12 小时内存会话，服务重启即失效。
- 设备配对码：设置「连接」生成 10 分钟有效、只可使用一次的 8 位码，设备在 `/login` 兑换后得到长期令牌。令牌只保存 SHA-256 摘要，按设备逐个撤销，撤销后下一次请求立即 401。

登录与兑换都按来源地址限速：5 分钟内失败 10 次锁定 15 分钟。登录、配对码兑换与退出可从非本机使用；密码设置、配对码生成、设备列表与撤销仅限本机。密码或配对码都没有时，`POST /api/settings` 拒绝把局域网打开，避免开出一个所有设备都进不去的服务。未设置密码时，密码登录返回 409。

传输只做家用局域网明文 HTTP，不提供 HTTPS，也不应暴露到公网；需要远程访问时在外层用 Tailscale 或 WireGuard。跨站防护仍然生效：`Origin` 与 `Sec-Fetch-Site` 不合法时写请求返回 403，认证不绕过这一层。

局域网可达性还取决于部署环境：两端必须能互相访问同一网段，路由器的访客网络、AP 隔离或无线客户端隔离会阻止设备互访；电脑上的 VPN、企业安全客户端（如 aTrust、EasyConnect）和防火墙可能改写路由或拦截入站。二维码只使用服务公布的地址，多网卡或 VPN 环境可用 `lanAddress` 指定本机局域网地址。这类问题不属于服务端的认证或绑定逻辑，诊断时先确认两端能否互相 ping 通并访问目标端口。Windows 防火墙最常见：已有允许规则可能只覆盖「专用」配置文件，而 Wi-Fi 被判为「公用」时入站仍被拦截。设置「连接」页的防火墙状态读取 `GET /api/panel/firewall`，「放行端口」调用 `POST /api/panel/firewall`，由 `host/firewall.py` 添加一条覆盖全部配置文件、按端口命名的 TCP 入站规则；普通进程会弹一次 UAC，取消授权时返回未生效。

## 控制面板与日志

`/panel` 是本机服务控制台，读取 `/api/panel/info`、`/api/panel/qr.svg`、`/api/panel/firewall`、`/api/logs/tail` 与任务接口，写操作有局域网开关（复用 `POST /api/settings`）、防火墙放行（`POST /api/panel/firewall`）、诊断导出（`POST /api/diagnostics`）与访问控制。2026-11-17 起这些连接控制也接进主页设置的「连接」页（`viewer/app/settings-connection.js` 复用同一组接口），主页不再提供 `/panel` 链接；非本机即使已认证也不能访问 `/panel`、日志、任务或诊断。二维码只为服务已公布的地址生成，不接受任意目标。

访问地址由 `host/netinfo.py` 统一选择：当前连接实际使用的网卡排最前，其次是默认路由所在网卡与其他非公网地址，回环、组播与 `169.254.0.0/16` 链路本地地址被过滤，主机名解析结果还要通过本机 UDP 绑定校验；`lanAddress` 为具体地址时只公布该网卡。mDNS 宣告与 `Host` 白名单复用同一套地址，`Host` 校验对当前连接地址直接放行。

日志由 `host/logs.py` 统一配置，根 logger 为 `dsv`，写 `<用户数据>/logs/liovault.log`，按 2 MiB 轮转并保留 3 份，`DSV_LOG_DIR` 可覆盖目录。任务时间线由 `collector/task_logs.py` 保存在内存，每任务最多 300 行、最多 50 个任务。诊断包在内存中组装，含脱敏后的环境、库摘要（每个游戏的代际、条目数、完整性、目录快照标记、来源版本与索引文件是否存在）、设置、任务、程序更新状态与上次安装结果（`updates/state.json`、`updates/result.json`）以及日志副本，不落盘。

`host/single_instance.py` 用命名互斥量保证单实例，第二次启动通过 `/api/instance/activate` 唤起已有实例并打开主页。托盘退出前会检查局域网客户端窗口，有人在访问时先确认。

## 观看层调试能力

各插件的播放页在地址带 `?debug=1` 时显示指令侧栏。TSKX 由共享 `viewer/app/core/adv-player.js` 的 `seek(index)` 静默重放，DOTABYSS 由插件内的调试模块把命令行换算成对白序号后调用 `engine.seek`。流畅模式共用 `viewer/app/core/playback-settings.js`，状态存 `localStorage` 的 `cg-smooth`；TSKX 降低 Spine 画布像素比例，DOTABYSS 降低 Live2D 像素预算并关闭泛光与色差。

TSKX 的播放进度、句数统计与拖拽跳转只覆盖当前这一集：`viewer/app/core/story-start.js` 的 `playerStartIndex` 给出集起点，`playerEpisodeRange` 给出从集起点到首个 `endscenario`（不含）的半开区间；`seek(index)` 仍接收整章绝对下标。同章出现重复 label 时按 `endscenario` 分段计数定位，匹配不上或没有可用 label 时改走标题卡与分段兜底，往回找 `bg` 也不跨过上一集的 `endscenario`。播放器起播语音与 BGM 分段音轨时，失败和结束回调都会核对对应音轨是否仍是当前音轨，避免 seek、换曲或销毁后旧回调改动状态或重新拉起循环音。

## 第三方运行时

`/vendor/` 提供 Spine 与 Live2D 的浏览器运行时，由 `host/server/` 从 `vendor_root` 静态提供。`core.paths.default_vendor_root()` 按运行形态取目录：冻结态先找包内 `_MEIPASS/vendor`，再找当前工作目录的 `vendor/`；源码态先找 `LioVault/vendor/`，再找 `LioVault/` 同级的 `vendor/`。冻结 exe 与源码 zip 都内置 `vendor/`；源码仓库布局把它放在 `LioVault/` 同级，由 `tools/vendor_live2d.py` 生成 Live2D 部分，Spine 运行时按数据版本分开放：TSKX 的 4.0 骨架用 `vendor/spine/`，DOTABYSS 的 4.1 骨架用 `vendor/spine41/`。运行时缺失时页面按缺口处理，不回退到外网加载。
