/**
 * 插件列表解析与同源管理接口。纯逻辑层可注入 fetch，测试不依赖浏览器。
 */

const PLUGIN_SOURCES = new Set(["bundled", "installed", "dev"])
const PLUGIN_API_VERSION = 1
const MAX_PLUGIN_BYTES = 512 * 1024 * 1024

/**
 * 判断值是否为普通对象。
 * @param {unknown} value - 待判断值。
 * @returns {boolean} 普通对象时为 true。
 */
function isObject(value) {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value)
}

/**
 * 读取非空字符串并去掉首尾空白。
 * @param {unknown} value - 原始值。
 * @returns {string} 有效文本或空串。
 */
function text(value) {
  return typeof value === "string" ? value.trim() : ""
}

/**
 * 接受插件使用的三段数字版本号。
 * @param {unknown} value - 原始版本。
 * @returns {string|null} 有效版本或 null。
 */
function version(value) {
  const candidate = text(value)
  return /^\d+\.\d+\.\d+$/u.test(candidate) ? candidate : null
}

/**
 * 规范化插件条目；缺少 id 或结构错误时忽略该条目。
 * @param {unknown} raw - 原始条目。
 * @returns {object|null} 插件记录或 null。
 */
function normalizePlugin(raw) {
  if (!isObject(raw)) return null
  const id = text(raw.id)
  if (!id) return null
  const source = typeof raw.activeSource === "string" ? raw.activeSource.trim() : ""
  return {
    id,
    name: text(raw.name) || id,
    bundledVersion: raw.bundledVersion === null ? null : version(raw.bundledVersion),
    installedVersion: raw.installedVersion === null ? null : version(raw.installedVersion),
    activeVersion: raw.activeVersion === null ? null : version(raw.activeVersion),
    activeSource: PLUGIN_SOURCES.has(source) ? source : null,
    pendingRestart: raw.pendingRestart === true,
    note: text(raw.note) || null,
  }
}

/**
 * 把可展示的扫描错误统一成文本。
 * @param {unknown} raw - 错误项。
 * @returns {string} 错误文本或空串。
 */
function errorText(raw) {
  if (typeof raw === "string") return raw.trim()
  if (!isObject(raw)) return ""
  return text(raw.message) || text(raw.detail) || text(raw.error)
}

/**
 * 解析 `/api/plugins`。字段缺失或类型异常时回落到安全值，重复 id 只留第一条。
 * @param {unknown} doc - 服务端文档。
 * @returns {{local: boolean, appVersion: string|null, plugins: object[], errors: string[]}} 插件快照。
 */
export function parsePluginList(doc) {
  if (!isObject(doc)) {
    return { local: false, appVersion: null, plugins: [], errors: [], repository: null }
  }

  const source = Array.isArray(doc.plugins) ? doc.plugins : []
  const seen = new Set()
  const plugins = []
  for (const raw of source) {
    const plugin = normalizePlugin(raw)
    if (!plugin || seen.has(plugin.id)) continue
    seen.add(plugin.id)
    plugins.push(plugin)
  }

  const errors = Array.isArray(doc.errors)
    ? doc.errors.map(errorText).filter(Boolean)
    : typeof doc.errors === "string" && doc.errors.trim() ? [doc.errors.trim()] : []

  return {
    local: doc.local === true,
    appVersion: version(doc.appVersion),
    plugins,
    errors,
    repository: normalizeRepository(doc.repository),
  }
}

