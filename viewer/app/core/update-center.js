/**
 * 更新相关的纯逻辑：解析 `/api/update/app` 与 `/api/update/games` 的响应、
 * 格式化体积与下载进度、判断安装与回滚入口是否可用。
 *
 * 这里不碰 DOM 也不发请求；页面装配在 `app/update-center.js`，Node 测试
 * 直接 import 本文件。坏文档一律回落到安全默认值，不抛异常，页面拿到
 * 的结果永远可以画。
 */

const APP_STATES = new Set([
  "idle", "checking", "available", "current",
  "downloading", "downloaded", "installing", "error",
])
const GAME_STATES = new Set([
  "available", "current", "unsupported", "unknown", "not-installed",
])
const DOWNLOAD_STATES = new Set(["none", "downloading", "downloaded", "failed"])

/** 体积无法确定时统一显示的文案。 */
export const SIZE_UNKNOWN = "体积未知"

/**
 * 判断值是不是普通对象（排除 null 与数组）。
 * @param {unknown} value - 待判断值。
 * @returns {boolean} 是普通对象时返回 true。
 */
function isObject(value) {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value)
}

/**
 * 读取去空白后的文本；其它类型一律当作缺省。
 * @param {unknown} value - 原始字段。
 * @returns {string} 去首尾空白后的文本，缺省为空串。
 */
function text(value) {
  return typeof value === "string" ? value.trim() : ""
}

/**
 * 读取原样文本，保留内部换行与空白；其它类型当作缺省。
 * @param {unknown} value - 原始字段。
 * @returns {string} 原文本，缺省为空串。
 */
function rawText(value) {
  return typeof value === "string" ? value : ""
}

/**
 * 读取非负整数；非法值返回 null，保留 0 与未知的区别。
 * @param {unknown} value - 原始字段。
 * @returns {number|null} 向下取整的非负整数，或 null。
 */
function nonNegativeInt(value) {
  return typeof value === "number" && Number.isFinite(value) && value >= 0
    ? Math.floor(value)
    : null
}

/**
 * 去掉定点小数末尾的零；整数原样返回。
 * @param {string} value - `toFixed` 的结果。
 * @returns {string} 去零后的文本。
 */
function trimZeros(value) {
  return value.includes(".") ? value.replace(/\.?0+$/u, "") : value
}

/**
 * 把字节数格式化成 B、KB、MB 或 GB。
 *
 * 1 GiB 及以上按 GB 显示：100 GB 以上取整，10 GB 以上留一位小数，
 * 其余留两位；不足 1 GiB 按 MB 显示，10 MB 以下留一位小数；不足 1 MB
 * 按 KB 显示。未知或负数字节返回「体积未知」，不抛异常。
 * @param {unknown} bytes - 字节数。
 * @returns {string} 形如 `8.4 MB`、`0 B`、`体积未知` 的文本。
 * 时间与空间均为 O(1)。
 */
export function formatBytes(bytes) {
  if (typeof bytes !== "number" || !Number.isFinite(bytes) || bytes < 0) return SIZE_UNKNOWN
  if (bytes < 1024) return Math.round(bytes) + " B"
  if (bytes < 1024 ** 2) return Math.max(1, Math.round(bytes / 1024)) + " KB"
  const mb = bytes / 1024 ** 2
  if (mb < 1024) {
    const value = mb >= 10 ? Math.round(mb) : Math.round(mb * 10) / 10
    return (bytes > 0 && value === 0 ? 1 : value) + " MB"
  }
  const gb = mb / 1024
  const digits = gb >= 100 ? 0 : gb >= 10 ? 1 : 2
  return trimZeros(gb.toFixed(digits)) + " GB"
}

/**
 * 规范化发布信息；版本号缺失时整条 release 视为不可用。
 * @param {unknown} raw - 接口里的 `release`。
 * @returns {object|null} 发布信息，或 null。
 */
