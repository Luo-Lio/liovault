/**
 * 控制面板的数据层：响应解析、格式化与可注入 fetch 的接口封装。
 *
 * 纯函数不触碰 DOM，浏览器装配放在 `app/pages/panel/page.js`；Node 测试只 import 本文件。
 */

const ACTIVE_STATES = new Set(["pending", "running"])

/** 访问密码的最小长度；后端同样按 6 位校验。 */
export const MIN_PASSWORD_LENGTH = 6

/**
 * 判断值是不是普通对象（排除 null 与数组）。
 * @param {unknown} value - 待判断值。
 * @returns {boolean} 是普通对象时返回 true。
 */
function isObject(value) {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value)
}

/**
 * 读取非空文本字段。
 * @param {unknown} value - 字段值。
 * @param {string} label - 错误信息里的字段名。
 * @returns {string} 原文本。
 * @throws {Error} 字段不是非空字符串时。
 */
function textField(value, label) {
  if (typeof value !== "string" || !value.trim()) throw new Error(label + " 必须是非空字符串")
  return value
}

/**
 * 读取非负整数字段。
 * @param {unknown} value - 字段值。
 * @param {string} label - 错误信息里的字段名。
 * @returns {number} 原整数。
 * @throws {Error} 字段不是非负整数时。
 */
function nonNegativeInteger(value, label) {
  if (!Number.isInteger(value) || value < 0) throw new Error(label + " 必须是非负整数")
  return value
}

/**
 * 把 HTTP 状态码翻成可读错误；404/503 单独说明，面板据此给空态。
 * @param {string} label - 接口名。
 * @param {number} status - HTTP 状态码。
 * @returns {Error} 带中文说明的错误。
 */
function httpError(label, status) {
  if (status === 404) return new Error(label + "接口不存在（HTTP 404）")
  if (status === 503) return new Error(label + "暂不可用（HTTP 503）")
  return new Error(label + "失败（HTTP " + status + "）")
}

/**
 * 发同源请求并解析 JSON；状态码先于解析检查。
 * @param {string} url - 请求地址。
 * @param {{fetchImpl?: typeof fetch, method?: string, body?: string, label: string}} options - 请求参数。
 * @returns {Promise<any>} 已解析的响应文档。
 * @throws {Error} 网络失败、HTTP 非 2xx、响应缺少状态或 json() 时。
 */
async function requestJson(url, { fetchImpl = globalThis.fetch, method = "GET", body, label } = {}) {
  const options = {
    method,
    credentials: "same-origin",
    headers: { Accept: "application/json" },
  }
  if (method === "GET") options.cache = "no-store"
  if (body !== undefined) {
    options.headers["Content-Type"] = "application/json"
    options.body = body
  }
  const response = await fetchImpl(url, options)
  if (!response || !Number.isInteger(response.status)) {
    throw new Error(label + "响应缺少有效 HTTP 状态")
  }
  if (response.status < 200 || response.status >= 300) throw httpError(label, response.status)
  if (typeof response.json !== "function") throw new Error(label + "响应缺少 json()")
  return response.json()
}

/**
 * 发带 cookie 的请求，并在失败时优先采用后端正文。
 *
 * 后端错误响应是纯文本「状态码 原因」，去掉状态码前缀才是给人看的句子；
 * 拿不到正文时才退回 {@link httpError} 的中文兜底。
 * @param {string} url - 请求地址。
 * @param {{fetchImpl?: typeof fetch, method?: string, body?: string, label: string}} options - 请求参数。
 * @returns {Promise<any>} 已解析的响应文档。
 * @throws {Error} 网络失败、HTTP 非 2xx、响应缺少状态或 json() 时。
 */