function normalizeRemoteVersion(raw) {
  if (!isObject(raw)) return null
  const pluginVersion = version(raw.version)
  const minAppVersion = version(raw.minAppVersion)
  const url = text(raw.url)
  const parsedUrl = (() => {
    try { return new URL(url) } catch { return null }
  })()
  const notes = raw.notes === undefined ? null : raw.notes
  const channel = raw.channel === undefined ? "stable" : raw.channel
  const yanked = raw.yanked === undefined ? false : raw.yanked
  const yankedReason = raw.yankedReason
  if (!pluginVersion || !Number.isSafeInteger(raw.apiVersion) || raw.apiVersion < 1 ||
      !minAppVersion || !parsedUrl || parsedUrl.protocol !== "https:" ||
      !parsedUrl.pathname.toLowerCase().endsWith(".zip") ||
      typeof raw.sha256 !== "string" || !/^[0-9a-f]{64}$/u.test(raw.sha256) ||
      !Number.isSafeInteger(raw.size) ||
      raw.size < 1 || raw.size > MAX_PLUGIN_BYTES || typeof raw.compatible !== "boolean" ||
      !(raw.reason === null || typeof raw.reason === "string") ||
      !(notes === null || typeof notes === "string") ||
      !["stable", "canary"].includes(channel) || typeof yanked !== "boolean" ||
      (yankedReason !== undefined && (typeof yankedReason !== "string" || !text(yankedReason)))) return null
  const record = {
    version: pluginVersion,
    apiVersion: raw.apiVersion,
    minAppVersion,
    url,
    sha256: raw.sha256,
    size: raw.size,
    notes,
    compatible: raw.compatible,
    reason: raw.reason,
    channel,
    yanked,
  }
  if (yankedReason !== undefined) record.yankedReason = text(yankedReason)
  return record
}

function normalizeRemoteVersions(raw, plugin) {
  if (!Array.isArray(raw) || raw.length === 0) return null
  const records = []
  const seen = new Set()
  for (const item of raw) {
    const record = normalizeRemoteVersion(item)
    if (!record || seen.has(record.version)) return null
    seen.add(record.version)
    records.push(record)
  }
  const top = records.find((record) => record.version === plugin.version)
  if (!top || top.channel !== "stable" || top.yanked) return null
  records.sort((left, right) => {
    const order = comparePluginVersions(right.version, left.version)
    return order === null ? 0 : order
  })
  return records
}

function normalizeRemotePlugin(raw) {
  if (!isObject(raw)) return null
  const id = text(raw.id)
  const pluginVersion = version(raw.version)
  const minAppVersion = version(raw.minAppVersion)
  const url = text(raw.url)
  const parsedUrl = (() => {
    try { return new URL(url) } catch { return null }
  })()
  const notes = raw.notes === undefined ? null : raw.notes
  const status = raw.status === undefined ? "released" : raw.status
  const statusNote = raw.statusNote
  const statusText = raw.statusText
  if (!/^[a-z][a-z0-9_-]*$/u.test(id) || !pluginVersion ||
      !Number.isSafeInteger(raw.apiVersion) || raw.apiVersion < 1 ||
      !minAppVersion || !parsedUrl || parsedUrl.protocol !== "https:" ||
      !parsedUrl.pathname.toLowerCase().endsWith(".zip") ||
      typeof raw.sha256 !== "string" || !/^[0-9a-f]{64}$/u.test(raw.sha256) ||
      !Number.isSafeInteger(raw.size) ||
      raw.size < 1 || raw.size > MAX_PLUGIN_BYTES || typeof raw.compatible !== "boolean" ||
      !(raw.reason === null || typeof raw.reason === "string") ||
      !(notes === null || typeof notes === "string") || !text(raw.name) ||
      !["released", "paused"].includes(status) ||
      (statusNote !== undefined && (typeof statusNote !== "string" || !text(statusNote))) ||
      (statusText !== undefined && (typeof statusText !== "string" || !text(statusText)))) return null
  const plugin = {
    id,
    name: text(raw.name),
    status,
    version: pluginVersion,
    apiVersion: raw.apiVersion,
    minAppVersion,
    url,
    sha256: raw.sha256,
    size: raw.size,
    notes,
    compatible: raw.compatible,
    reason: raw.reason,
  }
  if (statusNote !== undefined) plugin.statusNote = text(statusNote)
  if (statusText !== undefined) plugin.statusText = text(statusText)
  if (raw.versions !== undefined) {
    const versions = normalizeRemoteVersions(raw.versions, plugin)
    if (!versions) return null
    plugin.versions = versions
  }
  return plugin
}

