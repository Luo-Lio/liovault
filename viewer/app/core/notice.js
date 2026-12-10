/**
 * 右下角页面提示。
 *
 * 主页第一次启动用完整免责声明弹框，之后每次启动只在这里放一条短提示；游戏页
 * 用它显示本页的基本信息。启动类提示按页面记在本地，同一进程刷新不会重复，
 * 程序重启后再出现。提示固定在窗口右下角，不遮挡页头操作；自动关闭，也可以
 * 手动关掉；鼠标悬停或键盘焦点落在提示上时暂停计时，读完再走。
 *
 * 样式在 `notice.css`，颜色用系统色（`Canvas` / `CanvasText`）跟随各页的
 * `color-scheme`，左侧强调色取各页自己的主题变量。
 *
 * @module viewer/app/core/notice
 */

/** 同时最多保留几条，超出时先关掉最早的一条。 */
const MAX_NOTICES = 3

/** 关闭动画时长，与 notice.css 的过渡保持一致。 */
const LEAVE_MS = 180

/** 当前提示容器。 */
let host = null

/** 按 id 记录提示，便于同 id 覆盖。 */
const active = new Map()

/** 没有 id 时用的自增序号。 */
let sequence = 0

/**
 * 取或创建提示容器。
 * @returns {HTMLElement|null} 容器；没有 document.body 时返回 null。
 */
function ensureHost() {
  if (host && host.isConnected) return host
  if (typeof document === 'undefined' || !document.body) return null
  host = document.createElement('div')
  host.className = 'cg-notice-host'
  host.id = 'cgNoticeHost'
  host.setAttribute('aria-label', '页面提示')
  document.body.append(host)
  return host
}

/**
 * 显示一条提示。
 * @param {object} [options] - 提示内容。
 * @param {string} [options.title] - 标题。
 * @param {string} [options.message] - 正文。
 * @param {'info'|'success'|'warning'|'error'} [options.tone='info'] - 色调。
 * @param {number} [options.timeout=9000] - 自动关闭毫秒数；0 表示不自动关闭。
 * @param {boolean} [options.dismissible=true] - 是否显示关闭按钮。
 * @param {{label: string, onClick?: () => void}|null} [options.action] - 可选操作按钮。
 * @param {string} [options.id] - 去重 id；同 id 的旧提示会先关掉。
 * @returns {{dismiss: () => void}} 控制器。
 */
export function showNotice(options = {}) {
  const settings = {
    title: '',
    message: '',
    tone: 'info',
    timeout: 9000,
    dismissible: true,
    action: null,
    id: '',
    ...options,
  }
  const root = ensureHost()
  if (!root) return { dismiss: () => {} }
  if (!settings.title && !settings.message) return { dismiss: () => {} }

  const key = settings.id || 'notice-' + (++sequence)
  const previous = active.get(key)
  if (previous) previous()

  const card = document.createElement('section')
  card.className = 'cg-notice'
  card.dataset.tone = settings.tone
  card.dataset.noticeId = key
  card.setAttribute('role', settings.tone === 'error' ? 'alert' : 'status')
  card.setAttribute('aria-live', settings.tone === 'error' ? 'assertive' : 'polite')

  const copy = document.createElement('div')
  copy.className = 'cg-notice-copy'
  if (settings.title) {
    const title = document.createElement('p')
    title.className = 'cg-notice-title'
    title.textContent = settings.title
    copy.append(title)
  }
  if (settings.message) {
    const message = document.createElement('p')
    message.className = 'cg-notice-message'
    message.textContent = settings.message
    copy.append(message)
  }
  if (settings.action && settings.action.label) {
    const action = document.createElement('button')
    action.type = 'button'
    action.className = 'cg-notice-action'
    action.textContent = settings.action.label
    action.addEventListener('click', () => {
      try {
        settings.action.onClick?.()
      } finally {
        dismiss()
      }
    })
    copy.append(action)
  }
  card.append(copy)

  let dismiss = () => {}
  if (settings.dismissible) {
    const close = document.createElement('button')
    close.type = 'button'
    close.className = 'cg-notice-close'
    close.setAttribute('aria-label', '关闭提示')
    close.textContent = '×'
    close.addEventListener('click', () => dismiss())
    card.append(close)
  }

  let remaining = Number(settings.timeout) || 0
  let startedAt = 0
  let timer = null
  let leaving = false

  /**
   * 启动或继续计时。
   * @returns {void}
   */
  function arm() {
    if (leaving || timer || remaining <= 0 || typeof globalThis.setTimeout !== 'function') return
    startedAt = performance.now()
    timer = globalThis.setTimeout(() => {
      timer = null
      dismiss()
    }, remaining)
  }

  /**
   * 暂停计时；悬停或聚焦时用。
   * @returns {void}
   */
  function hold() {
    if (!timer) return
    globalThis.clearTimeout(timer)
    timer = null
    remaining = Math.max(0, remaining - (performance.now() - startedAt))
  }

  /**
   * 离开悬停/焦点后继续计时。
   * @returns {void}
   */
  function release() {
    if (remaining > 0) arm()
  }

  dismiss = () => {
    if (leaving) return
    leaving = true
    if (timer) {
      globalThis.clearTimeout(timer)
      timer = null
    }
    active.delete(key)
    card.classList.add('is-leaving')
    const remove = () => card.remove()
    if (typeof globalThis.setTimeout === 'function') globalThis.setTimeout(remove, LEAVE_MS)
    else remove()
  }

  active.set(key, dismiss)

  card.addEventListener('pointerenter', hold)
  card.addEventListener('pointerleave', release)
  card.addEventListener('focusin', hold)
  card.addEventListener('focusout', (event) => {
    if (!card.contains(event.relatedTarget)) release()
  })

  // 超过上限时先收掉最早的一条；新提示仍然要出现在最上面。
  const cards = root.querySelectorAll('.cg-notice')
  if (cards.length >= MAX_NOTICES) {
    const oldest = cards[0]
    const id = oldest?.dataset?.noticeId
    if (id && active.has(id)) active.get(id)()
    else oldest?.remove()
  }

  root.append(card)
  // 下一帧再加 is-on，让入场过渡真的从初始状态开始。
  if (typeof globalThis.requestAnimationFrame === 'function') {
    globalThis.requestAnimationFrame(() => card.classList.add('is-on'))
  } else {
    card.classList.add('is-on')
  }
  arm()
  return { dismiss }
}

