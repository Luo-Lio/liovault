import { userVisibleEntries } from './library.js'

const FILTERS = new Set(['all', 'downloaded', 'not-downloaded'])

/** @param {unknown} value - 待校验列表。@param {string} label - 字段名。@returns {Array} 原列表，不把坏数据当作空集合。 */
function array(value, label) {
  if (!Array.isArray(value)) throw new Error(label + ' 必须是数组')
  return value
}

/** @param {unknown} value - 字符串字段。@param {string} label - 字段名。@returns {string} 非空且无控制字符的原字符串。 */
function text(value, label) {
  if (typeof value !== 'string' || !value.trim() || /[\u0000-\u001f\u007f]/u.test(value)) throw new Error(label + ' 必须是非空字符串')
  return value
}

/** @param {object} entry - 已解析的索引条目。@returns {boolean} 是否已有本地文件；complete 表达闭包完整性，不等同于文件已下载。 */
function isDownloaded(entry) {
  return array(entry.files, 'files').length > 0
}

/** @param {object} section - 数据驱动的分区声明。@returns {object} 校验后的原声明；时间/空间 O(kinds 数)。 */
function declaration(section) {
  if (!section || typeof section !== 'object' || Array.isArray(section)) throw new Error('section 必须是对象')
  text(section.id, 'section.id')
  text(section.label, 'section.label')
  // 空前缀是明确的全匹配规则；它仍会让位于任何更长的前缀，不应被当成缺声明。
  if (Object.hasOwn(section, 'keyPrefix') && (typeof section.keyPrefix !== 'string' || /[\u0000-\u001f\u007f]/u.test(section.keyPrefix))) {
    throw new Error('section.keyPrefix 必须是字符串且不含控制字符')
  }
  if (Object.hasOwn(section, 'kinds')) array(section.kinds, 'section.kinds').forEach((kind) => text(kind, 'section.kinds[]'))
  return section
}

/**
 * 声明按最长前缀、再按 kinds 归区，未命中进入最后的“其他”；缺声明按 kind 首次出现顺序退化。
 * @param {object[]} entries - 索引条目；带 viewer-ext 标签的派生数据不参与分区。
 * @param {object[]|null} [declaredSections=null] - 扩展提供的分区；显式 [] 表示无匹配规则，并非缺声明。
 * @returns {{id: string, label: string, entries: object[], empty: boolean}[]} 分区副本，素材对象不变；时间 O(n×声明匹配成本)，空间 O(n+s)。
 */
export function sectionsFor(entries, declaredSections = null) {
  const visible = userVisibleEntries(entries)
  const declared = declaredSections === null ? null : array(declaredSections, 'librarySections').map(declaration)
  if (visible.length === 0) return []
  if (declared === null) {
    const byKind = new Map()
    for (const entry of visible) {
      const kind = text(entry.kind, 'kind')
      if (!byKind.has(kind)) byKind.set(kind, { id: kind, label: kind, entries: [], empty: false })
      byKind.get(kind).entries.push(entry)
    }
    return [...byKind.values()]
  }

  const sections = declared.map(({ id, label }) => ({ id, label, entries: [], empty: true }))
  const other = { id: 'other', label: '其他', entries: [], empty: false }
  for (const entry of visible) {
    let target = -1
    let longest = -1
    for (let index = 0; index < declared.length; index += 1) {
      const prefix = declared[index].keyPrefix
      // 只接受严格更长的命中；等长保留声明在前者，不靠排序改变展示顺序。
      if (prefix !== undefined && entry.key.startsWith(prefix) && prefix.length > longest) {
        target = index
        longest = prefix.length
      }
    }
    if (target === -1) target = declared.findIndex((section) => section.kinds?.includes(entry.kind))
    const section = target === -1 ? other : sections[target]
    section.entries.push(entry)
    section.empty = false
  }
  // 不允许静默丢弃未识别素材；空声明区保留，兜底区仅在确有素材时追加。
  if (other.entries.length > 0) sections.push(other)
  return sections
}

/**
 * 从整组的真实文件计数派生状态，空组不是“全部下载完成”。
 * @param {{total: number, downloaded: number}} group - 整组计数，不是搜索结果的局部计数。
 * @returns {'done'|'partial'|'none'} 组状态；时间/空间 O(1)，矛盾计数显式抛错。
 */
export function groupState(group) {
  if (!group || !Number.isSafeInteger(group.total) || !Number.isSafeInteger(group.downloaded) ||
      group.total < 0 || group.downloaded < 0 || group.downloaded > group.total) throw new Error('无效的素材组计数')
  if (group.downloaded === 0) return 'none'
  return group.downloaded === group.total ? 'done' : 'partial'
}

