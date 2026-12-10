/**
 * 首页应用列表的纯逻辑：解析 GET /api/apps、格式化体积、判断安装状态、
 * 发起安装请求，并把失败结果翻成可显示的中文。
 *
 * 页面只负责把这里的结果画成 DOM；测试用注入的 fetch 直接调用，
 * 不依赖浏览器与真实服务。接口形状以应用列表契约为准：
 * `{apps: [{id, name, installed, metadata, generation, entries, complete,
 * estimateBytes, estimateSource, installable, installableReason}],
 * freeBytes, libraryRoot}`。
 */

const GIB = 1024 ** 3
const MIB = 1024 ** 2
const COUNT_FORMAT = new Intl.NumberFormat('zh-CN')
const ESTIMATE_SOURCES = new Set(['download-index', 'cache', 'unknown'])

/** 体积无法确定时统一显示的文案。 */
export const SIZE_UNKNOWN = '体积未知'

/**
 * 去掉定点小数末尾的零，保留有效位。
 * @param {string} text - `toFixed` 的结果，如 `16.00`。
 * @returns {string} 去零后的文本，如 `16`；整数原样返回。
 */
function trimZeros(text) {
  return text.includes('.') ? text.replace(/\.?0+$/u, '') : text
}

/**
 * 把字节数格式化成 GB 或 MB。
 *
 * 1 GiB 及以上按 GB 显示：100 GB 以上取整，10 GB 以上留一位小数，
 * 其余留两位；不足 1 GiB 按 MB 显示，10 MB 以下留一位小数，
 * 非零但不足 0.1 MB 的报 1 MB，避免写成 0 MB 让人以为不占空间。
 * @param {unknown} bytes - 字节数；`null` 或非法值表示体积未知。
 * @returns {string} 形如 `16 GB`、`3.15 GB`、`820 MB`、`体积未知` 的文本。
 * 时间与空间均为 O(1)。
 */
export function formatBytes(bytes) {
  if (typeof bytes !== 'number' || !Number.isFinite(bytes) || bytes < 0) return SIZE_UNKNOWN
  if (bytes < GIB) {
    const mb = bytes / MIB
    if (mb >= 10) return Math.round(mb) + ' MB'
    const value = Math.round(mb * 10) / 10
    return (bytes > 0 && value === 0 ? 1 : value) + ' MB'
  }
  const gb = bytes / GIB
  const digits = gb >= 100 ? 0 : gb >= 10 ? 1 : 2
  return trimZeros(gb.toFixed(digits)) + ' GB'
}

/**
 * 读取非空字符串；其它类型与纯空白都当作缺省。
 * @param {unknown} value - 原始字段。
 * @returns {string} 去首尾空白后的文本，缺省为空串。
 */
function text(value) {
  return typeof value === 'string' ? value.trim() : ''
}

/**
 * 读取非负整数；非法值返回 null，保留 0 与空值（null）的区别。
 * @param {unknown} value - 原始字段。
 * @returns {number|null} 取整后的非负整数，或 null。
 */
function nonNegativeInt(value) {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0
    ? Math.floor(value)
    : null
}

/**
 * 规范化单个游戏条目。
 * @param {unknown} raw - `/api/apps` 里的一个元素。
 * @returns {object|null} 含 id/name/installed/metadata/generation/entries/complete/
 * estimateBytes/estimateSource/installable/installableReason 的对象；
 * 缺 id 或不是对象时返回 null。
 */
function normalizeApp(raw) {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null
  const id = text(raw.id)
  if (!id) return null
  return {
    id,
    name: text(raw.name) || id,
    installed: raw.installed === true,
    metadata: raw.metadata === true,
    generation: text(raw.generation) || null,
    entries: nonNegativeInt(raw.entries),
    complete: typeof raw.complete === 'boolean' ? raw.complete : null,
    estimateBytes: nonNegativeInt(raw.estimateBytes),
    estimateSource: ESTIMATE_SOURCES.has(raw.estimateSource) ? raw.estimateSource : 'unknown',
    // 只有服务端明确说能装才放行；缺字段按不能装处理，避免前端猜出一条死路。
    installable: raw.installable === true,
    installableReason: text(raw.installableReason) || null,
  }
}

/**
 * 解析 `/api/apps` 文档。
 *
 * 顶层字段坏掉时回落到空列表 / null，不抛异常：列表读不到时页面还能
 * 显示错误态，而不是整页脚本失效。重复 id 只保留第一条。
 * @param {unknown} doc - 接口返回的 JSON。
 * @returns {{apps: object[], freeBytes: number|null, libraryRoot: string}} 规范化结果。
 * 时间 O(n)，空间 O(n)，n 为条目数。
 */
