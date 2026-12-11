/**
 * 剧情演出粒子：把预制体里的粒子层按 Canvas 2D 重放。
 *
 * 文档由导出器从 Unity 预制体读出（像素深渊的 ``Effects/Novel`` 与闪耀星骑士的
 * ``Adventure/Effects`` 共用同一套导出），每层保留原始的 Unity ``ParticleSystem``
 * 模块（发射、形状、速度、尺寸、颜色、旋转），再加上该层在预制体里的累积位移与
 * 缩放。Unity 的渲染管线不在浏览器里，所以这里按同样的曲线与发射规则自己排粒子
 * 的出生时刻与轨迹。
 *
 * 与点击特效的差别在规模：点击特效只有一簇固定层，演出特效是完整预制体，
 * 层数多、有层级位移、有循环发射与一次性爆发，采样状态按种子确定，回看同一条
 * 命令得到的画面一致。
 *
 * 不支持的部分：网格粒子（``renderMode === 4``）与自定义着色器的扭曲效果仍按
 * 公告板绘制，画出来与 Unity 有差异。
 *
 * @module viewer/app/core/story-particles
 */

/** 设计稿尺寸；导出文档的坐标与尺寸都以它为基准。 */
const DESIGN_WIDTH = 1920
const DESIGN_HEIGHT = 1080
/** 单层单帧最多排多少颗粒子：爆发层给再大的数量也不拖垮主线程。 */
const MAX_LAYER_PARTICLES = 300
/** 整帧粒子上限；超出后只画已经排好的部分。 */
const MAX_FRAME_PARTICLES = 900
/** 单层寿命下限，避免除零把粒子瞬移。 */
const MIN_LIFETIME = 0.01

/**
 * 采样 Unity 的 MinMaxCurve。
 *
 * ``minMaxState`` 为 1 时读 ``maxCurve.m_Curve`` 的关键帧（三次 Hermite），
 * 其余情况取常数 ``scalar``；曲线为空也退回常数。
 *
 * @param {object|null} spec - MinMaxCurve 字段。
 * @param {number} time - 归一化时间（0–1）。
 * @returns {number} 曲线值。
 */
export function particleCurve(spec, time) {
  if (!spec || spec.minMaxState !== 1) return Number(spec?.scalar ?? 1)
  const scalar = Number(spec.scalar ?? 1)
  const keys = spec.maxCurve?.m_Curve || []
  if (!keys.length) return scalar
  const right = keys.findIndex((key) => key.time >= time)
  if (right === 0) return keys[0].value * scalar
  if (right < 0) return keys.at(-1).value * scalar
  const a = keys[right - 1]
  const b = keys[right]
  const duration = b.time - a.time
  if (!(duration > 0)) return b.value * scalar
  const t = (time - a.time) / duration
  const t2 = t * t
  const t3 = t2 * t
  const value = (2 * t3 - 3 * t2 + 1) * a.value
    + (t3 - 2 * t2 + t) * a.outSlope * duration
    + (-2 * t3 + 3 * t2) * b.value
    + (t3 - t2) * b.inSlope * duration
  return value * scalar
}

/**
 * 采样 Unity 的颜色渐变。
 *
 * 关键帧时间存在 ``ctimeN``（颜色）或 ``atimeN``（透明度）里，取值 0–65535；
 * 播放层只用到 8 个固定槽位。颜色返回 0–255 的三元组，透明度返回 0–1。
 *
 * @param {object|null} value - Gradient 字段。
 * @param {number} time - 归一化时间（0–1）。
 * @param {boolean} [alpha=false] - true 时取透明度而不是颜色。
 * @returns {number[]|number} 颜色三元组或透明度。
 */
