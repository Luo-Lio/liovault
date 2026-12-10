import assert from 'node:assert/strict'
import test from 'node:test'
import {
  readSmoothMode,
  writeSmoothMode,
  spinePixelRatio,
} from '../../viewer/app/core/playback-settings.js'

/** @returns {{getItem: (key: string) => string|null, setItem: (key: string, value: string) => void, values: Map<string, string>}} 内存存储。 */
function memoryStorage() {
  const values = new Map()
  return {
    values,
    getItem(key) { return values.get(key) ?? null },
    setItem(key, value) { values.set(key, String(value)) },
  }
}

test('流畅模式:缺省关闭,只识别 1 与 0', () => {
  const storage = memoryStorage()
  assert.equal(readSmoothMode(storage), false)
  storage.setItem('cg-smooth', '1')
  assert.equal(readSmoothMode(storage), true)
  storage.setItem('cg-smooth', '0')
  assert.equal(readSmoothMode(storage), false)
  assert.equal(readSmoothMode(), false)
})

test('流畅模式:坏值与存储异常回退到关闭', () => {
  const storage = memoryStorage()
  storage.setItem('cg-smooth', 'yes')
  assert.equal(readSmoothMode(storage), false)
  assert.equal(readSmoothMode({ getItem() { throw new Error('blocked') } }), false)
  assert.equal(readSmoothMode({ getItem() { return '1' } }), true)
})

test('流畅模式:写入 1/0,存储异常不向调用方抛出', () => {
  const storage = memoryStorage()
  assert.equal(writeSmoothMode(true, storage), true)
  assert.equal(storage.getItem('cg-smooth'), '1')
  assert.equal(writeSmoothMode(false, storage), true)
  assert.equal(storage.getItem('cg-smooth'), '0')
  assert.equal(writeSmoothMode(true, { setItem() { throw new Error('blocked') } }), false)
  assert.equal(writeSmoothMode(true, null), false)
})

test('DPR:普通模式最高 2,流畅模式最高 1,缺失或零值回退到 1', () => {
  assert.deepEqual([0, 1, 2, 3, undefined].map((ratio) => spinePixelRatio(ratio)), [1, 1, 2, 2, 1])
  assert.deepEqual([0, 1, 2, 3, undefined].map((ratio) => spinePixelRatio(ratio, true)), [1, 1, 1, 1, 1])
})
