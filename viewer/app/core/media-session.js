/**
 * 页面级媒体暂停。
 *
 * 窗口被最小化、切到别的程序或标签页隐藏时，游戏里的语音、剧情音频与自动
 * 推进都应该停下；回到前台再接着播。各页的媒体来源不统一：Aoharu 是 DOM 里的
 * `<video>` / `<audio>`，TSKX 与独立播放页是 `adv-player` 里脱离 DOM 的
 * `new Audio()`，DOTABYSS 是 `StoryAudio` 的通道。所以这里不做
 * `querySelectorAll('audio, video')`，而是让每个播放器注册一对
 * `pause()` / `resume()`，模块只负责统一时机与“恢复被自己暂停的那部分”。
 *
 * 注册时传 `isPlaying()` 的条目只会在确实播放时被暂停，恢复时也只恢复这些；
 * 用户自己按下的暂停不会被这里改回播放。
 *
 * @module viewer/app/core/media-session
 */

/** 已注册的可暂停对象。 */
const entries = new Set()

/** 被本模块暂停的条目；用 WeakSet 避免给播放器加可见属性。 */
const suspendedEntries = new WeakSet()

/** 当前是否处于“窗口不可见/失焦”的暂停态。 */
let suspended = false

/** 事件监听是否已经装上。 */
let installed = false

/**
 * 取条目的播放状态。
 * @param {object} entry - 注册对象。
 * @returns {boolean} 没有 `isPlaying` 时按播放中处理。
 */
function entryPlaying(entry) {
  if (typeof entry.isPlaying !== 'function') return true
  try {
    return Boolean(entry.isPlaying())
  } catch {
    return false
  }
}

/**
 * 暂停一个条目。
 * @param {object} entry - 注册对象。
 * @returns {void}
 */
function suspendEntry(entry) {
  if (!entry || suspendedEntries.has(entry)) return
  if (!entryPlaying(entry)) return
  suspendedEntries.add(entry)
  try {
    entry.pause()
  } catch (error) {
    console.error('[media-session] 暂停失败', error)
  }
}

/**
 * 恢复一个被本模块暂停的条目。
 * @param {object} entry - 注册对象。
 * @returns {void}
 */
function resumeEntry(entry) {
  if (!entry || !suspendedEntries.has(entry)) return
  suspendedEntries.delete(entry)
  try {
    entry.resume()
  } catch (error) {
    console.error('[media-session] 恢复失败', error)
  }
}

/**
 * 暂停所有注册的媒体。
 * @returns {void}
 */
export function suspendMediaSession() {
  if (suspended) return
  suspended = true
  for (const entry of [...entries]) suspendEntry(entry)
}

/**
 * 恢复所有由本模块暂停的媒体。
 * @returns {void}
 */
export function resumeMediaSession() {
  if (!suspended) return
  suspended = false
  for (const entry of [...entries]) resumeEntry(entry)
}

/**
 * 安装窗口事件监听；重复调用只装一次。
 * @returns {void}
 */
export function installMediaSession() {
  if (installed || typeof window === 'undefined' || typeof document === 'undefined') return
  installed = true
  const doc = document
  const onVisibility = () => {
    if (doc.hidden) suspendMediaSession()
    else resumeMediaSession()
  }
  doc.addEventListener('visibilitychange', onVisibility)
  // pagehide 之后页面可能进 bfcache，不主动恢复；pageshow 回来再看可见性。
  window.addEventListener('pagehide', suspendMediaSession)
  window.addEventListener('pageshow', () => {
    if (!doc.hidden) resumeMediaSession()
  })
  // 切到别的程序时 document 仍然可见，但窗口已经不在前台，按“不在显示的窗口”
  // 处理。输入框、文件选择器关闭后 focus 会回来，媒体跟着续播。
  window.addEventListener('blur', suspendMediaSession)
  window.addEventListener('focus', () => {
    if (!doc.hidden) resumeMediaSession()
  })
  if (doc.hidden) suspendMediaSession()
}

/**
 * 注册一个可暂停的播放器。
 * @param {{pause: () => void, resume: () => void, isPlaying?: () => boolean}} entry -
 *   播放器提供的暂停/恢复方法；`isPlaying` 省略时按始终播放处理。
 * @returns {() => void} 注销函数。
 */
export function registerPausable(entry) {
  if (!entry || typeof entry.pause !== 'function' || typeof entry.resume !== 'function') {
    return () => {}
  }
  installMediaSession()
  entries.add(entry)
  // 注册时窗口已经不可见：新播放器如果正在出声，也先停住。
  if (suspended) suspendEntry(entry)
  return () => {
    entries.delete(entry)
    suspendedEntries.delete(entry)
  }
}

/**
 * 把 DOM 媒体元素包成注册对象。
 * @param {HTMLMediaElement|null} element - `<audio>` 或 `<video>`。
 * @returns {{pause: () => void, resume: () => void, isPlaying: () => boolean}} 注册对象。
 */
export function mediaElementEntry(element) {
  return {
    isPlaying: () => Boolean(element) && !element.paused && !element.ended,
    pause: () => {
      if (element) element.pause()
    },
    resume: () => {
      if (!element) return
      const played = element.play()
      if (played && typeof played.catch === 'function') played.catch(() => {})
    },
  }
}
