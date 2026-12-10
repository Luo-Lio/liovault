import { fetchJson } from './config.js'
import { entryUrl } from './library-view.js'

const EXTENSION_ID = 'tskx-native-ui'
const SUPPORTED_VERSION = 1
const ENTRY_KEY = 'native-ui/tskx.json'
const MAX_DEPTH = 32
const MAX_NODES = 4096

/** @param {unknown} value - 待校验值。@param {string} label - 字段名。@returns {object} 非数组对象。 */
function record(value, label) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error(`${label} 必须是对象`)
  return value
}

/** @param {unknown} value - 待校验值。@param {string} label - 字段名。@returns {Array} 原数组;缺失不当成空集合。 */
function list(value, label) {
  if (!Array.isArray(value)) throw new Error(`${label} 必须是数组`)
  return value
}

/** @param {unknown} value - 待校验值。@param {string} label - 字段名。@returns {number} 有限数值。 */
function number(value, label) {
  if (typeof value !== 'number' || !Number.isFinite(value)) throw new Error(`${label} 必须是有限数值`)
  return value
}

/** @param {unknown} value - 待校验值。@param {string} label - 字段名。@returns {string} 无控制字符的非空文本。 */
function text(value, label) {
  if (typeof value !== 'string' || !value.trim() || /[\u0000-\u001f\u007f]/u.test(value)) throw new Error(`${label} 必须是非空字符串`)
  return value
}

/** @param {unknown} value - 待校验值。@param {string} label - 字段名。@param {number} size - 期望长度。@returns {number[]} 定长数值数组。 */
function doubles(value, label, size) {
  if (!Array.isArray(value) || value.length !== size) throw new Error(`${label} 必须是长度 ${size} 的数组`)
  return value.map((item, index) => number(item, `${label}[${index}]`))
}

/**
 * 校验一份原生 UI 规格:节点树只允许声明过的字段,精灵引用必须落在 sprites 表里。
 * @param {unknown} node - 节点。@param {object} sprites - 精灵表。@param {number} depth - 当前深度。@param {{count: number}} state - 节点计数。@returns {object} 白名单副本。
 */
function parseNode(node, sprites, depth, state) {
  if (depth > MAX_DEPTH) throw new Error(`原生 UI 层级超过 ${MAX_DEPTH} 层`)
  state.count += 1
  if (state.count > MAX_NODES) throw new Error(`原生 UI 节点超过 ${MAX_NODES} 个`)
  const input = record(node, 'root')
  const name = text(input.name, 'node.name')
  if (typeof input.active !== 'boolean') throw new Error(`node.active 必须是布尔值: ${name}`)
  const parsed = {
    name,
    active: input.active,
    x: number(input.x, `node.x: ${name}`),
    y: number(input.y, `node.y: ${name}`),
    w: number(input.w, `node.w: ${name}`),
    h: number(input.h, `node.h: ${name}`),
    pivot: doubles(input.pivot, `node.pivot: ${name}`, 2),
    scale: doubles(input.scale, `node.scale: ${name}`, 2),
    children: [],
  }
  // 原版用绕 Y 轴 180° 的旋转做水平镜像(标题卡右半),等价于 scaleX(-1)。
  if (Object.hasOwn(input, 'mirrorX')) {
    if (typeof input.mirrorX !== 'boolean') throw new Error(`node.mirrorX 必须是布尔值: ${name}`)
    if (input.mirrorX) parsed.mirrorX = true
  }
  // 与左邻共用接缝的镜像半图向内叠的宽度,单位是画布像素;负数或非数字都不接受。
  if (Object.hasOwn(input, 'overlapLeft')) {
    const overlap = number(input.overlapLeft, `node.overlapLeft: ${name}`)
    if (!(overlap > 0)) throw new Error(`node.overlapLeft 必须是正数: ${name}`)
    parsed.overlapLeft = overlap
  }
  if (Object.hasOwn(input, 'sprite')) {
    const sprite = text(input.sprite, `node.sprite: ${name}`)
    if (!Object.hasOwn(sprites, sprite)) throw new Error(`节点引用了未声明的精灵: ${sprite}`)
    parsed.sprite = sprite
  }
  if (Object.hasOwn(input, 'states')) {
    const states = record(input.states, `node.states: ${name}`)
    const off = text(states.off, `node.states.off: ${name}`)
    const on = text(states.on, `node.states.on: ${name}`)
    if (!Object.hasOwn(sprites, off)) throw new Error(`节点开关态引用了未声明的精灵: ${off}`)
    if (!Object.hasOwn(sprites, on)) throw new Error(`节点开关态引用了未声明的精灵: ${on}`)
    parsed.states = { off, on }
  }
  if (!Array.isArray(input.children)) throw new Error(`node.children 必须是数组: ${name}`)
  parsed.children = input.children.map((child) => parseNode(child, sprites, depth + 1, state))
  return parsed
}

/**
 * 解释原生 UI 文档;不改动入参,不认识的版本直接拒绝。
 * @param {unknown} doc - 库内 ``native-ui/tskx.json`` 的内容。
 * @param {{supportedVersion?: number}} [options] - 解释器支持的最高版本。
 * @returns {{canvas: {width: number, height: number}, sprites: object, root: object}} 规范化副本;时间/空间 O(节点数)。
 */
