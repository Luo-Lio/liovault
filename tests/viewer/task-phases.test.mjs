import assert from 'node:assert/strict'
import { readFileSync, readdirSync } from 'node:fs'
import test from 'node:test'
import {
  PHASES, PHASE_LABELS, normalizePhase, phaseLabel, phaseStep, phaseText,
} from '../../viewer/app/core/task-phases.js'

test('PHASES:顺序固定为采集推进的六步,标签与阶段一一对应', () => {
  assert.deepEqual(PHASES, [
    'select', 'download', 'export', 'merge', 'publish', 'prune',
  ])
  assert.equal(PHASES.length, 6)
  assert.deepEqual(Object.keys(PHASE_LABELS), PHASES)
  assert.deepEqual(PHASES.map((phase) => PHASE_LABELS[phase]), [
    '挑选范围', '下载资源', '导出文件', '合并索引', '发布版本', '清理旧版',
  ])
})

test('PHASES:与采集器实际发出的阶段集合一致', () => {
  // 映射表和后端各写一份时最容易漂移:直接读流水线包里 _notify 的阶段名核对。
  const packageUrl = new URL('../../collector/pipeline/', import.meta.url)
  const source = readdirSync(packageUrl)
    .filter((name) => name.endsWith('.py'))
    .map((name) => readFileSync(new URL(name, packageUrl), 'utf8'))
    .join('\n')
  const emitted = new Set(
    [...source.matchAll(/_notify\(\s*on_progress,\s*"([a-z_]+)"/gu)].map((m) => m[1]),
  )
  assert.deepEqual([...emitted].sort(), [...PHASES].sort())
})

test('normalizePhase:只接受字符串,去首尾空白,其它值一律空串', () => {
  assert.equal(normalizePhase('select'), 'select')
  assert.equal(normalizePhase('  export  '), 'export')
  assert.equal(normalizePhase(''), '')
  assert.equal(normalizePhase('   '), '')
  assert.equal(normalizePhase(null), '')
  assert.equal(normalizePhase(undefined), '')
  assert.equal(normalizePhase(1), '')
  assert.equal(normalizePhase({ phase: 'select' }), '')
})

test('phaseLabel:六个阶段显示中文,未知阶段原样返回', () => {
  assert.equal(phaseLabel('select'), '挑选范围')
  assert.equal(phaseLabel('download'), '下载资源')
  assert.equal(phaseLabel('export'), '导出文件')
  assert.equal(phaseLabel('merge'), '合并索引')
  assert.equal(phaseLabel('publish'), '发布版本')
  assert.equal(phaseLabel('prune'), '清理旧版')
  assert.equal(phaseLabel('  prune '), '清理旧版')
  assert.equal(phaseLabel('import'), '导入资源')
  assert.equal(phaseStep('import'), null)

  // 后端出现新阶段时没有映射就按原名展示,不猜测含义。
  assert.equal(phaseLabel('shard'), 'shard')
  // 原型上的键不能被当成已知阶段
  assert.equal(phaseLabel('toString'), 'toString')
  assert.equal(phaseLabel('constructor'), 'constructor')
  assert.equal(phaseLabel('__proto__'), '__proto__')
  assert.equal(phaseLabel(''), '')
  assert.equal(phaseLabel(null), '')
})

test('phaseStep:按流水线序号从 1 起,未知阶段没有序号', () => {
  assert.equal(phaseStep('select'), 1)
  assert.equal(phaseStep('download'), 2)
  assert.equal(phaseStep('export'), 3)
  assert.equal(phaseStep('merge'), 4)
  assert.equal(phaseStep('publish'), 5)
  assert.equal(phaseStep('prune'), 6)
  assert.equal(phaseStep('  export '), 3)

  assert.equal(phaseStep('shard'), null)
  assert.equal(phaseStep(''), null)
  assert.equal(phaseStep('   '), null)
  assert.equal(phaseStep(null), null)
  assert.equal(phaseStep(3), null)
})

test('phaseText:导出文件对应 3/6,首尾阶段不越过总数', () => {
  assert.equal(phaseText('select'), '挑选范围 · 1/6')
  assert.equal(phaseText('download'), '下载资源 · 2/6')
  assert.equal(phaseText('export'), '导出文件 · 3/6')
  assert.equal(phaseText('merge'), '合并索引 · 4/6')
  assert.equal(phaseText('publish'), '发布版本 · 5/6')
  assert.equal(phaseText('prune'), '清理旧版 · 6/6')
})

test('phaseText:未知阶段只给原名,空值不给整行', () => {
  assert.equal(phaseText('shard'), 'shard')
  assert.equal(phaseText('some-new-phase'), 'some-new-phase')
  assert.equal(phaseText(''), '')
  assert.equal(phaseText('   '), '')
  assert.equal(phaseText(null), '')
  assert.equal(phaseText(undefined), '')
  assert.equal(phaseText(0), '')
})

test('页面:home.js 从纯模块取阶段文本,阶段与进度都读真实字段', () => {
  const js = readFileSync(new URL('../../viewer/app/home.js', import.meta.url), 'utf8')
  const css = readFileSync(new URL('../../viewer/app/home.css', import.meta.url), 'utf8')

  assert.match(js, /from "\.\/core\/task-phases\.js"/u)
  assert.match(js, /phaseText\(progress\.phase\)/u)
  assert.match(js, /className = "task-state" \+ taskStateClass/u)
  assert.match(js, /className = "task-progress"/u)
  // 阶段变了但 done/total 没变时,轮询也要重画这一行。
  assert.match(js, /task\.progress \? task\.progress\.phase : null/u)
  // 总进度优先用后端折算的 percent,不再只按阶段内 done/total 显示。
  assert.match(js, /typeof progress\.percent === "number"/u)

  assert.match(css, /\.task-state\s*\{/u)
  assert.match(css, /\.task-progress\s*\{/u)
  assert.match(css, /\.task-top\s*\{[^}]*display:\s*flex/u)
})