export function particleGradient(value, time, alpha = false) {
  const count = Number(value?.[alpha ? 'm_NumAlphaKeys' : 'm_NumColorKeys'] ?? 0)
  if (!value || !(count > 0)) return alpha ? 0 : [255, 255, 255]
  const prefix = alpha ? 'atime' : 'ctime'
  const keys = Array.from({ length: Math.min(count, 8) }, (_, index) => ({
    time: Number(value[`${prefix}${index}`] ?? 0) / 65535,
    color: value[`key${index}`] || { r: 1, g: 1, b: 1, a: 1 },
  })).sort((left, right) => left.time - right.time)
  const right = keys.findIndex((key) => key.time >= time)
  const a = right <= 0 ? keys[right < 0 ? keys.length - 1 : 0] : keys[right - 1]
  const b = right < 0 ? a : keys[right]
  const span = b.time - a.time
  const t = a === b || !(span > 0) ? 0 : (time - a.time) / span
  if (alpha) return a.color.a + (b.color.a - a.color.a) * t
  return ['r', 'g', 'b'].map((channel) => Math.round(
    (a.color[channel] + (b.color[channel] - a.color[channel]) * t) * 255,
  ))
}

/**
 * 由种子取一个 0–1 的伪随机数。
 *
 * 参考实现用同一公式，好处是同一条命令在回看时排出的粒子完全一致。
 *
 * @param {number} seed - 任意数值种子。
 * @returns {number} 0–1 的伪随机数。
 */
export function particleRandom(seed) {
  const value = Math.sin(seed * 12.9898 + 78.233) * 43758.5453
  return value - Math.floor(value)
}

/**
 * 采样一个 Unity ``MinMaxCurve``。
 *
 * ``minMaxState`` 为 3（``TwoConstants``）时在 ``minScalar`` 与 ``scalar`` 之间
 * 按种子取随机值；其余情况交给 :func:`particleCurve` 读关键帧或常数。
 *
 * @param {object|null} spec - ``MinMaxCurve`` 字段。
 * @param {number} time - 归一化时间（0–1）。
 * @param {number} [seed=0] - 随机种子，仅 ``TwoConstants`` 用得到。
 * @returns {number} 采样值。
 */
export function particleSample(spec, time, seed = 0) {
  if (!spec) return 0
  if (spec.minMaxState === 3) {
    const low = Number(spec.minScalar ?? spec.scalar ?? 0)
    const high = Number(spec.scalar ?? low)
    return low + (high - low) * particleRandom(seed)
  }
  return particleCurve(spec, time)
}

/**
 * 排出一层在这一帧里存活粒子的出生表。
 *
 * 发射分两路：``rateOverTime`` 按固定频率连续产卵，``m_Bursts`` 在每轮循环的
 * 固定时刻一次性喷一簇。只排寿命窗口内的粒子，超过上限就不再排。
 *
 * @param {object} layer - 层参数。
 * @param {number} layerIndex - 层序号，参与种子。
 * @param {number} elapsed - 特效已播放的秒数。
 * @param {number} [limit=MAX_LAYER_PARTICLES] - 本层本帧的粒子上限。
 * @returns {{time: number, seeds: Array<[number, number]>}} 层内时间与
 *     ``[粒子序号, 出生时刻]`` 列表；未到启动时刻时 ``time`` 为 ``-1``。
 */
export function particleSeeds(layer, layerIndex, elapsed, limit = MAX_LAYER_PARTICLES) {
  const emission = layer.emission || {}
  if (emission.enabled === false) return { time: -1, seeds: [] }
  const time = elapsed - particleSample(layer.startDelay, 0, layerIndex)
  if (!(time >= 0)) return { time: -1, seeds: [] }
  const initial = layer.initial || {}
  const life = Math.max(
    MIN_LIFETIME,
    particleSample(initial.startLifetime, 0, layerIndex) || 1,
  )
  const windowStart = Math.max(0, time - life)
  const length = Math.max(MIN_LIFETIME, Number(layer.lengthInSec) || 1)
  const seeds = []
  const rate = Math.max(0, particleSample(emission.rateOverTime, 0, layerIndex))
  if (rate > 0) {
    const first = Math.max(0, Math.floor(windowStart * rate))
    const last = Math.min(Math.floor(time * rate), first + limit - 1)
    for (let index = first; index <= last; index += 1) {
      const born = index / rate
      // 不循环的层只发射一轮；超出一轮时长的不再产卵。
      if (layer.looping || born < length) seeds.push([index, born])
    }
  }
  // 循环发射的层每一轮都会重新触发爆发；只回看寿命覆盖得到的那几轮。
  const cycles = layer.looping ? Math.floor(time / length) : 0
  const firstCycle = layer.looping ? Math.max(0, cycles - Math.ceil(life / length)) : 0
  for (let cycle = firstCycle; cycle <= cycles; cycle += 1) {
    for (const burst of emission.m_Bursts || []) {
      const born = cycle * length + (Number(burst.time) || 0)
      if (born > time || born < windowStart) continue
      const count = Math.min(
        limit,
        Math.max(0, Math.round(particleSample(burst.countCurve, 0, cycle))),
      )
      for (let index = 0; index < count; index += 1) {
        seeds.push([10000 + cycle * 1000 + index, born])
      }
    }
  }
  return { time, seeds }
}

