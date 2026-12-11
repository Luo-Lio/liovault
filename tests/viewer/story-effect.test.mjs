import assert from 'node:assert/strict'
import test from 'node:test'

import { parseStoryEffect } from '../../viewer/app/core/story-effect.js'

// tests/viewer/story-effect.test.mjs

/**
 * 造一层合法的粒子层参数。
 * @param {object} [overrides] - 要覆盖的字段。
 * @returns {object} 层参数。
 */
function layer(overrides = {}) {
  return {
    name: 'smoke',
    file: 'image-a.png',
    position: [1, 2, 3],
    scale: [1, 1, 1],
    localScale: [1, 1, 1],
    scalingMode: 1,
    lengthInSec: 1.5,
    looping: true,
    blend: 'alpha',
    renderMode: 0,
    ...overrides,
  }
}

/**
 * 造一份完整的特效文档。
 * @param {object} [overrides] - 要覆盖的字段。
 * @returns {object} 文档。
 */
function doc(overrides = {}) {
  return {
    schema: 1,
    format: 'tskx-effect',
    version: 1,
    pixelsPerUnit: 100,
    playable: true,
    layers: [layer()],
    ...overrides,
  }
}

test('演出特效:合法文档通过,缺省字段按约定补齐', () => {
  const parsed = parseStoryEffect({
    ...doc(),
    layers: [{ ...layer(), startDelay: undefined, localScale: undefined, renderMode: undefined }],
  })

  assert.equal(parsed.pixelsPerUnit, 100)
  assert.equal(parsed.layers.length, 1)
  const [first] = parsed.layers
  assert.deepEqual(first.localScale, [1, 1, 1])
  assert.deepEqual(first.startDelay, {})
  assert.equal(first.renderMode, 0)
  assert.equal(first.blend, 'alpha')
})

test('演出特效:tint 透传,缺失时不带字段', () => {
  const parsed = parseStoryEffect(doc({
    layers: [
      layer({ tint: { main: [1, 0.5, 0.25, 0.75], emission: [2, 2, 2, 1] } }),
      layer({ name: 'plain' }),
    ],
  }))
  assert.deepEqual(parsed.layers[0].tint, { main: [1, 0.5, 0.25, 0.75], emission: [2, 2, 2, 1] })
  assert.equal('tint' in parsed.layers[1], false)
})

test('演出特效:format / schema / version 不匹配都拒绝', () => {
  assert.throws(() => parseStoryEffect(doc({ format: 'dotabyss-effect' })), /format/u)
  assert.throws(() => parseStoryEffect(doc({ schema: 2 })), /schema/u)
  assert.throws(() => parseStoryEffect(doc({ version: 2 })), /version/u)
})

test('演出特效:pixelsPerUnit 必须为正有限数', () => {
  assert.throws(() => parseStoryEffect(doc({ pixelsPerUnit: 0 })), /pixelsPerUnit/u)
  assert.throws(() => parseStoryEffect(doc({ pixelsPerUnit: 'x' })), /pixelsPerUnit/u)
})

test('演出特效:导出器标 playable:false 的空文档可用', () => {
  const parsed = parseStoryEffect(doc({ playable: false, layers: [] }))
  assert.deepEqual(parsed.layers, [])
})

test('演出特效:没有层又没标 playable:false 视为损坏', () => {
  assert.throws(() => parseStoryEffect(doc({ layers: [] })), /没有可用的粒子层/u)
})

test('演出特效:坏层单独跳过,好层照常保留', () => {
  const parsed = parseStoryEffect(doc({
    layers: [
      layer({ file: '' }),
      layer({ position: [0, 0] }),
      layer({ name: 'ok', file: 'image-b.png' }),
    ],
  }))

  assert.equal(parsed.layers.length, 1)
  assert.equal(parsed.layers[0].file, 'image-b.png')
})

test('演出特效:贴图路径拒绝绝对路径与向上跳目录', () => {
  for (const file of ['C:/tmp/a.png', '../a.png', '/a.png', 'a//b.png']) {
    assert.throws(
      () => parseStoryEffect(doc({ layers: [layer({ file })] })),
      /没有可用的粒子层/u,
      file,
    )
  }
})

test('演出特效:非加了混合一律按普通透明度处理', () => {
  const parsed = parseStoryEffect(doc({ layers: [layer({ blend: 'additive' }), layer({ blend: 'weird' })] }))
  assert.deepEqual(parsed.layers.map((item) => item.blend), ['additive', 'alpha'])
})