function normalizeRelease(raw) {
  if (!isObject(raw)) return null
  const version = text(raw.version)
  if (!version) return null
  return {
    version,
    notes: rawText(raw.notes),
    publishedAt: text(raw.publishedAt) || null,
    destructive: raw.destructive === true,
    minVersion: text(raw.minVersion) || null,
    assetName: text(raw.assetName) || null,
    bytes: nonNegativeInt(raw.bytes),
    pageUrl: text(raw.pageUrl) || null,
  }
}

/**
 * 规范化下载进度。
 * @param {unknown} raw - 接口里的 `download`。
 * @returns {{state: string, done: number, total: number, error: string|null}}
 * 状态未知时回落为 `none`，负数进度回落为 0。
 */
function normalizeDownload(raw) {
  const source = isObject(raw) ? raw : {}
  return {
    state: DOWNLOAD_STATES.has(source.state) ? source.state : "none",
    done: nonNegativeInt(source.done) || 0,
    total: nonNegativeInt(source.total) || 0,
    error: text(source.error) || null,
  }
}

/**
 * 规范化备份信息；只有明确可用才保留。
 * @param {unknown} raw - 接口里的 `backup`。
 * @returns {{available: true, version: string|null, kind: string|null,
 *   path: string|null}|null} 可回滚的备份，或 null。
 */
function normalizeBackup(raw) {
  if (!isObject(raw) || raw.available !== true) return null
  return {
    available: true,
    version: text(raw.version) || null,
    kind: text(raw.kind) || null,
    path: text(raw.path) || null,
  }
}

/**
 * 规范化上一次安装/回滚结果。
 * @param {unknown} raw - 接口里的 `lastResult`。
 * @returns {object|null} 结果记录，模式不认识时为 null。
 */
function normalizeLastResult(raw) {
  if (!isObject(raw)) return null
  if (raw.mode !== "install" && raw.mode !== "rollback") return null
  return {
    ok: raw.ok === true,
    mode: raw.mode,
    version: text(raw.version) || null,
    message: rawText(raw.message),
    at: text(raw.at) || null,
  }
}

/**
 * 把版本号拆成数字段与预发布后缀。
 *
 * 接受 `0.7.23`、`v0.7.23` 与 `0.7.23-rc.1` 这类写法；缺少的段按 0
 * 处理，构建元数据忽略。无法识别时返回 null，由调用方按不可比较处理。
 * @param {unknown} value - 版本号。
 * @returns {{parts: number[], prerelease: string}|null} 拆好的版本，或 null。
 * 时间与空间均为 O(版本字符串长度)。
 */
