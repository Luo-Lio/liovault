# 游戏插件

游戏插件让一款游戏连同它的 Python 模块、`game.json` 与观看层页面一起独立更新，主程序版本不需要跟着变。主程序不再内置游戏，也不预设游戏数量；插件从在线仓库安装，离线导入只作备用。开发时用 `--plugin-dir` 直接加载独立源码仓。

插件系统只接受官方签名。插件代码在主程序进程内执行，安装第三方签名的插件等同于信任该代码，不能把它当成沙箱。未打包的开发目录只用于本机自测，不属于发布入口。

## 目录布局

主程序发布树的 `games/` 只保留空清单 `index.json` 与 `__init__.py`，作为插件代码根的挂载点，不再放任何游戏包。

安装态插件放在 `<可写根>/plugins/<id>/`：

```text
<可写根>/plugins/<id>/
  plugin.json
  files.json
  files.json.sig
  game.json
  <id>/                # 安装后对应 games.<id> 包
  viewer/              # 可选，观看层根
```

可写根由 `core.paths.writable_root()` 决定：源码态是 `LioVault/` 的上一级仓库根，冻结态是启动 exe 时的当前目录；设置环境变量 `DSV_DATA_ROOT` 时改用它。插件不写进只读资源目录。

拆库后的插件源码仓按仓根组织，`--plugin-dir` 直接指向仓根：

```text
<repo>/
  <id>/plugin.json
  <id>/game.json
  <id>/                # Python 包，对应 games.<id>
  viewer/app/games/<id>/
  viewer/app/assets/games/<id>/
```

加载器扫描 `<repo>/<id>/plugin.json`，把仓根加入 `games.__path__`，并把 `<repo>/viewer` 作为观看层根。每款插件一个源码仓，仓内只放这一款插件。游戏页与品牌图都从插件观看层读取，`/app/assets/games/<id>/` 优先命中该插件的 `viewer/app/assets/games/<id>/`，主程序只保留通用兜底。

构建工具把插件源目录的 `__init__.py`、`module.py` 等文件收进安装包的 `<id>/` 下，包名保持 `games.<id>`，游戏模块内部的 `games.<id>.*` 绝对导入不需要改写。

## 目录快照

插件包可以在 `<id>/seed/` 携带发布时生成的目录快照，让用户装完插件就能看到角色、头像与剧情标题；素材仍按需下载或从资源包导入。

```text
seed/
  seed.json                # 代际身份、源身份与逐文件哈希
  index.json               # 裁剪后的代际索引
  derived/                 # 发布时的派生文档
  assets/icon/...          # 随包头像
  story/catalog.json       # 可选，TSKX 编译后的章节标题清单
  native-ui/...            # 可选，播放器读取的原生界面规格与贴图
  catalog/<文件名>.gz      # 可选，按需下载要绑定的官方 Addressables catalog
  download/index.json.gz   # 可选，官方下载清单
```

安装插件后，主程序把快照发布成 `metadata=true`、`complete=false` 的代际。索引条目除随包头像外 `files` 为空，不能当成已下载素材；应用列表把这种状态写成「目录已就绪 · 可按需下载」，主页与游戏页先给按需下载入口，整包下载改称「下载全部资源」。该游戏已有真实代际时不会覆盖；已有目录快照时按代际新旧比较，自带快照更新才替换，本地快照更新则保留。快照校验失败只让安装结果的 `seed` 字段带错误，插件本身仍可用。程序升级后启动时会为带快照的插件补发布一次。快照本身可能落后于官方：只有快照的游戏同样参与启动与定时后台检查，官方版本变化或快照清单陈旧时自动执行基础资料更新，以快照代际为基底合并并发布真实代际，先把新角色与新剧情刷进总览，素材仍按需下载，见[更新](updates.md)。

