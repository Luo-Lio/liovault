import { fetchJson } from './config.js'
import { parseManifest } from './library.js'
import { defaultPage, parsePage } from './page.js'

/** @param {unknown} value - 字符串字段。 @param {string} label - 字段名。 @returns {string} 非空文本。 */
function text(value, label) {
  if (typeof value !== 'string' || !value.trim() || /[\u0000-\u001f\u007f]/u.test(value)) throw new Error(label + ' 必须是非空字符串')
  return value
}

/** @param {unknown} registry - 注册文档。 @returns {object[]} 按原顺序、去除未知字段的游戏；时间/空间 O(n)。 */
function registeredGames(registry, { preservePage = false } = {}) {
  if (!registry || typeof registry !== 'object' || !Array.isArray(registry.games)) throw new Error('registry.games 必须是数组')
  const seen = new Set()
  return registry.games.map((game) => {
    if (!game || typeof game !== 'object' || Array.isArray(game)) throw new Error('registry.games[] 必须是对象')
    const result = { id: text(game.id, 'id'), name: text(game.name, 'name') }
    if (seen.has(result.id)) throw new Error('重复注册游戏: ' + result.id)
    seen.add(result.id)
    if (Object.hasOwn(game, 'gameError')) result.gameError = text(game.gameError, 'gameError')
    if (Object.hasOwn(game, 'pageError')) result.pageError = text(game.pageError, 'pageError')
    if (game.catalog && typeof game.catalog === 'object' && !Array.isArray(game.catalog)) {
      result.catalog = { ...game.catalog }
      if (Array.isArray(game.catalog.stats)) result.catalog.stats = game.catalog.stats.slice()
    }
    if (Object.hasOwn(game, 'catalogError')) result.catalogError = text(game.catalogError, 'catalogError')
    if (Object.hasOwn(game, 'page') || result.pageError) result.page = result.pageError ? defaultPage(result.name)
      : preservePage ? game.page : parsePage(game.page, result.name)
    return result
  })
}

/**
 * 加载注册清单及已安装指针；原样保留明确的库错误/游戏错误，不伪装成空库。
 * @param {{fetchImpl?: typeof fetch}} [options] - 可注入的 fetch。
 * @returns {Promise<{games: object[], installed: object, libraryError?: string}>} 白名单注册文档。
 */
export async function loadRegistry({ fetchImpl } = {}) {
  const doc = await fetchJson('/registry.json', { fetchImpl })
  const games = registeredGames(doc)
  // 接口允许不带 schema 的合成文档，但一旦声明了版本就必须认识。
  if (Object.hasOwn(doc, 'schema') && doc.schema !== 1) throw new Error('库格式不兼容: schema=' + doc.schema)
  if (!doc.installed || typeof doc.installed !== 'object' || Array.isArray(doc.installed)) throw new Error('registry.installed 必须是对象')
  const pointers = Object.entries(doc.installed).map(([id, game]) => {
    if (!game || typeof game !== 'object' || Array.isArray(game)) throw new Error('installed 游戏必须是对象')
    if (Object.hasOwn(game, 'id') && game.id !== id) throw new Error('installed 游戏 id 与映射键不一致')
    return { ...game, id }
  })
  const installed = Object.fromEntries(parseManifest({ schema: 1, games: pointers }).games.map((game) => [game.id, game]))
  const result = { games, installed }
  if (Object.hasOwn(doc, 'libraryError')) result.libraryError = text(doc.libraryError, 'libraryError')
  return result
}

/**
 * 以注册清单为准合并安装状态；manifest 为 null 时所有游戏均未安装。
 * @param {{games: object[]}} registry - 可用游戏，决定顺序与名称。
 * @param {object|null} manifest - 库指针文档；只有显式 null 表示空库。
 * @returns {object[]} 含 id/name/installed/generation/entryCount/complete/state 的游戏；时间/空间 O(r+m)。
 */
export function mergeGames(registry, manifest) {
  const games = registeredGames(registry, { preservePage: true })
  const installed = new Map((manifest === null ? [] : parseManifest(manifest).games).map((game) => [game.id, game]))
  return games.map((game) => {
    const pointer = installed.get(game.id)
    return {
      ...game, installed: Boolean(pointer), generation: pointer?.generation ?? null,
      // 这是索引总数，不是排除派生条目后的素材数；视图必须读取索引再调用 userVisibleEntries。
      entryCount: pointer?.entry_count ?? 0, complete: pointer?.complete ?? false,
      state: pointer ? 'installed' : 'not-installed',
    }
  })
}