async function requestWithBody(url, { fetchImpl = globalThis.fetch, method = "GET", body, label } = {}) {
  const options = {
    method,
    credentials: "same-origin",
    headers: { Accept: "application/json" },
  }
  if (method === "GET") options.cache = "no-store"
  if (body !== undefined) {
    options.headers["Content-Type"] = "application/json"
    options.body = body
  }
  const response = await fetchImpl(url, options)
  if (!response || !Number.isInteger(response.status)) {
    throw new Error(label + "响应缺少有效 HTTP 状态")
  }
  if (response.status < 200 || response.status >= 300) {
    let detail = ""
    if (typeof response.text === "function") {
      try { detail = await response.text() } catch { detail = "" }
    }
    const message = String(detail).replace(/^\d{3}\s+/u, "").trim()
    throw new Error(message || httpError(label, response.status).message)
  }
  if (typeof response.json !== "function") throw new Error(label + "响应缺少 json()")
  return response.json()
}

/**
 * 校验 `GET /api/panel/info` 的响应。
 * @param {unknown} doc - 响应文档。
 * @returns {{schema: 1, local: boolean, port: number, lanEnabled: boolean, lanAddress: string,
 *   urls: string[], panelUrl: string, lanClients: number, startedAt: string,
 *   uptimeSeconds: number, version: string}} 面板信息。
 * @throws {Error} 缺字段、类型不符或 schema 不兼容时。
 */
export function parsePanelInfo(doc) {
  if (!isObject(doc)) throw new Error("面板信息必须是对象")
  if (doc.schema !== 1) throw new Error("面板信息格式不兼容: schema=" + doc.schema)
  if (typeof doc.local !== "boolean") throw new Error("local 必须是布尔值")
  if (!Number.isInteger(doc.port) || doc.port < 0 || doc.port > 65535) {
    throw new Error("port 必须是 0..65535 的整数")
  }
  if (typeof doc.lanEnabled !== "boolean") throw new Error("lanEnabled 必须是布尔值")
  const lanAddress = textField(doc.lanAddress, "lanAddress")
  if (!Array.isArray(doc.urls) || doc.urls.length === 0) throw new Error("urls 必须是非空数组")
  const urls = doc.urls.map((url, index) => textField(url, "urls[" + index + "]"))
  const panelUrl = textField(doc.panelUrl, "panelUrl")
  const lanClients = nonNegativeInteger(doc.lanClients, "lanClients")
  const startedAt = textField(doc.startedAt, "startedAt")
  if (typeof doc.uptimeSeconds !== "number" || !Number.isFinite(doc.uptimeSeconds) || doc.uptimeSeconds < 0) {
    throw new Error("uptimeSeconds 必须是非负数")
  }
  const version = textField(doc.version, "version")
  return {
    schema: 1,
    local: doc.local,
    port: doc.port,
    lanEnabled: doc.lanEnabled,
    lanAddress,
    urls,
    panelUrl,
    lanClients,
    startedAt,
    uptimeSeconds: doc.uptimeSeconds,
    version,
  }
}

/**
 * 校验 `GET /api/logs/tail` 的响应。
 * @param {unknown} doc - 响应文档。
 * @returns {{lines: string[], file: string}} 日志行与文件名；缺 file 时回退 `liovault.log`。
 * @throws {Error} lines 不是字符串数组时。
 */
export function parseLogTail(doc) {
  if (!isObject(doc)) throw new Error("日志响应必须是对象")
  if (!Array.isArray(doc.lines)) throw new Error("日志响应缺少 lines 数组")
  const lines = doc.lines.map((line, index) => {
    if (typeof line !== "string") throw new Error("lines[" + index + "] 必须是字符串")
    return line
  })
  const file = typeof doc.file === "string" && doc.file.trim() ? doc.file : "liovault.log"
  return { lines, file }
}

/**
 * 校验 `GET /api/auth/status` 的响应。
 * @param {unknown} doc - 响应文档。
 * @returns {{local: boolean, lan: boolean, authenticated: boolean,
 *   passwordSet: boolean, deviceCount: number}} 身份状态。
 * @throws {Error} 缺字段或类型不符时。
 */
export function parseAuthStatus(doc) {
  if (!isObject(doc)) throw new Error("身份状态必须是对象")
  for (const key of ["local", "lan", "authenticated", "passwordSet"]) {
    if (typeof doc[key] !== "boolean") throw new Error(key + " 必须是布尔值")
  }
  return {
    local: doc.local,
    lan: doc.lan,
    authenticated: doc.authenticated,
    passwordSet: doc.passwordSet,
    deviceCount: doc.deviceCount === undefined
      ? 0
      : nonNegativeInteger(doc.deviceCount, "deviceCount"),
  }
}