`catalog/` 下的文件不写入游戏树，安装时解压到 `data/cache/<game>/catalog/`，文件名保持下载清单里的 `catalog_file` / `supplement_catalog_file`。已有同名文件且内容一致时跳过，内容不一致时覆盖。DOTABYSS 的取包与导出必须持有与清单同源的 catalog；只带下载清单、不带 catalog 时，空库用户首次按需下载会报 catalog 缺失。`seed.json` 的 `catalogs` 数组记录每份文件的快照路径、目标文件名、字节数、SHA-256 与编码。

快照数据体积大，不提交插件源码仓，由各游戏插件仓的 `tools/build_seed.py` 从维护者本机完整库生成，构建签名包时随包打入。描述格式与校验规则见 `core/library/seed.py`，生成工具见 `tools/seed_pack.py`。发布前必须从当前活动库重新生成快照：快照目录通常被插件仓忽略，源码提交与远端历史不能证明包内快照是新的；构建工具的 `--require-seed` 只检查 `seed/seed.json` 是否存在，不校验代际是否过期。构建后对照 `seed.json` 与活动库 `manifest.json` 的代际、下载清单的资源版本，以及目录里的角色与剧情数量；带新角色的版本还要确认该角色有剧情行与可下载语音组。

快照发布后，按角色或单段剧情的下载属于局部采集。流水线会给声明了 `partial` 参数的 `build_derived(index, root, *, partial=True)` 传局部标记；插件应在上一代派生目录上合并，保留 seed 里已能播放的章节与其余目录，只把本次新下载且更完整的章节替换进来。首次安装与整代重建传 `False`，仍从头生成。没有声明该参数的插件维持旧签名，流水线按两参数调用。`build_derived` 还接受可选的 `chapters` 关键字：局部下载时流水线把本次选中的剧情键传进来，插件只重编译这些章节，其余章节由合并步骤沿用上一代程序；整代重建不传该参数，必须覆盖全部章节。

按需任务还会走增量观看清单：流水线只导出本次范围，写入 `<game>/derived/view/overlay.json`，不发布新代际。

插件有两种接入方式。TSKX 声明 `build_generation_artifacts`，流水线在写清单前调用它；函数接受 `chapters` 关键字时只传本次选中的章节，插件把对应的章节剧情程序放进返回映射的 `story/<章节>.json`。DOTABYSS 声明 `build_overlay_artifacts(index, root, *, chapters, previous_catalog)`，返回 `{"files": {相对路径: {"data": 字节, "role": 角色}}, "catalog": 目录补丁}`。流水线把 `files` 写到游戏树的 `derived/` 下并登记为增量条目，把 `catalog` 补丁存进 `overlay.json` 的 `catalog` 字段。补丁只带相对基础目录有变化的行，观看层启动时把它叠加到基础 `catalog.json` 上再统一校验。这样下载一章或一组语音只需编译本次内容，不需要重编整库剧情，也不需要额外重建目录。overlay 条目只保存路径与角色，字节数记 0、摘要留空；插件要按未知大小处理，不能拿 0 做完整性校验，否则上一轮按需下载的素材在下一轮增量目录里会变成不可用。

`files` 的条目可以带 `"replace": True`：目标路径已存在且内容不同时原地原子替换，而不是按普通固定路径拒绝覆盖。目录与剧情程序都引用同一路径的派生文档要用它，例如 DOTABYSS 的立绘场景；替换后所有引用同时拿到新内容。不声明时仍按摘要与大小判断，内容不同直接报冲突。

## 清单

`plugin.json` 是插件入口。主程序只认识 `schema: 1` 与 `apiVersion: 1`，多写字段按错误拒绝，避免拼写错误被静默忽略。

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `schema` | 是 | 固定为 `1` |
| `id` | 是 | 小写字母开头，只含小写字母、数字、下划线与连字符；同时是目录名与 `games.<id>` 包名 |
| `name` | 是 | 展示名称 |
| `version` | 是 | 三段数字版本号，例如 `1.0.0` |
| `apiVersion` | 是 | 插件加载 API 版本，当前为 `1` |
| `minAppVersion` | 是 | 允许运行该插件的最低主程序版本 |
| `entry` | 是 | 游戏模块入口，必须写成 `games.<id>.<模块>:<属性>` |
| `update` | 否 | 更新 provider 入口，规则同 `entry` |
| `game` | 否 | `game.json` 的相对路径，缺省 `game.json` |
| `viewer` | 否 | 观看层根的相对路径；构建工具在存在页面时写 `viewer` |

