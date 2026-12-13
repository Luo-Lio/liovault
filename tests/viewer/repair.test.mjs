import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { runInNewContext } from 'node:vm'

const html = readFileSync(new URL('../../viewer/index.html', import.meta.url), 'utf8')
const js = readFileSync(new URL('../../viewer/app/home.js', import.meta.url), 'utf8')
const css = readFileSync(new URL('../../viewer/app/home.css', import.meta.url), 'utf8')

function sourceOf(name) {
  const match = js.match(new RegExp(`function ${name}\\([^)]*\\) \\{[\\s\\S]*?\\n  \\}`, 'u'))
  assert.ok(match, `找不到 ${name}`)
  return match[0]
}

class FakeElement {
  constructor() {
    this.children = []
    this.dataset = {}
    this.attributes = {}
    this.disabled = false
    this.hidden = false
    this.classList = { toggle() {}, add() {}, remove() {} }
    this._text = ''
  }

  set textContent(value) {
    this._text = String(value)
    if (!value) this.children = []
  }

  get textContent() { return this._text }
  setAttribute(name, value) { this.attributes[name] = value }
  appendChild(child) { this.children.push(child); return child }
  addEventListener() {}
}

function elements() {
  return Object.fromEntries([
    'repairSection', 'repairCheckBtn', 'repairRunBtn', 'repairLocalNote', 'repairStatus',
    'repairError', 'repairDiagnostic', 'repairProblemList', 'repairOutput', 'repairActionList',
    'repairRemainingWrap', 'repairRemainingList', 'repairRestartHint',
  ].map(id => [id, new FakeElement()]))
}

function runFunction(name, names, context = {}) {
  const code = names.map(sourceOf).join('\n') + `\n${name};`
  return runInNewContext(code, context)
}

function repairContext(overrides = {}) {
  const nodes = elements()
  const base = {
    ...nodes,
    document: { createElement: () => new FakeElement() },
    catalogById: { tskx: { title: '闪耀星骑士' } },
    registryById: {},
    sessionIsLocal: true,
    repairBusy: false,
    repairCanRun: false,
    window: { confirm: () => true },
    fetch: async () => ({ ok: true, json: async () => ({}), text: async () => '' }),
    ...overrides,
  }
  return { nodes, base }
}

test('设置存储区追加安全修复说明与检查、执行和结果区域', () => {
  const panel = html.match(/<section class="settings-section" data-panel="storage"[\s\S]*?<\/section>/u)?.[0]
  assert.ok(panel)
  const repairStart = panel.indexOf('<div class="repair-section"')
  const repairEnd = panel.indexOf('<div class="setting-row">', repairStart)
  assert.ok(repairStart >= 0 && repairEnd > repairStart)
  const repair = panel.slice(repairStart, repairEnd)
  assert.match(repair, /修复配置、目录结构与损坏插件/u)
  assert.match(repair, /不删除资源库和已下载文件/u)
  assert.match(repair, /隔离改名，不会删除/u)
  assert.match(repair, /之后可从插件页重新安装/u)
  assert.match(repair, /id="repairCheckBtn"/u)
  assert.match(repair, /id="repairRunBtn"/u)
  assert.match(repair, /id="repairProblemList"/u)
  assert.match(repair, /id="repairActionList"/u)
  assert.match(repair, /id="repairRestartHint"[^>]*>请关闭并重新打开程序后生效/u)
  assert.match(css, /body\.home-page \.repair-section \[hidden\] \{ display: none; \}/u)
})

test('检查无问题时显示正常态并禁用执行按钮', async () => {
  const { nodes, base } = repairContext({
    fetch: async (url, options) => {
      assert.equal(url, '/api/repair/status')
      assert.equal(options.cache, 'no-store')
      return { ok: true, json: async () => ({ problems: [], plugins: [] }) }
    },
  })
  const check = runFunction('checkRepair', [
    'repairProblemEntries', 'renderRepairIssues', 'setRepairAvailability', 'setRepairBusy', 'checkRepair',
  ], base)

  await check()

  assert.equal(nodes.repairStatus.textContent, '未发现问题，程序当前状态正常。')
  assert.equal(nodes.repairStatus.dataset.state, 'ok')
  assert.equal(nodes.repairDiagnostic.hidden, true)
  assert.equal(nodes.repairRunBtn.disabled, true)
})

