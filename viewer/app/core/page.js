const HEX_COLOR = /^#[0-9a-f]{6}$/iu
const PRESENTS = new Set(['chapters', 'gallery', 'audio', 'list'])
const MOODS = new Set(['dark', 'light'])

const DEFAULT_THEME = Object.freeze({ accent: '#B7C4D8', accentInk: '#0C1017', glow: '#263142', mood: 'dark' })
const DEFAULT_SECTIONS = Object.freeze([
  { id: 'all', label: '素材', summary: '按条目浏览已声明的素材', present: 'list', match: {} },
])

/** @param {unknown} value - 待校验值。@param {string} label - 字段名。@returns {object} 非数组对象。 */
function record(value, label) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error(`${label} 必须是对象`)
  return value
}

/** @param {unknown} value - 待校验值。@param {string} label - 字段名。@returns {string} 非空且无控制字符的字符串。 */
function text(value, label) {
  if (typeof value !== 'string' || !value.trim() || /[\u0000-\u001f\u007f]/u.test(value)) throw new Error(`${label} 必须是非空字符串`)
  return value
}

/** @param {unknown} value - 待校验值。@param {string} label - 字段名。@returns {string} 允许为空的规则前缀。 */
function prefix(value, label) {
  if (typeof value !== 'string' || /[\u0000-\u001f\u007f]/u.test(value)) throw new Error(`${label} 必须是字符串且不含控制字符`)
  return value
}

/** @param {unknown} value - 规则对象。@param {string} label - 字段名。@returns {{keyPrefix?: string, kinds?: string[]}} 白名单匹配规则。 */
function matchRule(value, label) {
  const rule = value === undefined ? {} : record(value, label)
  const result = {}
  if (Object.hasOwn(rule, 'keyPrefix')) result.keyPrefix = prefix(rule.keyPrefix, `${label}.keyPrefix`)
  if (Object.hasOwn(rule, 'kinds')) {
    if (!Array.isArray(rule.kinds)) throw new Error(`${label}.kinds 必须是数组`)
    result.kinds = rule.kinds.map((kind) => text(kind, `${label}.kinds[]`))
  }
  return result
}

/** @param {unknown} value - 主题对象。@returns {{accent: string, accentInk: string, glow: string, mood: 'dark'|'light'}} 安全主题。 */
function theme(value) {
  if (value === undefined) return { ...DEFAULT_THEME }
  const input = record(value, 'page.theme')
  const result = { ...DEFAULT_THEME }
  for (const key of ['accent', 'accentInk', 'glow']) {
    if (Object.hasOwn(input, key)) {
      if (typeof input[key] !== 'string' || !HEX_COLOR.test(input[key])) throw new Error(`page.theme.${key} 必须是 #RRGGBB`)
      result[key] = input[key]
    }
  }
  if (Object.hasOwn(input, 'mood')) {
    if (!MOODS.has(input.mood)) throw new Error('page.theme.mood 必须是 dark 或 light')
    result.mood = input.mood
  }
  return result
}

/** @param {unknown} value - 链接数组。@returns {{label: string, href: string}[]} 安全链接白名单。 */
function links(value) {
  if (value === undefined) return []
  if (!Array.isArray(value)) throw new Error('page.links 必须是数组')
  return value.map((item) => {
    const link = record(item, 'page.links[]')
    const label = text(link.label, 'page.links[].label')
    const href = text(link.href, 'page.links[].href')
    let parsed
    try { parsed = new URL(href, 'http://localhost') } catch { throw new Error('page.links[].href 不是有效地址') }
    if (!['http:', 'https:'].includes(parsed.protocol) || parsed.username || parsed.password || parsed.hash.includes('\u0000')) {
      throw new Error('page.links[].href 必须是 HTTP(S) 地址')
    }
    return { label, href }
  })
}

/** @param {unknown} value - 分区声明。@param {string} label - 字段前缀。@returns {object} 已解析分区。 */
function section(value, label) {
  const input = record(value, label)
  const result = {
    id: text(input.id, `${label}.id`),
    label: text(input.label, `${label}.label`),
    present: input.present === undefined ? 'list' : input.present,
    match: matchRule(input.match, `${label}.match`),
    summary: input.summary === undefined ? '' : text(input.summary, `${label}.summary`),
  }
  if (!PRESENTS.has(result.present)) throw new Error(`${label}.present 不受支持: ${result.present}`)
  if (Object.hasOwn(input, 'buckets')) {
    if (!Array.isArray(input.buckets)) throw new Error(`${label}.buckets 必须是数组`)
    const seen = new Set()
    result.buckets = input.buckets.map((bucket, index) => {
      const parsed = section({ ...bucket, present: 'list' }, `${label}.buckets[${index}]`)
      delete parsed.present
      if (seen.has(parsed.id)) throw new Error(`${label}.buckets 重复 id: ${parsed.id}`)
      seen.add(parsed.id)
      return parsed
    })
    const fallbackIndex = result.buckets.findIndex((bucket) => isFullMatch(bucket.match))
    if (fallbackIndex !== -1 && fallbackIndex !== result.buckets.length - 1) throw new Error(`${label}.buckets 的全匹配规则必须是最后一段`)
  }
  return result
}

