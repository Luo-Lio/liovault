/**
 * 观看层的**统一数据入口**:按需读取某一代际的分片,拿不到分片时退回完整索引。
 *
 * 以前三个页面各自拼库路径、各自判断"有没有拆分索引、还是不是当前代"。口径分散
 * 的后果是每加一个页面就重写一遍,而且很容易写出"拿旧分片当新代际"的错。现在只有
 * 这里知道:
 *
 * 1. 先去问服务端 ``/api/games/<game>/view`` 这一代该读哪些分片(服务端读库清单,
 *    所以永远是**当前激活代际**的口径);
 * 2. 服务端说 ``source: "split"`` → 逐个取 ``view/<kind>.json`` 并拼成一份条目表
 *    (语音按前缀拆成 ``view/voice-<prefix>.json``,首屏先跳过,读到剧本后由
 *    {@link loadViewVoiceEntries} 按需补取);
 * 3. 说 ``source: "full"``(旧代际没分片)或不认这个端点(旧服务) → 退回
 *    {@link loadGeneration} 读完整索引。
 *
 * **为什么首屏变快**:完整索引是采集侧账本(星骑士一代十几万条 / 上百 MB),分片
 * 只保留观看层真正读的字段,同一代体积小一个量级;而且大多数 ``kind`` 一片,语音再按
 * 前缀拆开,首屏不必拉整片。
 *
 * 分片身份必须与请求的代际一致 —— 不一致就退回完整索引,绝不把旧分片当新代际用。
 *
 * @module viewer/app/core/view-index
 */

import { fetchJson, normalizeLibraryRoot } from './config.js'
import { loadGeneration } from './library.js'

const SCHEMA = 1
const VOICE_KIND = 'voice'
const VOICE_SELECTOR = /^[A-Za-z0-9-]{1,64}$/u

/**
 * 取音轨名的分片前缀。必须与发布端 `core.library.view_index.voice_selector`
 * 使用同一规则:文件名第一段;`vo_<单位>_<编号>` 取 `vo-<单位>`;不合法时归入 `misc`。
 * @param {string} name - 音轨名或 key;可带目录与扩展名。
 * @returns {string} 分片 selector。
 */
export function voiceSelector(name) {
  const file = String(name).split('/').pop().replace(/\.[^.]+$/u, '')
  const parts = file.split('_')
  const prefix = parts[0] === 'vo' && parts.length > 1 ? `vo-${parts[1]}` : parts[0]
  return VOICE_SELECTOR.test(prefix) ? prefix : 'misc'
}

/** @param {unknown} value - 待校验值。@param {string} label - 字段名。@returns {string} 非空且无控制字符的文本。 */
function text(value, label) {
  if (typeof value !== 'string' || !value.trim() || /[\u0000-\u001f\u007f]/u.test(value)) throw new Error(label + ' 必须是非空字符串')
  return value
}

/** @param {unknown} value - 待校验值。@param {string} label - 字段名。@returns {Array} 原数组,缺失不当成空集合。 */
function list(value, label) {
  if (!Array.isArray(value)) throw new Error(label + ' 必须是数组')
  return value
}

/** @param {unknown} value - 待校验值。@param {string} label - 字段名。@returns {number} 非负安全整数。 */
function count(value, label) {
  if (!Number.isSafeInteger(value) || value < 0) throw new Error(label + ' 必须是非负安全整数')
  return value
}

/**
 * 校验一条分片条目。
 *
 * 只校验观看层真正读的字段:分片是瘦身过的投影,拿完整索引的严格校验器来跑会
 * 因为"缺 sha256"之类的正常情况整页报错。
 * @param {unknown} value - 分片里的条目。
 * @param {string} label - 错误信息里的位置。
 * @returns {{key: string, kind: string, group: string, tags: string[], files: object[]}} 白名单条目。
 */
function viewEntry(value, label) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error(label + ' 必须是对象')
  const files = list(value.files, label + '.files').map((file, index) => {
    if (!file || typeof file !== 'object' || Array.isArray(file)) throw new Error(label + '.files[' + index + '] 必须是对象')
    const path = text(file.path, label + '.files[' + index + '].path')
    if (/[\\:]/u.test(path) || path.split('/').some((part) => !part || part === '.' || part === '..')) {
      throw new Error(label + '.files[' + index + '].path 必须是安全的相对路径')
    }
    return { role: text(file.role, label + '.files[' + index + '].role'), path }
  })
  return {
    key: text(value.key, label + '.key'),
    kind: text(value.kind, label + '.kind'),
    group: text(value.group, label + '.group'),
    tags: list(value.tags, label + '.tags').map((tag) => text(tag, label + '.tags[]')),
    files,
  }
}

