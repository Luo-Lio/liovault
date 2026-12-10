import assert from 'node:assert/strict'
import test from 'node:test'
import { easingOf, isNoWait, parseFadeColor, parseParams, pingPongFraction } from '../../viewer/app/core/adv-effects.js'
import * as effects from '../../viewer/app/core/adv-effects.js'

test('参数解析:数值键取数,键名归小写,非数值键与非数字值不进结果', () => {
  assert.deepEqual(parseParams('time=0.5 x=-350'), { time: 0.5, x: -350 })
  // 剧本里键序不固定、等号两侧空格随意,取法必须一致
  assert.deepEqual(parseParams('x=-350 time=1'), { x: -350, time: 1 })
  assert.deepEqual(parseParams('PingPong=2'), { pingpong: 2 })
  assert.deepEqual(parseParams('time = .5'), { time: 0.5 })
  // ColorTo 的 color= 与文本值不是数值消费方的事
  assert.deepEqual(parseParams('color=#ff0000'), {})
  assert.deepEqual(parseParams(''), {})
  assert.deepEqual(parseParams(null), {})
})

test('pingPong 相位:偶数段折返回起点,奇数段停在终点', () => {
  // pingPong=2 的中点在终点,结束回起点——摇晃小动作的标准形态
  assert.equal(pingPongFraction(0, 2), 0)
  assert.equal(pingPongFraction(0.25, 2), 0.5)
  assert.equal(pingPongFraction(0.5, 2), 1)
  assert.equal(pingPongFraction(0.75, 2), 0.5)
  assert.equal(pingPongFraction(1, 2), 0)
  // 奇数段(如 pingPong=1)单向走到终点
  assert.equal(pingPongFraction(1, 1), 1)
  assert.equal(pingPongFraction(0.5, 1), 0.5)
  // pingPong=4 两去两回,结束同样回起点
  assert.equal(pingPongFraction(1, 4), 0)
  // 越界进度被夹住,不产生反向比例
  assert.equal(pingPongFraction(-0.5, 2), 0)
  assert.equal(pingPongFraction(1.5, 2), 0)
})

test('缓动:easeOutQuad 按名命中,空串与未知名回线性', () => {
  const ease = easingOf('easeOutQuad')
  assert.equal(ease(0), 0)
  assert.equal(ease(0.5), 0.75)
  assert.equal(ease(1), 1)
  assert.equal(easingOf('')(0.5), 0.5)
  assert.equal(easingOf('easeInOutBogus')(0.5), 0.5)
})

test('淡入淡出颜色:black/white/十六进制按剧本写法认识,空串与未知名给 null 沿用当前色', () => {
  assert.equal(parseFadeColor('black'), '#000000')
  assert.equal(parseFadeColor('BLACK'), '#000000')
  assert.equal(parseFadeColor('white'), '#ffffff')
  assert.equal(parseFadeColor('#000000'), '#000000')
  assert.equal(parseFadeColor('#ffff00cc'), '#ffff00cc')
  assert.equal(parseFadeColor(''), null)
  assert.equal(parseFadeColor('navy'), null)
  assert.equal(parseFadeColor(null), null)
  assert.equal(parseFadeColor('#12345'), null)
  assert.equal(parseFadeColor('#1234567'), null)
})

test('WaitType:NoWait 大小写不敏感,空列占主线', () => {
  assert.equal(isNoWait(['', '', '', '', '', '', '', '', '', '', '', 'NoWait']), true)
  assert.equal(isNoWait(['', '', '', '', '', '', '', '', '', '', '', ' nowait ']), true)
  assert.equal(isNoWait([]), false)
  assert.equal(isNoWait(undefined), false)
})

test('Tween计划:MoveBy 保留小数时长、缓动、pingPong 与 NoWait', () => {
  assert.equal(typeof effects.tweenPlan, 'function')
  const plan = effects.tweenPlan(
    ['Chara1', 'MoveBy', 'time=.3 x=-30 y=10', 'easeOutQuad', 'pingPong=2', '', '', '', '', '', '', 'NoWait'],
    { x: 10, y: -5 },
  )

  assert.equal(plan.durationMs, 600)
  assert.equal(plan.noWait, true)
  assert.deepEqual(plan.channels, ['x', 'y'])
  assert.deepEqual([plan.from.x, plan.from.y, plan.to.x, plan.to.y], [10, -5, -20, 5])
  assert.equal(plan.easing(0.5), 0.75)
})