/**
 * 校验一条配对码记录。
 * @param {unknown} raw - `{code, expiresAt}`。
 * @param {string} label - 错误信息里的字段前缀。
 * @returns {{code: string, expiresAt: string}} 配对码与到期时间（ISO）。
 * @throws {Error} 字段缺失或到期时间无法解析时。
 */
function pairingRecord(raw, label) {
  if (!isObject(raw)) throw new Error(label + " 必须是对象")
  const code = textField(raw.code, label + ".code")
  const expiresAt = textField(raw.expiresAt, label + ".expiresAt")
  if (Number.isNaN(Date.parse(expiresAt))) throw new Error(label + ".expiresAt 必须是 ISO 时间")
  return { code, expiresAt }
}

/**
 * 校验 `GET /api/auth/pairing` 的响应；没有待用配对码时为 null。
 * @param {unknown} doc - 响应文档。
 * @returns {{code: string, expiresAt: string}|null} 配对码或 null。
 * @throws {Error} 形状不符时。
 */
export function parsePairing(doc) {
  if (!isObject(doc)) throw new Error("配对码响应必须是对象")
  if (doc.pairing === null || doc.pairing === undefined) return null
  return pairingRecord(doc.pairing, "pairing")
}

/**
 * 校验 `POST /api/auth/pairing` 的响应。
 * @param {unknown} doc - 响应文档。
 * @returns {{code: string, expiresAt: string}} 新配对码。
 * @throws {Error} 形状不符时。
 */
export function parsePairingCreated(doc) {
  return pairingRecord(doc, "配对码")
}

/**
 * 校验 `GET /api/auth/devices` 的响应。
 * @param {unknown} doc - 响应文档。
 * @returns {Array<{id: string, name: string, createdAt: string, lastUsedAt: string}>} 设备列表。
 * @throws {Error} devices 不是数组或条目缺 id/name 时。
 */
export function parseDevices(doc) {
  if (!isObject(doc) || !Array.isArray(doc.devices)) throw new Error("设备响应缺少 devices 数组")
  return doc.devices.map((raw, index) => {
    const label = "devices[" + index + "]"
    if (!isObject(raw)) throw new Error(label + " 必须是对象")
    return {
      id: textField(raw.id, label + ".id"),
      name: textField(raw.name, label + ".name"),
      createdAt: typeof raw.createdAt === "string" ? raw.createdAt : "",
      lastUsedAt: typeof raw.lastUsedAt === "string" && raw.lastUsedAt ? raw.lastUsedAt : "",
    }
  })
}

/**
 * 把秒数格式化成中文运行时长；取整到秒，最多显示两级单位。
 * @param {unknown} seconds - 运行秒数。
 * @returns {string} 如 `2 小时 14 分`；非法值返回 `—`。
 */
export function formatUptime(seconds) {
  if (typeof seconds !== "number" || !Number.isFinite(seconds) || seconds < 0) return "—"
  const total = Math.floor(seconds)
  const days = Math.floor(total / 86400)
  const hours = Math.floor((total % 86400) / 3600)
  const minutes = Math.floor((total % 3600) / 60)
  const secs = total % 60
  if (days > 0) return hours > 0 ? days + " 天 " + hours + " 小时" : days + " 天"
  if (hours > 0) return minutes > 0 ? hours + " 小时 " + minutes + " 分" : hours + " 小时"
  if (minutes > 0) return secs > 0 ? minutes + " 分 " + secs + " 秒" : minutes + " 分"
  return secs + " 秒"
}

/**
 * 把字节数格式化成便于扫读的占用；GB 以下也保留合适小数位。
 * @param {unknown} bytes - 字节数。
 * @returns {string} 如 `12.4 GB`；非法值返回 `—`。
 */
