/**
 * ADV 演出指令的纯语义:参数解析、颜色、补间相位、阻塞判断。
 *
 * 这些规则从全部剧本的实际用法里取证得来,与 DOM 无关,
 * 单独成模块让它们可以在没有舞台的情况下被单元测试钉住。播放层只负责把结果
 * 画到原生 UI 舞台上。
 *
 * @module viewer/app/core/adv-effects
 */

/**
 * 解析 ``time=0.5 x=-350`` 形态的参数串(Tween/Shake 的 Arg3/Arg5)。
 *
 * 只取数值项;``color=...`` 这类非数值键不进结果——ColorTo 本来就不由数值消费方处理。
 * 键名统一小写,剧本里大小写混写是常态。
 * @param {string} text - 参数串。 @returns {Record<string, number>} 键值表;空串给空对象。
 */
export function parseParams(text) {
  const out = {}
  for (const match of String(text ?? '').matchAll(/([a-zA-Z]+)\s*=\s*(-?[\d.]+)/gu)) {
    const value = Number(match[2])
    if (Number.isFinite(value)) out[match[1].toLowerCase()] = value
  }
  return out
}

/** 补间的缓动函数表;剧本里只出现 easeOutQuad,缺省走线性。 */
const EASINGS = {
  linear: (t) => t,
  easeoutquad: (t) => t * (2 - t),
}

/**
 * 按剧本里的缓动名取缓动函数。不认识的名字(含空串)回线性——
 * 原版缺省即线性,不猜成别的曲线。
 * @param {string} name - Tween 的 Arg4,如 ``easeOutQuad``。 @returns {(t: number) => number} 缓动函数。
 */
export function easingOf(name) {
  return EASINGS[String(name ?? '').trim().toLowerCase()] ?? EASINGS.linear
}

/**
 * pingPong 补间的相位折返:进度落在第几段就按段内比例走,奇数段反向。
 *
 * ``pingPong=N`` 表示去 N 段、每段末折返,所以**偶数段数结束时回到起点**——
 * 这是剧本里摇晃小动作的标准写法;奇数段数(少数写法)停在终点。
 * @param {number} progress - 归一进度(0~1)。@param {number} loops - 总段数,至少 1。
 * @returns {number} 0~1 的段内比例,可直接喂缓动函数。
 */
export function pingPongFraction(progress, loops) {
  const total = Math.max(1, loops)
  const phase = Math.min(1, Math.max(0, progress)) * total
  const segment = Math.floor(phase)
  let fraction = phase - segment
  if (segment % 2 === 1) fraction = 1 - fraction
  return fraction
}

/**
 * 认识剧本里出现过的颜色写法:``black`` / ``white`` / ``#RGB`` / ``#RRGGBB`` / ``#RRGGBBAA``。
 * 不认识的名字(含空串)返回 null,由调用方决定沿用当前色罩,不瞎猜。
 * @param {string} raw - FadeOut/FadeIn 的 Arg1。 @returns {string|null} 可直接给 CSS 的颜色。
 */
