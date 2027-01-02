# 资源库格式

## 根目录

```text
<library-root>/
  library.json
  manifest.json
  <game>/
    index/<generation>.json
    assets/<kind>/<sha8>/<filename>
    story/
    view/
    viewer-ext/
    native-ui/
    overrides/
    derived/<derived-files>
    .next/<staged-derived-files>
  generations/<game>/<generation>/  # 旧布局，迁移完成前保留
  derived/<game>/<legacy-files>      # 旧版派生数据
```

`library.json` 是本机库身份标记。`manifest.json` 保存当前索引版本、游戏目录和索引文件路径。新布局的游戏目录是 `<game>/`，清单的 `path` 指向该目录，`index` 指向 `<game>/index/<generation>.json`。`generation` 保留为索引版本号，不再对应代际目录。旧清单仍可指向 `generations/<game>/<generation>/`。

清单条目可带 `metadata: true`，表示这是插件发布时的目录快照：索引与派生文档齐全，素材没有随包。快照代际的条目除随包头像外 `files` 为空、`complete` 为 `false`，`entry_count` 仍是目录条目总数。应用列表把这类游戏按「未安装」显示并提供下载资源入口，游戏页仍可打开；按需下载或资源包导入把素材合并进该代际后，清单切回普通代际。`metadata` 缺省为 `false`，旧清单不需要迁移。

资源文件写入 `<game>/assets/` 后保持不变。索引采用版本化文件名，每次发布新增一个索引。派生文件写入 `<game>/derived/`，发布暂存位于 `<game>/.next/`。

## 库位置

`library.json` 的 `library_id` 是库身份，库目录整体搬到新位置后保持不变。运行中的服务通过 `POST /api/library/migrate` 复制并校验到新目录，或通过 `POST /api/library/adopt` 接管一个已有库；成功后把新位置写入用户数据目录 `settings.json` 的 `libraryRoot`，在同一端口切到新库，不需要重启进程。迁移目标必须不存在或为空目录，不能落在当前库及其父子目录中，复制时拒绝链接与 reparse point。接管只校验库标记，不读取目标目录里的设置、任务或凭证。

`libraryRoot` 是存储流程的专属字段，`POST /api/settings` 不接受该键；查询当前库用 `GET /api/library/location`。库位置与命令行工具的对应关系见[开发与验证](development.md)。

## 版本

当前库格式版本是 `schema = 1`。观看层遇到未知版本必须报告不兼容，不能把不兼容库伪装成空库。

`index.json` 的条目包含资源 key、kind、分组、标签、源 bundle、依赖和导出文件。文件记录包含相对路径、角色、字节数和 SHA-256。写入阶段校验相对路径、重复 key、文件完整性和依赖闭包。一个条目可以有多份文件：首个文件决定条目在采集清单里的角色（也是条目标识用的角色），其余是同一资源键的附加文件，例如立绘的合成图与分层图；附加文件不会另起一条索引，避免同 key 重复。DOTABYSS 的 Spine 角色按同一模式收成单条：`kind` 与 `section` 都是 `spine`，首个文件角色为 `skel`，另带 `atlas` 与 `texture`；派生剧情用 `resource_key` 加 `spine: {skel, atlas, images}` 引用整组，不把 atlas 页图当成通用 `file`。

TSKX 的 `derived/book.json` 保持 `schema = 1`。当前完整官方主目录与声音目录给出有效覆盖时，`source.officialUnitIds` 保存资源编号名单，`source.qualifiedUnitIds` 保存有实装证据的单位号子集；空列表也是有效值。单位行的 `unitEvidence` 记录图鉴、客户端单位表或精确同号官方角色章来源；`characterId` 缺失时按单位号推导（7 位取第 3–5 位，8 位特殊号段取前 3 位），同一角色的不同服装因此共用角色号。图鉴语音只保留 `vo_c`，`vo_h`/`vo_z` 属于剧情语音。头像、立绘、语音等素材不会单独产生服装条目，剧情别名也不占一个单位号。没有当前有效覆盖时，完整重建会清除旧名单，不以名单缺失推断单位未实装。旧 `_roster_discovered` 行只代表社区发现记录，Viewer 不将其计入总览；`implementationStatus="not_in_catalog"` 仍仅作旧数据兼容。

下载清单的 `unitResourceIds` 是完整覆盖元数据，只在合并主目录与声音目录的全量字符串键扫描完成时写入，并与 `source_asset_version`、`catalog_hash` 同属该快照；空列表也是有效覆盖。它按精确资源路径识别剧情章、头像、角色立绘、静态立绘、剧情语音、图鉴语音、SD 资源，以及分类器确认的 cutin 与 anim 角色组；不从下载计划的条目子集或普通文本中的数字推断。字段缺失或格式无效表示没有当前有效覆盖；导入器不据此写 `not_in_catalog`。下载清单不提供角色名或服装称号，新增名称字段应来自按同一单位号核实的官方游戏资料。公告、Wiki、社区名册和称号快照均不回填。实装日期不写 `book.json`，观看层也不展示或按它排序；该字段只在需要登录态的官方图鉴接口里，CDN 的 Master 表没有。