export function parseApps(doc) {
  const source = doc && typeof doc === 'object' && Array.isArray(doc.apps) ? doc.apps : []
  const seen = new Set()
  const apps = []
  for (const raw of source) {
    const app = normalizeApp(raw)
    if (!app || seen.has(app.id)) continue
    seen.add(app.id)
    apps.push(app)
  }
  const freeBytes = doc && typeof doc === 'object' ? nonNegativeInt(doc.freeBytes) : null
  return {
    apps,
    freeBytes,
    libraryRoot: doc && typeof doc === 'object' ? text(doc.libraryRoot) : '',
  }
}

/**
 * 判断条目是否已安装；只有显式的 true 才算。
 * @param {unknown} app - 规范化后的条目。
 * @returns {boolean} 已安装返回 true。
 */
export function isInstalled(app) {
  return Boolean(app) && app.installed === true
}

/**
 * 判断条目现在能否打开游戏页。目录快照（``metadata``）没有素材，但游戏页
 * 已经能读目录、显示角色与剧情标题，必须允许用户先进去看。
 * @param {unknown} app - 规范化后的条目。
 * @returns {boolean} 已安装或已有目录快照时返回 true。
 */
export function isOpenable(app) {
  return isInstalled(app) || (Boolean(app) && app.metadata === true)
}

/**
 * 生成条目状态文案：未安装只写「未安装」，目录快照写「目录已就绪 · 可按需下载」，
 * 已安装尽量带上条目数。
 * @param {unknown} app - 规范化后的条目。
 * @returns {string} 形如 `已安装 · 12,345 项`、`目录已就绪 · 可按需下载` 或 `未安装`。
 */
export function statusText(app) {
  if (!isInstalled(app)) {
    return Boolean(app) && app.metadata === true ? '目录已就绪 · 可按需下载' : '未安装'
  }
  const entries = app.entries
  return typeof entries === 'number' && Number.isFinite(entries) && entries >= 0
    ? '已安装 · ' + COUNT_FORMAT.format(entries) + ' 项'
    : '已安装'
}

/**
 * 计算开始下载还差多少空间。
 * @param {unknown} freeBytes - `/api/apps` 的 freeBytes，未知时传 null。
 * @param {unknown} estimateBytes - 该游戏的预计体积，未知时传 null。
 * @returns {number|null} 还差的字节数；空间够时为 0，任一值未知时为 null。
 * 时间与空间均为 O(1)。
 */
export function spaceShortfall(freeBytes, estimateBytes) {
  if (typeof freeBytes !== 'number' || !Number.isFinite(freeBytes) || freeBytes < 0) return null
  if (typeof estimateBytes !== 'number' || !Number.isFinite(estimateBytes) || estimateBytes < 0) return null
  return Math.max(0, Math.ceil(estimateBytes - freeBytes))
}

/**
 * 生成空间不足的文案；差额已知且为正时带上还差多少。
 * @param {unknown} shortfall - `spaceShortfall` 的结果。
 * @returns {string} 形如 `空间不足，无法开始下载，还差 2 GB。`。
 */
export function spaceErrorText(shortfall) {
  const base = '空间不足，无法开始下载'
  return typeof shortfall === 'number' && Number.isFinite(shortfall) && shortfall > 0
    ? base + '，还差 ' + formatBytes(shortfall) + '。'
    : base + '。'
}

/**
 * 服务端没给 error 文案时按状态码补一句。
 * @param {number} status - HTTP 状态码；0 表示请求没有到达服务端。
 * @returns {string} 中文错误文案。
 */
function defaultInstallError(status) {
  if (status === 507) return spaceErrorText(null)
  if (status === 409) return '已有下载任务或这个游戏暂时不能安装。'
  if (status === 400) return '未知游戏。'
  if (status === 0) return '连接服务失败，请稍后再试。'
  return '开始下载失败（' + (status || '未知状态') + '）。'
}

/**
 * 把安装失败结果翻成界面文案。
 *
 * 507 一律按本地 freeBytes 与 estimateBytes 重算差额：服务端报错不一定
 * 带上数字，而界面要求写清楚还差多少。其余状态优先用服务端文案。
 * @param {{ok: boolean, status: number, error?: string}} result - `requestInstall` 的结果。
 * @param {{freeBytes?: unknown, estimateBytes?: unknown}} [context] - 算差额用的体积。
 * @returns {string} 可直接放进错误区域的文本。
 */
