import assert from 'node:assert/strict'
import test from 'node:test'
import {
  markLaunchNoticeShown,
  shouldShowLaunchNotice,
} from '../../viewer/app/core/notice.js'

/** @returns {{getItem: (key: string) => string|null, setItem: (key: string, value: string) => void, values: Map<string, string>}} 内存存储。 */
function memoryStorage() {
  const values = new Map()
  return {
    values,
    getItem(key) { return values.get(key) ?? null },
    setItem(key, value) { values.set(key, String(value)) },
  }
}

test('启动提示:同一进程只显示一次,重启后重新显示', () => {
  const storage = memoryStorage()
  assert.equal(shouldShowLaunchNotice('home', '2026-12-08T10:00:00Z', storage), true)
  markLaunchNoticeShown('home', '2026-12-08T10:00:00Z', storage)
  assert.equal(shouldShowLaunchNotice('home', '2026-12-08T10:00:00Z', storage), false)
  assert.equal(shouldShowLaunchNotice('home', '2026-12-08T10:01:00Z', storage), true)
})

test('启动提示:不同页面的记录互不影响', () => {
  const storage = memoryStorage()
  markLaunchNoticeShown('home', '2026-12-08T10:00:00Z', storage)
  assert.equal(shouldShowLaunchNotice('tskx', '2026-12-08T10:00:00Z', storage), true)
  markLaunchNoticeShown('tskx', '2026-12-08T10:00:00Z', storage)
  assert.equal(shouldShowLaunchNotice('dotabyss', '2026-12-08T10:00:00Z', storage), true)
})

test('启动提示:取不到启动时间时不显示', () => {
  const storage = memoryStorage()
  assert.equal(shouldShowLaunchNotice('home', '', storage), false)
  assert.equal(shouldShowLaunchNotice('home', null, storage), false)
  assert.doesNotThrow(() => markLaunchNoticeShown('home', '', storage))
})

test('启动提示:存储不可用或异常时不崩溃', () => {
  assert.equal(shouldShowLaunchNotice('home', '2026-12-08T10:00:00Z', null), true)
  assert.equal(
    shouldShowLaunchNotice('home', '2026-12-08T10:00:00Z', {
      getItem() { throw new Error('blocked') },
    }),
    true,
  )
  assert.doesNotThrow(() => markLaunchNoticeShown('home', '2026-12-08T10:00:00Z', null))
  assert.doesNotThrow(() => markLaunchNoticeShown('home', '2026-12-08T10:00:00Z', {
    setItem() { throw new Error('blocked') },
  }))
})