function parseVersion(value) {
  const textValue = typeof value === "string" ? value.trim() : ""
  const match = /^[vV]?(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$/u
    .exec(textValue)
  if (!match) return null
  return {
    parts: [
      Number(match[1]),
      Number(match[2] || 0),
      Number(match[3] || 0),
    ],
    prerelease: match[4] || "",
  }
}

/**
 * 比较两个版本号。
 *
 * 数字段逐段比较；数字段相同时，没有预发布后缀的版本更高。任一版本
 * 无法识别时返回 0，调用方不会把坏数据当成更新。
 * @param {unknown} left - 左版本。
 * @param {unknown} right - 右版本。
 * @returns {number} 左低为 -1，相等或不可比较为 0，左高为 1。
 * 时间与空间均为 O(版本字符串长度)。
 */
export function compareVersions(left, right) {
  const a = parseVersion(left)
  const b = parseVersion(right)
  if (!a || !b) return 0
  for (let index = 0; index < 3; index += 1) {
    if (a.parts[index] !== b.parts[index]) {
      return a.parts[index] < b.parts[index] ? -1 : 1
    }
  }
  if (a.prerelease === b.prerelease) return 0
  if (!a.prerelease) return 1
  if (!b.prerelease) return -1
  return a.prerelease < b.prerelease ? -1 : 1
}

/**
 * 判断候选版本是否严格高于当前版本。
 * @param {unknown} candidate - 候选版本。
 * @param {unknown} current - 当前版本。
 * @returns {boolean} 候选更高时为 true；相等、更低或无法比较时为 false。
 * 时间与空间均为 O(版本字符串长度)。
 */
export function isNewerVersion(candidate, current) {
  return compareVersions(candidate, current) > 0
}

/**
 * 解析 `GET /api/update/app` 文档。
 *
 * 顶层不是对象、字段缺失或类型不对时逐项回落；状态不认识按 `idle`
 * 处理。返回结构可以直接交给页面渲染。
 * @param {unknown} doc - 接口返回的 JSON。
 * @returns {{enabled: boolean, repo: string, currentVersion: string,
 *   kind: string, installRoot: string, state: string, checkedAt: string|null,
 *   release: object|null, download: object, backup: object|null,
 *   lastResult: object|null, installStartedAt: string|null,
 *   error: string|null}} 规范化后的状态。
 * 时间 O(1)，空间 O(1)。
 */
export function parseAppUpdate(doc) {
  const source = isObject(doc) ? doc : {}
  return {
    enabled: source.enabled === true,
    repo: text(source.repo),
    currentVersion: text(source.currentVersion),
    kind: source.kind === "frozen" ? "frozen" : source.kind === "source" ? "source" : "",
    installRoot: text(source.installRoot),
    state: APP_STATES.has(source.state) ? source.state : "idle",
    checkedAt: text(source.checkedAt) || null,
    release: normalizeRelease(source.release),
    download: normalizeDownload(source.download),
    backup: normalizeBackup(source.backup),
    lastResult: normalizeLastResult(source.lastResult),
    installStartedAt: text(source.installStartedAt) || null,
    error: text(source.error) || null,
  }
}

/**
 * 解析 `GET /api/update/games` 文档。
 *
 * 缺 id 的条目直接丢弃，重复 id 只留第一条；状态不认识按 `unknown`
 * 处理。`rollbackAvailable` 优先读接口字段，其次读 `backup.available`；
 * 两者都没有时，已安装的游戏按可回滚处理，交给服务端在提交时裁决。
 * @param {unknown} doc - 接口返回的 JSON。
 * @returns {{games: object[], checkedAt: string|null}} 规范化后的列表。
 * 时间 O(n)，空间 O(n)，n 为条目数。
 */
export function parseGameUpdates(doc) {
  const source = isObject(doc) && Array.isArray(doc.games) ? doc.games : []
  const seen = new Set()
  const games = []
  for (const raw of source) {
    if (!isObject(raw)) continue
    const id = text(raw.id)
    if (!id || seen.has(id)) continue
    seen.add(id)
    const state = GAME_STATES.has(raw.state) ? raw.state : "unknown"
    const installed = raw.installed === true
    let rollbackAvailable = installed
    if (typeof raw.rollbackAvailable === "boolean") rollbackAvailable = raw.rollbackAvailable
    else if (typeof raw.canRollback === "boolean") rollbackAvailable = raw.canRollback
    else if (isObject(raw.backup)) rollbackAvailable = raw.backup.available === true
    const modes = []
    if (Array.isArray(raw.modes)) {
      const seenModes = new Set()
      for (const mode of raw.modes) {
        if (!isObject(mode)) continue
        const modeId = text(mode.id)
        if (modeId !== "light" && modeId !== "full") continue
        if (seenModes.has(modeId)) continue
        seenModes.add(modeId)
        modes.push({
          id: modeId,
          label: text(mode.label) || (modeId === "light" ? "基础资料" : "完整资源"),
          description: text(mode.description),
        })
      }
    }
    games.push({
      id,
      name: text(raw.name) || id,
      installed,
      state,
      currentVersion: text(raw.currentVersion),
      latestVersion: text(raw.latestVersion),
      title: text(raw.title),
      notes: rawText(raw.notes),
      destructive: raw.destructive === true,
      applyable: raw.applyable === true,
      sizeBytes: nonNegativeInt(raw.sizeBytes),
      sizeSource: text(raw.sizeSource) || null,
      reason: text(raw.reason) || null,
      rollbackAvailable,
      modes,
      manifestVersion: text(raw.manifestVersion),
      manifestStale: raw.manifestStale === true,
      canRefreshManifest: raw.canRefreshManifest === true,
      checkedAt: text(raw.checkedAt) || null,
    })
  }
  return {
    games,
    checkedAt: isObject(doc) ? text(doc.checkedAt) || null : null,
  }
}

/**
 * 计算下载百分比。
 * @param {unknown} doc - 规范化后的程序状态，或带 `download` 的原始文档。
 * @returns {number|null} 0–100 的整数；总量未知或为 0 时返回 null。
 * 时间与空间均为 O(1)。
 */
export function downloadPercent(doc) {
  if (!isObject(doc) || !isObject(doc.download)) return null
  const total = nonNegativeInt(doc.download.total)
  if (total === null || total <= 0) return null
  const done = nonNegativeInt(doc.download.done)
  if (done === null) return 0
  if (done >= total) return 100
  return Math.max(0, Math.min(100, Math.round((done / total) * 100)))
}

/**
 * 判断程序安装按钮是否可用。
 *
 * 只在本机、更新已下载、存在发布信息且发布版本高于当前版本时放行；
 * 同一版本、更低版本以及检查中、下载中与安装中一律不可用。
 * @param {unknown} doc - `parseAppUpdate` 的结果。
 * @param {unknown} local - 是否本机访问。
 * @returns {boolean} 可以安装时返回 true。
 */
export function canInstallApp(doc, local) {
  if (!isObject(doc) || local !== true || doc.enabled !== true) return false
  const release = doc.release
  if (!isObject(release) || !text(release.version)) return false
  if (!isNewerVersion(release.version, doc.currentVersion)) return false
  if (!isObject(doc.download) || doc.download.state !== "downloaded") return false
  return doc.state !== "installing" && doc.state !== "checking" && doc.state !== "downloading"
}

/**
 * 判断程序回滚入口是否可用。
 *
 * 回滚只在上次安装失败时提供：正常拿到新版本、已下载待安装、检查失败
 * 与已是最新都不该出现「回滚」这种带破坏性的后悔药。备份必须真实可用。
 * @param {unknown} doc - `parseAppUpdate` 的结果。
 * @returns {boolean} 备份可用且上次安装失败时返回 true。
 */
export function canRollbackApp(doc) {
  if (!isObject(doc) || !isObject(doc.backup) || doc.backup.available !== true) return false
  const result = doc.lastResult
  return isObject(result) && result.mode === "install" && result.ok !== true
}

/**
 * 生成回滚提示；不可回滚时返回空串。
 *
 * @param {unknown} doc - `parseAppUpdate` 的结果。
 * @returns {string} 形如「上次安装没有成功，可以回滚到 0.1.0」的文案。
 */
export function appRollbackNotice(doc) {
  if (!canRollbackApp(doc)) return ""
  const version = isObject(doc.backup) ? text(doc.backup.version) : ""
  return "上次安装没有成功，可以回滚到 " + (version || "上一版")
}

/**
 * 生成程序状态文案。
 * @param {unknown} doc - `parseAppUpdate` 的结果。
 * @returns {string} 中文状态。
 */
export function appStatusText(doc) {
  const state = isObject(doc) ? doc.state : "idle"
  switch (state) {
    case "checking": return "正在检查"
    case "available": return "有新版本"
    case "current": return "已是最新"
    case "downloading": return "正在下载"
    case "downloaded": return "已下载，待安装"
    case "installing": return "正在安装"
    case "error": return "检查失败"
    default: return "尚未检查"
  }
}

/**
 * 生成游戏状态文案。
 * @param {unknown} game - `parseGameUpdates` 里的一个条目。
 * @returns {string} 中文状态。
 */
export function gameStatusText(game) {
  const state = isObject(game) ? game.state : "unknown"
  switch (state) {
    case "available": return "有新版本"
    case "current": return "已是最新"
    case "unsupported": return "不支持更新"
    case "not-installed": return "资源未下载"
    default: return "无法确认"
  }
}

/**
 * 把发布说明拆成行，保留空行与行尾换行。
 *
 * 统一 `\r\n` 与 `\r`；空串或纯空白返回空数组。
 * @param {unknown} value - 发布说明文本。
 * @returns {string[]} 行数组，空行以空串表示。
 * 时间 O(n)，空间 O(n)。
 */
export function releaseNotesLines(value) {
  if (typeof value !== "string" || !value.trim()) return []
  return value.replace(/\r\n?/gu, "\n").split("\n")
}

/**
 * 生成游戏更新大小文案。
 *
 * 0 字节表示新版本只需切换清单，没有新增资源包；未知大小不猜数字。
 * @param {unknown} sizeBytes - 预计下载字节数，`null` 表示未知。
 * @returns {string} 面向用户的体积说明。
 */
export function gameSizeText(sizeBytes) {
  if (sizeBytes === null || sizeBytes === undefined) return "更新大小未知"
  if (sizeBytes === 0) return "无需下载新资源"
  return "预计下载 " + formatBytes(sizeBytes)
}

/**
 * 判断程序是否有待处理的新版本。
 *
 * 只认已经拿到 release、发布版本高于当前版本且状态属于待处理的状态；
 * 检查失败、已是最新、低版本与尚未检查都不亮顶栏徽标。
 * @param {unknown} doc - `parseAppUpdate` 的结果。
 * @returns {boolean} 有新版本或更新正在下载/安装时返回 true。
 */
export function hasPendingAppUpdate(doc) {
  if (!isObject(doc) || !isObject(doc.release)) return false
  if (!isNewerVersion(doc.release.version, doc.currentVersion)) return false
  return ["available", "downloading", "downloaded", "installing"].includes(doc.state)
}

/**
 * 判断是否可以用已下载的同版本包重新安装。
 *
 * 安装失败或程序文件损坏后，更新中心仍留着校验过的包；此时版本已与发布
 * 版本相同，普通的「安装」入口不会再出现，需要单独的修复入口。
 * @param {unknown} doc - `parseAppUpdate` 的结果。
 * @returns {boolean} 有同版本已下载包时返回 true。
 */
export function canReinstallApp(doc) {
  if (!isObject(doc) || !isObject(doc.release) || !isObject(doc.download)) return false
  const version = text(doc.release.version)
  const current = text(doc.currentVersion)
  if (!version || !current) return false
  if (compareVersions(version, current) !== 0) return false
  if (doc.download.state !== "downloaded") return false
  return doc.state !== "installing" && doc.state !== "downloading" && doc.state !== "checking"
}

/**
 * 计算更新主按钮的文案与动作。
 *
 * 未下载时是下载按钮；下载中、安装中禁用并显示进度；下载完成后同一位置
 * 换成安装按钮。同版本已下载时给「重新安装」。没有可用动作时返回 `none`，
 * 调用方应隐藏按钮。
 * @param {unknown} doc - `parseAppUpdate` 的结果。
 * @param {unknown} local - 是否本机访问。
 * @returns {{mode: string, label: string, disabled: boolean}} 按钮状态。
 */
export function appUpdateAction(doc, local) {
  if (isObject(doc) && canReinstallApp(doc)) {
    return {
      mode: "reinstall",
      label: "重新安装 " + text(doc.release.version),
      disabled: local !== true,
    }
  }
  if (!isObject(doc) || !hasPendingAppUpdate(doc)) {
    return { mode: "none", label: "", disabled: true }
  }
  const release = doc.release
  const version = text(release.version)
  if (doc.state === "installing") {
    return { mode: "installing", label: "正在安装…", disabled: true }
  }
  const downloading = doc.state === "downloading" || doc.download.state === "downloading"
  if (downloading) {
    const percent = downloadPercent(doc)
    return {
      mode: "downloading",
      label: percent === null ? "正在下载…" : "下载中 " + percent + "%",
      disabled: true,
    }
  }
  if (doc.download.state === "downloaded") {
    return {
      mode: "install",
      label: "安装 " + version,
      disabled: !canInstallApp(doc, local),
    }
  }
  return {
    mode: "download",
    label: doc.download.state === "failed" ? "重新下载" : "下载更新",
    disabled: doc.enabled !== true,
  }
}

/**
 * 判断游戏列表里是否有可应用的更新。
 * @param {unknown} doc - `parseGameUpdates` 的结果。
 * @returns {boolean} 至少一个游戏有可应用更新时返回 true。
 */
export function hasPendingGameUpdate(doc) {
  return isObject(doc) && Array.isArray(doc.games)
    && doc.games.some((game) => isObject(game)
      && game.state === "available" && game.applyable === true)
}

/**
 * 判断链接地址是否允许渲染成可点击链接。
 *
 * 只接受 http/https；`javascript:`、`data:` 与相对地址一律当作纯文本，
 * 避免把发布说明里的任意协议带进页面。
 * @param {string} href - 原始链接地址。
 * @returns {boolean} 可以安全点击时返回 true。
 */
function safeHref(href) {
  return typeof href === "string" && /^https?:\/\/[^\s]+$/iu.test(href)
}

/**
 * 找到成对标记的结束位置；没有成对标记时返回 -1。
 * @param {string} value - 整段文本。
 * @param {string} marker - 开始与结束相同的标记。
 * @param {number} start - 从该下标之后开始查找。
 * @returns {number} 结束标记下标，或 -1。
 */
function closingMarker(value, marker, start) {
  let index = value.indexOf(marker, start)
  while (index >= 0) {
    if (marker === "_" && index > 0 && /\w/u.test(value[index - 1])) {
      index = value.indexOf(marker, index + 1)
      continue
    }
    return index
  }
  return -1
}

/**
 * 把行内 Markdown 拆成可安全渲染的 token。
 *
 * 支持粗体、斜体、删除线、行内代码、链接、反斜杠转义与 `<https://…>`。
 * 未闭合的标记按普通文字处理；HTML 标签始终是文字，不会被当成标记。
 * @param {string} value - 行内文本。
 * @returns {Array<object>} token 列表。
 */
export function parseReleaseInline(value) {
  const textValue = typeof value === "string" ? value : ""
  const tokens = []
  let buffer = ""
  let index = 0

  const flush = () => {
    if (buffer) {
      tokens.push({ type: "text", text: buffer })
      buffer = ""
    }
  }

  while (index < textValue.length) {
    const char = textValue[index]

    if (char === "\\" && index + 1 < textValue.length) {
      buffer += textValue[index + 1]
      index += 2
      continue
    }

    if (char === "`") {
      const end = textValue.indexOf("`", index + 1)
      if (end > index) {
        flush()
        tokens.push({ type: "code", text: textValue.slice(index + 1, end) })
        index = end + 1
        continue
      }
    }

    if (char === "[") {
      const close = textValue.indexOf("](", index + 1)
      if (close > index) {
        const end = textValue.indexOf(")", close + 2)
        if (end > close) {
          const href = textValue.slice(close + 2, end).trim()
          if (safeHref(href)) {
            flush()
            tokens.push({
              type: "link",
              href,
              children: parseReleaseInline(textValue.slice(index + 1, close)),
            })
            index = end + 1
            continue
          }
        }
      }
    }

    if (char === "<") {
      const end = textValue.indexOf(">", index + 1)
      if (end > index) {
        const href = textValue.slice(index + 1, end).trim()
        if (safeHref(href)) {
          flush()
          tokens.push({
            type: "link",
            href,
            children: [{ type: "text", text: href }],
          })
          index = end + 1
          continue
        }
      }
    }

    const strongMarker = textValue.startsWith("**", index)
      ? "**"
      : textValue.startsWith("__", index) ? "__" : ""
    if (strongMarker) {
      const end = closingMarker(textValue, strongMarker, index + 2)
      if (end > index + 2) {
        flush()
        tokens.push({
          type: "strong",
          children: parseReleaseInline(textValue.slice(index + 2, end)),
        })
        index = end + 2
        continue
      }
    }

    if (textValue.startsWith("~~", index)) {
      const end = textValue.indexOf("~~", index + 2)
      if (end > index + 2) {
        flush()
        tokens.push({
          type: "strike",
          children: parseReleaseInline(textValue.slice(index + 2, end)),
        })
        index = end + 2
        continue
      }
    }

    if (char === "*" || char === "_") {
      if (char !== "_" || index === 0 || !/\w/u.test(textValue[index - 1])) {
        const end = closingMarker(textValue, char, index + 1)
        if (end > index + 1) {
          flush()
          tokens.push({
            type: "em",
            children: parseReleaseInline(textValue.slice(index + 1, end)),
          })
          index = end + 1
          continue
        }
      }
    }

    buffer += char
    index += 1
  }
  flush()
  return tokens
}

/**
 * 判断一行是否开启一个块级结构。
 * @param {string} line - 单行文本。
 * @returns {boolean} 是标题、列表、代码围栏、引用或分隔线时返回 true。
 */
function startsBlock(line) {
  return /^\s{0,3}#{1,6}\s+/u.test(line)
    || /^\s{0,3}(?:[-*+]|\d{1,3}[.)])\s+/u.test(line)
    || /^\s{0,3}(?:```|~~~)/u.test(line)
    || /^\s{0,3}>\s?/u.test(line)
    || /^\s{0,3}([-*_])(?:\s*\1){2,}\s*$/u.test(line)
}

/**
 * 解析发布说明里的 Markdown 子集，生成可安全渲染的块结构。
 *
 * 支持标题、段落、无序/有序列表、围栏代码块、引用与分隔线；行内结构见
 * :func:`parseReleaseInline`。不执行原始 HTML，不加载图片，链接只允许
 * http/https。空文本返回空数组。
 * @param {unknown} value - 发布说明。
 * @returns {Array<object>} 块列表。
 */
export function parseReleaseMarkdown(value) {
  if (typeof value !== "string" || !value.trim()) return []
  const lines = value.replace(/\r\n?/gu, "\n").split("\n")
  const blocks = []
  let index = 0

  while (index < lines.length) {
    const line = lines[index]
    if (!line.trim()) {
      index += 1
      continue
    }

    const fence = line.match(/^\s{0,3}(`{3,}|~{3,})\s*([\w.+-]*)\s*$/u)
    if (fence) {
      const marker = fence[1]
      const closing = new RegExp(
        "^\\s{0,3}" + marker[0].replace(/[.*+?^${}()|[\]\\]/gu, "\\$&")
          + "{" + marker.length + ",}\\s*$", "u"
      )
      const code = []
      index += 1
      while (index < lines.length && !closing.test(lines[index])) {
        code.push(lines[index])
        index += 1
      }
      if (index < lines.length) index += 1
      blocks.push({ type: "code", lang: fence[2] || "", text: code.join("\n") })
      continue
    }

    const heading = line.match(/^\s{0,3}(#{1,6})\s+(.*)$/u)
    if (heading) {
      blocks.push({
        type: "heading",
        level: heading[1].length,
        children: parseReleaseInline(heading[2].trim()),
      })
      index += 1
      continue
    }

    if (/^\s{0,3}([-*_])(?:\s*\1){2,}\s*$/u.test(line)) {
      blocks.push({ type: "rule" })
      index += 1
      continue
    }

    if (/^\s{0,3}>\s?/u.test(line)) {
      const quoted = []
      while (index < lines.length && /^\s{0,3}>\s?/u.test(lines[index])) {
        quoted.push(lines[index].replace(/^\s{0,3}>\s?/u, ""))
        index += 1
      }
      blocks.push({ type: "quote", blocks: parseReleaseMarkdown(quoted.join("\n")) })
      continue
    }

    const listItem = line.match(/^\s{0,3}([-*+]|\d{1,3}[.)])\s+(.*)$/u)
    if (listItem) {
      const ordered = /^\d/u.test(listItem[1])
      const items = []
      while (index < lines.length) {
        const item = lines[index].match(/^\s{0,3}([-*+]|\d{1,3}[.)])\s+(.*)$/u)
        if (!item || /^\d/u.test(item[1]) !== ordered) break
        items.push(parseReleaseInline(item[2]))
        index += 1
      }
      blocks.push({ type: "list", ordered, items })
      continue
    }

    const paragraph = [line.trim()]
    index += 1
    while (index < lines.length && lines[index].trim() && !startsBlock(lines[index])) {
      paragraph.push(lines[index].trim())
      index += 1
    }
    blocks.push({ type: "paragraph", children: parseReleaseInline(paragraph.join("\n")) })
  }

  return blocks
}