/**
 * 取一层的尺寸缩放。
 *
 * Unity 的 ``scalingMode`` 决定粒子尺寸吃哪一级缩放：``Hierarchy``(0) 吃父级累积，
 * ``Local``(1) 只吃自身局部缩放，``Shape``(2) 由形状决定、整体缩放不影响尺寸。
 * 一律按累积缩放算会把 5× 的魔法阵放大成整屏，所以这里分开取。文档由旧导出器
 * 生成、没有这两个字段时退回累积缩放。
 *
 * @param {object} layer - 层参数。
 * @returns {[number, number]} x / y 方向的缩放（已取绝对值）。
 */
export function sizeScale(layer) {
  const mode = Number(layer?.scalingMode ?? 0)
  const source = mode === 1 ? (layer?.localScale ?? layer?.scale) : layer?.scale
  if (mode === 2) return [1, 1]
  const pick = (value, index) => {
    const number = Math.abs(Number(value?.[index]))
    return Number.isFinite(number) && number > 0 ? number : 1
  }
  return [pick(source, 0), pick(source, 1)]
}

/**
 * 取一层的综合染色。
 *
 * Unity 里粒子颜色是三部分相乘：材质脚本的主贴图色（``tint.main``）、
 * 粒子起始色（``startColor``）与贴图本身；自发光色（``tint.emission``）
 * 再以加色叠一遍。导出文档没有 ``tint`` 时按白色无染色处理，与旧文档兼容。
 * 起始色只取 ``maxColor``：双色随机（``TwoColors``）逐颗不同的部分画不出来，
 * 按上限色近似。
 *
 * @param {object} layer - 层参数。
 * @returns {{r: number, g: number, b: number, a: number, glow: number}}
 *   逐通道乘子（0–1）与自发光强度（0–1）。
 */
export function particleTint(layer) {
  const clamp01 = (value) => Math.max(0, Math.min(1, value))
  const channel = (value, fallback) => {
    const parsed = Number(value)
    return Number.isFinite(parsed) ? parsed : fallback
  }
  const main = layer?.tint?.main || [1, 1, 1, 1]
  const start = layer?.initial?.startColor?.maxColor || {}
  const emission = layer?.tint?.emission || [0, 0, 0, 1]
  return {
    r: clamp01(channel(main[0], 1) * channel(start.r, 1)),
    g: clamp01(channel(main[1], 1) * channel(start.g, 1)),
    b: clamp01(channel(main[2], 1) * channel(start.b, 1)),
    a: clamp01(channel(main[3], 1) * channel(start.a, 1)),
    glow: clamp01(((channel(emission[0], 0) + channel(emission[1], 0) + channel(emission[2], 0)) / 3) / 2),
  }
}

/**
 * 一段演出特效的播放实例。
 *
 * 画布固定按设计稿尺寸排布，再由 CSS 铺满宿主，因此脚本坐标不需要按视口换算。
 */
