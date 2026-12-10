import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import {
  KIND_LABELS, kindLabel, kindRows,
} from '../../viewer/app/core/integrity-kinds.js'

test('KIND_LABELS:覆盖真实库出现的 kind,中文名按约定', () => {
  const expected = {
    story: '剧情', chara: '角色', voice: '语音', bgm: '背景音乐', se: '音效',
    bg: '背景', bgv: '背景视频', cutin: '过场', anim: '动画', effect: '特效',
    live2d: 'Live2D', charastand: '立绘', scene: '场景',
    'scene-thumb': '缩略图', 'scene-icon': '场景图标', text: '文本',
    photo: '照片', card: '卡面', adult: '成人内容', gallery: '图鉴',
    picturebook: '图鉴', icon: '图标', ui: '界面', font: '字体', other: '其他',
  }
  Object.entries(expected).forEach(([kind, label]) => {
    assert.equal(KIND_LABELS[kind], label, kind)
  })
  assert.ok(Object.isFrozen(KIND_LABELS))
})

test('kindLabel:已知 kind 给中文,未知原样返回,空值与原型键不崩', () => {
  assert.equal(kindLabel('bg'), '背景')
  assert.equal(kindLabel('scene-thumb'), '缩略图')
  assert.equal(kindLabel('  live2d '), 'Live2D')
  assert.equal(kindLabel('some-new-kind'), 'some-new-kind')
  assert.equal(kindLabel('toString'), 'toString')
  assert.equal(kindLabel('constructor'), 'constructor')
  assert.equal(kindLabel('__proto__'), '__proto__')
  assert.equal(kindLabel(''), '')
  assert.equal(kindLabel('   '), '')
  assert.equal(kindLabel(null), '')
  assert.equal(kindLabel(undefined), '')
  assert.equal(kindLabel(3), '')
  assert.equal(kindLabel({ kind: 'bg' }), '')
})

test('kindRows:缺字段、空对象与非对象一律返回空数组,不抛错', () => {
  assert.deepEqual(kindRows(undefined), [])
  assert.deepEqual(kindRows(null), [])
  assert.deepEqual(kindRows({}), [])
  assert.deepEqual(kindRows([]), [])
  assert.deepEqual(kindRows('bg'), [])
  assert.deepEqual(kindRows(12), [])
  assert.deepEqual(kindRows(new Map()), [])
})

test('kindRows:正常数据逐项给出 total/done/missing/complete,缺口行排前面', () => {
  const rows = kindRows({
    bg: { total: 1379, done: 1379 },
    story: { total: 436, done: 435 },
  })

  assert.deepEqual(rows, [
    { kind: 'story', label: '剧情', total: 436, done: 435, missing: 1, complete: false },
    { kind: 'bg', label: '背景', total: 1379, done: 1379, missing: 0, complete: true },
  ])
})

test('kindRows:排序为有缺口在前,再比缺口数、total,最后按中文名', () => {
  const rows = kindRows({
    story: { total: 1000, done: 1000 },
    chara: { total: 300, done: 300 },
    bg: { total: 900, done: 880 },
    voice: { total: 500, done: 490 },
    effect: { total: 20, done: 20 },
    se: { total: 10, done: 10 },
    ui: { total: 10, done: 10 },
  })
  // 同 total 的完整行按中文名比较；用 localeCompare 求期望值，不写死 ICU 的拼音顺序。
  const tie = ['se', 'ui'].sort((a, b) => KIND_LABELS[a].localeCompare(KIND_LABELS[b], 'zh-Hans-CN'))
  assert.deepEqual(rows.map((row) => row.kind), [
    'bg', 'voice', 'story', 'chara', 'effect', ...tie,
  ])
})

test('kindRows:done > total 夹到 total,负 done 夹到 0,负 total 与非法 total 跳过', () => {
  assert.deepEqual(kindRows({ bg: { total: 10, done: 99 } }), [
    { kind: 'bg', label: '背景', total: 10, done: 10, missing: 0, complete: true },
  ])

  assert.deepEqual(kindRows({ bg: { total: 10, done: -3 } }), [
    { kind: 'bg', label: '背景', total: 10, done: 0, missing: 10, complete: false },
  ])

  assert.deepEqual(kindRows({
    bg: { total: -1, done: 0 },
    story: { total: '5', done: 0 },
    se: { total: 5 },
    voice: null,
    chara: [],
  }), [])
})

test('kindRows:小数向下取整,不把 done 高估', () => {
  assert.deepEqual(kindRows({ bg: { total: 10.9, done: 3.7 } }), [
    { kind: 'bg', label: '背景', total: 10, done: 3, missing: 7, complete: false },
  ])
})

test('kindRows:done 缺失时用 gaps.kinds 还原,没有缺口信息就跳过', () => {
  assert.deepEqual(kindRows({ bg: { total: 100 } }, { kinds: { bg: 7 } }), [
    { kind: 'bg', label: '背景', total: 100, done: 93, missing: 7, complete: false },
  ])

  // 缺口比 total 还多时 done 夹到 0，不出现负数完成数。
  assert.deepEqual(kindRows({ bg: { total: 10 } }, { kinds: { bg: 25 } }), [
    { kind: 'bg', label: '背景', total: 10, done: 0, missing: 10, complete: false },
  ])

  assert.deepEqual(kindRows({ bg: { total: 100 } }), [])
  assert.deepEqual(kindRows({ bg: { total: 100 } }, { kinds: {} }), [])
  assert.deepEqual(kindRows({ bg: { total: 100 } }, { kinds: 'bg' }), [])
  assert.deepEqual(kindRows({ bg: { total: 100 } }, null), [])
})

test('kindRows:未知 kind 用原名当标签,零条目 kind 也算一行', () => {
  assert.deepEqual(kindRows({ 'new-kind': { total: 5, done: 2 } }), [
    { kind: 'new-kind', label: 'new-kind', total: 5, done: 2, missing: 3, complete: false },
  ])

  assert.deepEqual(kindRows({ gallery: { total: 0, done: 0 }, bg: { total: 1, done: 1 } }), [
    { kind: 'bg', label: '背景', total: 1, done: 1, missing: 0, complete: true },
    { kind: 'gallery', label: '图鉴', total: 0, done: 0, missing: 0, complete: true },
  ])
})

test('kindRows:空 kind 键跳过,输出不修改输入', () => {
  const progress = Object.freeze({
    '': { total: 3, done: 1 },
    bg: Object.freeze({ total: 10, done: 4 }),
  })
  const gaps = Object.freeze({ kinds: Object.freeze({ bg: 6 }) })
  const before = JSON.stringify([progress, gaps])

  assert.deepEqual(kindRows(progress, gaps).map((row) => row.kind), ['bg'])
  assert.equal(JSON.stringify([progress, gaps]), before)
})

test('页面:主页不再渲染按类型详情与缺口清单', () => {
  const js = readFileSync(new URL('../../viewer/app/home.js', import.meta.url), 'utf8')
  const html = readFileSync(new URL('../../viewer/index.html', import.meta.url), 'utf8')

  assert.doesNotMatch(js, /from "\.\/core\/integrity-kinds\.js"/u)
  assert.doesNotMatch(js, /kindRows\(/u)
  assert.doesNotMatch(js, /className = "integrity-kinds"/u)
  assert.doesNotMatch(js, /className = "kind-miss"/u)
  assert.doesNotMatch(html, /id="integrityPanel"/u)
  assert.doesNotMatch(html, /id="integrityList"/u)
})