test('检查有问题时逐条显示通用问题与插件名', async () => {
  const response = {
    problems: ['存储根不可写', '插件目录损坏'],
    plugins: [{ id: 'tskx', ok: false, problems: ['插件目录损坏'] }],
  }
  const { nodes, base } = repairContext({
    fetch: async () => ({ ok: true, json: async () => response }),
  })
  const check = runFunction('checkRepair', [
    'repairPluginName', 'repairProblemEntries', 'renderRepairIssues',
    'setRepairAvailability', 'setRepairBusy', 'checkRepair',
  ], base)

  await check()

  assert.equal(nodes.repairStatus.textContent, '检查完成，发现 2 项问题。')
  assert.equal(nodes.repairDiagnostic.hidden, false)
  assert.deepEqual(nodes.repairProblemList.children.map(item => item.textContent), [
    '闪耀星骑士：插件目录损坏',
    '存储根不可写',
  ])
  assert.equal(nodes.repairRunBtn.disabled, false)
})

test('检查响应格式无效时显示错误，不误报正常', async () => {
  const { nodes, base } = repairContext({
    fetch: async () => ({ ok: true, json: async () => null }),
  })
  const check = runFunction('checkRepair', [
    'repairProblemEntries', 'renderRepairIssues', 'setRepairAvailability', 'setRepairBusy', 'checkRepair',
  ], base)

  await check()

  assert.equal(nodes.repairStatus.textContent, '检查失败。')
  assert.equal(nodes.repairError.textContent, '检查结果格式无效，请重试或查看程序日志。')
  assert.equal(nodes.repairError.hidden, false)
  assert.equal(nodes.repairRunBtn.disabled, true)
})

test('修复需确认后提交约定 payload，并显示操作和重启提示', async () => {
  const requests = []
  let confirmation = ''
  const { nodes, base } = repairContext({
    repairCanRun: true,
    window: { confirm: message => { confirmation = message; return true } },
    fetch: async (url, options) => {
      requests.push({ url, options })
      return {
        ok: true,
        json: async () => ({
          ok: true,
          actions: ['已重建目录结构'],
          problems: [],
          restartRequired: true,
        }),
      }
    },
  })
  nodes.repairRestartHint.textContent = '请关闭并重新打开程序后生效'
  const run = runFunction('runRepair', [
    'repairResponseError', 'renderRepairStrings', 'renderRepairResult',
    'setRepairAvailability', 'setRepairBusy', 'runRepair',
  ], base)

  await run()

  assert.match(confirmation, /资源库/u)
  assert.match(confirmation, /不会删除/u)
  assert.equal(requests.length, 1)
  assert.equal(requests[0].url, '/api/repair/run')
  assert.equal(requests[0].options.method, 'POST')
  assert.deepEqual(JSON.parse(requests[0].options.body), { confirm: 'repair' })
  assert.deepEqual(nodes.repairActionList.children.map(item => item.textContent), ['已重建目录结构'])
  assert.equal(nodes.repairStatus.textContent, '已恢复正常。')
  assert.equal(nodes.repairRestartHint.hidden, false)
  assert.equal(nodes.repairRestartHint.textContent, '请关闭并重新打开程序后生效')
})