test('Tween帧:插值相位沿用 easing 与 pingPong,偶数段回到起点', () => {
  assert.equal(typeof effects.tweenFrame, 'function')
  const plan = effects.tweenPlan(
    ['Chara1', 'MoveBy', 'time=.3 x=-30 y=10', 'easeOutQuad', 'pingPong=2'],
    { x: 10, y: -5 },
  )

  assert.deepEqual([effects.tweenFrame(plan, 0.25).x, effects.tweenFrame(plan, 0.25).y], [-12.5, 2.5])
  assert.deepEqual([effects.tweenFrame(plan, 0.5).x, effects.tweenFrame(plan, 0.5).y], [-20, 5])
  assert.deepEqual([effects.tweenFrame(plan, 1).x, effects.tweenFrame(plan, 1).y], [10, -5])
})

test('Tween计划:ScaleTo、RotateTo、AlphaTo 按各自参数目标补间', () => {
  assert.equal(typeof effects.tweenPlan, 'function')
  const scale = effects.tweenPlan(['Chara1', 'ScaleTo', 'x=1.5 y=.8 time=1.5'], { scaleX: 1, scaleY: 1 })
  assert.equal(scale.durationMs, 1500)
  assert.deepEqual(scale.channels, ['scaleX', 'scaleY'])
  assert.deepEqual([scale.to.scaleX, scale.to.scaleY], [1.5, 0.8])

  const rotate = effects.tweenPlan(['Chara1', 'RotateTo', 'x=360'], { rotation: 15 })
  assert.deepEqual(rotate.channels, ['rotation'])
  assert.equal(rotate.to.rotation, 360)

  const alpha = effects.tweenPlan(['Chara1', 'AlphaTo', 'alpha=0.25'], { alpha: 1 })
  assert.deepEqual(alpha.channels, ['alpha'])
  assert.equal(alpha.to.alpha, 0.25)
})

test('Tween计划:ColorTo 解析原色与 alpha,空值不覆盖当前状态', () => {
  assert.equal(typeof effects.tweenPlan, 'function')
  const plan = effects.tweenPlan(
    ['Chara1', 'ColorTo', 'time=0.2 color=#00bfff alpha=0.4'],
    { tint: [1, 1, 1], alpha: 1 },
  )

  assert.equal(plan.durationMs, 200)
  assert.deepEqual(plan.channels, ['tint', 'alpha'])
  assert.deepEqual(plan.to.tint, [0, 191 / 255, 1])
  assert.equal(plan.to.alpha, 0.4)
  assert.deepEqual(effects.tweenPlan([], {}).channels, [])
})

test('Tween计划:PunchPosition 使用独立的 Arg6 时长并在动画末尾回到起点', () => {
  const plan = effects.tweenPlan(
    ['Chara1', 'PunchPosition', 'y=-60', '', '', 0.5, '', '', '', '', '', 'NoWait'],
    { x: 0, y: 20 },
  )

  assert.equal(plan.durationMs, 500)
  assert.equal(plan.noWait, true)
  assert.equal(plan.mode, 'punch')
  assert.deepEqual(plan.channels, ['y'])
  assert.equal(effects.tweenFrame(plan, 1).y, 20)
  assert.equal(effects.tweenFrame(plan, 0.075).y, 20 + effects.punchPositionValue(-60, 0.075))

  for (const duration of ['', undefined, null, 'bad']) {
    assert.equal(
      effects.tweenPlan(['Chara1', 'PunchPosition', 'time=0.4 y=-60', '', '', duration]).durationMs,
      400,
    )
  }
  assert.equal(effects.tweenPlan(['Chara1', 'PunchPosition', 'y=-60', '', '', 0]).durationMs, 0)
})

test('ZoomCamera:档位按实际倍率解析,偏移围绕镜头中心换算,1 倍复位', () => {
  assert.equal(typeof effects.zoomCameraPlan, 'function')
  const zoom = effects.zoomCameraPlan(['SpriteCamera', '1.35', '-1100', '-100', '', '0.5', '', '', '', '', '', 'NoWait'])
  assert.equal(zoom.scale, 1.35)
  assert.ok(Math.abs(zoom.x - 385) < 1e-9)
  assert.ok(Math.abs(zoom.y + 35) < 1e-9)
  assert.equal(zoom.durationMs, 500)
  assert.equal(zoom.noWait, true)
  assert.equal(zoom.reset, false)

  // 真实形态:Arg3 空、Arg4=200。焦点在纵轴,不能被当成横轴。
  const vertical = effects.zoomCameraPlan(['SpriteCamera', '2', '', '200', '', 0])
  assert.equal(Math.abs(vertical.x), 0)
  assert.equal(vertical.y, 200)

  for (const scale of [1.5, 2, 3, 5, 0.8]) {
    assert.equal(effects.zoomCameraPlan(['SpriteCamera', String(scale)]).scale, scale)
  }

  const reset = effects.zoomCameraPlan(['SpriteCamera', '1', '800', '300', '', '0'])
  assert.deepEqual(reset, { scale: 1, x: 0, y: 0, durationMs: 0, noWait: false, reset: true })
  assert.deepEqual(effects.zoomCameraPlan([]), { scale: 1, x: 0, y: 0, durationMs: 0, noWait: false, reset: true })
  assert.deepEqual(effects.zoomCameraPlan(['SpriteCamera', 'bad', 'Infinity', '-Infinity', '', 'NaN']), {
    scale: 1, x: 0, y: 0, durationMs: 0, noWait: false, reset: true,
  })
})