/**
 * 校验一片分片文档,并确认它属于请求的这一代。
 * @param {unknown} doc - 分片 JSON。
 * @param {{game: string, generation: string, kind: string}} expected - 请求坐标。
 * @returns {object[]} 该片的条目。
 */
function parseShard(doc, expected) {
  if (!doc || typeof doc !== 'object' || Array.isArray(doc)) throw new Error('分片必须是对象')
  if (doc.schema !== SCHEMA) throw new Error('分片格式不兼容: schema=' + doc.schema)
  if (doc.game !== expected.game || doc.generation !== expected.generation || doc.kind !== expected.kind) {
    throw new Error('分片身份不匹配: ' + expected.game + '/' + expected.generation + '/' + expected.kind)
  }
  if (expected.selector !== undefined && expected.selector !== null && doc.selector !== expected.selector) {
    throw new Error('分片身份不匹配: ' + expected.game + '/' + expected.generation + '/' + expected.kind + '/' + expected.selector)
  }
  return list(doc.entries, '分片 entries').map((entry, index) =>
    viewEntry(entry, expected.kind + '[' + index + ']'))
}

/**
 * 把库内相对路径拼成同源 URL;拒绝任何越界成分。
 * @param {string} root - 已规范化的库根(无尾斜杠)。
 * @param {string} relative - 服务端给的库内相对路径。
 * @returns {string} 可直接 fetch 的地址。
 */