`entry` 与 `update` 只能指向本插件自己的 `games.<id>` 包。主程序不会根据清单加载包外的任意模块。

## 可选能力

七个必选方法之外的差异由入口对象上的可选能力声明，类型以 `core/module.py` 的 `OPTIONAL_CALLABLES`、`OPTIONAL_FLAGS`、`OPTIONAL_STRINGS` 与 `OPTIONAL_INTS` 为准；注册表载入时校验。缺失的能力由调用方回退到通用实现，但不允许主程序按游戏 id 猜测。

| 能力 | 类型 | 用途 |
| --- | --- | --- |
| `cli` | 可调用 | 返回 `core/cli_contract.py` 的 `CliHandlers`；`index`、`collect`、`update` 三个槽位可分别提供，未提供的子命令走主程序通用实现 |
| `import_profile` | 可调用 | 返回该游戏的 `ImportProfile`；声明角色分类、剧情分组、包内必需文件与 `view_shards` |
| `import_load` / `import_scan` / `import_select` / `import_derive` | 可调用 | 资源包读取、扫描、选择展开与派生重建；导入器负责包读取、复制、锁与代际发布 |
| `import_local_docs` | 可调用 | 可选；读取本地旧代际的派生文档，缺失时不合并旧目录 |
| `import_infer_entries` | 可调用 | 可选；无索引旧包中无法精确归属的文件按命名规则推断成条目，返回 `(条目, 警告)` |
| `expand_story_selection` | 可调用 | 把剧情批量选择展开成资源键 |
| `validate_delete_selection` | 可调用 | 校验角色整体与剧情单集删除选择；未提供时拒绝删除任务 |
| `plan_delete` | 可调用 | 按活动索引、派生目录和 overlay 生成 `keys`、`story_keys`、`character_ids`、`art_ids` 删除计划 |
| `filter_delete_artifacts` / `filter_delete_overlay` | 可调用 | 从重建派生文件与增量目录补丁中移除删除计划涉及的内容 |
| `build_derived` | 可调用 | 从代际索引生成派生目录；接受可选关键字 `partial` 时在上一代派生目录上合并，接受 `chapters` 时只重编译本次章节 |
| `build_generation_artifacts` | 可调用 | 采集时生成代际内派生文件；接受可选关键字 `chapters` 时，按需下载只处理本次章节 |
| `build_overlay_artifacts` | 可调用 | 增量观看清单模式下的模块产物：返回本次要补的派生文件与相对基础目录的补丁，文件条目可用 `replace` 原地刷新固定路径；优先于 `build_generation_artifacts` |
| `validate_update_selection` | 可调用 | 校验游戏专属的更新或批量选择 |
| `run_update_task` | 可调用 | 插件自己的更新任务 runner；例如 Aoharu 使用 |
| `collect_opener` / `refresh_download_manifest` | 可调用 | 采集用 opener 与官方下载清单刷新；清单刷新可接受可选 `fresh_install` 关键字，首次安装时跳过本机旧 catalog |
| `CDN` | 字符串 | 游戏默认 CDN；缺失时调用方要求显式地址 |
| `unit_resource_coverage` / `collect_module_update_task` | 布尔 | 启用单位资源覆盖；采集模块按更新任务语义运行 |

表里只列与插件接入关系最大的项；`fetch_bundle`、`export_bundle`、`build_collect_module`、`build_derived`、`fetch_snapshot`、`parse_catalogs`、`plan_for_keys`、`build_download_manifest`、`native_ui_assets`、`stream_bundles`、`asset_version` 与 `MANIFEST_RULES_VERSION` 等也在同一组集合里，缺省回退按 `core/module.py` 的说明处理。