test('淡出秒数:空栏取各指令缺省,显式 0 关掉渐变,坏值不静默变硬切', () => {
  // StopBgm / CharacterOff / SpriteOff / StopSe 空栏缺省 0.2 秒
  assert.equal(effects.fadeSeconds(['', '', '', '', '', ''], 5, 0.2), 0.2)
  assert.equal(effects.fadeSeconds([''], 5, 0.2), 0.2)
  assert.equal(effects.fadeSeconds([], 5, 0.2), 0.2)
  assert.equal(effects.fadeSeconds(null, 5, 0.2), 0.2)
  // Bgm 的淡入缺省是 0
  assert.equal(effects.fadeSeconds(['BGM_A002'], 5, 0), 0)
  // 显式数值按原样;显式 0 表示不做渐变,不能被缺省顶掉
  assert.equal(effects.fadeSeconds(['', '', '', '', '', '2'], 5, 0.2), 2)
  assert.equal(effects.fadeSeconds(['', '', '', '', '', 0.5], 5, 0.2), 0.5)
  assert.equal(effects.fadeSeconds(['', '', '', '', '', '0'], 5, 0.2), 0)
  assert.equal(effects.fadeSeconds(['', '', '', '', '', '0.0'], 5, 0.2), 0)
  // 负数夹到 0(如 -0.5),坏值退回缺省
  assert.equal(effects.fadeSeconds(['', '', '', '', '', '-0.5'], 5, 0.2), 0)
  assert.equal(effects.fadeSeconds(['', '', '', '', '', 'abc'], 5, 0.2), 0.2)
  assert.equal(effects.fadeSeconds(['', '', '', '', '', ' '], 5, 0.2), 0.2)
})

test('Se 计划:Arg2 循环缺省 FALSE,Arg3 音量缺省 1 并夹到 0~1', () => {
  assert.deepEqual(effects.sePlan(['SE_0001']), { loop: false, volume: 1 })
  assert.deepEqual(effects.sePlan(['SE_0001', '', '']), { loop: false, volume: 1 })
  assert.deepEqual(effects.sePlan([]), { loop: false, volume: 1 })
  assert.deepEqual(effects.sePlan(null), { loop: false, volume: 1 })
  // 循环标记写作 TRUE
  assert.deepEqual(effects.sePlan(['SE_0001', 'TRUE']), { loop: true, volume: 1 })
  assert.deepEqual(effects.sePlan(['SE_0001', 'true']), { loop: true, volume: 1 })
  assert.deepEqual(effects.sePlan(['SE_0001', 'FALSE']), { loop: false, volume: 1 })
  assert.deepEqual(effects.sePlan(['SE_0001', 'TRUE', '0.9']), { loop: true, volume: 0.9 })
  assert.deepEqual(effects.sePlan(['SE_0001', '', '0.3']), { loop: false, volume: 0.3 })
  // 音量越界夹住,坏值退回缺省 1 而不是静音
  assert.deepEqual(effects.sePlan(['SE_0001', '', '1.5']), { loop: false, volume: 1 })
  assert.deepEqual(effects.sePlan(['SE_0001', '', '-0.2']), { loop: false, volume: 0 })
  assert.deepEqual(effects.sePlan(['SE_0001', '', '0']), { loop: false, volume: 0 })
  assert.deepEqual(effects.sePlan(['SE_0001', '', 'abc']), { loop: false, volume: 1 })
})

