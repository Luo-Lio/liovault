import { loadRegistry } from './games.js'

/** @param {unknown} value - 待检查对象。 @returns {boolean} 普通对象时为 true。 */
function isObject(value) {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value)
}

/** @param {unknown} value - 文本值。 @returns {string} 去首尾空白且无控制字符的文本，否则为空串。 */
function safeText(value) {
  return typeof value === 'string' && !/[\u0000-\u001f\u007f]/u.test(value) ? value.trim() : ''
}

/** @param {unknown} value - 相对 app 根目录的图标路径。 @returns {string} 安全路径或空串。 */
function catalogIcon(value) {
  const path = safeText(value)
  return path.startsWith('app/assets/') && !path.includes('..') && !path.includes('\\') && !/[?#]/u.test(path)
    ? path
    : ''
}

/** @param {unknown} value - 本地游戏页路径。 @returns {string} 安全路径或空串。 */
function catalogHref(value) {
  const path = safeText(value)
  return /^\/[a-z0-9][a-z0-9/_-]*$/u.test(path) ? path : ''
}

/**
 * 从注册表生成其他游戏菜单项，不修改传入数据。
 * @param {unknown} registry - 已校验的注册表。
 * @param {string} currentId - 当前游戏 id。
 * @returns {Array<{id: string, title: string, tagline: string, icon: string, href: string}>} 可显示条目。
 */
export function switchItems(registry, currentId) {
  if (!isObject(registry) || !Array.isArray(registry.games) || !isObject(registry.installed)) return []

  return registry.games.flatMap((game) => {
    if (!isObject(game) || Object.hasOwn(game, 'gameError')) return []
    const id = safeText(game.id)
    if (!id || id === currentId || !Object.hasOwn(registry.installed, id)) return []

    const name = safeText(game.name) || id
    const catalog = isObject(game.catalog) ? game.catalog : {}
    const segment = encodeURIComponent(id)
    // 图标路径必须绝对化：游戏页在 /app/games/<id>/ 下，相对路径会解析到
    // 当前游戏目录里而 404（菜单里显示成破图）。
    const icon = catalogIcon(catalog.icon) || `app/assets/games/${segment}/icon.png`
    return [{
      id,
      title: safeText(catalog.title) || name,
      tagline: safeText(catalog.tagline),
      icon: icon.startsWith('/') ? icon : '/' + icon,
      href: catalogHref(catalog.href) || `/${segment}`,
    }]
  })
}

/**
 * 从注册表异步挂载游戏菜单项。请求失败时保留当前菜单内容。
 * @param {HTMLElement} menu - 已存在的 menu 容器。
 * @param {string} currentId - 当前游戏 id。
 * @param {{item?: string, icon?: string, copy?: string}} [classes] - 页面现有样式类名。
 * @param {{fetchImpl?: typeof fetch}} [options] - 可注入的 fetch。
 * @returns {Promise<HTMLAnchorElement[]>} 已挂载的菜单链接。
 */
export async function mountGameSwitch(menu, currentId, classes = {}, { fetchImpl } = {}) {
  const doc = menu?.ownerDocument
  if (!menu || typeof menu.replaceChildren !== 'function' || typeof doc?.createElement !== 'function') return []
  const container = typeof menu.closest === 'function' ? menu.closest('.game-switch, .pa-switch-game') : null

  let registry
  try {
    registry = await loadRegistry({ fetchImpl })
  } catch (error) {
    if (container) container.hidden = true
    console.warn('游戏切换菜单加载失败', error)
    return []
  }

  const nodes = switchItems(registry, currentId).map((item) => {
    const link = doc.createElement('a')
    link.className = classes.item || 'game-switch-item'
    link.setAttribute('role', 'menuitem')
    link.setAttribute('href', item.href)

    const icon = doc.createElement('img')
    icon.className = classes.icon || 'game-switch-icon'
    icon.setAttribute('src', item.icon)
    icon.setAttribute('alt', '')
    icon.setAttribute('width', '32')
    icon.setAttribute('height', '32')
    icon.setAttribute('loading', 'lazy')

    const copy = doc.createElement('span')
    copy.className = classes.copy || 'game-switch-copy'
    const title = doc.createElement('strong')
    title.textContent = item.title
    copy.append(title)
    if (item.tagline) {
      const tagline = doc.createElement('small')
      tagline.textContent = item.tagline
      copy.append(tagline)
    }
    link.append(icon, copy)
    return link
  })

  menu.replaceChildren(...nodes)
  if (container) container.hidden = nodes.length === 0
  return nodes
}
