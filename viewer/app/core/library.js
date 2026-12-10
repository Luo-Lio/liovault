import { fetchJson, normalizeLibraryRoot } from './config.js'

const SCHEMA = 1
const KINDS = new Set(['spine', 'charastand', 'cutin', 'bg', 'icon', 'ui', 'voice', 'story', 'chara', 'picturebook', 'anim', 'emo', 'live2d', 'bgm', 'bgv', 'se', 'font', 'other', 'effect'])

/** @param {unknown} value - 待校验值。 @param {string} label - 字段名。 @returns {object} 非数组对象。 */
function record(value, label) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error(label + ' 必须是对象')
  return value
}

/** @param {unknown} value - 待校验值。 @param {string} label - 字段名。 @returns {string} 非空且无控制字符的字符串。 */
function text(value, label) {
  if (typeof value !== 'string' || !value.trim() || /[\u0000-\u001f\u007f]/u.test(value)) throw new Error(label + ' 必须是非空字符串')
  return value
}

/** @param {unknown} value - 待校验值。 @param {string} label - 字段名。 @returns {number} 非负安全整数。 */
function count(value, label) {
  if (!Number.isSafeInteger(value) || value < 0) throw new Error(label + ' 必须是非负安全整数')
  return value
}

/** @param {unknown} value - 待校验值。 @param {string} label - 字段名。 @returns {boolean} 严格布尔值。 */
function flag(value, label) {
  if (typeof value !== 'boolean') throw new Error(label + ' 必须是布尔值')
  return value
}

/** @param {unknown} value - 待校验值。 @param {string} label - 字段名。 @returns {Array} 原数组，不填充缺字段。 */
function list(value, label) {
  if (!Array.isArray(value)) throw new Error(label + ' 必须是数组')
  return value
}

/** @param {unknown} value - 待校验列表。 @param {string} label - 字段名。 @returns {string[]} 字符串列表副本，时间/空间 O(n)。 */
function texts(value, label) {
  return list(value, label).map((item) => text(item, label))
}

/** @param {unknown} doc - 原文档。 @returns {object} schema 已严格校验的文档。 */
function versioned(doc) {
  record(doc, '库文档')
  // 未知版本不是空库；必须在读取其他字段之前拒绝。
  if (doc.schema !== SCHEMA) throw new Error('库格式不兼容: schema=' + doc.schema)
  return doc
}

/** @param {unknown} value - 库内相对路径。 @param {string} label - 字段名。 @returns {string} 不含穿越或绝对路径的 POSIX 路径。 */
function relativePath(value, label) {
  text(value, label)
  if (/[\\:]/u.test(value) || value.split('/').some((part) => !part || part === '.' || part === '..')) {
    throw new Error(label + ' 必须是安全的相对路径')
  }
  return value
}

/** @param {unknown} value - 哈希字段。 @param {string} label - 字段名。 @returns {string} SHA-256 十六进制摘要。 */
function sha256(value, label) {
  if (typeof value !== 'string' || !/^[a-f0-9]{64}$/u.test(value)) throw new Error(label + ' 必须是 SHA-256 摘要')
  return value
}

/** @param {object} game - 原始代际指针。 @returns {object} 仅含库格式白名单字段的指针。 */
function manifestGame(game) {
  record(game, 'manifest.games[]')
  const result = {
    id: text(game.id, 'id'), generation: text(game.generation, 'generation'),
    entry_count: count(game.entry_count, 'entry_count'), complete: flag(game.complete, 'complete'),
  }
  if (Object.hasOwn(game, 'path')) result.path = relativePath(game.path, 'path')
  if (Object.hasOwn(game, 'source_asset_version')) result.source_asset_version = text(game.source_asset_version, 'source_asset_version')
  return result
}

/**
 * 解析观看层所消费的 manifest 字段，忽略未知字段；版本不兼容直接抛错。
 * @param {unknown} doc - 原始 manifest JSON。
 * @returns {{schema: number, games: object[], tool_version?: string, generated_at?: string}} 白名单文档；时间/空间 O(n)。
 */
export function parseManifest(doc) {
  versioned(doc)
  const seen = new Set()
  const games = list(doc.games, 'games').map((game) => {
    const parsed = manifestGame(game)
    if (seen.has(parsed.id)) throw new Error('重复游戏: ' + parsed.id)
    seen.add(parsed.id)
    return parsed
  })
  const result = { schema: SCHEMA, games }
  if (Object.hasOwn(doc, 'tool_version')) result.tool_version = text(doc.tool_version, 'tool_version')
  if (Object.hasOwn(doc, 'generated_at')) result.generated_at = text(doc.generated_at, 'generated_at')
  return result
}

/** @param {object} file - 原始文件记录。 @returns {object} 白名单文件记录。 */
function libraryFile(file) {
  record(file, 'files[]')
  return {
    path: relativePath(file.path, 'files[].path'), role: text(file.role, 'files[].role'),
    bytes: count(file.bytes, 'files[].bytes'), sha256: sha256(file.sha256, 'files[].sha256'),
  }
}

/** @param {object} bundle - 原始源包记录。 @returns {{name: string, sha256: string}} 白名单源包记录。 */
function sourceBundle(bundle) {
  record(bundle, 'source_bundles[]')
  return { name: text(bundle.name, 'source_bundles[].name'), sha256: sha256(bundle.sha256, 'source_bundles[].sha256') }
}