export function parseFadeColor(raw) {
  const text = String(raw ?? '').trim().toLowerCase()
  if (!text) return null
  if (/^#(?:[0-9a-f]{3}|[0-9a-f]{6}|[0-9a-f]{8})$/u.test(text)) return text
  if (text === 'black') return '#000000'
  if (text === 'white') return '#ffffff'
  return null
}

/**
 * 解析 Tween 的 color= 参数为 RGB 通道。8 位颜色按 #RRGGBBAA 读取 alpha。
 * @param {string} raw - 颜色文本。 @returns {{tint: [number, number, number], alpha: number|null}|null} 颜色通道。
 */
export function parseTweenColor(raw) {
  const color = parseFadeColor(raw)
  if (!color) return null
  let hex = color.slice(1)
  if (hex.length === 3) hex = [...hex].map((digit) => `${digit}${digit}`).join('')
  const alpha = hex.length === 8 ? Number.parseInt(hex.slice(6, 8), 16) / 255 : null
  if (hex.length === 8) hex = hex.slice(0, 6)
  return {
    tint: [0, 2, 4].map((index) => Number.parseInt(hex.slice(index, index + 2), 16) / 255),
    alpha,
  }
}

/**
 * 按剧本 Tween 列生成补间计划。Move/Scale/Rotate/Alpha/Color 共用一套时长、循环和等待语义。
 * @param {(string|number)[]} args - Tween 指令参数表。@param {object} [current] - 当前变换状态。
 * @returns {{command: string, from: object, to: object, channels: string[], durationMs: number,
 *   loops: number, noWait: boolean, easing: (t: number) => number, mode: string, punch: object}} 可执行补间计划。
 */
export function tweenPlan(args = [], current = {}) {
  const command = String(args?.[1] ?? '').trim().toLowerCase()
  const paramsText = String(args?.[2] ?? '')
  const params = parseParams(paramsText)
  const options = parseParams(String(args?.[4] ?? ''))
  const to = {
    x: Number.isFinite(current.x) ? current.x : 0,
    y: Number.isFinite(current.y) ? current.y : 0,
    scaleX: Number.isFinite(current.scaleX) ? current.scaleX : 1,
    scaleY: Number.isFinite(current.scaleY) ? current.scaleY : 1,
    rotation: Number.isFinite(current.rotation) ? current.rotation : 0,
    alpha: Number.isFinite(current.alpha) ? current.alpha : 1,
    tint: Array.isArray(current.tint) && current.tint.length >= 3
      ? current.tint.slice(0, 3).map((value) => Number.isFinite(value) ? value : 1)
      : [1, 1, 1],
  }
  const from = { ...to, tint: [...to.tint] }
  const channels = []
  const punch = {}
  const colorText = paramsText.match(/(?:^|\s)color\s*=\s*(#[0-9a-f]+|black|white)(?=\s|$)/iu)?.[1]
  const color = parseTweenColor(colorText)

  if (command === 'moveto' || command === 'moveby') {
    for (const axis of ['x', 'y']) {
      if (params[axis] === undefined) continue
      to[axis] = command === 'moveto' ? params[axis] : from[axis] + params[axis]
      channels.push(axis)
    }
  } else if (command === 'scaleto') {
    for (const [axis, channel] of [['x', 'scaleX'], ['y', 'scaleY']]) {
      if (params[axis] === undefined) continue
      to[channel] = params[axis]
      channels.push(channel)
    }
  } else if (command === 'rotateto') {
    if (params.x !== undefined) {
      to.rotation = params.x
      channels.push('rotation')
    }
  } else if (command === 'alphato') {
    if (params.alpha !== undefined) {
      to.alpha = params.alpha
      channels.push('alpha')
    }
  } else if (command === 'colorto') {
    if (color) {
      to.tint = [...color.tint]
      channels.push('tint')
      if (color.alpha !== null) to.alpha = color.alpha
    }
    for (const [index, channel] of ['r', 'g', 'b'].entries()) {
      if (params[channel] === undefined) continue
      to.tint[index] = params[channel]
      if (!channels.includes('tint')) channels.push('tint')
    }
    if (params.alpha !== undefined) to.alpha = params.alpha
    if (params.alpha !== undefined || color?.alpha !== null && color?.alpha !== undefined) {
      channels.push('alpha')
    }
  } else if (command === 'punchposition') {
    for (const axis of ['x', 'y']) {
      if (params[axis] === undefined) continue
      punch[axis] = params[axis]
      channels.push(axis)
    }
  }

  const rawPunchDuration = args?.[5]
  const punchDuration = typeof rawPunchDuration === 'number'
    ? rawPunchDuration
    : typeof rawPunchDuration === 'string' && rawPunchDuration.trim() !== ''
      ? Number(rawPunchDuration)
      : Number.NaN
  const seconds = command === 'punchposition' && Number.isFinite(punchDuration)
    ? Math.max(0, punchDuration)
    : Math.max(0, params.time ?? 0.3)
  const loops = Math.max(1, Math.round(options.pingpong ?? 1))
  return {
    command,
    from,
    to,
    channels,
    durationMs: seconds * loops * 1000,
    loops,
    noWait: isNoWait(args),
    easing: easingOf(String(args?.[3] ?? '')),
    mode: command === 'punchposition' ? 'punch' : 'tween',
    punch,
  }
}

/**
 * 由 Tween 计划和归一进度算出当前帧状态。
 * @param {object} plan - {@link tweenPlan} 的结果。@param {number} progress - 0 到 1 的总进度。
 * @returns {object} 包含当前通道值的变换状态。
 */
export function tweenFrame(plan, progress) {
  const phase = Math.min(1, Math.max(0, progress))
  const fraction = plan.mode === 'punch' ? phase : plan.easing(pingPongFraction(phase, plan.loops))
  const frame = { ...plan.from, tint: [...plan.from.tint] }
  for (const channel of plan.channels) {
    if (plan.mode === 'punch') {
      frame[channel] = plan.from[channel] + punchPositionValue(plan.punch[channel], phase)
    } else if (channel === 'tint') {
      frame.tint = plan.from.tint.map((value, index) => value + (plan.to.tint[index] - value) * fraction)
    } else {
      frame[channel] = plan.from[channel] + (plan.to[channel] - plan.from[channel]) * fraction
    }
  }
  return frame
}

/**
 * 按原版 iTween ShakePosition 的公式衰减当前帧振幅。
 * @param {number} amplitude - 指令里的轴向振幅。@param {number} progress - 0 到 1 的动画进度。
 * @param {boolean} [infinite=false] - 无限循环时保持完整振幅。
 * @returns {number} 当前帧振幅。
 */
export function shakeAmplitude(amplitude, progress, infinite = false) {
  const phase = Math.min(1, Math.max(0, progress))
  return amplitude * (infinite ? 1 : 1 - phase)
}

/**
 * 按 iTween PunchPosition 的衰减正弦公式计算当前位置偏移。
 * @param {number} amplitude - 轴向位移。@param {number} progress - 0 到 1 的动画进度。
 * @returns {number} 当前帧相对起点的偏移。
 */
export function punchPositionValue(amplitude, progress) {
  const phase = Math.min(1, Math.max(0, progress))
  if (phase === 0 || phase === 1) return 0
  const period = 0.3
  return amplitude * (2 ** (-10 * phase)) * Math.sin(phase * 2 * Math.PI / period)
}

/**
 * 把画布中心为原点、Y 轴向上的位置与抖动偏移换成 CSS 屏幕坐标。
 * @param {{x: number, y: number}} point - 基准位置。@param {number} [dx=0] - 水平抖动。
 * @param {number} [dy=0] - 竖直抖动。@returns {{x: number, y: number}} CSS 坐标。
 */
export function screenPoint(point, dx = 0, dy = 0) {
  return { x: point.x + dx, y: -(point.y + dy) }
}

/**
 * 按 ZoomCamera 参数计算镜头变换。Arg2 是实际倍率,不是离散档位。
 * @param {(string|number)[]} args - ZoomCamera 指令参数表。
 * @returns {{scale: number, x: number, y: number, durationMs: number, noWait: boolean, reset: boolean}} 镜头计划。
 */
export function zoomCameraPlan(args = []) {
  const value = Number(args?.[1])
  const scale = Number.isFinite(value) && value > 0 ? value : 1
  // Utage 的列序是 Arg1 相机、Arg2 倍率、Arg3 中心 X、Arg4 中心 Y、Arg6 秒数。
  // 实测也如此:Arg3 出现 -1100/800,Arg4 出现 100/200,Arg5 恒空。
  const rawFocusX = Number(args?.[2])
  const rawFocusY = Number(args?.[3])
  const focusX = Number.isFinite(rawFocusX) ? rawFocusX : 0
  const focusY = Number.isFinite(rawFocusY) ? rawFocusY : 0
  const seconds = Number(args?.[5])
  return {
    scale,
    x: scale === 1 ? 0 : -focusX * (scale - 1),
    y: scale === 1 ? 0 : focusY * (scale - 1),
    durationMs: Number.isFinite(seconds) ? Math.max(0, seconds) * 1000 : 0,
    noWait: isNoWait(args),
    reset: scale === 1,
  }
}

/**
 * 该指令是否"不占主线"(WaitType 列 = NoWait)。
 *
 * 演出类指令的 WaitType 空 = 主线等它播完;NoWait = 画面动它的,指令流继续。
 * @param {(string|number)[]} args - 指令参数表(16 列,WaitType 在下标 11)。 @returns {boolean} 是否 NoWait。
 */
export function isNoWait(args) {
  return String(args?.[11] ?? '').trim().toLowerCase() === 'nowait'
}

/**
 * Se 的播放计划:Arg2 循环标记(空栏 FALSE)、Arg3 音量(空栏 1)。
 *
 * 剧本里的 Se 绝大多数不循环、不带音量,只有少数例外,语义明确,
 * 按官方命令表接上就够,不做额外猜测。
 * @param {(string|number)[]} args - 指令参数表。 @returns {{loop: boolean, volume: number}} 循环与 0~1 音量。
 */
export function sePlan(args = []) {
  const loopText = String(args?.[1] ?? '').trim().toLowerCase()
  const loop = loopText === 'true' || loopText === '1'
  const text = String(args?.[2] ?? '').trim()
  const raw = text ? Number(text) : Number.NaN
  const volume = Number.isFinite(raw) ? Math.min(1, Math.max(0, raw)) : 1
  return { loop, volume }
}

/**
 * 淡入淡出秒数。
 *
 * Utage 把这些秒数放在 Arg6(下标 5),空栏取各指令自己的缺省:StopBgm、
 * CharacterOff、SpriteOff、StopSe 是 0.2 秒,Bgm 的淡入是 0 秒。显式写 0 表示
 * 不做渐变,负数按 0 处理,认不出的值退回缺省而不是当成 0——静默取消淡出会
 * 让本该有过渡的地方变成硬切。
 * @param {(string|number)[]} args - 指令参数表。 @param {number} index - 秒数列下标。 @param {number} fallback - 空栏或缺省值。
 * @returns {number} 非负秒数。
 */
export function fadeSeconds(args, index, fallback) {
  const raw = args?.[index]
  const text = typeof raw === 'number' ? String(raw) : String(raw ?? '').trim()
  if (!text) return fallback
  const value = Number(text)
  if (!Number.isFinite(value)) return fallback
  return Math.max(0, value)
}

/**
 * bgevent 的取图计划。
 *
 * 原版实测(AdvProbe 采集 1041005 第♥話):演出素材画在 **BackGround 层的同一个
 * BG 对象**上,不是独立图层,所以它一定在立绘之下;同屏出现立绘时由原版把角色组
 * 收起来,网页端也要跟着收起角色层。
 *
 * AnimCompType(下标 9)的 stop/start 只是"定格/续播",画面不撤:同一话
 * ``bgevent st_1041005 cut_2_loop stop`` 之后连续十几句台词里,采样到的演出对象
 * 一直在场。把它当"收图"会让人物台词期间空屏。这两档只对当前这一条动画成立,
 * 同一骨架换下一条 cut 时仍要换动画(``cut_1`` → ``cut_2_loop start``)。
 *
 * 同一份素材连续下发 ``cut_1``→``cut_2_loop``→… 是换动画,不是换图:实机采集
 * (1046001 第♥話)里五次 cut 落在同一个演出对象上,原版不会重建骨架。
 * @param {(string|number)[]} args - bgevent 行的 V 位置参数(Arg1 在下标 0)。
 * @param {{name?: string, animation?: string}} [current] - 当前已挂的演出槽位。
 * @returns {{action: 'skip'|'hold'|'anim'|'draw', paused?: boolean, animation?: string, loop?: boolean}}
 *   skip=没有素材名;hold=画面不动;anim=同一骨架换动画;draw=重新挂。
 */
export function bgeventPlan(args, current = {}) {
  const name = String(args?.[0] ?? '').trim()
  if (!name) return { action: 'skip' }
  const animation = String(args?.[7] ?? '').trim()
  const comp = String(args?.[9] ?? '').trim().toLowerCase()
  const paused = comp === 'stop'
  const loop = /_loop$/iu.test(animation)
  // 换素材就必须重建,后面几条都只对同一具骨架成立。
  if (current.name !== name) return { action: 'draw', animation, loop, paused }
  // 同一条动画重复下发不去重启它:循环动画重启会从中间跳回第一帧。
  const sameAnimation = !animation || animation === current.animation
  // AnimCompType 的 stop/start 只是"定格/续播",但它描述的是**当前这条动画**的状态。
  // 同一骨架换下一条 cut 时(start 常见于 cut_1 之后的 cut_2_loop),只当 hold 会让
  // 画面永远停在上一条 cut:1004004 第♥話从第 18 句起整段 CG 静止就是这个原因。
  if (sameAnimation) {
    if (comp === 'stop' || comp === 'start') return { action: 'hold', paused }
    return { action: 'hold' }
  }
  return { action: 'anim', animation, loop, paused }
}
