/**
 * 两个播放页共用的观看设置与调试摘要。
 *
 * 流畅模式落在 `localStorage` 的 `cg-smooth` 键，值为 `"1"` 或 `"0"`；读取与
 * 写入都吞掉存储异常，浏览器禁用本地存储时按关闭处理，页面照常播放。TSKX 与
 * DOTABYSS 共用同一个键，玩家在一个页面开启后，另一个页面也按同一档位起播。
 *
 * 这里只放纯函数与常量，不碰 DOM，也不缓存运行时状态，便于 Node 测试。
 *
 * @module viewer/app/core/playback-settings
 */

import { storyText } from './story.js'

/** 流畅模式的存储键。 */
export const SMOOTH_KEY = 'cg-smooth'

/** 调试侧栏正文预览的默认字符上限。 */
const DEFAULT_PREVIEW_LENGTH = 72

/**
 * Live2D 渲染缓冲的像素预算。
 *
 * 默认值与 `live2d.js` 的历史常量一致（约 1080p 的 1.06 倍）；流畅模式减半，
 * 让全屏动态 CG 少画一半像素。
 */
export const LIVE2D_FRAME_PIXELS = Object.freeze({
  normal: 2_200_000,
  smooth: 1_100_000,
})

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
 * 读取流畅模式。
 * @param {Storage|null} [storage] - 可注入的存储，测试用；省略时用 localStorage。
 * @returns {boolean} 键值为 `"1"` 时为 true，其余（含异常）为 false。
 */
export function readSmoothMode(storage) {
  try {
    const target = storage === undefined ? defaultStorage() : storage
    return target?.getItem?.(SMOOTH_KEY) === '1'
  } catch {
    return false
  }
}

/**
 * 写入流畅模式。
 * @param {boolean} enabled - 是否开启。
 * @param {Storage|null} [storage] - 可注入的存储，测试用；省略时用 localStorage。
 * @returns {boolean} 写入成功为 true；存储不可用或写入异常为 false。
 */
export function writeSmoothMode(enabled, storage) {
  try {
    const target = storage === undefined ? defaultStorage() : storage
    if (typeof target?.setItem !== 'function') return false
    target.setItem(SMOOTH_KEY, enabled ? '1' : '0')
    return true
  } catch {
    return false
  }
}

/**
 * 取 Spine 画布的像素比例上限。
 * @param {number|undefined} devicePixelRatio - 浏览器 DPR。
 * @param {boolean} [smooth=false] - 是否开启流畅模式。
 * @returns {number} 普通模式最高 2，流畅模式最高 1；缺失或非正值按 1 处理。
 */
export function spinePixelRatio(devicePixelRatio, smooth = false) {
  const ratio = Number(devicePixelRatio)
  const validRatio = Number.isFinite(ratio) && ratio > 0 ? ratio : 1
  return Math.min(validRatio, smooth ? 1 : 2)
}

/**
 * 取该档位的 Live2D 像素预算。
 * @param {boolean} smooth - 是否开启流畅模式。
 * @returns {number} 像素预算。
 */
export function live2dPixelBudget(smooth) {
  return smooth ? LIVE2D_FRAME_PIXELS.smooth : LIVE2D_FRAME_PIXELS.normal
}

/**
 * 取后处理开关；流畅模式关掉泛光与色差。
 * @param {boolean} smooth - 是否开启流畅模式。
 * @returns {{bloom: boolean, chroma: boolean}} 后处理选项。
 */
export function postProcessOptions(smooth) {
  return { bloom: !smooth, chroma: !smooth }
}

/**
 * 把正文压成单行预览。
 * @param {unknown} text - 原始正文。
 * @param {number} [maxLength=72] - 最终预览长度上限。
 * @returns {string} 可能带省略号的正文预览。
 */
export function truncatePreview(text, maxLength = DEFAULT_PREVIEW_LENGTH) {
  const value = String(text ?? '')
  const parsedLimit = Number(maxLength)
  const limit = Number.isFinite(parsedLimit) ? Math.max(0, Math.trunc(parsedLimit)) : DEFAULT_PREVIEW_LENGTH
  if (limit === 0) return ''
  if (value.length <= limit) return value
  if (limit === 1) return '…'
  return `${value.slice(0, limit - 1)}…`
}

/**
 * 把 TSKX 剧情指令压成调试侧栏行。
 * @param {object[]} instructions - 剧情指令。
 * @param {number} [maxPreviewLength=72] - 正文预览长度。
 * @returns {{index:number, op:string, line:number|string, speaker:string, preview:string}[]} 摘要。
 */
export function summarizeInstructions(instructions, maxPreviewLength = DEFAULT_PREVIEW_LENGTH) {
  if (!Array.isArray(instructions)) return []
  return instructions.map((instruction, index) => {
    const op = typeof instruction?.op === 'string' ? instruction.op : ''
    const args = Array.isArray(instruction?.args) ? instruction.args : []
    const speaker = op === 'text' ? String(args[0] ?? '') : ''
    const preview = op === 'text'
      ? truncatePreview(storyText(args[1]), maxPreviewLength).replace(/\s+/gu, ' ')
      : ''
    return {
      index,
      op,
      line: instruction?.line ?? '',
      speaker,
      preview,
    }
  })
}

/**
 * 判断某一行是否为当前指令。
 * @param {number} index - 列表项下标。
 * @param {number} currentIndex - 当前指令下标。
 * @returns {boolean} 两者为同一有效非负整数时为 true。
 */
export function isCurrentInstruction(index, currentIndex) {
  return Number.isInteger(index) && index >= 0 && Number.isInteger(currentIndex) && index === currentIndex
}
