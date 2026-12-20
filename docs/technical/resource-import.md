# 资源包导入

资源包是维护者分发的完整游戏库树。用户拿到包后不必解压整包，也不必重新下载；导入器只复制勾选的角色、分类与剧情分组，合并进现有资源库，再发布一个新代际。任何声明 `import_profile` 与导入能力的插件都可以接入；主程序提供包读取、路径安全、文件复制、暂存校验与代际发布，选择口径和派生重建由插件决定。下面出现的具体游戏名只是当前插件的示例。

## 包格式

包根可以直接是游戏树，也可以外面多一层 `<game>/`。导入器向下最多找三层，要求同时存在代际索引与游戏自己的派生文档：

```
index/gNNNN.json
assets/**
```

插件通过 `import_profile` 的 `package_files` 声明包内必需文件；下表是当前已接入插件的示例：

| 示例插件 | 必需派生文档 | 说明 |
| --- | --- | --- |
| DOTABYSS | `derived/catalog.json` | 剧情程序在 `derived/stories/*.json`，立绘、语音、Live2D 与窗口文档按选中范围一并复制 |
| TSKX | `derived/book.json`、`derived/story.json` | `derived/titleband/spec.json` 与它声明的图片可选；有则复制 |
| Aoharu | `derived/catalog.json` | 索引必须包含 `text-master` 与 `text-gametext` 条目，否则导入后无法重建场景设定 |

`view/**` 与可选的 `liovault-package.json` 不参与导入。观看层分片是否重建由插件的 `view_shards` 决定：例如 DOTABYSS 按合并后的索引重新生成；TSKX 重建 `derived/view/{index,bookvoices,audio}.json`；Aoharu 的目录不从观看层分片读取。原始游戏 bundle 不在支持范围内，导入端不运行 UnityPy。

没有 `index/gNNNN.json` 的旧库（只拷了资源文件）也可以导入：包根按 `package_files` 定位，条目按可信度分层还原。先用本机活动索引的文件表把同路径文件挂回原条目，再用包内 `derived/view/index.json` 与 `derived/view/overlay.json` 的文件表补，剩下的交给插件的 `import_infer_entries(reader, files, local_index, local_docs)` 按命名规则推断；`files` 是 `{"path","bytes","sha256"}` 列表，主程序已读好摘要。无法归属的文件逐条记警告，不静默丢弃。无索引包必须配合本机已有代际，来源身份沿用本机活动代际；空库没有来源身份时拒绝导入。

ZIP 与已解压目录按同一套规则读取。ZIP 只读中央目录和选中成员，不会先解压整包；目录导入直接读文件，不复制、不移动源目录。

## 插件契约

主程序只在 `core/library/import_profile.py` 定义 `ImportProfile` 与选择结构，具体口径由插件提供：

- `import_profile()` 返回 `ImportProfile`，`game` 必须等于请求的游戏 id；分类、剧情分组、包内必需文件或 `view_shards` 不合法时按 `TypeError` 拒绝，不静默回退。
- `import_load(reader, package_index, package_catalog)` 读取包内派生文档；`import_scan(...)` 产出扫描结果；`import_select(...)` 把选择展开成索引条目与派生文件；`import_derive(...)` 重建该游戏的派生文档。
- `import_local_docs(library_root, game)` 可选，读取本地旧代际的派生文档；缺失时不合并旧目录。
- `view_shards` 决定发布后是否重建 `view/<kind>.json`；具体值由插件声明，例如 DOTABYSS 为 `true`，TSKX 与 Aoharu 为 `false`。

`scan_package` 与 `run_import_task` 都必须接收已解析的插件 `module`；主程序不再根据游戏 id 选择实现。缺少上述能力时返回「不支持资源包导入」或对应的能力缺失错误。

## 选择路径

导入弹窗保留可编辑的路径输入框，并提供「选择 ZIP」「选择文件夹」两个按钮。按钮调用 `POST /api/import/pick`，请求体是 `{"kind":"zip"}` 或 `{"kind":"directory"}`；接口只允许本机调用，返回 `{"ok":true,"path":"..."}`，用户取消时 `path` 为空串。选中后路径写回输入框并立即扫描，也可以继续手动修改路径。

## 扫描

`POST /api/import/scan` 只允许本机调用。请求体是 `{"game":"<id>","path":"..."}`。游戏插件必须声明 `import_profile`，包内还必须存在该插件要求的派生文档。响应包含包类型、代际、来源、条目数、目录统计、角色分类、剧情分组、界面素材可用性与警告。

下面按当前已接入的插件说明分类判定，只作示例；插件可以按自己的资源格式定义分类。

DOTABYSS 的分类判定：