function normalizeRepository(raw) {
  if (!isObject(raw)) return null
  const url = text(raw.url)
  const fetchedAt = raw.fetchedAt === null ? null : text(raw.fetchedAt)
  const error = raw.error === null ? null : text(raw.error)
  if (!/^https:\/\//iu.test(url) || typeof raw.stale !== "boolean" ||
      !(fetchedAt === null || (fetchedAt && Number.isFinite(Date.parse(fetchedAt)))) ||
      !(error === null || typeof raw.error === "string") || !Array.isArray(raw.plugins)) return null
  const plugins = []
  const seen = new Set()
  for (const item of raw.plugins) {
    const plugin = normalizeRemotePlugin(item)
    if (!plugin || seen.has(plugin.id)) return null
    seen.add(plugin.id)
    plugins.push(plugin)
  }
  return { url, fetchedAt, stale: raw.stale, error, plugins }
}

/**
 * 比较三段数字版本；输入不合法时返回 null。
 * @param {unknown} left - 左侧版本。
 * @param {unknown} right - 右侧版本。
 * @returns {-1|0|1|null} 比较结果或 null。
 */
export function comparePluginVersions(left, right) {
  const a = version(left)
  const b = version(right)
  if (!a || !b) return null
  const leftParts = a.split(".").map(Number)
  const rightParts = b.split(".").map(Number)
  if (leftParts.concat(rightParts).some((part) => !Number.isSafeInteger(part))) return null
  for (let index = 0; index < leftParts.length; index += 1) {
    if (leftParts[index] < rightParts[index]) return -1
    if (leftParts[index] > rightParts[index]) return 1
  }
  return 0
}

/**
 * 列出在线插件的可选版本；旧清单没有 `versions` 时退化为当前推荐版本。
 * @param {object|null} remote - 在线清单条目。
 * @returns {object[]} 版本记录，按版本号从高到低。
 */
export function remoteVersionOptions(remote) {
  if (!isObject(remote)) return []
  if (Array.isArray(remote.versions) && remote.versions.length > 0) return remote.versions
  return [remote]
}

/**
 * 决定在线插件的安装按钮状态。
 * @param {object|null} plugin - 本地插件状态；在线独有插件传 null。
 * @param {object|null} remote - 在线清单条目。
 * @param {object|null} [target] - 选定的版本记录；缺省用推荐版本。
 * @returns {{disabled?: boolean, label: string, reason?: string}|null} 按钮决策。
 */
export function remotePluginAction(plugin, remote, target = null) {
  if (!isObject(remote)) return null
  const chosen = isObject(target) ? target : remote
  const remoteVersion = version(chosen.version)
  if (!remoteVersion) return null
  if (remote.status === "paused") {
    return {
      disabled: true,
      label: text(remote.statusText) || "暂停发布",
      reason: text(remote.statusNote) || "该插件当前暂不可安装。",
    }
  }
  if (chosen.yanked === true) {
    return {
      disabled: true,
      label: "已撤回",
      reason: text(chosen.yankedReason) || "该版本已从插件仓库撤回。",
    }
  }
  if (chosen.compatible !== true) {
    const required = version(chosen.minAppVersion)
    const apiVersion = Number.isSafeInteger(chosen.apiVersion) ? chosen.apiVersion : null
    const reason = text(chosen.reason) || "此插件与当前主程序不兼容。"
    const label = apiVersion !== null && apiVersion !== PLUGIN_API_VERSION
      ? `需要支持插件 API ${apiVersion} 的主程序`
      : required ? `需要主程序 ${required}` : "主程序版本不兼容"
    return { disabled: true, label, reason }
  }
  if (plugin && plugin.activeSource === "dev") {
    return {
      disabled: true,
      label: "开发目录已加载",
      reason: "当前版本从开发目录加载；移除 --plugin-dir 后再安装发布版本。",
    }
  }
  const installed = plugin && version(plugin.installedVersion)
  const bundled = plugin && version(plugin.bundledVersion)
  if (installed && comparePluginVersions(remoteVersion, installed) === 0) {
    return {
      disabled: true,
      label: `已安装 v${remoteVersion}`,
      reason: "当前已安装该版本。",
    }
  }
  if (bundled && comparePluginVersions(remoteVersion, bundled) <= 0) {
    if (comparePluginVersions(remoteVersion, remote.version) === 0) {
      return { disabled: true, label: "已是最新", reason: "当前已是在线最新版本。" }
    }
    return {
      disabled: true,
      label: "低于内置版本",
      reason: `内置版本 v${bundled} 已不低于此版本，安装不会生效。`,
    }
  }
  const current = [installed, bundled].filter(Boolean).reduce((highest, candidate) => {
    if (!highest || comparePluginVersions(candidate, highest) === 1) return candidate
    return highest
  }, null)
  const flavor = chosen.channel === "canary" ? "测试版 " : " "
  if (!current) return { label: `安装${flavor}v${remoteVersion}` }
  if (comparePluginVersions(remoteVersion, current) > 0) {
    return { label: `更新到${flavor}v${remoteVersion}` }
  }
  if (comparePluginVersions(remoteVersion, current) < 0) {
    return { label: `回滚到${flavor}v${remoteVersion}` }
  }
  return { disabled: true, label: "已是最新", reason: "当前已是在线最新版本。" }
}