export class StoryParticles {
  /**
   * @param {HTMLElement} host - 承载画布的宿主（``.dotabyss-effect-host``）。
   * @param {object} data - 已校验的特效文档（见 ``parseEffect``）。
   * @param {object} options - 播放参数。
   * @param {(path: string) => string} options.asset - 代际相对路径 → 同源地址。
   * @param {() => number} options.clock - 剧本时间（秒）。
   * @param {number} [options.start=0] - 开始播放时的剧本时间。
   * @param {Document} [options.document] - 文档对象。
   */
  constructor(host, data, { asset, clock, start = 0, document: doc = globalThis.document }) {
    this.host = host
    this.data = data
    this.clock = clock
    this.start = start
    this.document = doc
    this.images = new Map()
    this.tinted = new Map()
    this.disposed = false
    this.failed = false
    this.frame = 0
    this.canvas = doc.createElement('canvas')
    this.canvas.className = 'dotabyss-effect-canvas'
    this.canvas.width = DESIGN_WIDTH
    this.canvas.height = DESIGN_HEIGHT
    this.canvas.setAttribute('aria-hidden', 'true')
    host.append(this.canvas)
    const files = [...new Set((data.layers || []).map((layer) => layer.file).filter(Boolean))]
    this.ready = Promise.all(files.map((file) => new Promise((resolve) => {
      const url = asset(file)
      // 索引里缺这张贴图时 asset 返回空串:直接跳过,别把空地址塞给 Image。
      if (!url) {
        resolve()
        return
      }
      const image = new Image()
      image.onload = () => {
        this.images.set(file, image)
        resolve()
      }
      image.onerror = () => resolve()
      image.src = url
    }))).then(() => {
      if (this.disposed) return
      // 一张贴图都没读到时只剩空白画布，直接停掉，别让空循环一直跑。
      this.failed = this.images.size === 0
      if (this.failed) return
      this.draw()
    })
  }

  /** @returns {void} 停掉动画并移除画布。 */
  destroy() {
    this.disposed = true
    if (this.frame) cancelAnimationFrame(this.frame)
    this.frame = 0
    this.canvas.remove()
    this.images.clear()
    this.tinted.clear()
  }

  /**
   * 取一层实际要画的贴图：按该层染色把原图乘一遍并缓存。
   *
   * 同一张贴图被多层共用时各层颜色不同（如 RomanceShine 的白色方块被染成
   * 粉、黄、蓝、紫），所以缓存按层序号存。染色画布建不出来（测试替身、
   * 画布不可用）时退回原图，至少不丢画面。
   *
   * @param {object} layer - 层参数。
   * @param {number} layerIndex - 层序号。
   * @returns {HTMLImageElement|HTMLCanvasElement|null} 可绘制对象；贴图未就绪时为 ``null``。
   */
  layerImage(layer, layerIndex) {
    if (this.tinted.has(layerIndex)) return this.tinted.get(layerIndex)
    const image = this.images.get(layer.file)
    if (!image) return null
    const tint = particleTint(layer)
    let result = image
    if (tint.r !== 1 || tint.g !== 1 || tint.b !== 1) {
      try {
        const canvas = this.document.createElement('canvas')
        canvas.width = image.naturalWidth || image.width
        canvas.height = image.naturalHeight || image.height
        const context = canvas.getContext('2d')
        if (!context || !(canvas.width > 0) || !(canvas.height > 0)) throw new Error('染色画布不可用')
        context.drawImage(image, 0, 0)
        context.globalCompositeOperation = 'multiply'
        context.fillStyle = `rgb(${Math.round(tint.r * 255)}, ${Math.round(tint.g * 255)}, ${Math.round(tint.b * 255)})`
        context.fillRect(0, 0, canvas.width, canvas.height)
        context.globalCompositeOperation = 'destination-in'
        context.drawImage(image, 0, 0)
        result = canvas
      } catch {
        result = image
      }
    }
    this.tinted.set(layerIndex, result)
    return result
  }

  /**
   * 画一帧。
   * @returns {void} 无返回值；下一帧用 ``requestAnimationFrame`` 续排。
   */
  draw() {
    if (this.disposed) return
    const context = this.canvas.getContext('2d')
    if (!context) return
    const elapsed = this.clock() - this.start
    context.clearRect(0, 0, DESIGN_WIDTH, DESIGN_HEIGHT)
    let budget = MAX_FRAME_PARTICLES
    for (const [index, layer] of (this.data.layers || []).entries()) {
      if (budget <= 0) break
      budget -= this.paintLayer(context, layer, index, elapsed, budget)
    }
    this.frame = requestAnimationFrame(() => this.draw())
  }

