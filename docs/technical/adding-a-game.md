# 新增游戏

新增一款游戏时，后端注册、观看层首页卡片、游戏切换菜单与 Android 页面路由都由注册表驱动。剩下必须手写的是游戏模块、采集或导入流程、观看层页面与视觉资源。

游戏以插件形式接入。主程序不内置游戏，插件共用 `GameModule`、`game.json`、观看层目录与注册表，并用 `plugin.json` 声明版本与入口，可脱离主程序版本单独打包更新。已拆出的插件可作为参考，它们不在主程序的内置列表里。

## 1. 注册游戏

### 插件

插件在独立源码仓的 `<id>/plugin.json` 里声明 id、版本、入口与最低主程序版本，不需要改主程序的 `games/index.json`：

```json
{
  "schema": 1,
  "id": "example",
  "name": "示例游戏",
  "version": "0.1.0",
  "apiVersion": 1,
  "minAppVersion": "0.7.21",
  "entry": "games.example.module:MODULE",
  "game": "game.json"
}
```

字段、版本选择、签名与安装流程见[游戏插件](game-plugins.md)。用 `python -B tools/new_game_plugin.py --id example --name 示例游戏` 可以直接生成插件骨架。

### `<id>/game.json`

至少声明 `schema`、`id` 与 `name`：

```json
{
  "schema": 1,
  "id": "example",
  "name": "示例游戏"
}
```

`page` 与 `catalog` 都是可选段。`page` 描述游戏页的分区、主题与链接；页面目录与别名见[当前架构](architecture.md)的观看层静态资源一节，字段白名单见 `host/registry.py` 的 `_PAGE_FIELDS`、`_SECTION_FIELDS` 与 `_THEME_FIELDS`。`catalog` 描述首页卡片、应用列表与切换菜单，缺省值由 `host/registry.py` 补齐。

`catalog` 字段：

| 字段 | 类型 | 缺省 | 用途 |
| --- | --- | --- | --- |
| `title` | 非空字符串 | `name` | 卡片与菜单显示名 |
| `tagline` | 字符串，可为空 | 空串 | 卡片角标与菜单副标题 |
| `icon` | `app/assets/` 下的同源路径 | `app/assets/games/<id>/icon.png` | 卡片、应用列表与菜单图标 |
| `cover` | CSS class，`^[a-z][a-z0-9-]*$` | `cover-default` | 首页封面视觉 |
| `stats` | 恰好两个非空字符串 | `["剧情", "角色"]` | 卡片底部两个统计位 |
| `import` | 布尔 | `false` | 是否显示导入资源包入口 |
| `tag` | 非空字符串 | 不出现 | 应用列表里的额外标签 |
| `href` | 同源绝对路径 | `/<id>` | 卡片与菜单入口 |

`catalog` 写坏时，该游戏仍出现在注册表与首页，但带 `catalogError`，卡片退回缺省数据。`page` 写坏只影响游戏页，不影响卡片。

### `<id>/module.py`

实现 `GameModule` 的七个必选方法：`discover`、`parse_catalog`、`classify`、`plan_dependencies`、`convert`、`build_story`、`native_ui`。可选能力在 `core/module.py` 登记，注册表载入时会校验类型。

### `<id>/update_provider.py`

需要游戏资源更新时实现 `UpdateProvider`，字段契约见 `core/game_update_contract.py`。`provider` 只依赖该契约、标准库与自己的游戏代码，不反向导入 `host`。

## 2. 观看层页面

游戏页放在插件仓的 `viewer/app/games/<id>/`，至少包含 `index.html`、`page.js` 与 `page.css`。主题脚本、播放器与专属样式也放在该目录。品牌图放在插件仓的 `viewer/app/assets/games/<id>/`，按 `icon.*`、`logo.*`、`cover.*`、`hero-icon.*` 的约定取用，不要求四种齐全。页面引用 `/app/assets/games/<id>/...` 时，服务端优先解析该插件的观看层，主程序不再保存游戏专属素材。