/**
 * 按键、种类、组、标签、文件路径及源包名进行不区分大小写的子串搜索。
 * @param {object} entry - 素材条目；可选溯源列表缺省为空。
 * @param {string} query - 查询词；空串或纯空白匹配所有素材。
 * @returns {boolean} 是否命中；时间/空间 O(可搜索文本长度)。
 */
export function matchesQuery(entry, query) {
  if (typeof query !== 'string') throw new Error('query 必须是字符串')
  const needle = query.trim().toLowerCase()
  if (needle === '') return true
  const values = [entry.key, entry.kind, entry.group, ...array(entry.tags, 'tags'),
    ...array(entry.files, 'files').map((file) => file.path),
    ...array(entry.source_bundles ?? [], 'source_bundles').map((bundle) => bundle.name)]
  return values.some((value) => typeof value === 'string' && value.toLowerCase().includes(needle))
}

/**
 * 按 group 首次出现顺序建组；筛选/搜索仅改变展示条目，不改写整组状态。
 * @param {object[]} entries - 供当前分区展示的索引条目。
 * @param {{filter?: 'all'|'downloaded'|'not-downloaded', query?: string}} [options] - 文件状态及搜索词。
 * @returns {{group: string, entries: object[], total: number, downloaded: number, state: string}[]} 非空匹配组；时间 O(n+搜索文本长度)，空间 O(n)。
 */
export function buildGroups(entries, { filter = 'all', query = '' } = {}) {
  // 必须先校验筛选值，即便输入为空也不能把未知筛选伪装成零结果。
  if (!FILTERS.has(filter)) throw new Error('未知筛选: ' + String(filter))
  if (typeof query !== 'string') throw new Error('query 必须是字符串')
  const groups = new Map()
  for (const entry of userVisibleEntries(entries)) {
    const name = text(entry.group, 'group')
    if (!groups.has(name)) groups.set(name, { group: name, entries: [], total: 0, downloaded: 0 })
    const group = groups.get(name)
    const downloaded = isDownloaded(entry)
    group.total += 1
    if (downloaded) group.downloaded += 1
    if ((filter === 'all' || (filter === 'downloaded' ? downloaded : !downloaded)) && matchesQuery(entry, query)) group.entries.push(entry)
  }
  return [...groups.values()].filter((group) => group.entries.length > 0).map((group) => ({ ...group, state: groupState(group) }))
}

/** @param {string} assetBase - 已编码的同源代际根。@returns {string} 无尾斜杠的根；保留已编码的游戏/代际坐标。 */
function assetRoot(assetBase) {
  text(assetBase, 'assetBase')
  if (!assetBase.startsWith('/') || assetBase.startsWith('//') || /[\\?#\u0000-\u0020\u007f]/u.test(assetBase)) throw new Error('assetBase 必须是同源绝对路径')
  const root = assetBase.replace(/\/+$/u, '')
  for (const part of root.slice(1).split('/')) {
    if (!root) break
    const decoded = decodeURIComponent(part)
    if (!decoded || /[\\\u0000-\u001f\u007f]/u.test(decoded) || decoded.split('/').some((segment) => segment === '.' || segment === '..')) {
      throw new Error('assetBase 含不安全路径')
    }
  }
  return root
}

/**
 * 解析指定角色唯一文件的同源 URL；零命中和多命中均报错，绝不取第一条猜测。
 * @param {string} assetBase - 从配置及当前代际坐标拼出的已编码根路径。
 * @param {{key: string, files: object[]}} entry - 素材及其文件清单。
 * @param {string} role - 精确匹配的文件角色。
 * @returns {string} 可直接赋给 img.src 的按段编码 URL；时间/空间 O(文件数+路径长度)。
 */
export function entryUrl(assetBase, entry, role) {
  const files = array(entry.files, 'files').filter((file) => file.role === role)
  if (files.length === 0) throw new Error(`缺文件: ${entry.key} role=${role}`)
  if (files.length > 1) throw new Error(`歧义: ${entry.key} role=${role}`)
  const path = text(files[0].path, 'files[].path')
  if (/[\\:]/u.test(path) || path.split('/').some((part) => !part || part === '.' || part === '..')) throw new Error('files[].path 必须是安全的相对路径')
  return `${assetRoot(assetBase)}/${path.split('/').map(encodeURIComponent).join('/')}`
}