/**
 * 生成面板里的状态文案。
 * @param {unknown} raw - 插件记录。
 * @returns {string} 状态文本。
 */
export function pluginStatusText(raw) {
  if (!isObject(raw)) return "状态未知"
  const installed = version(raw.installedVersion)
  const active = version(raw.activeVersion)

  if (raw.pendingRestart === true && !installed && raw.activeSource === "installed") {
    return version(raw.bundledVersion)
      ? "已移除，等待恢复内置版本"
      : "已移除，等待停止加载"
  }
  if (raw.pendingRestart === true) return "等待重新载入"
  if (raw.activeSource === "dev") return "使用中（开发目录）"

  const versionOrder = comparePluginVersions(installed, raw.bundledVersion)
  if (installed && versionOrder === -1 && raw.activeSource === "bundled") {
    return "已安装但低于内置版本（未启用）"
  }
  if (active && raw.activeSource) return "使用中"
  if (installed) return "已安装，尚未生效"
  return active ? "当前版本未标明来源" : "未安装"
}

/**
 * 读取响应状态并把网络失败转换成中文兜底。
 * @param {string} url - 接口地址。
 * @param {object} options - fetch 参数。
 * @param {typeof fetch} fetchImpl - 注入的 fetch。
 * @returns {Promise<Response>} HTTP 响应。
 */
async function request(url, options, fetchImpl) {
  if (typeof fetchImpl !== "function") throw new Error("当前环境不支持网络请求。")
  let response
  try {
    response = await fetchImpl(url, options)
  } catch {
    throw new Error("连接服务失败，请确认服务仍在运行。")
  }
  if (!response || !Number.isInteger(response.status)) {
    throw new Error("插件接口响应缺少有效 HTTP 状态。")
  }
  return response
}

/**
 * 从纯文本错误响应提取原因。
 * @param {Response} response - HTTP 响应。
 * @param {string} label - 操作名称。
 * @returns {Promise<Error>} 可展示错误。
 */
async function responseError(response, label) {
  let detail = ""
  if (typeof response.text === "function") {
    try {
      detail = await response.text()
    } catch {
      detail = ""
    }
  }
  const message = String(detail).replace(/^\s*\d{3}\s+/u, "").trim()
  return new Error(message || label + "失败（HTTP " + response.status + "）。")
}

/**
 * 读取 JSON 成功响应。
 * @param {Response} response - HTTP 响应。
 * @param {string} label - 接口名。
 * @returns {Promise<any>} JSON 文档。
 */