export function installErrorText(result, context = {}) {
  const status = result && typeof result.status === 'number' ? result.status : 0
  if (status === 507) {
    return spaceErrorText(spaceShortfall(context.freeBytes, context.estimateBytes))
  }
  const message = result && typeof result.error === 'string' ? result.error.trim() : ''
  return message || defaultInstallError(status)
}

/**
 * 读取应用列表。
 * @param {typeof fetch} [fetchImpl] - 可注入的 fetch。
 * @returns {Promise<{apps: object[], freeBytes: number|null, libraryRoot: string}>} 规范化后的文档。
 * @throws {Error} 网络失败、响应非 2xx 或 JSON 解析失败时抛出中文错误。
 */
export async function fetchApps(fetchImpl = fetch) {
  if (typeof fetchImpl !== 'function') throw new Error('当前环境不支持网络请求。')
  let response
  try {
    response = await fetchImpl('/api/apps', {
      cache: 'no-store',
      credentials: 'same-origin',
      headers: { Accept: 'application/json' },
    })
  } catch {
    throw new Error('连接服务失败，请稍后再试。')
  }
  if (!response || !response.ok) {
    const status = response && response.status ? response.status : 0
    throw new Error('应用列表读取失败（' + status + '）。')
  }
  let doc
  try {
    doc = await response.json()
  } catch {
    throw new Error('应用列表读取失败：响应格式不对。')
  }
  return parseApps(doc)
}

/**
 * 发起安装请求。
 *
 * 失败响应是纯文本，形如 `507 空间不足:需要约 23.4 GB,当前可用 10.1 GB`，
 * 这里读 text 并去掉开头的状态码；只有 202 才按 JSON 读任务 id。
 * 所有失败都收敛成返回值，不向调用方抛异常；网络错误用 status 0 表示。
 * @param {string} id - 游戏 id。
 * @param {typeof fetch} [fetchImpl] - 可注入的 fetch。
 * @returns {Promise<{ok: boolean, status: number, taskId?: string, error?: string}>}
 * 202 返回 taskId；其余状态返回 error。
 */
export async function requestInstall(id, fetchImpl = fetch) {
  const gameId = typeof id === 'string' ? id.trim() : ''
  if (!gameId) return { ok: false, status: 400, error: '缺少游戏 id。' }
  if (typeof fetchImpl !== 'function') {
    return { ok: false, status: 0, error: '当前环境不支持网络请求。' }
  }

  let response
  try {
    response = await fetchImpl('/api/apps/' + encodeURIComponent(gameId) + '/install', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
      body: '{}',
    })
  } catch {
    return { ok: false, status: 0, error: '连接服务失败，请稍后再试。' }
  }

  if (response.ok) {
    let doc = null
    try {
      doc = await response.json()
    } catch {
      doc = null
    }
    const taskId = doc && typeof doc.id === 'string' ? doc.id.trim() : ''
    return { ok: true, status: response.status, taskId }
  }

  let message = ''
  try {
    const body = await response.text()
    // 正文是「状态码 + 空格 + 原因」，状态码只给日志看，界面只留原因。
    message = String(body).replace(/^\s*\d{3}\s+/u, '').trim()
  } catch {
    message = ''
  }
  return {
    ok: false,
    status: response.status,
    error: message || defaultInstallError(response.status),
  }
}

/**
 * 创建带在途去重的安装器。
 *
 * 同一个 id 在请求返回前再次调用会拿到同一个 Promise，不会重复 POST；
 * 请求结束后才允许重试。页面还应在请求期间禁用按钮，两层一起防重复。
 * @param {{fetchImpl?: typeof fetch}} [options] - 可注入的 fetch。
 * @returns {{isPending: (id: string) => boolean, install: (id: string) => Promise<object>}}
 * 安装器；install 的结果与 `requestInstall` 相同。
 */
export function createInstaller(options = {}) {
  const fetchImpl = typeof options.fetchImpl === 'function'
    ? options.fetchImpl
    : typeof fetch === 'function' ? fetch : null
  const inflight = new Map()

  return {
    isPending(id) {
      const key = typeof id === 'string' ? id.trim() : ''
      return key !== '' && inflight.has(key)
    },
    install(id) {
      const key = typeof id === 'string' ? id.trim() : ''
      if (!key) return Promise.resolve({ ok: false, status: 400, error: '缺少游戏 id。' })
      if (inflight.has(key)) return inflight.get(key)
      const request = requestInstall(key, fetchImpl).finally(() => {
        inflight.delete(key)
      })
      inflight.set(key, request)
      return request
    },
  }
}
