/**
 * 校验闪耀星骑士的演出特效文档。
 *
 * 文档由采集器从 ``Adventure/Effects/AE_*`` 的预制体导出（见
 * ``collector/effects.py``），每层保留 Unity ``ParticleSystem`` 的模块参数、
 * 层在预制体里的累积位移与缩放，以及一张贴图的落盘名。播放层用
 * {@link module:viewer/app/core/story-particles} 在 Canvas 上重放。
 *
 * 身份只认 ``schema`` / ``format`` / ``version`` 三个字段：文档与索引同代际
 * 一起落盘，路径又只允许相对文件名，因此不做跨代际摘要把关。单层参数读不全
 * 时只丢这一层；整份文档一层可用都没有才拒绝，避免把损坏的导出当空特效。
 *
 * @module viewer/app/core/story-effect
 */

/** 本文档格式标识；与像素深渊的 ``dotabyss-effect`` 区分。 */
export const TSKX_EFFECT_FORMAT = 'tskx-effect'

/** 支持的文档版本。 */
export const TSKX_EFFECT_VERSION = 1

/**
 * 断言值是非数组对象。
 * @param {unknown} value - 待检查值。
 * @param {string} label - 报错时用的字段名。
 * @returns {Record<string, unknown>} 原对象。
 */
function record(value, label) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    throw new Error(`${label} 必须是对象`)
  }
  return value
}

/**
 * 断言值是数组。
 * @param {unknown} value - 待检查值。
 * @param {string} label - 报错时用的字段名。
 * @returns {unknown[]} 原数组。
 */
function list(value, label) {
  if (!Array.isArray(value)) throw new Error(`${label} 必须是数组`)
  return value
}

/**
 * 断言值是非空字符串。
 * @param {unknown} value - 待检查值。
 * @param {string} label - 报错时用的字段名。
 * @returns {string} 原字符串。
 */
function text(value, label) {
  if (typeof value !== 'string' || !value) throw new Error(`${label} 必须是非空字符串`)
  return value
}

/**
 * 取有限数。
 * @param {unknown} value - 待检查值。
 * @param {string} label - 报错时用的字段名。
 * @returns {number} 有限数。
 */
function finite(value, label) {
  const number = Number(value)
  if (!Number.isFinite(number)) throw new Error(`${label} 必须是有限数`)
  return number
}

/**
 * 取正整数。
 * @param {unknown} value - 待检查值。
 * @param {string} label - 报错时用的字段名。
 * @returns {number} 正整数。
 */
function positive(value, label) {
  const number = finite(value, label)
  if (!(number > 0)) throw new Error(`${label} 必须大于 0`)
  return number
}

/**
 * 取整数。
 * @param {unknown} value - 待检查值。
 * @param {string} label - 报错时用的字段名。
 * @returns {number} 整数。
 */
function integer(value, label) {
  const number = finite(value, label)
  if (!Number.isInteger(number)) throw new Error(`${label} 必须是整数`)
  return number
}

/**
 * 取布尔值。
 * @param {unknown} value - 待检查值。
 * @param {string} label - 报错时用的字段名。
 * @returns {boolean} 原布尔值。
 */
function flag(value, label) {
  if (typeof value !== 'boolean') throw new Error(`${label} 必须是布尔值`)
  return value
}

/**
 * 取安全的相对路径，拒绝绝对路径与向上跳目录。
 * @param {unknown} value - 待检查值。
 * @param {string} label - 报错时用的字段名。
 * @returns {string} 相对路径。
 */
function safePath(value, label) {
  const path = text(value, label)
  if (/[\\:]/u.test(path) || path.split('/').some((part) => !part || part === '.' || part === '..')) {
    throw new Error(`${label} 必须是安全的相对路径`)
  }
  return path
}

/**
 * 取定长有限数数组。
 * @param {unknown} value - 待检查值。
 * @param {number} size - 期望长度。
 * @param {string} label - 报错时用的字段名。
 * @returns {number[]} 数值数组。
 */
function finiteList(value, size, label) {
  const rows = list(value, label)
  if (rows.length !== size) throw new Error(`${label} 必须是 ${size} 个数值`)
  return rows.map((item, index) => finite(item, `${label}[${index}]`))
}

/**
 * 校验一份演出特效文档。
 *
 * @param {unknown} doc - 特效 JSON。
 * @returns {{pixelsPerUnit: number, layers: object[]}} 白名单文档；无粒子层但
 *   导出器标了 ``playable: false`` 时返回空层。
 */
export function parseStoryEffect(doc) {
  const input = record(doc, '演出特效')
  if (input.schema !== 1) throw new Error(`演出特效 schema 不兼容: ${input.schema}`)
  if (input.format !== TSKX_EFFECT_FORMAT) {
    throw new Error(`演出特效 format 不受支持: ${input.format}`)
  }
  if (input.version !== TSKX_EFFECT_VERSION) {
    throw new Error(`演出特效 version 不受支持: ${input.version}`)
  }
  const pixelsPerUnit = positive(input.pixelsPerUnit, '演出特效 pixelsPerUnit')
  const layers = []
  for (const [index, raw] of list(input.layers, '演出特效 layers').entries()) {
    const label = `演出特效 layers[${index}]`
    try {
      const layer = record(raw, label)
      const tintRecord = layer.tint === undefined ? undefined : record(layer.tint, `${label}.tint`)
      const tint = tintRecord === undefined ? undefined : {
        main: finiteList(tintRecord.main ?? [1, 1, 1, 1], 4, `${label}.tint.main`),
        emission: finiteList(tintRecord.emission ?? [0, 0, 0, 1], 4, `${label}.tint.emission`),
      }
      layers.push({
        name: layer.name === undefined
          ? ''
          : text(layer.name, `${label}.name`),
        file: safePath(layer.file, `${label}.file`),
        position: finiteList(layer.position, 3, `${label}.position`),
        scale: finiteList(layer.scale, 3, `${label}.scale`),
        localScale: layer.localScale === undefined
          ? finiteList(layer.scale, 3, `${label}.scale`)
          : finiteList(layer.localScale, 3, `${label}.localScale`),
        scalingMode: integer(layer.scalingMode ?? 0, `${label}.scalingMode`),
        lengthInSec: positive(layer.lengthInSec, `${label}.lengthInSec`),
        looping: flag(layer.looping, `${label}.looping`),
        startDelay: record(layer.startDelay ?? {}, `${label}.startDelay`),
        blend: layer.blend === 'additive' ? 'additive' : 'alpha',
        renderMode: integer(layer.renderMode ?? 0, `${label}.renderMode`),
        initial: record(layer.initial ?? {}, `${label}.initial`),
        emission: record(layer.emission ?? {}, `${label}.emission`),
        shape: record(layer.shape ?? {}, `${label}.shape`),
        velocity: record(layer.velocity ?? {}, `${label}.velocity`),
        size: record(layer.size ?? {}, `${label}.size`),
        color: record(layer.color ?? {}, `${label}.color`),
        rotation: record(layer.rotation ?? {}, `${label}.rotation`),
        ...(tint ? { tint } : {}),
      })
    } catch {
      // 单层参数不全就跳过这一层；剩多少层就画多少层。
    }
  }
  if (!layers.length) {
    if (input.playable === false) return { pixelsPerUnit, layers }
    throw new Error('演出特效没有可用的粒子层')
  }
  return { pixelsPerUnit, layers }
}
