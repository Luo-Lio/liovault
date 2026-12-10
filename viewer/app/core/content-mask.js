/**
 * R18 内容遮罩的共享状态。
 *
 * 开关只放在主页设置里，值写入 `localStorage` 的 `cg-r18`：`"shown"` 表示
 * 明确关掉遮罩，其余情况（含读取失败）都按遮罩处理。游戏页不需要自己的开关，
 * 由 `r18-early.js` 在首屏前把 `data-r18` 挂到 `<html>` 上，`r18-mask.css`
 * 再按这个属性处理所有 `[data-r18-cover]` 封面。
 *
 * 这里只放纯函数，不碰 DOM，便于 Node 测试；需要加属性的地方调用
 * `applyR18Mask`。
 *
 * @module viewer/app/core/content-mask
 */

/** R18 遮罩的存储键，与 `r18-early.js` 保持一致。 */
export const R18_KEY = 'cg-r18'

/** 挂在 `<html>` 上的属性名。 */
export const R18_ATTRIBUTE = 'data-r18'

/**
 * 取可用的本地存储。
 * @returns {Storage|null} 浏览器禁用存储或不在浏览器环境时为 null。
 */
function defaultStorage() {
  try {
    return globalThis.localStorage ?? null
  } catch {
    return null
  }
}

/**
 * 读取当前是否应该遮罩。
 * @param {Storage|null} [storage] - 可注入的存储，测试用；省略时用 localStorage。
 * @returns {boolean} 只有明确存过 `"shown"` 才返回 false。
 */
export function readR18Masked(storage) {
  const store = storage === undefined ? defaultStorage() : storage
  if (!store) return true
  try {
    return store.getItem(R18_KEY) !== 'shown'
  } catch {
    return true
  }
}

/**
 * 写入遮罩开关。
 * @param {boolean} masked - 是否遮罩。
 * @param {Storage|null} [storage] - 可注入的存储，测试用；省略时用 localStorage。
 * @returns {void}
 */
export function writeR18Masked(masked, storage) {
  const store = storage === undefined ? defaultStorage() : storage
  if (!store) return
  try {
    store.setItem(R18_KEY, masked ? 'masked' : 'shown')
  } catch {
    // 隐私模式下写入失败：设置只在本次页面生效，刷新后回到默认遮罩。
  }
}

/**
 * 把遮罩状态写到根元素。
 * @param {Element|null} root - 通常是 `document.documentElement`。
 * @param {boolean} masked - 是否遮罩。
 * @returns {void}
 */
export function applyR18Mask(root, masked) {
  if (!root || typeof root.setAttribute !== 'function') return
  root.setAttribute(R18_ATTRIBUTE, masked ? 'masked' : 'shown')
}
