/**
 * 首次使用的免责声明状态与文案。
 *
 * 只记“看过一次”，不带版本号：程序更新后不再重复弹完整弹框，启动时改用右下角
 * 短提示。清掉浏览器站点数据后会重新弹一次，这是预期行为。
 *
 * @module viewer/app/core/disclaimer
 */

/** 免责声明确认状态的存储键。 */
export const DISCLAIMER_KEY = 'cg-disclaimer-accepted'

/** 完整免责声明的标题。 */
export const DISCLAIMER_TITLE = '免责声明'

/** 完整免责声明的正文条目。 */
export const DISCLAIMER_POINTS = Object.freeze([
  'LioVault 是免费开源项目，不售卖程序或资源。若你是付费获得的副本，建议向卖家申请退款。',
  'LioVault 只整理本机已有的游戏资源，不提供、不下载、不分发任何游戏内容。',
  '游戏资源的版权归原作品与发行方所有；请勿传播资源，也不要用于商业用途。',
  '第三方客户端、修改器，以及来源不明的插件与资源包不在兼容范围内；由此产生的风险与后果由使用者自行承担。',
])

/** 启动时右下角短提示的正文。 */
export const DISCLAIMER_SHORT = 'LioVault 只整理本机已有的游戏资源，不提供、不下载、不分发游戏内容。'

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
 * 是否已经确认过免责声明。
 * @param {Storage|null} [storage] - 可注入的存储，测试用；省略时用 localStorage。
 * @returns {boolean} 存储不可用时返回 false，宁可再看一次也不跳过。
 */
export function hasAcceptedDisclaimer(storage) {
  const store = storage === undefined ? defaultStorage() : storage
  if (!store) return false
  try {
    return store.getItem(DISCLAIMER_KEY) === '1'
  } catch {
    return false
  }
}

/**
 * 记下免责声明已确认。
 * @param {Storage|null} [storage] - 可注入的存储，测试用；省略时用 localStorage。
 * @returns {void}
 */
export function markDisclaimerAccepted(storage) {
  const store = storage === undefined ? defaultStorage() : storage
  if (!store) return
  try {
    store.setItem(DISCLAIMER_KEY, '1')
  } catch {
    // 隐私模式写不进去：本次会话不再弹，刷新后会再出现。
  }
}