| 分类 | 包内判定 |
| --- | --- |
| 立绘 | `roster.skins[].variants.G/X.key` 或 Live2D 模型 id 在包索引里 |
| 语音 | 包索引的 `voice` 组以 `outv_`、`hmn_`、`hmr_` 加角色九位立绘 id 开头 |
| 剧情 | 目录里该角色有 `hmn_`、`men_` 或 `hmr_` 剧情 |
| 仅 R18 | 目录里该角色有 `hmr_` 剧情 |

TSKX 的分类判定：

| 分类 | 包内判定 |
| --- | --- |
| 立绘 | 索引 `chara` 组含 `ch_`、`sd_` 或 `st_<单位号>`，或存在 `chara_<单位号>_2_1.png` 头像 |
| 语音 | 索引 `voice` 路径位于 `Sound/Voice/<单位号>/` 或 `Sound/Voice/ImportChara/<单位号>/` |
| 剧情 | `story.json` 的角色章节 `chapterAsset` 在索引 `story` 组里 |

TSKX 的角色单位来自 `book.json` 的 `units`（旧库曾有 305 条）。合并派生目录时，以有效的 `source.officialUnitIds` 限定资源覆盖。优先使用本机有效名单，本机没有有效名单时才回退包内名单。有效空数组表示当前无单位资源覆盖。收录还要求同号官方单位记录或角色剧情章；本机已有有效 `source.qualifiedUnitIds` 时，包内旧记录不能扩大该名单。单有头像、立绘、语音或社区名册记录不足以列为服装。剧情分组是 `main`（主线剧情）与 `event`（活动剧情），计数单位是「章」。资源包按章节整包分发，章节包含 R18 话与普通话，无法按集拆包，因此不提供「仅 R18」分类，也不支持界面素材。

Aoharu 的分类判定：

| 分类 | 包内判定 |
| --- | --- |
| 剧情 | `catalog.scenes` 里该角色有场景 |
| 卡片 | `catalog.cards` 里 `character` 等于该角色 |
| スチル | `catalog.photos` 里 `character` 等于该角色 |

Aoharu 的角色来自 `catalog.characters`，没有剧情分组，也没有界面素材。`character` 为 `null` 的スチル无法按角色选中，扫描会给出数量提示。

扫描响应里的 `storyGroups` 按插件返回：例如 DOTABYSS 为 `main` 与 `side`，TSKX 为 `main` 与 `event`，Aoharu 为空数组。TSKX 的分组项带 `unit` 字段，值为「章」；DOTABYSS 的分组项只有 `id`、`label` 与 `count`，没有 `unit`。角色 `stories` 是该角色的剧情数量，DOTABYSS 按剧情条数计，TSKX 按集数计，Aoharu 按场景数计。扫描会对比包来源与本地清单来源，版本不同只提示，不阻止导入。

## 导入事务

`POST /api/tasks` 接受 `action="import"`，任务参数包含游戏、包路径、`import_selection` 和可选的 `delete_package`。`import_selection` 的键固定为 `characters`、`story_groups`、`ui`。角色项的键固定为 `id` 与 `categories`；同一角色重复出现时分类取并集，剧情分组按游戏契约顺序去重。不支持界面素材的游戏只接受 `ui=false`。

各游戏允许的分类与分组：

| 游戏 | 角色分类 | 剧情分组 | 界面素材 |
| --- | --- | --- | --- |
| DOTABYSS | `sprites`、`voice`、`story`、`r18` | `main`、`side` | 支持 |
| TSKX | `sprites`、`voice`、`story` | `main`、`event` | 不支持 |
| Aoharu | `story`、`card`、`photo` | 无，必须空数组 | 不支持 |

DOTABYSS 的 `story` 会带入该角色的 `hmn_`、`men_` 与 `hmr_` 剧情，`r18` 只带 `hmr_`。TSKX 的角色 `story` 带入该单位的角色章节与章节引用素材，`main`、`event` 按章节整包带入。Aoharu 的 `story` 带入场景片段、场景封面与图标、场景语音；`card` 带入卡面原图与缩略图；`photo` 带入スチル原图与缩略图。

导入器按以下顺序执行：

