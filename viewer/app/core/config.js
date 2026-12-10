/**
 * 读取 JSON；HTTP 失败、网络失败和 JSON 错误全部交给调用者显式处理。
 * @param {string} url - 请求地址。
 * @param {{fetchImpl?: typeof fetch}} [options] - 可注入的 fetch，不要求真实联网。
 * @returns {Promise<any>} 已解析的响应文档。
 */
export async function fetchJson(url, { fetchImpl = fetch } = {}) {
  const response = await fetchImpl(url, { cache: 'no-store' })
  if (!response || !Number.isInteger(response.status)) {
    throw new Error('JSON 响应缺少有效 HTTP 状态')
  }
  // 状态码先于解析检查，不能把错误页或重定向当作成功数据。
  if (response.status < 200 || response.status >= 300) {
    throw new Error('HTTP ' + response.status)
  }
  if (typeof response.json !== 'function') throw new Error('JSON 响应缺少 json()')
  return response.json()
}

/**
 * 校验同源库根路径并移除尾斜杠，防止路径被解释成外部来源或目录穿越。
 * @param {unknown} value - 服务端配置的库根 URL 路径。
 * @returns {string} 规范化路径；根目录保持为 /。
 */
export function normalizeLibraryRoot(value) {
  if (typeof value !== 'string' || !value.startsWith('/') || value.startsWith('//') || /[\\?#\u0000-\u0020\u007f]/u.test(value)) {
    throw new Error('配置 libraryRoot 必须是同源绝对路径')
  }
  const root = value.replace(/\/+$/u, '') || '/'
  if (root !== '/') {
    for (const segment of root.slice(1).split('/')) {
      let decoded
      try {
        decoded = decodeURIComponent(segment)
      } catch {
        throw new Error('配置 libraryRoot 含无效路径编码')
      }
      if (!decoded || decoded === '.' || decoded === '..' || /[/\\\u0000-\u001f\u007f]/u.test(decoded)) {
        throw new Error('配置 libraryRoot 含不安全路径')
      }
    }
  }
  return root
}

/**
 * 校验配置中的非空文本字段。
 * @param {unknown} value - 待校验值。
 * @param {string} label - 错误信息中的字段名。
 * @returns {string} 已校验的文本。
 */
function configText(value, label) {
  if (typeof value !== 'string' || !value.trim() || /[\u0000-\u001f\u007f]/u.test(value)) {
    throw new Error(`配置 ${label} 必须是非空字符串`)
  }
  return value
}

/**
 * 加载观看层配置；只接受当前服务端的 schema、库根路径和可选库身份。
 * @param {{fetchImpl?: typeof fetch}} [options] - 可注入的 fetch。
 * @returns {Promise<{schema: 1, libraryRoot: string, libraryId?: string}>} 配置。
 */
export async function loadConfig({ fetchImpl } = {}) {
  const doc = await fetchJson('/config.json', { fetchImpl })
  if (!doc || typeof doc !== 'object' || Array.isArray(doc)) throw new Error('配置文档必须是对象')
  if (doc.schema !== 1) throw new Error('配置格式不兼容: schema=' + doc.schema)
  const result = { schema: 1, libraryRoot: normalizeLibraryRoot(doc.libraryRoot) }
  if (Object.hasOwn(doc, 'libraryId')) result.libraryId = configText(doc.libraryId, 'libraryId')
  return result
}