async function responseJson(response, label) {
  if (typeof response.json !== "function") throw new Error(label + "响应格式不正确。")
  try {
    return await response.json()
  } catch {
    throw new Error(label + "响应格式不正确。")
  }
}

/**
 * 读取并解析插件列表。
 * @param {typeof fetch} [fetchImpl] - 可注入的 fetch。
 * @returns {Promise<object>} 规范化的插件列表。
 */
export async function fetchPlugins(fetchImpl = globalThis.fetch, refresh = false) {
  const response = await request(refresh ? "/api/plugins?refresh=1" : "/api/plugins", {
    method: "GET",
    cache: "no-store",
    credentials: "same-origin",
    headers: { Accept: "application/json" },
  }, fetchImpl)
  if (response.status < 200 || response.status >= 300) {
    throw await responseError(response, "插件列表读取")
  }
  return parsePluginList(await responseJson(response, "插件列表"))
}

function normalizePluginJob(raw) {
  if (!isObject(raw)) return null
  const id = text(raw.id)
  const pluginId = text(raw.pluginId)
  const pluginVersion = version(raw.version)
  const state = text(raw.state)
  const phase = text(raw.phase)
  const bytesDone = raw.bytesDone
  const bytesTotal = raw.bytesTotal
  const error = raw.error === null ? null : text(raw.error)
  const startedAt = text(raw.startedAt)
  const endedAt = raw.endedAt === null ? null : text(raw.endedAt)
  if (!id || !/^[a-z][a-z0-9_-]*$/u.test(pluginId) || !pluginVersion ||
      !["running", "done", "failed"].includes(state) ||
      !["checking", "downloading", "verifying", "installing", "publishing", "done", "failed"]
        .includes(phase) ||
      !Number.isSafeInteger(bytesDone) || bytesDone < 0 ||
      !(bytesTotal === null || (Number.isSafeInteger(bytesTotal) && bytesTotal >= 0)) ||
      !(raw.error === null || typeof raw.error === "string") || !startedAt ||
      !(endedAt === null || endedAt)) return null
  return {
    id, pluginId, version: pluginVersion, state, phase, bytesDone, bytesTotal,
    error, startedAt, endedAt,
  }
}

/**
 * 读取本机在线插件安装任务。
 * @param {typeof fetch} [fetchImpl] - 可注入的 fetch。
 * @returns {Promise<object[]>} 有效任务快照。
 */
export async function fetchPluginJobs(fetchImpl = globalThis.fetch) {
  const response = await request("/api/plugins/jobs", {
    method: "GET",
    cache: "no-store",
    credentials: "same-origin",
    headers: { Accept: "application/json" },
  }, fetchImpl)
  if (response.status < 200 || response.status >= 300) {
    throw await responseError(response, "插件安装任务读取")
  }
  const doc = await responseJson(response, "插件安装任务")
  if (!isObject(doc) || !Array.isArray(doc.jobs)) {
    throw new Error("插件安装任务响应格式不正确。")
  }
  return doc.jobs.map(normalizePluginJob).filter(Boolean)
}

/**
 * 打开本机插件包选择框；取消时返回空串。
 * @param {typeof fetch} [fetchImpl] - 可注入的 fetch。
 * @returns {Promise<string>} 所选 zip 路径或空串。
 */
export async function pickPluginPackage(fetchImpl = globalThis.fetch) {
  const response = await request("/api/plugins/pick", {
    method: "POST",
    credentials: "same-origin",
    headers: { Accept: "application/json", "Content-Type": "application/json" },
    body: "{}",
  }, fetchImpl)
  if (response.status < 200 || response.status >= 300) {
    throw await responseError(response, "选择插件包")
  }
  const doc = await responseJson(response, "选择插件包")
  if (!isObject(doc) || doc.ok !== true || typeof doc.path !== "string") {
    throw new Error("选择插件包响应格式不正确。")
  }
  return doc.path.trim()
}