1. 解析选择，按游戏展开成索引条目。DOTABYSS 从 `derived/stories/<key>.json` 的 `actors`、`resource_key`、`voice`、`audio`、`resource` 与 `model` 字段解析引用素材；`actors` 既可能是数组，也可能是按槽位命名的对象，两种形状都会展开，立绘场景与 Spine 依赖一并纳入。TSKX 按章节 `assets` 的 `bg/bgm/se/ui/cutin/still/chara/voice/bgvoice` 组展开；Aoharu 用目录里的文件路径反查索引条目。
2. 读取本地激活索引，保留原有条目；包中选中的同 key 条目覆盖本地条目，新条目按 key 排序追加。缺少依赖的条目改为 `complete=false`，并记录 `import-missing:<key>`。
3. 复制前先检查固定路径文件（不是 `assets/<kind>/<sha8>/<名>` 内容寻址形状的路径）。活树里的同路径文件已存在且字节数或 SHA-256 与包索引不同时，整条条目跳过并记「跳过冲突文件」警告，保留本地版本，其余条目继续导入；全部条目都冲突时报错并列出路径。内容寻址路径内容变了路径也会变，不做这项检查。
4. 逐文件复制剩余选中条目。复制时计算 SHA-256，与包索引记录不一致立即失败；目标已有同路径文件时只接受摘要与大小完全相同，否则拒绝覆盖。
5. 把选中的派生文件写入暂存目录，再按游戏重建派生文档。目录合并与裁剪只保留新代际真实存在的内容。
6. 重新生成观看层文档或分片，校验暂存文件，提交新代际索引，物化派生文件并切换 `manifest.json` 指针。发布后把增量观看清单（`derived/view/overlay.json`）的代际号跟到新代际，避免按需下载的 BGM、语音因代际不符被观看层整份丢弃。
7. 提交成功后，如果任务带 `delete_package=true` 且源是 ZIP，删除该 ZIP。目录导入不提供删除。

合并同 key 条目时，包内条目没有文件而本地已有文件，保留本地文件记录，不把本机可播放的 BGM、语音降级成空条目。

导入任务按阶段与文件上报进度。逐文件事件做节流，只在阶段切换、百分比变化或距上次通知达到时间间隔时发送，完成时强制上报 100%；导入结果、选择口径与文件校验不受节流影响。

任何一步失败都不会切换指针。已经复制进资产桶的孤立文件不参与新索引，后续由索引级回收清理。

## 派生重建

DOTABYSS 的 `catalog.json` 以包目录为基，与本地旧目录按剧情键、角色 id 合并，包条目优先。合并后按新代际实际内容过滤：

- 剧情要求索引里有该 key，且 `derived/stories/<key>.json` 存在；官方占位行（`catalog: true`，脚本还没下载）例外，保留下载入口，否则新角色会显示「没有剧情」且无法提交下载。
- 角色保留条件是有立绘、模型、语音或关联剧情；衣装只保留变体 key 在索引里的项，Live2D 与语音只保留派生文件存在的项。
- 剧情窗口文档只在文件存在时保留，否则 `ui` 为 `null`，播放层退回简化文本框。
- 重建的目录写入新代际号，`source` 与新索引一致，`source_mode` 沿用包目录的取值。包内派生文档与目录合并时复用的本地派生 JSON 都改写为新代际号与 `source`；播放层只按 `source`（`asset_version` 与 `catalog_hash`）比较内容身份，`generation` 仅校验是否为安全路径段。

TSKX 重建 `book.json`、`story.json` 与 `derived/view/` 三份文档。`book.json` 按官方单位证据保留可列入角色目录的单位，并重算角色与单位计数；图鉴语音按后缀复用其他单位一致名称，`vo_h`/`vo_z` 不进入图鉴列表，未知后缀明确标为未命名。有同号官方角色章节、本地还没有剧情的单位可保留最小记录；`story.json` 给这类单位留一条 `catalogOnly` 占位章，下载并编译后由下一次离线导入替换成真实分集。`story.json` 按最终索引里的章节裁剪主线、活动与角色剧情，重算集数与章数。标题卡规格与图片从包内复制，缺失时剧情标题卡退化为不显示。

Aoharu 重建唯一派生文档 `catalog.json`：

- 场景按最终索引里存在的片段、封面、图标与语音裁剪；一段片段都不剩的场景直接丢弃。
- 卡片与スチル至少保留一张图才写入目录，缺失的图与字节数置为 `null`。
- 角色只保留仍有场景、卡片或スチル的角色，`scene_count` 按保留后的场景数重算。
- 场景按角色重新编号 `archive_index` 与 `archive_total`，统计块按目录内容重算。
- 只导入卡片或スチル时，`scenes` 可以是空数组；观看层已接受这种目录。
- `text-master` 与 `text-gametext` 条目始终导入，`h_episode.csv` 缺失会让后续重建目录直接失败。

## 入口与限制

各游戏插件页的更新坞都有「导入资源包」入口，主页的入口在「已安装游戏」的应用行里，只对已安装游戏显示。游戏页不要求已经安装：未下载资源时坞内先给「下载游戏资源」，直接调用应用安装接口开始完整下载，同时保留导入按钮；`?import=1` 也能直接打开导入弹窗。导入弹窗里可以手动填写路径，也可以用本机文件对话框选择 ZIP 或解压目录。导入完成后任务面板会显示进度，重新打开游戏页即可读取新代际。

删除选项只对 ZIP 提供，默认不勾选。导入包是用户自己选择的本地文件，服务端只删除任务里记录的那一个 ZIP，不删除目录，也不清理同目录的其它文件。
