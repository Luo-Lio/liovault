import assert from 'node:assert/strict'
import test from 'node:test'
import {
  summarizeInstructions,
  truncatePreview,
  isCurrentInstruction,
} from '../../viewer/app/core/playback-settings.js'

test('指令摘要:包含下标、操作、行号、说话人和正文预览', () => {
  assert.deepEqual(summarizeInstructions([
    { op: 'text', line: 7, args: ['小春', '今日はいい天気です'] },
    { op: 'bg', line: 8, args: ['bg_01'] },
  ]), [
    { index: 0, op: 'text', line: 7, speaker: '小春', preview: '今日はいい天気です' },
    { index: 1, op: 'bg', line: 8, speaker: '', preview: '' },
  ])
})

test('指令摘要:正文预览按给定长度截断', () => {
  assert.equal(truncatePreview('abcdefghij', 6), 'abcde…')
  assert.equal(truncatePreview('短句', 6), '短句')
  assert.equal(truncatePreview('abcdefghij', 1), '…')
  assert.equal(truncatePreview('abcdefghij', 0), '')
})

test('指令摘要:默认预览长度在上限前后保持稳定', () => {
  const source = 'x'.repeat(73)
  assert.equal(truncatePreview(source, 71).length, 71)
  assert.equal(truncatePreview(source, 72).length, 72)
  assert.equal(truncatePreview(source, 73).length, 73)
})

test('指令摘要:空指令表返回空列表', () => {
  assert.deepEqual(summarizeInstructions([]), [])
  assert.deepEqual(summarizeInstructions(null), [])
})

test('调试器:只有相同的有效下标判为当前行', () => {
  assert.equal(isCurrentInstruction(3, 3), true)
  assert.equal(isCurrentInstruction(2, 3), false)
  assert.equal(isCurrentInstruction(-1, -1), false)
  assert.equal(isCurrentInstruction('3', 3), false)
})