/** 启动提示的本地记录键前缀；值为该次进程的启动时间。 */
const LAUNCH_NOTICE_PREFIX = 'cg-launch-notice:'

/**
 * 取本地存储；浏览器禁用存储时返回 null。
 * @returns {Storage|null} 可用的存储。
 */
function launchStorage() {
  try {
    return globalThis.localStorage ?? null
  } catch {
    return null
  }
}

/**
 * 判断某个页面在本次启动中是否还没显示过提示。
 *
 * 用 `/api/session` 的 `startedAt` 区分进程：同一进程刷新页面不会重复显示，
 * 程序重启后重新显示。存储不可用时无法去重，按显示处理。
 *
 * @param {string} page - 页面标识，例如 `home` 或游戏 id。
 * @param {string} startedAt - 当前服务进程的启动时间；空串表示取不到。
 * @param {Storage|null} [storage] - 可注入的存储，测试用；省略时用 localStorage。
 * @returns {boolean} 需要显示时为 true。
 */
export function shouldShowLaunchNotice(page, startedAt, storage) {
  if (typeof startedAt !== 'string' || !startedAt) return false
  const store = storage === undefined ? launchStorage() : storage
  if (!store) return true
  try {
    return store.getItem(LAUNCH_NOTICE_PREFIX + page) !== startedAt
  } catch {
    return true
  }
}

/**
 * 记下某个页面在本次启动中已经显示过提示。
 * @param {string} page - 页面标识。
 * @param {string} startedAt - 当前服务进程的启动时间。
 * @param {Storage|null} [storage] - 可注入的存储，测试用；省略时用 localStorage。
 * @returns {void}
 */
export function markLaunchNoticeShown(page, startedAt, storage) {
  if (typeof startedAt !== 'string' || !startedAt) return
  const store = storage === undefined ? launchStorage() : storage
  if (!store) return
  try {
    store.setItem(LAUNCH_NOTICE_PREFIX + page, startedAt)
  } catch {
    // 写不进去就退化成每次页面加载都提示，不阻断页面。
  }
}

/**
 * 读取服务进程的启动时间。
 * @param {typeof fetch} [fetchImpl] - 可注入的 fetch，测试用。
 * @returns {Promise<string>} 启动时间；取不到时为空串。
 */
async function readLaunchStartedAt(fetchImpl) {
  if (typeof fetchImpl !== 'function') return ''
  try {
    const response = await fetchImpl('/api/session', {
      cache: 'no-store',
      credentials: 'same-origin',
      headers: { Accept: 'application/json' },
    })
    if (!response || !response.ok) return ''
    const session = await response.json()
    return typeof session?.startedAt === 'string' ? session.startedAt : ''
  } catch {
    return ''
  }
}

/**
 * 每次启动只显示一次的页面提示。
 *
 * 同一进程内刷新或重新进入页面时不再重复显示；程序重启后再次显示。
 * 取不到启动时间时直接跳过，避免退化成每次加载都弹。
 *
 * @param {string} page - 页面标识，例如 `home` 或游戏 id。
 * @param {object} [options] - 同 `showNotice` 的选项。
 * @param {typeof fetch} [options.fetchImpl] - 可注入的 fetch，测试用。
 * @returns {Promise<{dismiss: () => void, shown: boolean}>} 控制器与是否显示。
 */
export async function showLaunchNoticeOnce(page, options = {}) {
  const { fetchImpl = globalThis.fetch, ...noticeOptions } = options
  const startedAt = await readLaunchStartedAt(fetchImpl)
  if (!shouldShowLaunchNotice(page, startedAt)) {
    return { dismiss: () => {}, shown: false }
  }
  markLaunchNoticeShown(page, startedAt)
  return { ...showNotice(noticeOptions), shown: true }
}

/**
 * 关掉当前所有提示。
 * @returns {void}
 */
export function dismissAllNotices() {
  for (const dismiss of [...active.values()]) dismiss()
}