export function formatBytes(bytes) {
  if (typeof bytes !== "number" || !Number.isFinite(bytes) || bytes < 0) return "—"
  if (bytes < 1024) return Math.round(bytes) + " B"
  const units = ["KB", "MB", "GB", "TB"]
  let value = bytes / 1024
  let index = 0
  while (value >= 1024 && index < units.length - 1) {
    value /= 1024
    index += 1
  }
  const digits = value >= 100 ? 0 : value >= 10 ? 1 : 2
  return value.toFixed(digits) + " " + units[index]
}

/**
 * 按游戏把任务分成进行中与终态两组，终态只保留最近若干条。
 *
 * 分组顺序：有进行中任务的分组在前；同组内保持输入顺序。终态裁剪取输入
 * 顺序的末尾，因为服务端的任务历史按启动顺序追加。
 * @param {Array<object>} tasks - `/api/tasks` 的 tasks 数组。
 * @param {{nameOf?: (game: string) => string, terminalLimit?: number}} [options] - 名称映射与终态上限。
 * @returns {Array<{game: string, name: string, active: object[], terminal: object[]}>} 分组。
 * @throws {Error} tasks 不是数组、terminalLimit 非法或 nameOf 不是函数时。
 */
export function groupTasksForPanel(tasks, { nameOf = (game) => game, terminalLimit = 5 } = {}) {
  if (!Array.isArray(tasks)) throw new Error("任务列表必须是数组")
  if (!Number.isInteger(terminalLimit) || terminalLimit < 0) {
    throw new Error("terminalLimit 必须是非负整数")
  }
  if (typeof nameOf !== "function") throw new Error("nameOf 必须是函数")

  const groups = new Map()
  for (const task of tasks) {
    if (!isObject(task) || typeof task.game !== "string" || !task.game) continue
    if (typeof task.state !== "string" || !task.state) continue
    let group = groups.get(task.game)
    if (!group) {
      group = { game: task.game, name: "", active: [], terminal: [] }
      groups.set(task.game, group)
    }
    if (ACTIVE_STATES.has(task.state)) group.active.push(task)
    else group.terminal.push(task)
  }

  const list = Array.from(groups.values())
  for (const group of list) {
    group.name = String(nameOf(group.game) || group.game)
    if (terminalLimit === 0) group.terminal = []
    else if (group.terminal.length > terminalLimit) group.terminal = group.terminal.slice(-terminalLimit)
  }
  return list
    .filter((group) => group.active.length > 0)
    .concat(list.filter((group) => group.active.length === 0))
}

/**
 * 汇总 `/stats.json`：游戏数、条目数与占用字节。
 * @param {unknown} doc - 统计文档。
 * @returns {{games: number, entries: number, bytes: number}} 汇总值。
 * @throws {Error} 文档缺少 games 数组时。
 */
export function summarizeLibrary(doc) {
  if (!isObject(doc) || !Array.isArray(doc.games)) throw new Error("统计文档必须是带 games 数组的对象")
  let games = 0
  let entries = 0
  let bytes = 0
  for (const game of doc.games) {
    if (!isObject(game)) continue
    games += 1
    if (typeof game.entries === "number" && Number.isFinite(game.entries) && game.entries >= 0) {
      entries += game.entries
    }
    if (typeof game.bytes === "number" && Number.isFinite(game.bytes) && game.bytes >= 0) {
      bytes += game.bytes
    }
  }
  return { games, entries, bytes }
}

/**
 * 读取面板信息。
 * @param {{fetchImpl?: typeof fetch}} [options] - 可注入的 fetch。
 * @returns {Promise<object>} 已校验的面板信息。
 */
export async function fetchPanelInfo({ fetchImpl = globalThis.fetch } = {}) {
  return parsePanelInfo(await requestJson("/api/panel/info", { fetchImpl, label: "面板信息" }))
}

/**
 * 读取 Windows 防火墙放行状态。
 * @param {{fetchImpl?: typeof fetch}} [options] - 可注入的 fetch。
 * @returns {Promise<{supported: boolean, port: number, ruleName: string, ruleExists: boolean, admin: boolean}>} 状态文档。
 * @throws {Error} 接口失败或响应缺少 `ruleExists` 时。
 */
