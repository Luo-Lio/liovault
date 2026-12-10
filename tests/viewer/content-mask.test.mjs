import assert from 'node:assert/strict'
import test from 'node:test'
import {
  R18_ATTRIBUTE,
  R18_KEY,
  applyR18Mask,
  readR18Masked,
  writeR18Masked,
} from '../../viewer/app/core/content-mask.js'

/** @returns {{getItem: (key: string) => string|null, setItem: (key: string, value: string) => void, values: Map<string, string>}} 内存存储。 */
function memoryStorage() {
  const values = new Map()
  return {
    values,
    getItem(key) { return values.get(key) ?? null },
    setItem(key, value) { values.set(key, String(value)) },
  }
}

/** @returns {{attributes: Map<string, string>, setAttribute: (name: string, value: string) => void}} 假根元素。 */
function fakeRoot() {
  const attributes = new Map()
  return {
    attributes,
    setAttribute(name, value) { attributes.set(name, String(value)) },
  }
}

test('R18 遮罩:默认遮罩,只有明确存过 shown 才放开', () => {
  const storage = memoryStorage()
  assert.equal(readR18Masked(storage), true)
  storage.setItem(R18_KEY, 'masked')
  assert.equal(readR18Masked(storage), true)
  storage.setItem(R18_KEY, 'shown')
  assert.equal(readR18Masked(storage), false)
  storage.setItem(R18_KEY, 'anything')
  assert.equal(readR18Masked(storage), true)
})

test('R18 遮罩:存储不可用或读取异常时回退到遮罩', () => {
  assert.equal(readR18Masked(null), true)
  assert.equal(readR18Masked({ getItem() { throw new Error('blocked') } }), true)
})

test('R18 遮罩:写入 masked/shown,异常不向调用方抛出', () => {
  const storage = memoryStorage()
  writeR18Masked(true, storage)
  assert.equal(storage.getItem(R18_KEY), 'masked')
  writeR18Masked(false, storage)
  assert.equal(storage.getItem(R18_KEY), 'shown')
  assert.doesNotThrow(() => writeR18Masked(true, { setItem() { throw new Error('blocked') } }))
  assert.doesNotThrow(() => writeR18Masked(true, null))
})

test('R18 遮罩:根元素属性与状态一致', () => {
  const root = fakeRoot()
  applyR18Mask(root, true)
  assert.equal(root.attributes.get(R18_ATTRIBUTE), 'masked')
  applyR18Mask(root, false)
  assert.equal(root.attributes.get(R18_ATTRIBUTE), 'shown')
  assert.doesNotThrow(() => applyR18Mask(null, true))
})
