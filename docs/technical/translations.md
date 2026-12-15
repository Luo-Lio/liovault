# 汉化与翻译源

观看层的游戏内容多为日文原文。社区汉化以「原文到译文」的词表形式发布，浏览器不能跨域直接读取翻译站点，因此由本机服务代为取回并缓存，插件只负责章节映射与页面替换。

## 数据源

当前允许的来源只有 `translation.lolida.best`（星騎士翻譯組的繁中项目）。地址必须是 HTTPS、不带用户名密码、使用默认端口，路径以 `/download/` 开头。新增来源时把主机加入 `host/translation_source.py` 的 `ALLOWED_HOSTS`，不要在请求里放开任意 URL。

译文仅供非商业使用，界面与文档保留来源与翻译组署名。

## 接口

```text
GET /api/translations/fetch?url=<encodeURIComponent(源地址)>
GET /api/translations/fetch?url=<源地址>&refresh=1
GET /api/translations/fetch?url=<源地址>&variant=hans
```

成功返回源站的 JSON 对象（原文到译文的字符串映射），响应头带 `Cache-Control: no-store`，缓存在服务端。`refresh=1` 跳过有效期，但仍发条件请求。`variant` 取 `hant`（缺省，原样）或 `hans`（简体），其它值返回 400。简体转换用 OpenCC 的 `tw2s` 配置，只转换译文值，原文键保持不动；依赖 `opencc-python-reimplemented`，在 `requirements-optional.txt` 里，缺失时返回 502 并说明原因。错误码：

| 状态 | 含义 |
| --- | --- |
| 400 | 缺少 `url`，地址不在白名单、协议或路径不合法，或 `variant` 不认识 |
| 405 | 不是 GET/HEAD |
| 502 | 上游网络失败、非 JSON 对象、超过大小上限、重定向到非白名单地址，或缺少简体转换依赖 |
| 503 | 本实例未装配翻译源 |

该接口只对本机开放，不加入 `REMOTE_API_PATHS`；局域网设备继续只能观看已有资源。

## 缓存

缓存位于 `<存储根>/data/translations/`，按源地址的 SHA-256 命名：

```text
<摘要>.json       译文对象
<摘要>.meta.json  url、fetchedAt、ETag、Last-Modified
```

TTL 为 24 小时，只用于触发后台校验。只要本地已有缓存，播放取词就立即返回缓存内容，不等待网络；缓存过期后在后台带 `If-None-Match` / `If-Modified-Since` 条件请求更新。同一源同时只运行一个后台校验，304 只刷新时间戳并沿用旧译文；后台请求失败会静默保留旧缓存。手动 `refresh=1` 仍同步强制请求，失败会返回错误；没有缓存时也必须同步取回。单份响应上限 16 MiB。

## 插件负责的部分

翻译源是通用能力，章节怎么对应、哪段文字替换由游戏插件决定。以 TSKX 为例：剧情 label `S-ch10010011-1` 对应组件 `ch10010011`，插件取回该组件词表后只替换台词与标题；说话人显示名可用 `tsk_name` / `tsk_subname` 翻译，但立绘、语音与回调匹配键保持原文。插件侧的开关、匹配规则与降级行为见该插件仓库的 `docs/game.md`。

当前只做精确匹配：词表里没有的原句保留日文。翻译源与库内文本版本不一致时会有一部分句子未命中，这是已知限制，不做模糊匹配以免替换错句。