export async function fetchFirewallStatus({ fetchImpl = globalThis.fetch } = {}) {
  const doc = await requestJson("/api/panel/firewall", { fetchImpl, label: "防火墙状态" })
  if (!isObject(doc) || typeof doc.ruleExists !== "boolean") throw new Error("防火墙响应缺少 ruleExists")
  return doc
}

/**
 * 请求为当前端口添加防火墙放行规则；普通进程会弹出一次管理员授权。
 * @param {{fetchImpl?: typeof fetch}} [options] - 可注入的 fetch。
 * @returns {Promise<object>} 放行结果，含 `ok`、`message` 与状态字段。
 * @throws {Error} 接口失败或响应缺少 `ok` 时。
 */
export async function allowFirewallPort({ fetchImpl = globalThis.fetch } = {}) {
  const doc = await requestWithBody("/api/panel/firewall", {
    fetchImpl,
    method: "POST",
    body: "{}",
    label: "防火墙放行",
  })
  if (!isObject(doc) || typeof doc.ok !== "boolean") throw new Error("防火墙响应缺少 ok")
  return doc
}

/**
 * 读取服务日志尾部。
 * @param {{fetchImpl?: typeof fetch, limit?: number}} [options] - 可注入的 fetch 与行数。
 * @returns {Promise<{lines: string[], file: string}>} 日志行与文件名。
 */
export async function fetchLogTail({ fetchImpl = globalThis.fetch, limit = 200 } = {}) {
  if (!Number.isInteger(limit) || limit < 1 || limit > 1000) {
    throw new Error("limit 必须是 1..1000 的整数")
  }
  return parseLogTail(await requestJson("/api/logs/tail?limit=" + limit, { fetchImpl, label: "日志" }))
}

/**
 * 读取任务列表。
 * @param {{fetchImpl?: typeof fetch}} [options] - 可注入的 fetch。
 * @returns {Promise<object[]>} 任务快照数组。
 */
export async function fetchTasks({ fetchImpl = globalThis.fetch } = {}) {
  const doc = await requestJson("/api/tasks", { fetchImpl, label: "任务" })
  if (!isObject(doc) || !Array.isArray(doc.tasks)) throw new Error("任务响应缺少 tasks 数组")
  return doc.tasks
}

/**
 * 保存局域网开关；请求体只带 `lanEnabled`，不夹带其它设置字段。
 * @param {boolean} enabled - 新的开关状态。
 * @param {{fetchImpl?: typeof fetch}} [options] - 可注入的 fetch。
 * @returns {Promise<object>} 服务端返回的设置文档。
 * @throws {Error} 参数不是布尔值、接口失败或响应不是对象时。
 */
export async function saveLanEnabled(enabled, { fetchImpl = globalThis.fetch } = {}) {
  if (typeof enabled !== "boolean") throw new Error("lanEnabled 必须是布尔值")
  const doc = await requestWithBody("/api/settings", {
    fetchImpl,
    method: "POST",
    body: JSON.stringify({ lanEnabled: enabled }),
    label: "设置",
  })
  if (!isObject(doc)) throw new Error("设置响应必须是对象")
  return doc
}

/**
 * 读取设置文档（含代理模式与地址）。
 * @param {{fetchImpl?: typeof fetch}} [options] - 可注入的 fetch。
 * @returns {Promise<object>} 服务端返回的设置文档。
 */
export async function fetchSettings({ fetchImpl = globalThis.fetch } = {}) {
  const doc = await requestJson("/api/settings", { fetchImpl, label: "设置" })
  if (!isObject(doc)) throw new Error("设置响应必须是对象")
  return doc
}

/**
 * 保存更新代理设置；请求体只带 `proxyMode` 与 `proxyUrl`。
 * @param {string} proxyMode - `auto`、`manual` 或 `off`。
 * @param {string} proxyUrl - 手动代理地址；自动与直连时可为空。
 * @param {{fetchImpl?: typeof fetch}} [options] - 可注入的 fetch。
 * @returns {Promise<object>} 服务端返回的设置文档。
 * @throws {Error} 模式非法、接口失败或响应不是对象时。
 */