/**
 * 安装已选插件包。
 * @param {string} path - 本机 zip 路径。
 * @param {typeof fetch} [fetchImpl] - 可注入的 fetch。
 * @returns {Promise<{ok: true, id: string, version: string, restartRequired: boolean}>} 安装结果。
 */
export async function installPlugin(path, fetchImpl = globalThis.fetch) {
  const packagePath = text(path)
  if (!packagePath) throw new Error("请选择插件包。")
  const response = await request("/api/plugins/install", {
    method: "POST",
    credentials: "same-origin",
    headers: { Accept: "application/json", "Content-Type": "application/json" },
    body: JSON.stringify({ path: packagePath }),
  }, fetchImpl)
  if (response.status < 200 || response.status >= 300) {
    throw await responseError(response, "安装插件")
  }
  return parseInstallResult(await responseJson(response, "安装插件"), "安装插件", "offline")
}

function parseInstallResult(doc, label, expectedSource) {
  const id = isObject(doc) ? text(doc.id) : ""
  const installedVersion = isObject(doc) ? version(doc.version) : null
  const source = isObject(doc) ? text(doc.source) : ""
  const keyId = isObject(doc) ? text(doc.keyId) : ""
  if (!isObject(doc) || doc.ok !== true || !id || !installedVersion ||
      !["offline", "repository"].includes(source) || !keyId ||
      (expectedSource && source !== expectedSource)) {
    throw new Error(label + "响应格式不正确。")
  }
  return {
    ok: true,
    id,
    version: installedVersion,
    restartRequired: doc.restartRequired === true,
    source,
    keyId,
  }
}

/**
 * 从在线仓库安装指定插件版本。
 * @param {string} id - 插件 id。
 * @param {string} pluginVersion - 插件版本。
 * @param {typeof fetch} [fetchImpl] - 可注入的 fetch。
 * @returns {Promise<{ok: true, job: object}>} 后台安装任务。
 */
export async function installRemotePlugin(id, pluginVersion, fetchImpl = globalThis.fetch) {
  const pluginId = text(id)
  const targetVersion = version(pluginVersion)
  if (!/^[a-z][a-z0-9_-]*$/u.test(pluginId) || !targetVersion) {
    throw new Error("插件 id 或版本格式无效。")
  }
  const response = await request("/api/plugins/install", {
    method: "POST",
    credentials: "same-origin",
    headers: { Accept: "application/json", "Content-Type": "application/json" },
    body: JSON.stringify({ id: pluginId, version: targetVersion }),
  }, fetchImpl)
  if (response.status !== 202) {
    throw await responseError(response, "安装插件")
  }
  const doc = await responseJson(response, "安装插件")
  const job = isObject(doc) ? normalizePluginJob(doc.job) : null
  if (!isObject(doc) || doc.ok !== true || !job ||
      job.pluginId !== pluginId || job.version !== targetVersion) {
    throw new Error("安装插件响应格式不正确。")
  }
  return { ok: true, job }
}

/**
 * 移除一个已安装插件。
 * @param {string} id - 插件 id。
 * @param {typeof fetch} [fetchImpl] - 可注入的 fetch。
 * @returns {Promise<{ok: true, id: string, restartRequired: boolean}>} 移除结果。
 */
export async function removePlugin(id, fetchImpl = globalThis.fetch) {
  const pluginId = text(id)
  if (!pluginId) throw new Error("缺少插件 id。")
  const response = await request("/api/plugins/remove", {
    method: "POST",
    credentials: "same-origin",
    headers: { Accept: "application/json", "Content-Type": "application/json" },
    body: JSON.stringify({ id: pluginId }),
  }, fetchImpl)
  if (response.status < 200 || response.status >= 300) {
    throw await responseError(response, "移除插件")
  }
  const doc = await responseJson(response, "移除插件")
  const removedId = isObject(doc) ? text(doc.id) : ""
  if (!isObject(doc) || doc.ok !== true || !removedId) {
    throw new Error("移除插件响应格式不正确。")
  }
  return { ok: true, id: removedId, restartRequired: doc.restartRequired === true }
}