  /**
   * 画一层：先按发射规则排出本帧存活的粒子，再逐颗画。
   *
   * @param {CanvasRenderingContext2D} context - 画布上下文。
   * @param {object} layer - 层参数。
   * @param {number} layerIndex - 层序号，参与种子。
   * @param {number} elapsed - 特效已播放的秒数。
   * @param {number} budget - 本帧还能画多少颗。
   * @returns {number} 这一层实际画了多少颗。
   */
  paintLayer(context, layer, layerIndex, elapsed, budget) {
    const { time, seeds } = particleSeeds(layer, layerIndex, elapsed, budget)
    if (!seeds.length) return 0
    context.globalCompositeOperation = layer.blend === 'additive' ? 'lighter' : 'source-over'
    let painted = 0
    for (const [id, born] of seeds) {
      if (painted >= budget) break
      if (this.paintParticle(context, layer, layerIndex, id, born, time)) painted += 1
    }
    context.globalCompositeOperation = 'source-over'
    return painted
  }

  /**
   * 画一颗粒子；落在寿命外或读不到贴图时跳过。
   *
   * @param {CanvasRenderingContext2D} context - 画布上下文。
   * @param {object} layer - 层参数。
   * @param {number} layerIndex - 层序号，参与种子。
   * @param {number} id - 粒子序号。
   * @param {number} born - 出生时刻（秒）。
   * @param {number} time - 该层已播放的秒数。
   * @returns {boolean} 是否画了一颗。
   */
  paintParticle(context, layer, layerIndex, id, born, time) {
    const image = this.layerImage(layer, layerIndex)
    if (!image) return false
    const seed = id + layerIndex * 541
    const initial = layer.initial || {}
    const age = time - born
    const lifetime = Math.max(MIN_LIFETIME, particleSample(initial.startLifetime, 0, seed) || 1)
    const t = age / lifetime
    if (!(t >= 0 && t <= 1)) return false
    const angle = particleRandom(seed + 1) * Math.PI * 2
    const shape = layer.shape || {}
    let x = Number(layer.position?.[0]) || 0
    let y = Number(layer.position?.[1]) || 0
    if (shape.enabled) {
      const radius = particleSample(shape.radius, 0, seed + 2)
        || Number(shape.radius?.scalar) || 1
      const spread = particleRandom(seed + 3)
      x += Math.cos(angle) * radius * (Number(shape.m_Scale?.x) || 1) * spread
      y += Math.sin(angle) * radius * (Number(shape.m_Scale?.y) || 1) * spread
    }
    const velocity = layer.velocity || {}
    if (velocity.enabled) {
      x += particleSample(velocity.x, t, seed + 4) * age
      y += particleSample(velocity.y, t, seed + 5) * age
    } else {
      const speed = particleSample(initial.startSpeed, 0, seed + 6)
      x += Math.cos(angle) * speed * age
      y += Math.sin(angle) * speed * age
    }
    const factor = layer.size?.enabled ? particleSample(layer.size.curve, t, seed) : 1
    const unit = Number(this.data.pixelsPerUnit) || 108
    const [scaleX, scaleY] = sizeScale(layer)
    const size = particleSample(initial.startSize, 0, seed + 7) * factor * unit * scaleX
    const height = initial.size3D
      ? particleSample(initial.startSizeY, 0, seed + 7) * factor * unit * scaleY
      : size
    if (!(size > 0) || !(height > 0)) return true
    const tint = particleTint(layer)
    const fade = layer.color?.enabled
      ? particleGradient(layer.color.gradient?.maxGradient, t, true)
      : 1
    const alpha = Math.max(0, Math.min(1, tint.a * fade))
    if (!(alpha > 0)) return true
    const rotation = particleSample(initial.startRotation, 0, seed + 8)
      + (layer.rotation?.enabled ? particleSample(layer.rotation.curve, t, seed) * age : 0)
    context.save()
    context.translate(
      DESIGN_WIDTH / 2 + x * unit,
      DESIGN_HEIGHT / 2 - y * unit,
    )
    context.rotate(rotation)
    context.globalAlpha = alpha
    context.drawImage(image, -size / 2, -height / 2, size, height)
    if (tint.glow > 0) {
      // 自发光按加色再叠一遍；画布颜色封顶在 255，HDR 部分只保留亮度感。
      context.globalCompositeOperation = 'lighter'
      context.globalAlpha = alpha * tint.glow
      context.drawImage(image, -size / 2, -height / 2, size, height)
    }
    context.restore()
    return true
  }
}