/** @param {{keyPrefix?: string, kinds?: string[]}} rule - 匹配规则。@returns {boolean} 是否为全匹配规则。 */
function isFullMatch(rule) {
  return !Object.hasOwn(rule, 'keyPrefix') && !Object.hasOwn(rule, 'kinds')
}

/** @param {object} value - 原始 page 声明。@param {string} fallbackTitle - 游戏名。@returns {object} 页面白名单声明。 */
export function parsePage(value, fallbackTitle) {
  if (value === undefined || value === null) return defaultPage(fallbackTitle)
  const input = record(value, 'game.page')
  const result = {
    title: input.title === undefined ? text(fallbackTitle, 'game.name') : text(input.title, 'page.title'),
    tagline: input.tagline === undefined ? '' : text(input.tagline, 'page.tagline'),
    hero: input.hero === undefined ? null : text(input.hero, 'page.hero'),
    theme: theme(input.theme),
    links: links(input.links),
    sections: input.sections === undefined ? DEFAULT_SECTIONS.map((item) => ({ ...item, match: {} })) : (() => {
      if (!Array.isArray(input.sections)) throw new Error('page.sections 必须是数组')
      const seen = new Set()
      const parsed = input.sections.map((item, index) => {
        const value = section(item, `page.sections[${index}]`)
        if (seen.has(value.id)) throw new Error(`page.sections 重复 id: ${value.id}`)
        seen.add(value.id)
        return value
      })
      const fallbackIndex = parsed.findIndex((item) => isFullMatch(item.match))
      if (fallbackIndex !== -1 && fallbackIndex !== parsed.length - 1) throw new Error('page.sections 的全匹配规则必须是最后一段')
      return parsed
    })(),
  }
  return result
}

/** @param {string} title - 游戏名称。@returns {object} 中性页面声明。 */
export function defaultPage(title) {
  return {
    title: text(title, 'game.name'), tagline: '', hero: null, theme: { ...DEFAULT_THEME }, links: [],
    sections: DEFAULT_SECTIONS.map((item) => ({ ...item, match: {} })),
  }
}

/** @param {object} entry - 索引条目。@param {{keyPrefix?: string, kinds?: string[]}} rule - 匹配规则。@returns {boolean} 是否命中；规则内条件为或关系。 */
export function matchesPageRule(entry, rule) {
  if (!entry || typeof entry.key !== 'string' || !rule || typeof rule !== 'object') throw new Error('素材或匹配规则无效')
  if (Object.hasOwn(rule, 'keyPrefix') && entry.key.startsWith(rule.keyPrefix)) return true
  if (Object.hasOwn(rule, 'kinds') && rule.kinds.includes(entry.kind)) return true
  return isFullMatch(rule)
}

/** @param {object[]} entries - 已排除派生条目的素材。@param {object[]} sections - 页面分区声明。@returns {object[]} 带分桶条目的分区；时间 O(n×s×b)，空间 O(n)。 */
export function partitionPageEntries(entries, sections) {
  if (!Array.isArray(entries) || !Array.isArray(sections)) throw new Error('entries 和 sections 必须是数组')
  const result = sections.map((declaration) => ({ ...declaration, entries: [], buckets: declaration.buckets?.map((bucket) => ({ ...bucket, entries: [] })) ?? [] }))
  const otherBuckets = result.map((section) => ({ section, other: [] }))
  const unassigned = []
  for (const entry of entries) {
    const sectionIndex = result.findIndex((item) => matchesPageRule(entry, item.match))
    if (sectionIndex === -1) { unassigned.push(entry); continue }
    const target = result[sectionIndex]
    target.entries.push(entry)
    if (!target.buckets.length) continue
    let bucketIndex = -1
    let longest = -1
    for (let index = 0; index < target.buckets.length; index += 1) {
      const bucket = target.buckets[index]
      const value = bucket.match.keyPrefix
      if (value !== undefined && entry.key.startsWith(value) && value.length > longest) {
        bucketIndex = index
        longest = value.length
      }
    }
    if (bucketIndex === -1) bucketIndex = target.buckets.findIndex((bucket) => bucket.match.kinds?.includes(entry.kind) || isFullMatch(bucket.match))
    if (bucketIndex === -1) otherBuckets[sectionIndex].other.push(entry)
    else target.buckets[bucketIndex].entries.push(entry)
  }
  for (let index = 0; index < result.length; index += 1) {
    if (otherBuckets[index].other.length) result[index].buckets.push({ id: 'other', label: '其他', summary: '', match: {}, entries: otherBuckets[index].other })
  }
  result.unassigned = unassigned
  return result
}