test('修复结果列出剩余问题并允许再次执行', () => {
  const { nodes, base } = repairContext()
  const render = runFunction('renderRepairResult', ['renderRepairStrings', 'renderRepairResult'], base)
  const setAvailability = runFunction('setRepairAvailability', ['setRepairAvailability'], base)

  render({ ok: true, actions: ['已修复目录结构'], problems: ['存储根仍不可写'], restartRequired: false })
  setAvailability(true)

  assert.deepEqual(nodes.repairRemainingList.children.map(item => item.textContent), ['存储根仍不可写'])
  assert.equal(nodes.repairRemainingWrap.hidden, false)
  assert.equal(nodes.repairStatus.textContent, '修复已执行，但仍有 1 项问题。')
  assert.equal(nodes.repairRunBtn.disabled, false)
  assert.equal(nodes.repairRestartHint.hidden, true)
})

test('执行期间设置忙碌态并阻止重复提交', async () => {
  const requests = []
  let confirmations = 0
  let resolveResponse
  const { nodes, base } = repairContext({
    repairCanRun: true,
    window: { confirm: () => { confirmations++; return true } },
    fetch: (url, options) => {
      requests.push({ url, options })
      return new Promise(resolve => { resolveResponse = resolve })
    },
  })
  const run = runFunction('runRepair', [
    'repairResponseError', 'renderRepairStrings', 'renderRepairResult',
    'setRepairAvailability', 'setRepairBusy', 'runRepair',
  ], base)

  const first = run()
  const second = await run()

  assert.equal(nodes.repairRunBtn.disabled, true)
  assert.equal(nodes.repairRunBtn.textContent, '正在修复…')
  assert.equal(second, null)
  assert.equal(requests.length, 1)
  assert.equal(confirmations, 1)

  resolveResponse({ ok: true, json: async () => ({ ok: true, actions: [], problems: [], restartRequired: false }) })
  await first
  assert.equal(nodes.repairRunBtn.disabled, true)
})

test('取消确认不会提交修复请求', async () => {
  let submitted = false
  const { base } = repairContext({
    repairCanRun: true,
    window: { confirm: () => false },
    fetch: async () => { submitted = true; throw new Error('不应提交') },
  })
  const run = runFunction('runRepair', [
    'setRepairAvailability', 'setRepairBusy', 'runRepair',
  ], base)

  await run()

  assert.equal(submitted, false)
})

test('修复区在非本机会话下禁用并显示限制说明', () => {
  const { nodes, base } = repairContext()
  const setAvailability = runFunction('setRepairAvailability', ['setRepairAvailability'], base)

  setAvailability(false)

  assert.equal(nodes.repairSection.attributes['aria-disabled'], 'true')
  assert.equal(nodes.repairCheckBtn.disabled, true)
  assert.equal(nodes.repairRunBtn.disabled, true)
  assert.equal(nodes.repairLocalNote.hidden, false)
})

test('非本机会话下诊断和执行函数不发请求也不弹确认', async () => {
  let requests = 0
  let confirmations = 0
  const { base } = repairContext({
    sessionIsLocal: false,
    repairCanRun: true,
    window: { confirm: () => { confirmations++; return true } },
    fetch: async () => { requests++; return { ok: true, json: async () => ({}) } },
  })
  const check = runFunction('checkRepair', [
    'setRepairAvailability', 'setRepairBusy', 'checkRepair',
  ], base)
  const run = runFunction('runRepair', [
    'setRepairAvailability', 'setRepairBusy', 'runRepair',
  ], base)

  await check()
  await run()

  assert.equal(requests, 0)
  assert.equal(confirmations, 0)
})

test('HTTP 错误显示后端 detail 原因', async () => {
  const responseError = runFunction('repairResponseError', ['repairResponseError'])
  const message = await responseError({
    status: 409,
    text: async () => JSON.stringify({ detail: '有活动任务，暂不能修复' }),
  })

  assert.equal(message, '有活动任务，暂不能修复')
})

test('空 JSON 错误正文回退到 HTTP 状态提示', async () => {
  const responseError = runFunction('repairResponseError', ['repairResponseError'])
  const message = await responseError({ status: 409, text: async () => 'null' })

  assert.equal(message, '请求失败（409）')
})