首页不需要改 `viewer/index.html` 或 `viewer/app/home.js`。首页启动时读 `/registry.json`，为每个有效的 `catalog` 生成卡片；已有静态卡片按 `data-game-id` 识别。想让新游戏有专属封面，在 `catalog.cover` 指定 class，并在 `viewer/app/home.css` 的 `body.home-page` 下补对应样式。`viewer/app/games/<id>/` 里的页面样式不会进入首页。

游戏页的「切换游戏」菜单由 `viewer/app/core/game-switch.js` 渲染，只列 `/registry.json` 的 `installed` 里存在、且不是当前游戏的条目。菜单为空或注册表读取失败时整个切换入口隐藏。新增游戏不需要回改已有游戏页。

Android 的 `ViewerRoutes` 把任意单段路径 `/<id>`、`/<id>/`、`/<id>.html` 映射到 `app/games/<id>/index.html`。新增游戏不需要改 Kotlin 路由表，但页面必须真的打进 APK assets。

## 3. 采集与导入

采集与更新由插件实现，通用流水线在 `collector/`。游戏专属的清单解析、资源分类、采集 opener、下载清单刷新与更新任务通过 `module.py` 的可选能力声明，主程序不再按游戏 id 写分支。

资源包导入也走插件契约：`import_profile()` 返回 `core/library/import_profile.py` 的 `ImportProfile`，声明角色分类、剧情分组、包内必需文件与 `view_shards`；插件实现 `import_load`、`import_scan`、`import_select`、`import_derive`，需要读取旧代际派生文档时再实现 `import_local_docs`。主程序只负责包读取、路径安全、选择校验、文件复制与代际发布，分类与重建口径由插件决定。游戏页接入 `viewer/app/core/resource-import.js` 后即可使用。CLI 维护命令通过 `cli()` 返回 `core/cli_contract.py` 的 `CliHandlers` 声明，未提供的子命令走主程序通用实现。字段与调用顺序见[游戏插件](game-plugins.md)与[资源包导入](resource-import.md)。

资源类别沿用 `core/library/schema.py` 的约定。新增类别时先确认观看层、统计与导入选择都能识别，不要只在采集器里加字符串。

## 4. 文档

在插件仓的 `docs/game.md` 记录该游戏的资源格式、分类规则、解析边界与已知缺口，并在插件仓 README 加链接。

## 5. 验收

在 `LioVault` 目录依次运行：

```text
python -B -m pytest tests/core/test_registry.py tests/core/test_plugins.py tests/host/test_registry_page.py tests/host/test_registry_catalog.py tests/host/test_plugin_install.py tests/tools/test_plugin_tools.py -q
npm test
python -B tools/check_public_release.py
python -B tools/md_style_lint.py
```

按插件发布时再加构建与校验，`--source` 与 `--viewer` 指向插件仓：

```text
python -B tools/build_plugin.py --plugin <id> --source <repo>/<id> --viewer <repo>/viewer/app/games/<id>
python -B tools/verify_plugin.py --package local/plugin-packages/<id>-<版本>.zip
```

品牌素材默认从 `--viewer` 目录的相邻位置读取 `<repo>/viewer/app/assets/games/<id>/`；放在别处时用 `--assets` 显式指定。

再启动观看服务，确认：

1. `/registry.json` 里该游戏带 `id`、`name`、`catalog`，没有 `gameError`、`pageError`、`catalogError`。
2. 首页出现该游戏卡片，图标、名称、两个统计位与入口地址正确。
3. 安装该游戏后，其他游戏页的切换菜单出现该游戏；卸载后消失。
4. 直接打开 `/<id>`，页面与品牌资源都能加载。

Android 有可用 SDK 时再跑 `:app:testDebugUnitTest`，确认通用路由测试通过。

## 6. 必须手写与自动生成

必须手写：游戏模块、更新 provider（如果需要）、采集或导入流程、插件维护命令（如果需要）、游戏页 HTML 与脚本、游戏专属样式与品牌图、游戏文档。

自动生成：`/registry.json` 条目、首页卡片、应用列表图标与标签、游戏切换菜单、Android 页面别名。

这套分层不能做到纯配置接入。新增游戏仍有真实的解析、播放与视觉工作，注册表只消除清单式改动，避免每加一款游戏就回改所有已有游戏页。