function libraryUrl(root, relative) {
  const path = text(relative, '分片路径')
  if (/[\\?#\u0000-\u0020\u007f]/u.test(path) || path.split('/').some((part) => !part || part === '.' || part === '..')) {
    throw new Error('分片路径必须是安全的库内相对路径: ' + path)
  }
  return root + '/' + path.split('/').map(encodeURIComponent).join('/')
}

/**
 * 读服务端的分片清单;端点不可用(旧服务、纯静态托管)时读库内分片清单。
 * @param {string} root - 已规范化的库根。
 * @param {string} game - 游戏 id。
 * @param {{fetchImpl?: typeof fetch, entryState?: boolean}} [options]
 *   - 可注入的 fetch;``entryState`` 请求条目状态(来源身份与不完整条目)。
 * @returns {Promise<object|null>} 清单文档;两路都拿不到时为 null(交给调用方退回完整索引)。
 */
async function loadManifest(root, game, { fetchImpl, entryState } = {}) {
  const endpoint = '/api/games/' + encodeURIComponent(game) + '/view' + (entryState ? '?entryState=1' : '')
  try {
    const doc = await fetchJson(endpoint, { fetchImpl })
    if (doc && typeof doc === 'object' && !Array.isArray(doc)) return doc
  } catch {
    // 端点不存在或该实例没装配 /api:继续走文件路径,不让首屏因此失败。
  }
  const fallback = root + '/derived/' + encodeURIComponent(game) + '/view/index.json'
  try {
    const doc = await fetchJson(fallback, { fetchImpl })
    return doc && typeof doc === 'object' && !Array.isArray(doc) ? doc : null
  } catch {
    return null
  }
}

/**
 * 校验清单里的一条分片声明。
 * @param {unknown} value - 清单里的 shards[] 元素。
 * @param {string} game - 请求的游戏 id,用于约束稳定派生路径。
 * @returns {{kind: string, path: string, entries: number}|null} 可用声明;不可用为 null。
 */
function shardDecl(value, game) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  try {
    const kind = text(value.kind, 'shard.kind')
    const path = text(value.path, 'shard.path')
    const entries = Object.hasOwn(value, 'entries') ? count(value.entries, 'shard.entries') : 0
    // 语音子分片用 selector 标出前缀;普通类别没有这个字段。
    let selector = null
    if (kind === VOICE_KIND && typeof value.selector === 'string') {
      if (!VOICE_SELECTOR.test(value.selector)) return null
      selector = value.selector
    }
    // URL 只能使用稳定派生路径;游戏与代际身份由清单和分片正文分别校验。
    if (/[\\?#\u0000-\u0020\u007f]/u.test(path)) return null
    if (path.split('/').some((part) => !part || part === '.' || part === '..')) return null
    const prefix = `derived/${game}/view/`
    if (!path.startsWith(prefix) || path.length <= prefix.length) return null
    return { kind, path, entries, selector }
  } catch {
    return null
  }
}

/**
 * 加载某游戏的观看层数据。
 *
 * @param {string} libraryRoot - ``/config.json`` 里的库根(同源绝对路径)。
 * @param {string} game - 游戏 id。
 * @param {string} generation - 代际 id(来自库清单,必须是当前激活代)。
 * @param {{fetchImpl?: typeof fetch, kinds?: string[], skipKinds?: string[],
 *   entryState?: boolean}} [options]
 *   - 可注入 fetch;``kinds`` 只取这几类,``skipKinds`` 先跳过这几类(例如首屏
 *   不取 ``voice``,等拿到剧本后再用 {@link loadViewVoiceEntries} 按前缀取);
 *   ``entryState`` 请求来源身份与 ``complete`` 标记,服务端不支持时照常返回。
 * @returns {Promise<{game: string, generation: string, source: 'split'|'full',
 *   counts: {entries: number, kinds: Record<string, number>}, entries: object[],
 *   sourceIdentity?: {asset_version: string, catalog_hash: string},
 *   entryState?: boolean}>}
 *   ``source`` 为 ``full`` 时 ``entries`` 来自完整索引(字段比 ``split`` 全)。
 *   ``entryState`` 为 true 表示每条 ``entries`` 都带 ``complete``。
 */
export async function loadViewIndex(libraryRoot, game, generation, { fetchImpl, kinds, skipKinds, entryState } = {}) {
  const root = normalizeLibraryRoot(libraryRoot).replace(/\/$/u, '')
  text(game, 'game')
  text(generation, 'generation')
  if ([game, generation].some((value) => value === '.' || value === '..' || /[/\\:]/u.test(value))) {
    throw new Error('game/generation 必须是安全的单段路径')
  }
  const wanted = Array.isArray(kinds) ? new Set(kinds.map((kind) => text(kind, 'kinds[]'))) : null
  const skipped = Array.isArray(skipKinds) ? new Set(skipKinds.map((kind) => text(kind, 'skipKinds[]'))) : null

  const manifest = await loadManifest(root, game, { fetchImpl, entryState })
  // 稳定 view/index.json 也承载旧式 TSKX 视觉索引；只有含 shards[] 的文档才是分片清单。
  const isSplit = Boolean(manifest)
    && (manifest.source === 'split' || manifest.source === undefined)
    && Array.isArray(manifest.shards)
    && manifest.game === game && manifest.generation === generation
  // 来源身份与不完整条目只在服务端明确给出时采用;形状不对就当作没给,
  // 调用方仍能退回完整索引,不让一份坏清单把首屏拖死。
  let sourceIdentity = null
  let incomplete = null
  if (isSplit && manifest.sourceIdentity !== undefined) {
    const identity = manifest.sourceIdentity
    if (identity && typeof identity === 'object' && !Array.isArray(identity)) {
      try {
        sourceIdentity = {
          asset_version: text(identity.asset_version, 'sourceIdentity.asset_version'),
          catalog_hash: text(identity.catalog_hash, 'sourceIdentity.catalog_hash'),
        }
      } catch {
        sourceIdentity = null
      }
    }
  }
  if (isSplit && sourceIdentity && manifest.incomplete !== undefined) {
    try {
      incomplete = new Set(list(manifest.incomplete, 'incomplete').map((key) => text(key, 'incomplete[]')))
    } catch {
      incomplete = null
      sourceIdentity = null
    }
  }
  if (isSplit) {
    const declared = list(manifest.shards ?? [], 'shards')
      .map((item) => shardDecl(item, game))
      .filter((item) => item !== null)
    const chosen = declared.filter((item) =>
      (wanted === null || wanted.has(item.kind)) && (skipped === null || !skipped.has(item.kind)))
    const entries = []
    const counts = {}
    // 顺序取而不要并发:分片按 kind 排序,串行能让首屏先拿到前几类就开始渲染,
    // 也不会在慢盘上同时压十几个请求。
    for (const shard of chosen) {
      const doc = await fetchJson(libraryUrl(root, shard.path), { fetchImpl })
      const expected = { game, generation, kind: shard.kind }
      // 语音子分片还要核对 selector,避免同类的另一片被当成这一片。
      if (shard.selector !== null) expected.selector = shard.selector
      const rows = parseShard(doc, expected)
      // 同一 kind 可能有多片(语音按前缀拆),计数必须累加。
      counts[shard.kind] = (counts[shard.kind] ?? 0) + rows.length
      for (const row of rows) entries.push(row)
    }
    // 这一代有分片却一片都没取(kinds 过滤掉了):返回空的 split 结果,**不**退回
    // 完整索引 —— 那是 101 MB,为了"什么都没取到"付这个代价不合理。
    const declaredTotal = Number.isSafeInteger(manifest.counts?.entries) ? manifest.counts.entries : 0
    if (incomplete !== null) {
      // 服务端只列不完整的键;不在表里的条目就是完整资源组。
      for (const row of entries) row.complete = !incomplete.has(row.key)
    }
    const result = { game, generation, source: 'split', counts: { entries: declaredTotal, kinds: counts }, entries }
    if (sourceIdentity !== null) result.sourceIdentity = sourceIdentity
    if (incomplete !== null) result.entryState = true
    return result
  }

  // 没有分片(早期采集的旧代际):退回完整索引,保证旧库还能看。
  const index = await loadGeneration(root, game, generation, { fetchImpl })
  return {
    game: index.game,
    generation: index.generation,
    source: 'full',
    counts: { entries: index.entries.length, kinds: {} },
    entries: index.entries,
  }
}

/**
 * 按需读取语音分片。
 *
 * 发布端把 ``voice`` 拆成 ``voice-<prefix>.json``;调用方给出本章实际引用的
 * 音轨名,这里只取前缀对得上的几片。旧库仍是整片 ``voice.json``(没有
 * ``selector``),此时只能整片取回;完整索引(``source: "full"``)本来就含语音,
 * 返回 ``null`` 让调用方直接用原索引。
 *
 * @param {string} libraryRoot - 库根(同 {@link loadViewIndex})。
 * @param {string} game - 游戏 id。
 * @param {string} generation - 当前代际。
 * @param {string[]} names - 剧本里的音轨名(可重复;可带扩展名)。
 * @param {{fetchImpl?: typeof fetch}} [options] - 可注入 fetch。
 * @returns {Promise<object[]|null>} 语音条目;无需再取时返回 ``null``。
 * @throws {Error} 分片声明越界、分片身份不符或正文不合法时抛出,由调用方决定
 *   是否降级(播放页只记警告,不因语音缺片中断整章)。
 */
export async function loadViewVoiceEntries(libraryRoot, game, generation, names, { fetchImpl } = {}) {
  const root = normalizeLibraryRoot(libraryRoot).replace(/\/$/u, '')
  text(game, 'game')
  text(generation, 'generation')
  const wanted = new Set(
    (Array.isArray(names) ? names : []).map((name) => voiceSelector(text(name, 'names[]'))))
  if (wanted.size === 0) return []

  const manifest = await loadManifest(root, game, { fetchImpl })
  const isSplit = Boolean(manifest)
    && (manifest.source === 'split' || manifest.source === undefined)
    && Array.isArray(manifest.shards)
    && manifest.game === game && manifest.generation === generation
  if (!isSplit) return null

  const declared = list(manifest.shards ?? [], 'shards')
    .map((item) => shardDecl(item, game))
    .filter((item) => item !== null)
    // 旧整片没有 selector,只能整片读;新子分片按前缀挑。
    .filter((item) => item.kind === VOICE_KIND && (item.selector === null || wanted.has(item.selector)))

  const entries = []
  const seen = new Set()
  for (const shard of declared) {
    const doc = await fetchJson(libraryUrl(root, shard.path), { fetchImpl })
    const expected = { game, generation, kind: VOICE_KIND }
    if (shard.selector !== null) expected.selector = shard.selector
    for (const row of parseShard(doc, expected)) {
      if (seen.has(row.key)) continue
      seen.add(row.key)
      entries.push(row)
    }
  }
  return entries
}