/** @param {object} ext - 扩展声明，仅数据。 @returns {{id?: string, min_version?: number}} 白名单扩展声明。 */
function extension(ext) {
  record(ext, 'ext')
  const result = {}
  // 未知字段不能成为隐式指令；扩展解释器只接收已声明的身份与版本。
  if (Object.hasOwn(ext, 'id') || Object.hasOwn(ext, 'min_version')) {
    result.id = text(ext.id, 'ext.id')
    result.min_version = count(ext.min_version, 'ext.min_version')
    if (result.min_version < 1) throw new Error('ext.min_version 必须至少为 1')
  }
  return result
}

/** @param {object} entry - 原始素材条目。 @returns {object} 深层白名单条目，时间/空间 O(条目内字段总量)。 */
function indexEntry(entry) {
  record(entry, 'entries[]')
  const kind = text(entry.kind, 'kind')
  if (!KINDS.has(kind)) throw new Error('未知 kind: ' + kind)
  return {
    key: text(entry.key, 'key'), kind, group: text(entry.group, 'group'),
    tags: texts(entry.tags, 'tags'), files: list(entry.files, 'files').map(libraryFile),
    source_bundles: list(entry.source_bundles, 'source_bundles').map(sourceBundle),
    depends_on: texts(entry.depends_on, 'depends_on'), complete: flag(entry.complete, 'complete'),
    ext: extension(entry.ext),
    // closure_issues 是 schema 中唯一新增且有默认值的兼容字段。
    closure_issues: Object.hasOwn(entry, 'closure_issues') ? texts(entry.closure_issues, 'closure_issues') : [],
  }
}

/**
 * 解析代际索引，仅保留已知字段，不接受缺失的身份或素材集合。
 * @param {unknown} doc - 原始 index JSON；source 是观看层不依赖的可选溯源元数据。
 * @returns {{schema: number, game: string, generation: string, entries: object[], source?: object}} 白名单索引；时间/空间 O(文档大小)。
 */
export function parseIndex(doc) {
  versioned(doc)
  const result = { schema: SCHEMA, game: text(doc.game, 'game'), generation: text(doc.generation, 'generation'), entries: [] }
  const seen = new Set()
  result.entries = list(doc.entries, 'entries').map((entry) => {
    const parsed = indexEntry(entry)
    if (seen.has(parsed.key)) throw new Error('重复素材 key: ' + parsed.key)
    seen.add(parsed.key)
    return parsed
  })
  if (Object.hasOwn(doc, 'source')) {
    record(doc.source, 'source')
    result.source = { asset_version: text(doc.source.asset_version, 'source.asset_version'), catalog_hash: text(doc.source.catalog_hash, 'source.catalog_hash') }
  }
  return result
}

/**
 * 排除派生条目，保留素材原顺序与对象，不依赖 key 前缀猜测类型。
 * @param {object[]} entries - 含 tags 数组的索引条目；畸形 tags 显式拒绝。
 * @returns {object[]} 用户可见素材；时间 O(条目与标签总量)，空间 O(n)。
 */
export function userVisibleEntries(entries) {
  return list(entries, 'entries').filter((entry) => {
    record(entry, 'entries[]')
    const tags = texts(entry.tags, 'tags')
    // 派生条目(观看扩展、原生 UI 规格)只服务渲染,不作为素材展示。
    return !tags.includes('viewer-ext') && !tags.includes('native-ui')
  })
}

/**
 * 按编码后的游戏/代际坐标加载索引；拒绝文档身份与请求不一致。
 * @param {string} libraryRoot - 同源库根路径。
 * @param {string} game - 游戏 id。
 * @param {string} generation - 代际 id。
 * @param {{fetchImpl?: typeof fetch}} [options] - 可注入的 fetch。
 * @returns {Promise<{game: string, generation: string, entries: object[], source?: {asset_version: string, catalog_hash: string}}>}
 *   已校验的代际；索引携带 source 时原样透传，供派生目录做身份比对。
 */
export async function loadGeneration(libraryRoot, game, generation, { fetchImpl } = {}) {
  const root = normalizeLibraryRoot(libraryRoot).replace(/\/$/u, '')
  text(game, 'game')
  text(generation, 'generation')
  if ([game, generation].some((value) => value === '.' || value === '..' || /[/\\:]/u.test(value))) {
    throw new Error('game/generation 必须是安全的单段路径')
  }
  const url = `${root}/derived/${encodeURIComponent(game)}/index.json`
  const doc = record(await fetchJson(url, { fetchImpl }), 'index')
  // 精简响应可使用请求中已明确的坐标；显式 null/错误坐标绝不能被默认值掩盖。
  const index = parseIndex({ ...doc,
    game: Object.hasOwn(doc, 'game') ? doc.game : game,
    generation: Object.hasOwn(doc, 'generation') ? doc.generation : generation,
  })
  if (index.game !== game || index.generation !== generation) throw new Error('索引身份不匹配: game/generation')
  const result = { game: index.game, generation: index.generation, entries: index.entries }
  // source 是派生目录的可选溯源坐标；缺省时不补空对象，避免把“没有身份”伪装成已校验。
  if (index.source !== undefined) result.source = index.source
  return result
}