export function interpretNativeUi(doc, { supportedVersion = SUPPORTED_VERSION } = {}) {
  const input = record(doc, '原生 UI 规格')
  if (input.id !== EXTENSION_ID) throw new Error(`未知原生 UI 规格: ${input.id}`)
  if (!Number.isSafeInteger(input.version) || input.version < 1) throw new Error('原生 UI 版本必须是正安全整数')
  if (input.version > supportedVersion) throw new Error(`不兼容的原生 UI 规格: v${input.version}`)
  if (input.schema !== 1) throw new Error(`原生 UI 格式不兼容: schema=${input.schema}`)
  const canvas = record(input.canvas, 'canvas')
  const spritesInput = record(input.sprites, 'sprites')
  const sprites = {}
  for (const [name, value] of Object.entries(spritesInput)) {
    const sprite = record(value, `sprites.${name}`)
    const parsedSprite = {
      file: text(sprite.file, `sprites.${name}.file`),
      // 顺序与 CSS border-image-slice 一致:上 右 下 左。
      border: doubles(sprite.border, `sprites.${name}.border`, 4),
    }
    // 原始像素尺寸是可选的:缺了就当"不知道原图多大",退回整幅拉伸。
    if (sprite.width !== undefined) parsedSprite.width = number(sprite.width, `sprites.${name}.width`)
    if (sprite.height !== undefined) parsedSprite.height = number(sprite.height, `sprites.${name}.height`)
    sprites[text(name, 'sprites key')] = parsedSprite
  }
  const root = parseNode(input.root, sprites, 0, { count: 0 })
  const defaults = input.defaults === undefined ? { forceActive: [] } : record(input.defaults, 'defaults')
  const forceActive = defaults.forceActive === undefined
    ? []
    : list(defaults.forceActive, 'defaults.forceActive').map((name, index) => text(name, `defaults.forceActive[${index}]`))
  return {
    canvas: { width: number(canvas.width, 'canvas.width'), height: number(canvas.height, 'canvas.height') },
    sprites,
    forceActive,
    root,
  }
}

/**
 * 把一个节点换算成 CSS 定位串。UGUI 的 y 从父节点底边向上,CSS 的 ``bottom`` 同义,
 * 因此这里不做任何翻转;缩放交给 ``transform``,枢轴决定缩放原点。
 * @param {object} node - 已规范化的节点。@returns {string} 可直接写进 style 的声明串。
 */
export function nodeStyle(node) {
  const [px, py] = node.pivot
  const [sx, sy] = node.scale
  // mirrorX 是原版「绕 Y 轴转 180°」的等价写法:绕枢轴水平翻转,位置与枢轴都不变。
  const mx = node.mirrorX ? -sx : sx
  // overlapLeft 是给「与左邻共用接缝的镜像半图」留的叠边:向左多铺一点盖住亚像素缝,
  // 外缘位置不变,所以只加宽、不改右边界。
  const overlap = node.overlapLeft ?? 0
  return [
    `left:${node.x - overlap}px`, `bottom:${node.y}px`, `width:${node.w + overlap}px`, `height:${node.h}px`,
    `transform-origin:${px * 100}% ${(1 - py) * 100}%`, `transform:scale(${mx},${sy})`,
  ].join(';')
}

/**
 * 找出库里的原生 UI 声明条目。
 * @param {{entries: object[]}} index - 代际索引。@returns {object|null} 条目;没有声明时返回 null。
 */
export function findNativeEntry(index) {
  record(index, 'index')
  if (!Array.isArray(index.entries)) throw new Error('index.entries 必须是数组')
  return index.entries.find((entry) => entry?.key === ENTRY_KEY && entry.tags?.includes('native-ui')) ?? null
}

/**
 * 拼某个图集文件在同代际里的地址;只允许条目内声明过的文件。
 * @param {string} assetBase - 代际根路径。@param {object} entry - 原生 UI 条目。@param {string} file - 图集文件名。@returns {string} 可直接给 img.src 的地址。
 */
export function spriteUrl(assetBase, entry, file) {
  const match = (entry.files ?? []).filter((item) => typeof item.path === 'string' && item.path.endsWith(`/${file}`))
  if (match.length !== 1) throw new Error(`原生 UI 图集缺失或歧义: ${file}`)
  return entryUrl(assetBase, { key: entry.key, files: match }, match[0].role)
}

/**
 * 从代际索引加载原生 UI 规格;没有声明时返回 null,不把"没有"当成错误。
 * @param {{entries: object[]}} index - 代际索引。@param {string} assetBase - 代际根路径。@param {{fetchImpl?: typeof fetch}} [options] - 可注入 fetch。
 * @returns {Promise<object|null>} 规格;无声明时为 null;缺文件、格式不符一律抛错。
 */
export async function loadNativeUi(index, assetBase, { fetchImpl } = {}) {
  const entry = findNativeEntry(index)
  if (entry === null) return null
  const url = entryUrl(assetBase, entry, 'text')
  return interpretNativeUi(await fetchJson(url, { fetchImpl }))
}
