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

/** 弱码模式的存储键。 */
export const MOSAIC_KEY = 'cg-weak-mosaic'

/**
 * 马赛克强度的可选档位，从标准到去码。
 *
 * 着色器按 `1000 / size` 取每轴块数，所以 0.5 是块数翻倍、0.25 是再翻倍；
 * 0 不缩放，而是直接跳过马赛克层。
 */
export const MOSAIC_LEVELS = Object.freeze([1, 0.5, 0.25, 0])

/** 默认档位：弱码。 */
export const DEFAULT_MOSAIC_SCALE = 0.5

/**
 * 把任意输入归一成合法档位。
 *
 * `null`、空串与布尔值不当作 0，避免「没有记录」被读成去码。
 * @param {unknown} value - 候选值。
 * @returns {number} 合法档位；非法值回落到默认档。
 */
export function normalizeMosaicScale(value) {
  if (value === null || value === undefined || typeof value === 'boolean' || String(value).trim() === '') {
    return DEFAULT_MOSAIC_SCALE
  }
  const scale = Number(value)
  return MOSAIC_LEVELS.includes(scale) ? scale : DEFAULT_MOSAIC_SCALE
}

/** 调试侧栏正文预览的默认字符上限。 */
const DEFAULT_PREVIEW_LENGTH = 72

/**
 * Live2D 渲染缓冲的像素预算。
 *
 * 普通档约等于 1080p 的 2 倍：1080p 全屏（约 207 万 CSS 像素）在 2 倍屏上
 * 能拿到约 1.4 倍的渲染分辨率，动态 CG 不再因为预算封顶而发虚。流畅模式
 * 仍压到约 1080p 的一半，让全屏动态 CG 少画一半像素。
 */
export const LIVE2D_FRAME_PIXELS = Object.freeze({
  normal: 4_200_000,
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
 * 读取马赛克强度档位。
 * @param {Storage|null} [storage] - 可注入的存储，测试用；省略时用 localStorage。
 * @returns {number} 合法档位；没有记录、坏值或存储异常时为默认档。
 */
export function readMosaicScale(storage) {
  try {
    const target = storage === undefined ? defaultStorage() : storage
    return normalizeMosaicScale(target?.getItem?.(MOSAIC_KEY))
  } catch {
    return DEFAULT_MOSAIC_SCALE
  }
}

/**
 * 写入马赛克强度档位。
 * @param {number} scale - 档位；非法值写成默认档。
 * @param {Storage|null} [storage] - 可注入的存储，测试用；省略时用 localStorage。
 * @returns {boolean} 写入成功为 true；存储不可用或写入异常为 false。
 */
export function writeMosaicScale(scale, storage) {
  try {
    const target = storage === undefined ? defaultStorage() : storage
    if (typeof target?.setItem !== 'function') return false
    target.setItem(MOSAIC_KEY, String(normalizeMosaicScale(scale)))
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
