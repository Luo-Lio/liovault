import assert from 'node:assert/strict'
import test from 'node:test'
import {
  DISCLAIMER_KEY,
  DISCLAIMER_POINTS,
  hasAcceptedDisclaimer,
  markDisclaimerAccepted,
} from '../../viewer/app/core/disclaimer.js'

/** @returns {{getItem: (key: string) => string|null, setItem: (key: string, value: string) => void, values: Map<string, string>}} 内存存储。 */
function memoryStorage() {
  const values = new Map()
  return {
    values,
    getItem(key) { return values.get(key) ?? null },
    setItem(key, value) { values.set(key, String(value)) },
  }
}

test('免责声明:未确认时为 false,确认后为 true', () => {
  const storage = memoryStorage()
  assert.equal(hasAcceptedDisclaimer(storage), false)
  markDisclaimerAccepted(storage)
  assert.equal(storage.getItem(DISCLAIMER_KEY), '1')
  assert.equal(hasAcceptedDisclaimer(storage), true)
})

test('免责声明:存储不可用或异常时不崩溃', () => {
  assert.equal(hasAcceptedDisclaimer(null), false)
  assert.equal(hasAcceptedDisclaimer({ getItem() { throw new Error('blocked') } }), false)
  assert.doesNotThrow(() => markDisclaimerAccepted(null))
  assert.doesNotThrow(() => markDisclaimerAccepted({ setItem() { throw new Error('blocked') } }))
})

test('免责声明:条目覆盖免费开源、版权与第三方边界,不随调用被修改', () => {
  assert.equal(DISCLAIMER_POINTS.length, 4)
  assert.ok(DISCLAIMER_POINTS.every((item) => item.length > 0))
  assert.match(DISCLAIMER_POINTS.join('\n'), /免费开源/u)
  assert.match(DISCLAIMER_POINTS.join('\n'), /版权归原作品与发行方/u)
  assert.match(DISCLAIMER_POINTS.join('\n'), /不提供、不下载、不分发/u)
  assert.match(DISCLAIMER_POINTS.join('\n'), /第三方客户端/u)
  assert.ok(Object.isFrozen(DISCLAIMER_POINTS))
})
