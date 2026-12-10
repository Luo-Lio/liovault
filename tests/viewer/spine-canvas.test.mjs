import assert from 'node:assert/strict'
import test from 'node:test'
import { canMipmap } from '../../viewer/app/core/spine-canvas.js'

test('Spine 贴图:只有两个维度都是 2 的幂才用 mipmap', () => {
  assert.equal(canMipmap(512, 256), true)
  assert.equal(canMipmap(1024, 1024), true)
  assert.equal(canMipmap(1, 1), true)
})

test('Spine 贴图:非 2 的幂尺寸退回线性过滤', () => {
  assert.equal(canMipmap(476, 140), false)
  assert.equal(canMipmap(512, 140), false)
  assert.equal(canMipmap(476, 256), false)
})

test('Spine 贴图:空尺寸与非法尺寸不生成 mipmap', () => {
  assert.equal(canMipmap(0, 256), false)
  assert.equal(canMipmap(256, 0), false)
  assert.equal(canMipmap(-256, 256), false)
  assert.equal(canMipmap(256.5, 256), false)
  assert.equal(canMipmap(undefined, 256), false)
})
