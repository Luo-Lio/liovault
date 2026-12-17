import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { runInNewContext } from 'node:vm'
import { formatBytes as formatPanelBytes } from '../../viewer/app/core/panel.js'

const html = readFileSync(new URL('../../viewer/index.html', import.meta.url), 'utf8')
const js = readFileSync(new URL('../../viewer/app/home.js', import.meta.url), 'utf8')
const css = readFileSync(new URL('../../viewer/app/home.css', import.meta.url), 'utf8')

function sourceOf(name) {
  const match = js.match(new RegExp(`function ${name}\\([^)]*\\) \\{[\\s\\S]*?\\n  \\}`, 'u'))
  assert.ok(match, `找不到 ${name}`)
  return match[0]
}

function runFunction(name, names, context = {}) {
  const code = names.map(sourceOf).join('\n') + `\n${name};`
  return runInNewContext(code, context)
}

test('清理区块包含本机门控、扫描、执行、明细与确认控件', () => {
  const panel = html.match(/<section class="settings-section" data-panel="storage"[\s\S]*?<\/section>/u)?.[0]
  assert.ok(panel)
  assert.match(panel, /id="cleanupSection"[^>]*aria-disabled="true"/u)
  assert.match(panel, /id="cleanupScanBtn"[^>]*disabled/u)
  assert.match(panel, /id="cleanupRunBtn"[^>]*disabled/u)
  assert.match(panel, /id="cleanupStatus"[^>]*role="status"[^>]*aria-live="polite"/u)
  assert.match(panel, /id="cleanupError"[^>]*role="alert"/u)
  assert.match(panel, /id="cleanupGameList"/u)
  assert.match(panel, /id="cleanupConfirm"[^>]*hidden/u)
  assert.match(panel, /id="cleanupCancelBtn"/u)
  assert.match(panel, /id="cleanupConfirmBtn"/u)
  assert.match(panel, /保留当前索引与最近 3 个旧版本/u)
  assert.match(panel, /不动下载缓存、其他游戏与用户设置/u)
  assert.match(css, /body\.home-page \.cleanup-section \[hidden\] \{ display: none; \}/u)
  assert.match(css, /@media \(max-width: 520px\)[\s\S]*cleanup-controls[\s\S]*min-height: 44px/u)
})

test('清理接口使用固定路径、请求体与 700ms running 轮询', () => {
  assert.match(js, /fetch\("\/api\/library\/cleanup\/job"/u)
  assert.match(js, /fetch\("\/api\/library\/cleanup\/scan"[\s\S]*?method: "POST"[\s\S]*?body: JSON\.stringify\(\{\}\)/u)
  assert.match(js, /fetch\("\/api\/library\/cleanup\/run"[\s\S]*?method: "POST"[\s\S]*?body: JSON\.stringify\(\{ confirm: "cleanup" \}\)/u)
  assert.match(js, /job && job\.state === "running"[\s\S]*?window\.setTimeout\(function \(\) \{[\s\S]*?pollCleanupJob\(\);[\s\S]*?\}, 700\)/u)
  assert.match(js, /window\.addEventListener\("beforeunload", stopCleanupPoll\)/u)
})

test('非本机会话不会发起清理请求，且本机状态会切换按钮可用性', () => {
  assert.match(js, /function startCleanupScan\(\) \{[\s\S]*?if \(!sessionIsLocal \|\| cleanupBusy\) return Promise\.resolve\(null\)/u)
  assert.match(js, /function runCleanup\(\) \{[\s\S]*?if \(!sessionIsLocal \|\| cleanupBusy \|\| !cleanupCanRun \|\| !cleanupConfirming\)/u)
  assert.match(js, /cleanupScanBtn\.disabled = !isLocal \|\| cleanupBusy/u)
  assert.match(js, /cleanupRunBtn\.disabled = !isLocal \|\| cleanupBusy \|\| !cleanupCanRun \|\| cleanupConfirming/u)
})

test('清理确认流程必须先显示确认区，再允许执行', () => {
  assert.match(js, /function requestCleanupConfirmation\(\)[\s\S]*?cleanupConfirming = true[\s\S]*?cleanupConfirm\.hidden = false/u)
  assert.match(js, /function runCleanup\(\)[\s\S]*?!cleanupConfirming\) return Promise\.resolve\(null\)/u)
  assert.match(js, /cleanupRunBtn\.addEventListener\("click", requestCleanupConfirmation\)/u)
  assert.match(js, /cleanupConfirmBtn\.addEventListener\("click", runCleanup\)/u)
})

test('清理完成摘要包含释放空间与跳过、失败概况', () => {
  const summarize = runFunction('cleanupCompletionSummary', ['cleanupCompletionSummary'], { formatCleanupBytes: formatPanelBytes })
  assert.equal(summarize({ freedBytes: 1312, skippedGames: 1, failedGames: 2 }), '清理完成，释放 1.28 KB；1 个游戏已跳过，2 个游戏清理失败')
})

test('清理区块保留小于 1 MB 的精确字节单位', () => {
  assert.equal(formatPanelBytes(1312), '1.28 KB')
  assert.match(js, /formatBytes as formatCleanupBytes/u)
  assert.match(js, /formatCleanupBytes\(bytes\)/u)
})

test('扫描分类明细只展示有数量的类别', () => {
  const formatNumber = new Intl.NumberFormat('zh-CN')
  const cleanupCategoryText = runFunction('cleanupCategoryText', ['cleanupCount', 'cleanupCategoryText'], {
    TASK_COUNT_FORMAT: formatNumber,
    isFinite,
  })
  assert.equal(cleanupCategoryText({ indexes: 2, assets: 0, staging: 3, temp: 0, dirs: 1 }), '旧索引 2 · 暂存 3 · 目录 1')
})

test('完成结果进入页面生命周期内的 running→done 才 toast，并刷新位置与统计', () => {
  assert.match(js, /previous && previous\.state === "running" && !cleanupCompletionNotified/u)
  assert.match(js, /toast\(cleanupCompletionSummary\(result\)\);[\s\S]*?loadLocation\(\);[\s\S]*?loadStats\(\)/u)
  assert.match(js, /if \(job\.state === "done" && job\.kind === "cleanup" && job\.result\)/u)
})

test('打开设置、选择存储页与启动时都会恢复清理任务状态', () => {
  assert.match(js, /function openSettings[\s\S]*?selectSettingsTab\("general"\);[\s\S]*?loadCleanupJob\(\)/u)
  assert.match(js, /if \(tab === "storage"\) \{[\s\S]*?loadLocation\(\);[\s\S]*?loadCleanupJob\(\);/u)
  assert.match(js, /readSessionLocal\(\)\.then\(function \(isLocal\) \{[\s\S]*?if \(isLocal\) loadCleanupJob\(\);/u)
})
