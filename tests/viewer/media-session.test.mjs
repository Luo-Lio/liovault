import assert from 'node:assert/strict'
import test from 'node:test'
import {
  mediaElementEntry,
  registerPausable,
  resumeMediaSession,
  suspendMediaSession,
} from '../../viewer/app/core/media-session.js'

/** @returns {{calls: string[], entry: object}} 记录调用的可暂停对象。 */
function trackedEntry(initialPlaying = true) {
  const calls = []
  let playing = initialPlaying
  return {
    calls,
    setPlaying(value) { playing = value },
    entry: {
      isPlaying: () => playing,
      pause: () => calls.push('pause'),
      resume: () => calls.push('resume'),
    },
  }
}

test('媒体暂停:只暂停正在播放的条目,重复调用不重复暂停', () => {
  const tracked = trackedEntry(true)
  const off = registerPausable(tracked.entry)
  try {
    suspendMediaSession()
    suspendMediaSession()
    assert.deepEqual(tracked.calls, ['pause'])
    resumeMediaSession()
    resumeMediaSession()
    assert.deepEqual(tracked.calls, ['pause', 'resume'])
  } finally {
    off()
    resumeMediaSession()
  }
})

test('媒体暂停:已经暂停的条目不恢复', () => {
  const tracked = trackedEntry(false)
  const off = registerPausable(tracked.entry)
  try {
    suspendMediaSession()
    tracked.setPlaying(true)
    resumeMediaSession()
    assert.deepEqual(tracked.calls, [])
  } finally {
    off()
    resumeMediaSession()
  }
})

test('媒体暂停:注销后不再收到暂停/恢复', () => {
  const tracked = trackedEntry(true)
  const off = registerPausable(tracked.entry)
  suspendMediaSession()
  off()
  resumeMediaSession()
  assert.deepEqual(tracked.calls, ['pause'])
})

test('媒体暂停:非法条目返回空注销函数', () => {
  assert.doesNotThrow(() => registerPausable(null)())
  assert.doesNotThrow(() => registerPausable({})())
  assert.doesNotThrow(() => registerPausable({ pause() {} })())
})

test('媒体元素包装:按 paused/ended 判断并在恢复时调用 play', () => {
  const element = {
    paused: false,
    ended: false,
    plays: 0,
    pauses: 0,
    pause() { this.paused = true; this.pauses += 1 },
    play() { this.paused = false; this.plays += 1; return Promise.resolve() },
  }
  const entry = mediaElementEntry(element)
  assert.equal(entry.isPlaying(), true)
  entry.pause()
  assert.equal(element.pauses, 1)
  assert.equal(entry.isPlaying(), false)
  entry.resume()
  assert.equal(element.plays, 1)
  assert.equal(mediaElementEntry(null).isPlaying(), false)
})