`import_profile` 必须返回 `ImportProfile`，且 `game` 与请求的游戏 id 一致；字段结构不合法时抛 `TypeError`，不静默回退。`scan_package` 与 `run_import_task` 接收已解析的插件模块，不再按游戏 id 选择实现。具体导入流程见[资源包导入](resource-import.md)。

插件只有同时提供上述四项删除能力与 `build_derived` 时才支持选择性删除。主程序校验计划里的索引 key，并负责依赖闭包、同游戏锁、取消检查与新代际发布；插件按计划过滤自己的派生目录和 overlay。

## 版本选择

发布树没有内置游戏。同 id 同时出现开发目录与已安装插件时：

- `--plugin-dir` 加载的开发插件无条件优先，不比较版本。多个开发目录出现同一 id 时使用最后一个，并记录诊断。
- 没有开发插件时使用已安装插件。
- 如果 `games/<id>/` 里仍有插件目录（只用于本地调试，发布树没有），它作为回退参与版本比较：已安装版本更高或相同用已安装，已安装更低时用该目录版本并记录说明。

安装、移除与版本切换在应用内操作后立即重新选择实现：服务端清掉该游戏的模块缓存，让下一次导入按新目录解析；已经导入的旧模块对象仍按旧代码跑完当前任务。命令行改的是另一个进程，运行中的服务要重启后才会看到变化。

插件版本与主程序版本相互独立。主程序升级只要满足插件的 `minAppVersion`，插件不需要重新发布；主程序加载 API 变化时提升 `apiVersion`。

## 信任与校验

主程序发布树不带内置插件，所有插件都走签名校验。

可写目录里的插件必须通过以下检查，任何一项失败都不会加载，也不会进入注册表：

- `plugin.json` 字段、id、入口与 `minAppVersion` 合法。
- `files.json.sig` 是 `files.json` 原始字节的 Ed25519 签名，使用 `core/identity.py` 里的官方公钥。
- `files.json` 覆盖除它自己和签名文件之外的全部普通文件，每个文件带小写 SHA-256。
- 每个文件的实际 SHA-256 与清单一致；多出未声明文件、缺文件或链接都拒绝。
- `__pycache__` 与 `*.pyc` 是 Python 运行时产物，允许存在但不参与清单。

安装 zip 时还会单独检查路径：拒绝绝对路径、`..`、反斜杠、盘符、符号链接与 Windows junction、重复条目与越界路径；解压后总字节上限为 512 MiB，单文件上限为 128 MiB。

签名只证明包来自官方构建流程，不提供运行时隔离。插件拥有与主程序相同的文件、网络与进程权限。

## 在线仓库

主程序从 `core/identity.py` 的 `PLUGIN_INDEX_URL` 读取在线清单。插件内容与清单放在独立分发仓 `Luo-Lio/liovault-plugins`：

```text
https://github.com/Luo-Lio/liovault-plugins/releases/download/plugins/plugins.json
```

`PLUGIN_REPOSITORY` 指向该仓，程序更新仍使用主程序仓库。清单与签名 zip 一起放在分发仓的 `plugins` Release 资产。地址必须是 HTTPS，重定向到非 HTTPS 会被拒绝；读取失败时插件页按仓库不可用降级显示。

在线清单是 schema 1 JSON：

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `schema` | 是 | 固定为 `1` |
| `generatedAt` | 否 | 生成时间，UTC ISO 8601，供人阅读 |
| `keyId` | 否 | 必须与 `core/identity.py` 的 `PLUGIN_KEY_ID` 一致，防止错配仓库 |
| `plugins` | 是 | 插件记录数组，同一 id 只能出现一次 |

