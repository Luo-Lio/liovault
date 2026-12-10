/**
 * 原生 UI 贴图层的九宫格决策。
 *
 * 只测 ``spriteLayer`` 的样式选择,不建真实 DOM:这一层是纯样式拼装,
 * 用最小假文档就能覆盖三种分支(正常切片、切片退化、节点过小)。
 */

import assert from 'node:assert/strict'
import test from 'node:test'
import { spriteLayer } from '../../viewer/app/core/native-stage.js'

/** @returns {{createElement: (tag: string) => object}} 只满足 spriteLayer 需要的最小文档。 */
function fakeDoc() {
  return {
    createElement(tag) {
      return { tagName: tag, style: {}, textContent: '', className: '' }
    },
  }
}

test('九宫格:边距小于源图时走 border-image 并带 fill', () => {
  const layer = spriteLayer(fakeDoc(), { w: 1280, h: 254 },
    { url: '/bg.png', width: 1280, height: 254, border: [0, 4, 0, 4] })
  assert.equal(layer.style.borderStyle, 'solid')
  assert.match(layer.style.borderImageSlice, /fill$/)
  assert.equal(layer.style.backgroundImage, undefined)
})

test('九宫格:源图没有中间区域时退回整幅拉伸', () => {
  // 16×16 纯色底图、四边各 8:切片中心是 0×0,fill 画不出来,必须整幅铺。
  const layer = spriteLayer(fakeDoc(), { w: 1960, h: 1200 },
    { url: '/bg.png', width: 16, height: 16, border: [8, 8, 8, 8] })
  assert.equal(layer.style.borderStyle, undefined)
  assert.equal(layer.style.backgroundImage, 'url("/bg.png")')
  assert.equal(layer.style.backgroundSize, '100% 100%')
})

test('九宫格:节点比四角之和还小时退回整幅拉伸', () => {
  const layer = spriteLayer(fakeDoc(), { w: 6, h: 254 },
    { url: '/bg.png', width: 1280, height: 254, border: [0, 4, 0, 4] })
  assert.equal(layer.style.borderStyle, undefined)
  assert.equal(layer.style.backgroundImage, 'url("/bg.png")')
})

test('没有贴图声明时只返回定位层', () => {
  const layer = spriteLayer(fakeDoc(), { w: 10, h: 10 }, undefined)
  assert.equal(layer.style.position, 'absolute')
  assert.equal(layer.style.backgroundImage, undefined)
  assert.equal(layer.style.borderStyle, undefined)
})