下载清单的 `rules_version` 记录分类、条目投影与跳过规则版本。官方版本没变但规则版本落后时，刷新清单会重新解析目录并重投影条目；同版本下 `entries` 或 `skipped_keys` 变化也触发重写。旧清单没有这个字段时按落后处理。规则版本只在分类、投影字段或跳过行为变化时递增，DOTABYSS 当前为 3：Spine 键从 Windows 基础目录排除，改由公开 WebGL 补充目录 `14834` 提供。

DOTABYSS 的 `derived/catalog.json` 里，`roster` 行除主数据登记的 `skins`、`live2d` 与 `voice` 外，还带 `voiceGroups`：派生阶段按九位立绘 id 汇总官方 catalog 中的 `hmn_`、`hmr_`、`outv_` ACB 组。它是可下载语音组，不代表本机已经导出音频；`voice` 仍只描述本代实际可播放的图鉴语音。旧代际缺这个字段时观看层按空数组处理。

## 索引发布

采集器把资产写入游戏活树，把新索引写入 `<game>/index/<generation>.json`，再把派生文件暂存到 `<game>/.next/`。资产、索引和派生文件就位后，采集器原子切换 manifest 指针。旧索引及其引用资产按保留策略回收。旧格式库仍通过 `generations/<game>/<generation>/` 读取，直到迁移完成。

发布前校验按整树口径进行：写入端一次遍历游戏活树，登记普通文件的相对路径与字节数，并拒绝符号链接；条目文件只按这张表核对，派生暂存文件仍逐条核对。回收规划复用同一次资产扫描的结果核对保留索引引用，`apply_gc` 在采集写锁内直接执行刚生成的计划，不再重算。独立调用 `apply_gc` 时仍会重新规划并拒绝过期或被修改的计划。

设置页「清理残留资源」按独立规则手动清理，不改自动回收的对外语义。每个已登记游戏保留清单当前索引与编号低于当前索引的最近 3 个旧索引；更旧的索引、编号高于当前索引的失败提交孤儿索引，以及不被任何保留索引引用的 `assets/` 文件都进入清理计划。编号比较按数字进行，当前索引必须存在且索引身份与路径一致，保留索引引用的资产必须存在且字节数一致，否则该游戏拒绝清理。`derived/view/overlay.json` 条目引用的 `assets/` 文件始终保留，overlay 损坏或格式无效时拒绝清理。游戏内 `.next` 按事务标记恢复语义处理：标记的 `generation` 与 `index` 和当前清单匹配时物化，否则删除；身份匹配但事务内容无效时拒绝清理。库根 `.staging` 整树与已知命名的临时文件一并清理，游戏内临时文件匹配 `.<name>.<hex>.part`、`*.tmp` 与 `*.part-<hex>`，但不匹配保留索引引用的资产。未登记、非隐藏但含 `index`、`assets`、`.next`、`derived` 或 `view` 之一的顶层目录在清单存在且有效时视为孤儿游戏，其所有版本化索引、不被 overlay 引用的资产、`.next` 与临时文件可清理；清单缺失时不推断孤儿，清单损坏则扫描失败。所有删除目标必须是库根内不经过符号链接或重解析点的普通文件，执行在游戏采集锁内重新规划，完成后刷新统计缓存与库占用缓存。

重复采集是增量的：条目的 `source_bundles` 记录源 bundle 名与 SHA-256，新清单的对应值一致、旧条目完整、且文件在活树里存在且大小相符时，整条沿用，不下载、不解包、不重写。清单里有、包里确实没有的对象不参与比对，记为缺口并让条目不完整，不会让整轮导出失败。

旧派生目录迁移仍由 `migrate-library` 的默认模式处理。它识别 `derived/<game>/<generation>/` 和 `derived/<game>/view/<generation>/`，分别移入旧代际目录的 `derived/` 和 `derived/view/`。默认模式只打印计划；增加 `--apply` 才改动文件。目标已存在或旧目录含符号链接时，迁移拒绝执行。

旧代际转活树使用 `python -m collector.cli migrate-library --to-flat --library-root <library-root> --game <game>`。命令默认只打印计划。增加 `--apply` 才执行迁移；默认全量校验通过后才删除旧目录。增加 `--no-verify` 会跳过全量校验，并保留旧目录。

## 观看层索引

`<game>/index/<generation>.json` 是采集侧的完整账本，条目多、字段全。稳定 URL `/lib/derived/<game>/index.json` 按清单指向当前索引。观看层可以按需读取派生索引：