每条插件记录：

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `id` | 是 | 插件 id，与 `plugin.json` 一致 |
| `name` | 是 | 展示名称 |
| `version` | 是 | 推荐安装的三段数字版本号，必须出现在 `versions` 中，且不能是预发布或已撤回版本 |
| `apiVersion` | 是 | 正整数；与当前加载 API 不同的条目仍显示，但标记为不兼容 |
| `minAppVersion` | 是 | 最低主程序版本 |
| `url` | 是 | 签名 zip 的 HTTPS 地址，路径以 `.zip` 结尾 |
| `sha256` | 是 | zip 的 64 位小写 SHA-256 |
| `size` | 是 | zip 字节数，1 至 512 MiB |
| `notes` | 否 | 版本说明 |
| `status` | 否 | 发布状态，只用两个值：`released`（可下载）或 `paused`（不可下载），缺省按 `released` 处理 |
| `statusText` | 否 | 不可下载时的显示标签，如待发布、维护中；缺省显示「暂停发布」，仅用于展示 |
| `statusNote` | 否 | 不可下载原因说明，非空字符串，仅用于展示 |
| `versions` | 否 | 历史版本数组；缺省时按只有推荐版本的旧清单处理 |

顶层字段描述稳定通道的推荐版本，供默认安装和旧版客户端使用；顶层不能带 `channel`、`yanked` 或 `yankedReason`。`versions` 中每个版本记录：

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `version` | 是 | 三段数字版本号，同一插件内不得重复 |
| `apiVersion` | 是 | 该版本的插件 API 版本 |
| `minAppVersion` | 是 | 该版本要求的最低主程序版本 |
| `url` | 是 | 该版本签名 zip 的 HTTPS 地址 |
| `sha256` | 是 | 该版本 zip 的 64 位小写 SHA-256 |
| `size` | 是 | 该版本 zip 字节数 |
| `notes` | 否 | 该版本说明 |
| `channel` | 否 | `stable` 或 `canary`；缺省按 `stable` 处理 |
| `yanked` | 否 | 布尔值；为 `true` 时该版本已撤回，禁止新安装 |
| `yankedReason` | 否 | 撤回原因，非空字符串，仅用于展示 |

不可下载的条目仍列在在线仓库中，但不能安装、更新或回滚；已安装版本仍可移除。不可下载只用 `paused` 一个状态码，覆盖暂停发布、待发布、维护中各种情形，具体显示由 `statusText`（标签）与 `statusNote`（说明）自定义，缺省标签为「暂停发布」。`statusText` 是较新的可选字段，旧版客户端会忽略它并显示默认标签，不影响在线仓库读取，故待发布条目可以直接写入线上索引，其签名 zip 资产在正式发布前可以尚未上传，服务端在下载前即按状态拒绝。撤回只针对具体版本：同一插件的其他版本仍可安装，推荐版本本身不能是撤回版本。

清单上限 2 MiB，清单读取与插件包下载超时 5 秒。读取成功后内存缓存 5 分钟；网络失败时保留上次有效清单并标记 `stale`，失败结果缓存 30 秒，期间重复打开插件页不会再次等待联网。`GET /api/plugins?refresh=1` 强制刷新。

在线安装时，服务端按 `id` 与 `version` 在 `versions` 中找到记录，先检查该版本的 `apiVersion` 与 `minAppVersion`，再下载 zip、核对大小与 SHA-256、读取包根 `plugin.json` 确认 id 与版本，最后交给签名与逐文件哈希校验。任何一步失败都不会替换已安装目录。撤回版本在下载前直接拒绝；要求回滚时显式传入旧版本号即可。下载按 1 MiB 分块报告实际字节数，安装任务阶段包括检查、下载、校验、安装与发布；安装和签名校验仍由原安装器完成。

## 离线导入

离线导入与在线安装使用同一个安装器和同一把官方公钥，只接受插件仓库同源的签名包。入口是「设置 → 插件」里的「从本地 zip 安装」，请求体为 `{"path":"..."}`；不需要联网，也不会跳过签名、哈希或路径检查。接口返回 `source: "offline"` 与 `keyId`。

离线包是网络不可用时的备用路径，不是第二套信任规则。来源不明或未签名的 zip 会被拒绝。