test('Shake 与 Punch:震幅随 iTween 进度衰减,位移方向遵循画布坐标', () => {
  assert.equal(typeof effects.shakeAmplitude === 'function' && typeof effects.punchPositionValue === 'function', true)
  assert.equal(effects.shakeAmplitude(10, 0), 10)
  assert.equal(effects.shakeAmplitude(10, 0.5), 5)
  assert.equal(effects.shakeAmplitude(10, 1), 0)
  assert.equal(effects.shakeAmplitude(10, 3, true), 10)
  assert.deepEqual(effects.screenPoint({ x: 10, y: 5 }, 2, 3), { x: 12, y: -8 })
  assert.equal(effects.punchPositionValue(60, 0), 0)
  assert.ok(Math.abs(effects.punchPositionValue(60, 0.075) - 60 * (2 ** -0.75)) < 1e-10)
  assert.equal(effects.punchPositionValue(60, 1), 0)
})

test('bgevent计划:同一素材的 stop/start 只定格与续播,不撤图', () => {
  // 原版实测(1041005 第♥話):stop 之后演出对象仍在场,连续台词期间不空屏
  const current = { name: 'st_1041005', animation: 'cut_2_loop' }
  const stop = effects.bgeventPlan(['st_1041005', '', '', '', '', '', '', 'cut_2_loop', '', 'stop'], current)
  assert.deepEqual(stop, { action: 'hold', paused: true })
  const start = effects.bgeventPlan(['st_1041005', '', '', '', '', '', '', 'cut_2_loop', '', 'start'], current)
  assert.deepEqual(start, { action: 'hold', paused: false })
})

test('bgevent计划:start 指向另一条 cut 时换动画,不能停在上一条', () => {
  // 1004004 第♥話 第 17→18 句:cut_1(单帧)之后下发 cut_2_loop start;
  // 旧逻辑只当 hold,整段 CG 从此静止。不少章节是这种写法。
  const current = { name: 'st_1004004', animation: 'cut_1' }
  const next = effects.bgeventPlan(['st_1004004', '', '', '', '', '', '', 'cut_2_loop', '', 'start'], current)
  assert.deepEqual(next, { action: 'anim', animation: 'cut_2_loop', loop: true, paused: false })
  const freeze = effects.bgeventPlan(['st_1004004', '', '', '', '', '', '', 'cut_3_loop', '', 'stop'], current)
  assert.deepEqual(freeze, { action: 'anim', animation: 'cut_3_loop', loop: true, paused: true })
})

test('bgevent计划:换素材必须重画,stop 只影响是否定格', () => {
  const next = effects.bgeventPlan(['st_1001003', '', '', '', '', '', '', 'cut_3_loop', '', 'stop'], { name: 'st_1041005' })
  assert.equal(next.action, 'draw')
  assert.equal(next.animation, 'cut_3_loop')
  assert.equal(next.loop, true)
  assert.equal(next.paused, true)
})

test('bgevent计划:普通演出按 cut_N 决定循环,空素材名直接跳过', () => {
  assert.deepEqual(
    effects.bgeventPlan(['st_1001003', '', '', '', '', '', '', 'cut_1'], {}),
    { action: 'draw', animation: 'cut_1', loop: false, paused: false },
  )
  assert.deepEqual(effects.bgeventPlan(['', '', '', '', '', '', '', 'cut_1'], {}), { action: 'skip' })
  assert.deepEqual(effects.bgeventPlan([], {}), { action: 'skip' })
  assert.deepEqual(effects.bgeventPlan(undefined, {}), { action: 'skip' })
})

test('bgevent计划:同一素材换 cut 走换动画,不重建骨架', () => {
  // 实机采集 1046001 第♥話:cut_1→cut_2_loop→cut_3_loop 落在同一个演出对象上
  const next = effects.bgeventPlan(
    ['st_1046001', '', '', '', '', '', '', 'cut_3_loop'],
    { name: 'st_1046001', animation: 'cut_2_loop' },
  )
  assert.deepEqual(next, { action: 'anim', animation: 'cut_3_loop', loop: true, paused: false })
})

test('bgevent计划:同一素材同一动画重复下发不重启循环', () => {
  // 653 与 678 两行都是 cut_2_loop;重启会让循环跳回第一帧
  const same = effects.bgeventPlan(
    ['st_1046001', '', '', '', '', '', '', 'cut_2_loop'],
    { name: 'st_1046001', animation: 'cut_2_loop' },
  )
  assert.deepEqual(same, { action: 'hold' })
  // 没有动画名时也只是保持画面,不去改定格状态
  const bare = effects.bgeventPlan(
    ['st_1046001'],
    { name: 'st_1046001', animation: 'cut_2_loop' },
  )
  assert.deepEqual(bare, { action: 'hold' })
})