export async function saveProxySettings(proxyMode, proxyUrl, { fetchImpl = globalThis.fetch } = {}) {
  if (proxyMode !== "auto" && proxyMode !== "manual" && proxyMode !== "off") {
    throw new Error("proxyMode 必须是 auto、manual 或 off")
  }
  const doc = await requestWithBody("/api/settings", {
    fetchImpl,
    method: "POST",
    body: JSON.stringify({ proxyMode, proxyUrl: String(proxyUrl || "") }),
    label: "设置",
  })
  if (!isObject(doc)) throw new Error("设置响应必须是对象")
  return doc
}

/**
 * 读取身份状态：本机/局域网、是否已认证、是否设置密码与设备数。
 * @param {{fetchImpl?: typeof fetch}} [options] - 可注入的 fetch。
 * @returns {Promise<object>} 已校验的身份状态。
 */
export async function fetchAuthStatus({ fetchImpl = globalThis.fetch } = {}) {
  return parseAuthStatus(await requestWithBody("/api/auth/status", { fetchImpl, label: "身份状态" }))
}

/**
 * 设置或修改访问密码。
 * @param {string} password - 新密码，至少 {@link MIN_PASSWORD_LENGTH} 位。
 * @param {{fetchImpl?: typeof fetch}} [options] - 可注入的 fetch。
 * @returns {Promise<object>} 服务端响应文档。
 * @throws {Error} 密码过短、接口失败或响应不是对象时。
 */
export async function setAccessPassword(password, { fetchImpl = globalThis.fetch } = {}) {
  if (typeof password !== "string" || password.length < MIN_PASSWORD_LENGTH) {
    throw new Error("密码至少 " + MIN_PASSWORD_LENGTH + " 位")
  }
  const doc = await requestWithBody("/api/auth/password", {
    fetchImpl,
    method: "POST",
    body: JSON.stringify({ password }),
    label: "密码",
  })
  if (!isObject(doc)) throw new Error("密码响应必须是对象")
  return doc
}

/**
 * 读取当前待用的配对码。
 * @param {{fetchImpl?: typeof fetch}} [options] - 可注入的 fetch。
 * @returns {Promise<{code: string, expiresAt: string}|null>} 配对码；没有时为 null。
 */
export async function fetchPairing({ fetchImpl = globalThis.fetch } = {}) {
  return parsePairing(await requestWithBody("/api/auth/pairing", { fetchImpl, label: "配对码" }))
}

/**
 * 生成一次性配对码（替换未过期的旧码）。
 * @param {{fetchImpl?: typeof fetch, label?: string}} [options] - 可注入的 fetch 与设备名提示。
 * @returns {Promise<{code: string, expiresAt: string}>} 新配对码。
 */
export async function createPairing({ fetchImpl = globalThis.fetch, label: pairingLabel } = {}) {
  const body = typeof pairingLabel === "string" && pairingLabel.trim()
    ? JSON.stringify({ label: pairingLabel.trim() })
    : "{}"
  return parsePairingCreated(await requestWithBody("/api/auth/pairing", {
    fetchImpl,
    method: "POST",
    body,
    label: "配对码",
  }))
}

/**
 * 读取已配对设备。
 * @param {{fetchImpl?: typeof fetch}} [options] - 可注入的 fetch。
 * @returns {Promise<Array<object>>} 设备列表。
 */
export async function fetchDevices({ fetchImpl = globalThis.fetch } = {}) {
  return parseDevices(await requestWithBody("/api/auth/devices", { fetchImpl, label: "设备" }))
}

/**
 * 撤销一台已配对设备。
 * @param {string} deviceId - 设备 id。
 * @param {{fetchImpl?: typeof fetch}} [options] - 可注入的 fetch。
 * @returns {Promise<object>} 服务端响应文档。
 * @throws {Error} id 为空、接口失败或响应不是对象时。
 */