## 开发目录

插件源码仓可以不打包、不签名，直接用 `--plugin-dir` 指向仓根：

```text
python -B -m collector.cli serve --library D:\library --plugin-dir D:\work\liovault-plugin-example
```

`index` 与 `collect` 子命令接受同一个 `--plugin-dir`，开发时可以直接用源码插件生成清单、采集资源：

```text
python -B -m collector.cli collect --game example --library D:\library --plugin-dir D:\work\liovault-plugin-example
```

参数可重复，每个目录按 `<id>/plugin.json` 发现一款插件。开发插件优先于同 id 的已安装版本，插件页把来源标为「开发目录」，并禁用在线安装与移除。加载器仍会校验清单、入口模块、`game.json` 与观看层目录，清单写错不会静默跳过。

开发插件只在本机自测使用。正式包由维护者签名，私钥不进入任何插件源码仓。

## 构建

在 `LioVault/` 目录执行：

```text
python -B tools/build_plugin.py --plugin dotabyss
```

默认输出到仓库根 `local/plugin-packages/<id>-<version>.zip`，使用 `local/keys/liovault-build-signing-ed25519.pem` 签名。私钥不在仓库内，构建机从安全位置取得；不要把私钥复制进发布树。正式发布构建加 `--require-seed`，包内缺 `<id>/seed/seed.json` 目录快照时直接失败不出包；暂未发布快照的插件不加这个开关。

发布游戏代码改动前先提高 `plugin.json` 的 `version`。同版本包可以覆盖安装，但只有更高版本才会被更新检查和用户视为新版本；版本号与主程序版本无关。

插件源在独立源码仓时，显式指定源目录与观看层目录：

```text
python -B tools/build_plugin.py --plugin example ^
  --source D:\work\liovault-plugin-example\example ^
  --viewer D:\work\liovault-plugin-example\viewer\app\games\example ^
  --out D:\work\dist
```

`--no-sign` 只用于开发期打包，不生成 `files.json.sig`；安装端默认拒绝这类包。构建工具会把 `plugin.json` 规范化后写入包内，并检查入口模块文件是否存在。

分发仓只放 `plugins.json` 与签名 zip。把 zip 收进同一目录后生成清单：

```text
python -B tools/build_plugin_index.py ^
  --dir D:\work\liovault-plugins\packages ^
  --base-url https://github.com/<owner>/liovault-plugins/releases/download/plugins ^
  --status-file D:\work\liovault-plugins\release-status.json
```

状态文件是按插件 id 索引的 JSON 对象。顶层写插件级 `status`（`released` 或 `paused`）、可选 `text`（不可下载时的显示标签）与可选 `note`（说明）；`versions` 按版本号写可选 `channel`（`stable` 或 `canary`）、`yanked` 与撤回原因 `note`：

```json
{
  "dotabyss": {
    "status": "released",
    "versions": {
      "1.0.2": {"channel": "canary", "note": "内测"},
      "1.0.1": {"yanked": true, "note": "启动崩溃"}
    }
  }
}
```

生成器把插件级说明写入在线清单的 `statusNote`，把版本级说明写入 `channel`、`yanked`、`yankedReason`。未指定 `--status-file` 时读取 `<dir>/release-status.json`（若存在），未列出的插件均按 `released` 生成，未列出的版本按 `stable`、未撤回生成。生成器保留目录内每个插件的全部版本，按版本号降序写入 `versions`；顶层推荐版本取最新的稳定且未撤回版本。若某个插件全部版本都是预发布或已撤回，构建直接失败，不生成无法默认安装的清单。不同版本的 zip 文件名不能重复，否则资产地址会互相覆盖；`--base-url` 必须是不带查询与片段的 HTTPS 地址，`url` 指向同一 Release 下的资产。

## 校验

发布前校验安装包：

```text
python -B tools/verify_plugin.py --package local/plugin-packages/dotabyss-1.0.0.zip
```

校验已解压的安装目录：

