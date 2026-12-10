const CATALOG_FIELDS = new Set(['title', 'tagline', 'icon', 'cover', 'stats', 'import', 'href', 'tag'])
const CONTROL_CHARS = /[\u0000-\u001f\u007f]/u
const COVER_NAME = /^[a-z][a-z0-9-]*$/u
const HREF = /^\/[a-z0-9][a-z0-9/_-]*$/u

function isRecord(value) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false
  const prototype = Object.getPrototypeOf(value)
  return prototype === Object.prototype || prototype === null
}

function isText(value, { empty = false } = {}) {
  return typeof value === 'string' && (empty || value.trim().length > 0) && !CONTROL_CHARS.test(value)
}

/** @param {unknown} game - Registry game entry. @returns {object|null} Backend-equivalent catalog defaults. */
export function defaultCatalog(game) {
  if (!isRecord(game) || !isText(game.id) || !isText(game.name)) return null
  return {
    title: game.name,
    tagline: '',
    icon: `app/assets/games/${game.id}/icon.png`,
    cover: 'cover-default',
    stats: ['剧情', '角色'],
    import: false,
    href: `/${game.id}`,
  }
}

function normalizeCatalog(game) {
  const defaults = defaultCatalog(game)
  if (!defaults) return null

  const source = game.catalog
  if (source == null) return defaults
  if (!isRecord(source) || Object.keys(source).some((key) => !CATALOG_FIELDS.has(key))) return null

  const catalog = { ...defaults }
  if (Object.hasOwn(source, 'title')) {
    if (!isText(source.title)) return null
    catalog.title = source.title
  }
  if (Object.hasOwn(source, 'tagline')) {
    if (!isText(source.tagline, { empty: true })) return null
    catalog.tagline = source.tagline
  }
  if (Object.hasOwn(source, 'icon')) {
    if (!isText(source.icon) || !source.icon.startsWith('app/assets/') || source.icon.includes('..')) return null
    catalog.icon = source.icon
  }
  if (Object.hasOwn(source, 'cover')) {
    if (typeof source.cover !== 'string' || !COVER_NAME.test(source.cover)) return null
    catalog.cover = source.cover
  }
  if (Object.hasOwn(source, 'stats')) {
    const stats = source.stats
    if (Array.isArray(stats) && stats.length === 2 && stats.every((label) => isText(label))) {
      catalog.stats = stats.slice()
    }
  }
  if (Object.hasOwn(source, 'import')) {
    if (typeof source.import !== 'boolean') return null
    catalog.import = source.import
  }
  if (Object.hasOwn(source, 'href')) {
    if (typeof source.href !== 'string' || !HREF.test(source.href)) return null
    catalog.href = source.href
  }
  if (Object.hasOwn(source, 'tag')) {
    if (!isText(source.tag)) return null
    catalog.tag = source.tag
  }
  return catalog
}

/** @param {unknown} registry - Registry document. @returns {Record<string, object>} Valid id-to-catalog entries. */
export function catalogMap(registry) {
  const result = Object.create(null)
  if (!isRecord(registry) || !Array.isArray(registry.games)) return result

  const seen = new Set()
  for (const game of registry.games) {
    if (!isRecord(game) || !isText(game.id) || !isText(game.name) || seen.has(game.id)) continue
    seen.add(game.id)
    const catalog = normalizeCatalog(game)
    if (catalog) result[game.id] = catalog
  }
  return result
}

/** @param {unknown} game - Registry game entry. @returns {object|null} Safe fields consumed by a home card. */
export function cardModel(game) {
  const catalog = normalizeCatalog(game)
  if (!catalog) return null
  return {
    id: game.id,
    title: catalog.title,
    tagline: catalog.tagline,
    icon: catalog.icon,
    cover: catalog.cover,
    stats: catalog.stats.slice(),
    import: catalog.import,
    href: catalog.href,
    tag: catalog.tag,
  }
}
