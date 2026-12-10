import assert from 'node:assert/strict'
import test from 'node:test'
import { findNativeEntry, interpretNativeUi, nodeStyle } from '../../viewer/app/core/nativeui.js'

/** @returns {object} 一份最小可用规格:一个根节点、一个带图的子节点。 */
function spec() {
  return {
    schema: 1, id: 'tskx-native-ui', version: 1, game: 'tskx',
    canvas: { width: 1920, height: 960 },
    sprites: { message_bg: { file: 'message_bg.png', border: [0, 0, 0, 0] } },
    root: {
      name: 'UI', active: true, x: 0, y: 0, w: 1920, h: 960, pivot: [0.5, 0.5], scale: [1, 1],
      children: [{
        name: 'MessageWindow', active: true, x: 0, y: 120, w: 1920, h: 283,
        pivot: [0.5, 0.5], scale: [1, 1], sprite: 'message_bg', children: [],
      }],
    },
  }
}

test('合法规格:保留层级、画布与精灵声明', () => {
  const parsed = interpretNativeUi(spec())
  assert.deepEqual(parsed.canvas, { width: 1920, height: 960 })
  assert.equal(parsed.root.children[0].sprite, 'message_bg')
  assert.deepEqual(parsed.sprites.message_bg.border, [0, 0, 0, 0])
})

test('身份与版本:未知 id、过高版本、错误 schema 一律拒绝', () => {
  for (const mutate of [
    (doc) => { doc.id = 'other' },
    (doc) => { doc.version = 2 },
    (doc) => { doc.schema = 2 },
  ]) {
    const doc = spec()
    mutate(doc)
    assert.throws(() => interpretNativeUi(doc))
  }
})

test('精灵引用必须已声明,不允许悬空名字', () => {
  const doc = spec()
  doc.root.children[0].sprite = 'nope'
  assert.throws(() => interpretNativeUi(doc), /未声明的精灵/)
})

test('按钮开关态:两层精灵都必须在 sprites 里', () => {
  const doc = spec()
  doc.sprites.auto_off = { file: 'auto_off.png', border: [0, 0, 0, 0] }
  doc.sprites.auto_on = { file: 'auto_on.png', border: [0, 0, 0, 0] }
  doc.root.children[0].states = { off: 'auto_off', on: 'auto_on' }
  assert.deepEqual(interpretNativeUi(doc).root.children[0].states, { off: 'auto_off', on: 'auto_on' })

  const broken = spec()
  broken.sprites.auto_off = { file: 'auto_off.png', border: [0, 0, 0, 0] }
  broken.root.children[0].states = { off: 'auto_off', on: 'missing_on' }
  assert.throws(() => interpretNativeUi(broken), /未声明的精灵/)
})

test('节点字段:缺 pivot、长度不符、非有限数值都拒绝', () => {
  const missing = spec()
  delete missing.root.children[0].pivot
  assert.throws(() => interpretNativeUi(missing))

  const wrongLength = spec()
  wrongLength.root.children[0].scale = [1]
  assert.throws(() => interpretNativeUi(wrongLength))

  const infinite = spec()
  infinite.root.children[0].x = Number.POSITIVE_INFINITY
  assert.throws(() => interpretNativeUi(infinite))
})

test('空规格与缺字段:根节点缺失时显式报错', () => {
  const doc = spec()
  delete doc.root
  assert.throws(() => interpretNativeUi(doc))
})

test('nodeStyle 用 left/bottom 表达 UGUI 坐标,不翻转', () => {
  const [node] = interpretNativeUi(spec()).root.children
  assert.equal(nodeStyle(node), 'left:0px;bottom:120px;width:1920px;height:283px;transform-origin:50% 50%;transform:scale(1,1)')
})

test('mirrorX:绕枢轴水平翻转,位置尺寸不变', () => {
  const doc = spec()
  doc.root.children[0].mirrorX = true
  const parsed = interpretNativeUi(doc)
  assert.equal(parsed.root.children[0].mirrorX, true)
  assert.equal(
    nodeStyle(parsed.root.children[0]),
    'left:0px;bottom:120px;width:1920px;height:283px;transform-origin:50% 50%;transform:scale(-1,1)',
  )
  // 缩放与镜像叠加:先取缩放,再取负号,不能把 y 也翻掉。
  doc.root.children[0].scale = [0.5, 2]
  assert.match(nodeStyle(interpretNativeUi(doc).root.children[0]), /transform:scale\(-0\.5,2\)$/)
})

test('mirrorX:只接受布尔值,false 不写进规格', () => {
  const broken = spec()
  broken.root.children[0].mirrorX = 'yes'
  assert.throws(() => interpretNativeUi(broken), /mirrorX 必须是布尔值/)

  const off = spec()
  off.root.children[0].mirrorX = false
  assert.equal(Object.hasOwn(interpretNativeUi(off).root.children[0], 'mirrorX'), false)
})

test('overlapLeft:向左叠边,外缘不动', () => {
  const doc = spec()
  doc.root.children[0].overlapLeft = 0.5
  const node = interpretNativeUi(doc).root.children[0]
  assert.equal(node.overlapLeft, 0.5)
  assert.equal(
    nodeStyle(node),
    'left:-0.5px;bottom:120px;width:1920.5px;height:283px;transform-origin:50% 50%;transform:scale(1,1)',
  )
  // 没有这个字段时不做任何补偿,规格里也不凭空出现 0。
  assert.equal(nodeStyle(interpretNativeUi(spec()).root.children[0]).startsWith('left:0px;'), true)
})

test('overlapLeft:零、负数与非数字都拒绝', () => {
  for (const bad of [0, -1, '0.5', null]) {
    const doc = spec()
    doc.root.children[0].overlapLeft = bad
    assert.throws(() => interpretNativeUi(doc), /overlapLeft/)
  }
})

test('findNativeEntry:没有声明时返回 null,不抛错', () => {
  assert.equal(findNativeEntry({ entries: [] }), null)
  assert.equal(findNativeEntry({ entries: [{ key: 'native-ui/tskx.json', tags: [] }] }), null)
  const entry = { key: 'native-ui/tskx.json', tags: ['native-ui'], files: [] }
  assert.equal(findNativeEntry({ entries: [entry] }), entry)
})