```text
python -B tools/verify_plugin.py --dir D:\LioVault\plugins\dotabyss
```

两者执行与安装端一致的清单、签名、哈希、路径与观看层检查。`--allow-unsigned` 只用于开发期的未签名目录，不要用于发布包。结果 JSON 里带 `seed` 字段报告包内是否带目录快照；正式发布前加 `--require-seed` 复验，缺 `<id>/seed/seed.json` 时校验失败，暂未发布快照的插件不加这个开关。

## 安装与移除

应用内的入口在「设置 → 插件」。首次启动没有游戏时，主页空态引导到这里。页面默认显示在线仓库里的推荐版本；有历史版本时出现版本选择框，可安装、更新或回滚到任一未撤回且兼容的版本，测试版会单独标注。在线安装由后台任务下载并校验摘要，再走签名安装器；插件行显示分块下载进度与检查、校验、安装、发布阶段。不同插件可以并行安装，同一插件同时只允许一个在线安装任务。任务失败保留后端错误并恢复操作按钮。离线导入选择本机签名 zip，保持同步请求；服务端先解压到临时目录，完成清单、签名与哈希校验，再整体替换 `plugins/<id>/`；任何一步失败都保留原插件目录。列表显示已安装版本、当前生效版本与来源（已安装或开发目录）。安装、更新、回滚或移除成功后服务端立即重新扫描插件并清掉该游戏的模块缓存，同时刷新游戏白名单与更新检查缓存；刷新浏览器页面就能使用新版本，不必重启程序。

插件页的写操作只对本机开放。已认证的局域网设备可以查看插件列表，但不能安装、移除或调用本机文件选择框。

安装与移除也可以走命令行。源码态：

```text
python -m collector.cli plugin list
python -m collector.cli plugin install D:\dist\dotabyss-1.0.0.zip
python -m collector.cli plugin remove dotabyss
```

冻结程序把 `python -m collector.cli` 换成 exe：

```text
liovault.exe plugin list
liovault.exe plugin install D:\dist\dotabyss-1.0.0.zip
liovault.exe plugin remove dotabyss
```

`plugin list` 列出已安装、开发插件与生效来源。`install` 默认拒绝同版本重装与降级，确需覆盖时加 `--force`。

移除只删除 `plugins/<id>/`，不动库数据、下载缓存与设置。应用内移除后服务立即重新扫描，该插件马上停止加载；命令行在独立进程里操作，运行中的服务要重启后才会看到变化。开发目录不会被移除命令删除。

### 插件管理接口

图形界面通过以下同源接口读写插件状态：

| 接口 | 用途 | 访问范围 |
| --- | --- | --- |
| `GET /api/plugins` | 已安装与开发插件，在线仓库快照、生效版本、生效来源与扫描错误 | 本机或已认证设备 |
| `GET /api/plugins?refresh=1` | 跳过 5 分钟缓存，强制刷新在线清单 | 本机或已认证设备 |
| `GET /api/plugins/jobs` | 查询在线安装任务及字节进度 | 仅本机 |
| `POST /api/plugins/pick` | 打开本机文件选择框，返回选中的 zip 路径 | 仅本机 |
| `POST /api/plugins/install` | 在线安装 `{"id":"...","version":"..."}` 返回 202 与任务快照；离线导入 `{"path":"..."}` 保持同步 | 仅本机 |
| `POST /api/plugins/remove` | 移除已安装插件，请求体为 `{"id":"..."}` | 仅本机 |

在线安装返回 `202 {"ok":true,"job":{...}}`，任务包含 `id`、`pluginId`、`version`、`state`、`phase`、`bytesDone`、`bytesTotal`、`error`、`startedAt` 与 `endedAt`；前端通过 `/api/plugins/jobs` 轮询。任务运行时同一插件再次安装返回 409；终态任务最多保留最近 20 条。后台发布阶段串行刷新插件注册表、游戏白名单、更新缓存与 seed。在线任务失败保留错误文本；任务完成后插件页刷新状态。离线安装与移除仍同步返回 `restartRequired: false`；服务端立即重新扫描插件、清掉该游戏的模块缓存，并刷新游戏白名单与更新检查缓存。若重新扫描后仍无法启用（例如清单不兼容），列表会把该插件标为等待重新载入，此时才需要重启程序。