- `<game>/view/*.json`：按资源类别拆分的播放索引，播放层通过 `/api/games/<game>/view` 获取清单，再从 `/lib/derived/<game>/view/` 取对应分片。清单带 `?entryState=1` 时还会从激活代际索引读取来源身份 `sourceIdentity` 与不完整条目键 `incomplete`，供需要 `complete` 标记的页面还原条目状态；读取结果按代际在进程内缓存，不改变分片本身。
- `<game>/derived/view/index.json`：供 TSKX 主页使用的精简视觉索引，只保留观看层读取的 `key`、`kind`、`group`、`tags` 与文件的 `role`、`path`；`counts` 记录完整索引条目总数。剧情语音只保留 `counts.storyVoiceNames` 计数，页面按音频解析表查具体语音，不再重复列出十几万条主干名。
- `<game>/derived/view/bookvoices.json`：图鉴语音（`Sound/Voice/<单位>/`），按单位登记语音 ID 与落盘路径，角色详情打开时才取。
- `<game>/derived/view/audio.json`：全部语音的文件主干名与落盘路径，开始播放剧情时才取。
- `<game>/derived/view/availability.json`：目前只由 TSKX 生成，记录官方下载清单里每个单位可下载的 `sprite`、`cutin`、`anim`、`voice`、`story` 类别。它只说明官方是否提供，不代表本机已下载；文件缺失时观看层退回本机索引判断。字段与生成规则见 [TSKX 插件仓文档](https://github.com/Luo-Lio/liovault-plugin-tskx/blob/main/docs/game.md)。
- `<game>/derived/view/overlay.json`：按需下载的增量观看清单，带 `schema`、`game`、`generation`、`entries`，可选 `catalog`。条目字段与精简索引相同，同一 key 多次下载按文件路径合并，不覆盖先前导出的其它文件。`catalog` 是相对基础 `catalog.json` 的补丁：`stories` 按 `key`、`characters` 与 `roster` 按 `id`、`live2d` 按模型 id 合并，`ui` 整份替换；补丁只列有变化的行，条目引用的派生文档必须同时出现在 `entries` 或基础目录已存在。它不是 manifest 的一部分，不改变代际号；观看层在精简索引上按 key 覆盖并合并文件，再把补丁叠加到基础目录后统一校验，补丁损坏时退回基础目录。整代重建或全范围采集时删除；其余增量发布（包括官方资源版本变化、但旧条目仍并入新代际的更新）改写 `generation` 并保留补丁，不会因资源版本变化丢弃按需下载的条目；文件存在期间旧代际回收暂停，避免删除尚未进入基础索引的素材。

按需下载的素材直接写进活动游戏树，只登记在增量观看清单里；这些文件在下次整代重建时由正常采集重新纳入索引。

`<game>/overrides/` 存放观看层覆盖表，例如 TSKX 的第♥話副标题。它不走派生索引，服务端按 `/lib/<game>/overrides/` 原样提供，文件缺失时观看层按 404 处理。

旧库的观看索引可能位于 `generations/<game>/<generation>/view/` 或 `derived/<game>/view/<generation>/`。迁移后，新索引和播放分片分别位于 `<game>/index/` 与 `<game>/view/`，精简索引位于 `<game>/derived/view/`。

播放分片都带 `generation`。观看层校验清单和分片身份，身份不符时退回完整索引，不会把旧分片当成新索引。稳定 URL 不包含索引版本号；原始素材使用 `/lib/<game>/<asset-path>`，由服务端解析到当前游戏树。

派生索引只读版本化索引，不改写已发布的原始素材。采集器生成播放分片；TSKX 的 `derived/view` 四份文档（含 `availability.json`）在 `build_derived` 中随代际发布，正常下载或更新后不需要再单独跑工具。需要手工重建时用：

```text
cd LioVault
python -B -m tools.build_view_index --library-root <library-root>
```

手工重建后刷新页面即可；未生成时观看层退回该代际的完整索引。

TSKX 插件仓的 `tools/add_story.py` 与 `tools/import_offline.py` 会发布新代际或覆盖 `derived/book.json`、`derived/story.json`，但不会重建 `derived/view`。这两条命令跑完后要再执行同仓的 `tools/build_view_index.py`，否则观看层仍读上一代的精简索引与语音、音轨分片。判断是否落后看 `derived/view/index.json` 的 `generation` 是否等于 manifest 里该游戏的代际。

## HTTP 白名单

host 只提供以下库路径：

- `/lib/manifest.json`
- `/lib/derived/<game>/...`：当前索引和派生文件的稳定地址。
- `/lib/<game>/<asset-path>`：当前游戏树的原始素材稳定地址。
- `/lib/generations/<game>/<generation>/...`：旧式物理路径兼容入口，不由观看层构造。

稳定路径由当前清单解析到游戏活树。旧库的代际路径与旧版派生路径仍可读取。所有目标必须位于库根内，点文件、目录请求和路径穿越均拒绝。音频和视频支持单段 HTTP Range；JSON、观看层 HTML/CSS/JS 与 SVG 按客户端能力 gzip。观看层的 HTML、JS 与 CSS 带按内容生成的 `ETag`，并忽略 `If-Modified-Since`：升级后即使安装保留了旧的修改时间，只要内容变了就不会回 304；内容未变时浏览器用 `If-None-Match` 仍可拿到 304。图片、音频、视频等观看层媒体与内容寻址资产继续带 `Last-Modified`，按时间回 304；`no-store` 的库数据不返回验证器。