export async function revokeDevice(deviceId, { fetchImpl = globalThis.fetch } = {}) {
  if (typeof deviceId !== "string" || !deviceId) throw new Error("设备 id 必须是非空字符串")
  const doc = await requestWithBody(
    "/api/auth/devices/" + encodeURIComponent(deviceId) + "/revoke",
    { fetchImpl, method: "POST", label: "撤销设备" },
  )
  if (!isObject(doc)) throw new Error("撤销设备响应必须是对象")
  return doc
}

/**
 * 退出当前会话。
 * @param {{fetchImpl?: typeof fetch}} [options] - 可注入的 fetch。
 * @returns {Promise<object>} 服务端响应文档。
 */
export async function logoutSession({ fetchImpl = globalThis.fetch } = {}) {
  const doc = await requestWithBody("/api/auth/logout", {
    fetchImpl,
    method: "POST",
    label: "退出登录",
  })
  if (!isObject(doc)) throw new Error("退出登录响应必须是对象")
  return doc
}

/**
 * 下载诊断包；校验响应确实是 zip，并取出服务端给的文件名。
 * @param {{fetchImpl?: typeof fetch}} [options] - 可注入的 fetch。
 * @returns {Promise<{blob: Blob, filename: string}>} 诊断包与建议文件名。
 * @throws {Error} 接口失败、Content-Type 不是 zip、blob 为空时。
 */
export async function downloadDiagnostics({ fetchImpl = globalThis.fetch } = {}) {
  const response = await fetchImpl("/api/diagnostics", { method: "POST", credentials: "same-origin" })
  if (!response || !Number.isInteger(response.status)) {
    throw new Error("诊断包响应缺少有效 HTTP 状态")
  }
  if (response.status < 200 || response.status >= 300) throw httpError("诊断包", response.status)

  const headers = response.headers
  const header = (name) => (headers && typeof headers.get === "function" ? headers.get(name) || "" : "")
  if (!/^application\/zip(?:\s*;|$)/i.test(header("Content-Type"))) {
    throw new Error("诊断包响应不是 zip")
  }
  if (typeof response.blob !== "function") throw new Error("诊断包响应缺少 blob()")
  const blob = await response.blob()
  if (!blob || typeof blob.size !== "number" || blob.size <= 0) throw new Error("诊断包为空")

  let filename = "liovault-diagnostics.zip"
  const disposition = header("Content-Disposition")
  const match = /filename\s*=\s*"([^"]+)"/i.exec(disposition) || /filename\s*=\s*([^;]+)/i.exec(disposition)
  if (match) filename = match[1].trim()
  return { blob, filename }
}

/**
 * 读取单个任务的时间线日志。
 * @param {string} taskId - 任务 id。
 * @param {{fetchImpl?: typeof fetch}} [options] - 可注入的 fetch。
 * @returns {Promise<string[]>} 日志行。
 * @throws {Error} id 为空、接口失败或响应形状不符时。
 */
export async function fetchTaskLog(taskId, { fetchImpl = globalThis.fetch } = {}) {
  if (typeof taskId !== "string" || !taskId) throw new Error("任务 id 必须是非空字符串")
  const doc = await requestJson("/api/tasks/" + encodeURIComponent(taskId) + "/log", {
    fetchImpl,
    label: "任务日志",
  })
  if (!isObject(doc) || !Array.isArray(doc.lines)) throw new Error("任务日志响应缺少 lines 数组")
  return doc.lines.map((line, index) => {
    if (typeof line !== "string") throw new Error("任务日志 lines[" + index + "] 必须是字符串")
    return line
  })
}

/**
 * 读取 `/stats.json` 原始文档。
 * @param {{fetchImpl?: typeof fetch}} [options] - 可注入的 fetch。
 * @returns {Promise<object>} 统计文档。
 */
export async function fetchStats({ fetchImpl = globalThis.fetch } = {}) {
  const doc = await requestJson("/stats.json", { fetchImpl, label: "统计" })
  if (!isObject(doc) || !Array.isArray(doc.games)) throw new Error("统计响应缺少 games 数组")
  return doc
}