## 新增插件

生成骨架：

```text
python -B tools/new_game_plugin.py --id example --name 示例游戏
```

生成内容先落在主仓 `games/example/` 与 `viewer/app/`，只用于本地调试；正式插件应把同样的结构移到独立仓 `<repo>/example/`、`<repo>/viewer/app/games/example/` 与 `<repo>/viewer/app/assets/games/example/`。

```text
games/example/plugin.json
games/example/game.json
games/example/__init__.py
games/example/module.py
viewer/app/games/example/index.html
viewer/app/games/example/page.css
viewer/app/games/example/page.js
```

生成器只写新文件，不覆盖已有目录。插件由 `plugin.json` 发现；主程序发布树不需要再往 `games/index.json` 登记。

接下来需要：

1. 在 `module.py` 实现 `GameModule` 的七个必选方法。`discover`、`parse_catalog`、`classify` 与 `plan_dependencies` 决定采集范围；`convert`、`build_story` 与 `native_ui` 可以暂时抛 `NotImplementedError`，但采集任务会失败。
2. 替换 `viewer/app/games/<id>/` 下的页面，按自己的数据与交互读取同源 API；不要直接连游戏服务器。
3. 需要资源包导入时，在 `module.py` 声明 `import_profile`，并实现 `import_load`、`import_scan`、`import_select`、`import_derive`；要读旧代际派生文档时再实现 `import_local_docs`。契约见 `core/library/import_profile.py` 与[资源包导入](resource-import.md)。
4. 需要游戏专属维护命令时声明 `cli`，返回 `core/cli_contract.py` 的 `CliHandlers`；未提供的子命令走主程序通用实现。
5. 需要更新 provider 时新增 `games/<id>/update_provider.py`，在 `plugin.json` 的 `update` 字段声明入口，契约见 `core/game_update_contract.py`。
6. 在插件仓的 `docs/game.md` 记录资源格式、分类规则与解析边界，并在插件仓 README 加链接。
7. 运行插件测试与相关游戏测试，再构建、校验、安装，确认 `/registry.json` 出现该游戏且页面可打开。

第三方开发可以在独立仓库里按 `<repo>/<id>/`、`<repo>/viewer/app/games/<id>/` 与 `<repo>/viewer/app/assets/games/<id>/` 的布局维护源文件，开发期用 `--plugin-dir` 直接加载，构建时用 `--source` 与 `--viewer` 指过来。品牌素材默认从游戏页目录的相邻位置发现，也可以显式传 `--assets`。发布包必须由官方私钥签名后才能进入安装流程。

## 当前范围

- 主程序发布树不内置游戏，`games/index.json` 为空，首次启动主页显示插件安装引导。
- 已拆出的插件各自维护独立源码仓，版本从 `1.0.0` 起，`minAppVersion` 为 `0.7.21`；本轮发布 TSKX 与 DOTABYSS `1.0.0`。
- 在线仓库、离线导入、`--plugin-dir` 开发加载、插件页与主页空态已实现。分发仓 `Luo-Lio/liovault-plugins` 已建立 `plugins` Release，主程序默认地址已切到该仓；在线安装与离线导入均已实测。Aoharu 本轮不发布，源码仓保留。
- 各插件的 Python 测试与观看层测试由各自插件仓承担；主仓只保留共享契约、启动链路与插件管理器测试。
- Android 客户端仍随主程序打包观看层，不读取桌面插件目录，暂不能安装游戏插件。
- 插件 id 不能覆盖主程序已有的非游戏模块。入口限制在 `games.<id>.*`，加载器不会执行清单里指向 `core`、`host` 或 `collector` 的对象。
