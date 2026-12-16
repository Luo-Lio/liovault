import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import {
  createPairing, downloadDiagnostics, fetchAuthStatus, fetchDevices, fetchLogTail,
  fetchPairing, fetchPanelInfo, fetchSettings, fetchStats, fetchTaskLog, fetchTasks,
  formatBytes, formatUptime, groupTasksForPanel, logoutSession, MIN_PASSWORD_LENGTH,
  parseAuthStatus, parseDevices, parseLogTail, parsePairing, parsePairingCreated,
  parsePanelInfo, revokeDevice, saveLanEnabled, saveProxySettings, setAccessPassword,
  summarizeLibrary,
} from '../../viewer/app/core/panel.js'

const PANEL_INFO = {
  schema: 1,
  local: true,
  port: 10721,
  lanEnabled: false,
  lanAddress: '0.0.0.0',
  urls: ['http://127.0.0.1:10721/'],
  panelUrl: 'http://127.0.0.1:10721/panel',
  lanClients: 0,
  startedAt: '2026-11-10T01:23:45Z',
  uptimeSeconds: 123,
  version: '0.0.1',
}

/**
 * 伪造 JSON 响应，不产生网络请求。
 * @param {any} body - JSON 内容。
 * @param {number} [status=200] - HTTP 状态码。
 * @returns {{status: number, ok: boolean, json: () => Promise<any>}} 响应对象。
 */
function jsonRes(body, status = 200) {
  return { status, ok: status >= 200 && status < 300, json: async () => body }
}

/**
 * 伪造诊断包响应。
 * @param {{contentType?: string, disposition?: string, size?: number}} [options] - 响应头与大小。
 * @returns {object} 带 headers/blob 的响应对象。
 */
function zipRes({ contentType = 'application/zip', disposition = 'attachment; filename="liovault-diagnostics-20261110-012345.zip"', size = 64 } = {}) {
  const headers = new Map([['Content-Type', contentType], ['Content-Disposition', disposition]])
  return {
    status: 200,
    ok: true,
    headers: { get: (name) => headers.get(name) || null },
    blob: async () => ({ size, type: contentType }),
  }
}

test('面板信息：完整字段通过，缺字段、错类型与 schema 不兼容显式失败', () => {
  assert.deepEqual(parsePanelInfo(PANEL_INFO), PANEL_INFO)
  assert.throws(() => parsePanelInfo(null), /必须是对象/u)
  assert.throws(() => parsePanelInfo({ ...PANEL_INFO, schema: 2 }), /schema/u)
  for (const key of ['local', 'port', 'lanEnabled', 'lanAddress', 'urls', 'panelUrl', 'lanClients', 'startedAt', 'uptimeSeconds', 'version']) {
    const doc = { ...PANEL_INFO }
    delete doc[key]
    assert.throws(() => parsePanelInfo(doc), new RegExp(key, 'u'), '缺 ' + key + ' 应失败')
  }
  assert.throws(() => parsePanelInfo({ ...PANEL_INFO, port: 70000 }), /port/u)
  assert.throws(() => parsePanelInfo({ ...PANEL_INFO, urls: [] }), /urls/u)
  assert.throws(() => parsePanelInfo({ ...PANEL_INFO, urls: [''] }), /urls\[0\]/u)
  assert.throws(() => parsePanelInfo({ ...PANEL_INFO, lanClients: 1.5 }), /lanClients/u)
  assert.throws(() => parsePanelInfo({ ...PANEL_INFO, uptimeSeconds: -1 }), /uptimeSeconds/u)
})

test('日志尾部：行原样保留，缺 file 回退默认名，坏形状显式失败', () => {
  assert.deepEqual(parseLogTail({ lines: ['a', '', 'b'], file: 'liovault.log' }), {
    lines: ['a', '', 'b'], file: 'liovault.log',
  })
  assert.deepEqual(parseLogTail({ lines: [] }), { lines: [], file: 'liovault.log' })
  assert.throws(() => parseLogTail({}), /lines/u)
  assert.throws(() => parseLogTail({ lines: ['ok', 3] }), /lines\[1\]/u)
  assert.throws(() => parseLogTail(null), /对象/u)
})

test('运行时长：秒/分/小时/天各取两级单位，非法值回退破折号', () => {
  assert.equal(formatUptime(0), '0 秒')
  assert.equal(formatUptime(45), '45 秒')
  assert.equal(formatUptime(90), '1 分 30 秒')
  assert.equal(formatUptime(600), '10 分')
  assert.equal(formatUptime(3600), '1 小时')
  assert.equal(formatUptime(3660), '1 小时 1 分')
  assert.equal(formatUptime(90000), '1 天 1 小时')
  assert.equal(formatUptime(172800), '2 天')
  assert.equal(formatUptime(-1), '—')
  assert.equal(formatUptime(Number.NaN), '—')
  assert.equal(formatUptime(null), '—')
})

test('占用格式化：B/KB/MB/GB 与小数位随量级变化', () => {
  assert.equal(formatBytes(0), '0 B')
  assert.equal(formatBytes(1023), '1023 B')
  assert.equal(formatBytes(1024), '1.00 KB')
  assert.equal(formatBytes(10 * 1024), '10.0 KB')
  assert.equal(formatBytes(100 * 1024), '100 KB')
  assert.equal(formatBytes(1024 * 1024 * 1024 * 1.5), '1.50 GB')
  assert.equal(formatBytes(-1), '—')
  assert.equal(formatBytes('12'), '—')
})

test('任务分组：有进行中的组在前，组内保序，终态按组裁到最近 5 条', () => {
  const tasks = [
    { id: 'b1', game: 'aoharu', state: 'done' },
    { id: 'a1', game: 'tskx', state: 'running' },
    { id: 'b2', game: 'aoharu', state: 'failed', error: '下载中断' },
    { id: 'a2', game: 'tskx', state: 'failed' },
    { id: 'a3', game: 'tskx', state: 'done' },
    { id: 'a4', game: 'tskx', state: 'cancelled' },
    { id: 'a5', game: 'tskx', state: 'done' },
    { id: 'a6', game: 'tskx', state: 'failed' },
    { id: 'a7', game: 'tskx', state: 'done' },
  ]
  const groups = groupTasksForPanel(tasks, {
    nameOf: (game) => (game === 'tskx' ? '闪耀星骑士' : '青春女友'),
  })
  assert.deepEqual(groups.map((group) => group.game), ['tskx', 'aoharu'])
  assert.equal(groups[0].name, '闪耀星骑士')
  assert.deepEqual(groups[0].active.map((task) => task.id), ['a1'])
  assert.deepEqual(groups[0].terminal.map((task) => task.id), ['a3', 'a4', 'a5', 'a6', 'a7'])
  assert.deepEqual(groups[1].active, [])
  assert.deepEqual(groups[1].terminal.map((task) => task.id), ['b1', 'b2'])
  // 输入数组不被改动，原顺序保持。
  assert.equal(tasks[0].id, 'b1')
})

test('任务分组：空数组、终态上限 0、未知状态与坏输入', () => {
  assert.deepEqual(groupTasksForPanel([]), [])
  const groups = groupTasksForPanel([
    { id: 'x', game: 'g', state: 'mystery' },
  ], { terminalLimit: 0 })
  assert.equal(groups.length, 1)
  assert.deepEqual(groups[0].terminal, [])
  assert.throws(() => groupTasksForPanel(null), /数组/u)
  assert.throws(() => groupTasksForPanel([], { terminalLimit: -1 }), /terminalLimit/u)
  assert.throws(() => groupTasksForPanel([], { nameOf: 'x' }), /nameOf/u)
})

test('库汇总：游戏数、条目与占用累加，坏文档显式失败', () => {
  assert.deepEqual(summarizeLibrary({
    games: [
      { id: 'a', entries: 10, bytes: 100 },
      { id: 'b', entries: 5, bytes: 50 },
      { id: 'c', entries: '3', bytes: null },
    ],
  }), { games: 3, entries: 15, bytes: 150 })
  assert.throws(() => summarizeLibrary({}), /games/u)
  assert.throws(() => summarizeLibrary(null), /games/u)
})

test('局域网开关：POST 请求体只带 lanEnabled，响应非对象失败', async () => {
  const calls = []
  const fetchImpl = async (url, options) => {
    calls.push({ url, options })
    return jsonRes({ schema: 1, lanEnabled: true })
  }
  const doc = await saveLanEnabled(true, { fetchImpl })
  assert.equal(doc.lanEnabled, true)
  assert.equal(calls.length, 1)
  assert.equal(calls[0].url, '/api/settings')
  assert.equal(calls[0].options.method, 'POST')
  assert.equal(calls[0].options.headers['Content-Type'], 'application/json')
  assert.equal(calls[0].options.body, '{"lanEnabled":true}')

  await saveLanEnabled(false, { fetchImpl: async () => jsonRes({ lanEnabled: false }) })
  await assert.rejects(saveLanEnabled('yes', { fetchImpl }), /布尔值/u)
  await assert.rejects(saveLanEnabled(true, { fetchImpl: async () => jsonRes(null) }), /必须是对象/u)
})

test('代理设置：只提交 proxyMode 与 proxyUrl，模式非法或响应非对象失败', async () => {
  const calls = []
  const fetchImpl = async (url, options) => {
    calls.push({ url, options })
    return jsonRes({ proxyMode: 'manual', proxyUrl: 'http://127.0.0.1:7890' })
  }
  const saved = await saveProxySettings('manual', '127.0.0.1:7890', { fetchImpl })
  assert.equal(saved.proxyUrl, 'http://127.0.0.1:7890')
  assert.equal(calls[0].url, '/api/settings')
  assert.equal(calls[0].options.method, 'POST')
  assert.equal(calls[0].options.body, '{"proxyMode":"manual","proxyUrl":"127.0.0.1:7890"}')

  await assert.rejects(saveProxySettings('socks', '', { fetchImpl }), /proxyMode/u)
  await assert.rejects(
    saveProxySettings('auto', '', { fetchImpl: async () => jsonRes(null) }),
    /必须是对象/u,
  )
})

test('读取设置：返回服务端文档，非对象失败', async () => {
  const doc = await fetchSettings({ fetchImpl: async () => jsonRes({ proxyMode: 'auto' }) })
  assert.equal(doc.proxyMode, 'auto')
  await assert.rejects(fetchSettings({ fetchImpl: async () => jsonRes([]) }), /必须是对象/u)
})

test('诊断包：校验 zip 头与文件名，非 zip、空包与 HTTP 失败都拒绝', async () => {
  const calls = []
  const ok = await downloadDiagnostics({
    fetchImpl: async (url, options) => {
      calls.push({ url, options })
      return zipRes()
    },
  })
  assert.equal(calls[0].url, '/api/diagnostics')
  assert.equal(calls[0].options.method, 'POST')
  assert.equal(ok.filename, 'liovault-diagnostics-20261110-012345.zip')
  assert.equal(ok.blob.size, 64)

  const plain = await downloadDiagnostics({
    fetchImpl: async () => zipRes({ contentType: 'text/plain' }),
  }).catch((error) => error)
  assert.match(plain.message, /不是 zip/u)

  await assert.rejects(downloadDiagnostics({
    fetchImpl: async () => zipRes({ size: 0 }),
  }), /诊断包为空/u)
  await assert.rejects(downloadDiagnostics({
    fetchImpl: async () => jsonRes({}, 503),
  }), /暂不可用（HTTP 503）/u)
  await assert.rejects(downloadDiagnostics({
    fetchImpl: async () => jsonRes({}, 404),
  }), /不存在（HTTP 404）/u)
})

test('任务日志：URL 编码、行校验与 404 空态', async () => {
  const calls = []
  const lines = await fetchTaskLog('task/1', {
    fetchImpl: async (url) => {
      calls.push(url)
      return jsonRes({ id: 'task/1', lines: ['12:00:00 任务开始', '12:00:01 任务完成'] })
    },
  })
  assert.deepEqual(lines, ['12:00:00 任务开始', '12:00:01 任务完成'])
  assert.equal(calls[0], '/api/tasks/task%2F1/log')
  await assert.rejects(fetchTaskLog('', { fetchImpl: async () => jsonRes({}) }), /任务 id/u)
  await assert.rejects(fetchTaskLog('x', { fetchImpl: async () => jsonRes({ lines: [1] }) }), /lines\[0\]/u)
  await assert.rejects(fetchTaskLog('x', { fetchImpl: async () => jsonRes({}, 404) }), /任务日志接口不存在/u)
})

test('接口空态：404/503 翻成可读错误，网络失败原样抛出交给页面兜底', async () => {
  await assert.rejects(fetchPanelInfo({ fetchImpl: async () => jsonRes({}, 404) }), /面板信息接口不存在（HTTP 404）/u)
  await assert.rejects(fetchLogTail({ fetchImpl: async () => jsonRes({}, 503) }), /日志暂不可用（HTTP 503）/u)
  await assert.rejects(fetchTasks({ fetchImpl: async () => jsonRes({}, 404) }), /任务接口不存在（HTTP 404）/u)
  await assert.rejects(fetchStats({ fetchImpl: async () => jsonRes({}, 503) }), /统计暂不可用（HTTP 503）/u)
  await assert.rejects(fetchPanelInfo({ fetchImpl: async () => { throw new TypeError('Failed to fetch') } }), /Failed to fetch/u)
})

test('请求地址与参数：panel info、日志 limit、任务列表形状', async () => {
  const calls = []
  const fetchImpl = async (url, options) => {
    calls.push({ url, options })
    if (url === '/api/panel/info') return jsonRes(PANEL_INFO)
    if (url.startsWith('/api/logs/tail')) return jsonRes({ lines: ['x'], file: 'liovault.log' })
    if (url === '/api/tasks') return jsonRes({ tasks: [{ id: 't1' }] })
    if (url === '/stats.json') return jsonRes({ schema: 1, games: [] })
    throw new Error('unexpected ' + url)
  }
  assert.equal((await fetchPanelInfo({ fetchImpl })).port, 10721)
  assert.deepEqual((await fetchLogTail({ fetchImpl, limit: 50 })).lines, ['x'])
  assert.deepEqual(await fetchTasks({ fetchImpl }), [{ id: 't1' }])
  assert.deepEqual(await fetchStats({ fetchImpl }), { schema: 1, games: [] })
  assert.equal(calls[1].url, '/api/logs/tail?limit=50')
  assert.equal(calls[0].options.cache, 'no-store')
  assert.equal(calls[1].options.credentials, 'same-origin')
  await assert.rejects(fetchLogTail({ fetchImpl, limit: 0 }), /limit/u)
  await assert.rejects(fetchTasks({ fetchImpl: async () => jsonRes({ nope: [] }) }), /tasks/u)
  await assert.rejects(fetchStats({ fetchImpl: async () => jsonRes({}) }), /games/u)
})

test('页面：无内联脚本与 style 属性，资源外置，关键控件齐全', () => {
  const html = readFileSync(new URL('../../viewer/app/pages/panel/index.html', import.meta.url), 'utf8')
  const css = readFileSync(new URL('../../viewer/app/pages/panel/style.css', import.meta.url), 'utf8')
  const js = readFileSync(new URL('../../viewer/app/pages/panel/page.js', import.meta.url), 'utf8')

  assert.doesNotMatch(html, /<script(?![^>]*\bsrc=)/u)
  assert.doesNotMatch(html, /\sstyle=/u)
  assert.doesNotMatch(html, /\son[a-z]+\s*=/u)
  assert.match(html, /<script type="module" src="\/app\/pages\/panel\/page\.js"><\/script>/u)
  assert.match(html, /href="\/app\/home\.css"/u)
  assert.match(html, /href="\/app\/pages\/panel\/style\.css"/u)
  assert.match(js, /from "\.\.\/\.\.\/core\/panel\.js"/u)
  assert.match(js, /from "\.\.\/\.\.\/core\/downloads\.js"/u)
  for (const id of [
    'lanSwitch', 'copyUrl', 'qrImage', 'logLines', 'logPause', 'diagnosticsBtn',
    'taskGroups', 'libGames', 'authSummary', 'passwordForm', 'passwordNew',
    'passwordConfirm', 'passwordSave', 'pairingCreate', 'pairingCode',
    'pairingExpiry', 'pairingCopy', 'deviceList', 'deviceEmpty', 'logoutBtn',
  ]) {
    assert.match(html, new RegExp('id="' + id + '"', 'u'), '缺少 #' + id)
  }
  assert.match(css, /\.workbench\s*\{/u)
  // pages/panel/style.css 只写布局：不复制 home.css 的颜色变量。
  assert.doesNotMatch(css, /--(?:bg|panel|fg|accent|line|danger)\s*:/u)
})

test('身份状态：布尔字段与设备数逐项校验', async () => {
  const doc = { local: false, lan: true, authenticated: true, passwordSet: true, deviceCount: 2 }
  assert.deepEqual(parseAuthStatus(doc), doc)
  for (const key of ['local', 'lan', 'authenticated', 'passwordSet']) {
    const broken = { ...doc }
    delete broken[key]
    assert.throws(() => parseAuthStatus(broken), new RegExp(key, 'u'), '缺 ' + key + ' 应失败')
  }
  const noCount = { ...doc }
  delete noCount.deviceCount
  assert.equal(parseAuthStatus(noCount).deviceCount, 0, '未认证时后端省略设备数')
  assert.throws(() => parseAuthStatus({ ...doc, local: 'yes' }), /local/u)
  assert.throws(() => parseAuthStatus({ ...doc, deviceCount: -1 }), /deviceCount/u)
  assert.throws(() => parseAuthStatus(null), /对象/u)

  const calls = []
  const status = await fetchAuthStatus({
    fetchImpl: async (url, options) => {
      calls.push({ url, options })
      return jsonRes(doc)
    },
  })
  assert.equal(status.deviceCount, 2)
  assert.equal(calls[0].url, '/api/auth/status')
  assert.equal(calls[0].options.credentials, 'same-origin')
})

test('访问密码：不足 6 位不发请求，成功请求带 cookie 与 JSON', async () => {
  const calls = []
  const fetchImpl = async (url, options) => {
    calls.push({ url, options })
    return jsonRes({ ok: true })
  }
  assert.equal(MIN_PASSWORD_LENGTH, 6)
  await assert.rejects(setAccessPassword('12345', { fetchImpl }), /至少 6 位/u)
  await assert.rejects(setAccessPassword(123456, { fetchImpl }), /至少 6 位/u)
  assert.equal(calls.length, 0)

  assert.deepEqual(await setAccessPassword('123456', { fetchImpl }), { ok: true })
  assert.equal(calls[0].url, '/api/auth/password')
  assert.equal(calls[0].options.method, 'POST')
  assert.equal(calls[0].options.credentials, 'same-origin')
  assert.deepEqual(JSON.parse(calls[0].options.body), { password: '123456' })
})

test('配对码：空态、生成响应与坏形状', async () => {
  assert.equal(parsePairing({ pairing: null }), null)
  assert.equal(parsePairing({}), null)
  assert.deepEqual(
    parsePairing({ pairing: { code: 'ABCD-EFGH', expiresAt: '2026-11-11T12:00:00Z' } }),
    { code: 'ABCD-EFGH', expiresAt: '2026-11-11T12:00:00Z' },
  )
  assert.throws(() => parsePairing({ pairing: { code: 'ABCD-EFGH' } }), /expiresAt/u)
  assert.throws(() => parsePairing({ pairing: { code: 'ABCD-EFGH', expiresAt: '不是时间' } }), /ISO/u)
  assert.throws(() => parsePairing(null), /对象/u)
  assert.deepEqual(
    parsePairingCreated({ code: 'WXYZ-2345', expiresAt: '2026-11-11T12:10:00Z' }),
    { code: 'WXYZ-2345', expiresAt: '2026-11-11T12:10:00Z' },
  )

  const calls = []
  const fetchImpl = async (url, options) => {
    calls.push({ url, options })
    return jsonRes({ pairing: null })
  }
  assert.equal(await fetchPairing({ fetchImpl }), null)
  assert.equal(calls[0].url, '/api/auth/pairing')
  assert.equal(calls[0].options.credentials, 'same-origin')

  const created = await createPairing({
    fetchImpl: async () => jsonRes({ code: 'ABCD-EFGH', expiresAt: '2026-11-11T12:10:00Z' }),
  })
  assert.equal(created.code, 'ABCD-EFGH')
})

test('设备：列表规范化、撤销路径编码与后端纯文本错误', async () => {
  assert.deepEqual(
    parseDevices({
      devices: [
        { id: 'd1', name: 'iPhone Safari', createdAt: '2026-11-01T00:00:00Z', lastUsedAt: null },
      ],
    }),
    [{ id: 'd1', name: 'iPhone Safari', createdAt: '2026-11-01T00:00:00Z', lastUsedAt: '' }],
  )
  assert.deepEqual(parseDevices({ devices: [] }), [])
  assert.throws(() => parseDevices({}), /devices/u)
  assert.throws(() => parseDevices({ devices: [{ name: 'x' }] }), /id/u)

  const calls = []
  const fetchImpl = async (url, options) => {
    calls.push({ url, options })
    return jsonRes({ ok: true })
  }
  assert.deepEqual(await revokeDevice('dev/1', { fetchImpl }), { ok: true })
  assert.equal(calls[0].url, '/api/auth/devices/dev%2F1/revoke')
  assert.equal(calls[0].options.method, 'POST')
  assert.equal(calls[0].options.credentials, 'same-origin')
  await assert.rejects(revokeDevice('', { fetchImpl }), /设备 id/u)

  const rejected = {
    status: 400, ok: false, json: async () => ({}), text: async () => '400 密码至少 6 位\n',
  }
  await assert.rejects(
    setAccessPassword('123456', { fetchImpl: async () => rejected }),
    /密码至少 6 位/u,
  )
  const noBody = { status: 403, ok: false, json: async () => ({}), text: async () => '' }
  await assert.rejects(
    logoutSession({ fetchImpl: async () => noBody }),
    /退出登录失败（HTTP 403）/u,
  )
})

test('登录页：无内联脚本与样式，两个入口的属性齐全', () => {
  const html = readFileSync(new URL('../../viewer/app/pages/login/index.html', import.meta.url), 'utf8')
  assert.match(html, /<html lang="zh-CN">/u)
  assert.match(html, /<title>登录 · LioVault<\/title>/u)
  assert.doesNotMatch(html, /<style/u)
  assert.doesNotMatch(html, /<script(?![^>]*\bsrc=)/u)
  assert.doesNotMatch(html, /\sstyle\s*=/u)
  assert.doesNotMatch(html, /\son[a-z]+\s*=/u)
  assert.doesNotMatch(html, /home\.css/u)
  assert.doesNotMatch(html, /@import|fonts\.googleapis/u)
  assert.match(html, /<link rel="stylesheet" href="\/app\/pages\/login\/style\.css" \/>/u)
  assert.match(html, /<script type="module" src="\/app\/pages\/login\/page\.js"><\/script>/u)
  assert.match(html, /<noscript>/u)
  assert.match(html, /需要启用 JavaScript/u)
  assert.match(html, /id="passwordForm"/u)
  assert.match(html, /id="pairingForm"/u)
  assert.match(html, /id="passwordInput"[^>]*type="password"/u)
  assert.match(html, /id="passwordInput"[^>]*autocomplete="current-password"/u)
  assert.match(html, /id="pairingInput"[^>]*autocomplete="one-time-code"/u)
  assert.match(html, /id="pairingInput"[^>]*inputmode="text"/u)
})

test('登录脚本：next 只接受站内路径，配对码归一化，设备名可读', async () => {
  const { safeNext, normalizePairingCode, deviceName } = await import('../../viewer/app/pages/login/page.js')
  assert.equal(safeNext('/panel'), '/panel')
  assert.equal(safeNext('/tskx?x=1#/story'), '/tskx?x=1#/story')
  assert.equal(safeNext(' /panel'), '/panel')
  for (const bad of [
    '', null, undefined, '//evil.com', 'https://evil.com', 'javascript:alert(1)',
    '/\\evil', '\\\\evil', '/a\u0000b', '/login', '/login?next=/panel', '/login.html',
  ]) {
    assert.equal(safeNext(bad), '/', '应拒绝 ' + String(bad))
  }
  assert.equal(normalizePairingCode(' abcd-efgh '), 'ABCDEFGH')
  assert.equal(normalizePairingCode('ABCD EFGH'), 'ABCDEFGH')
  assert.equal(normalizePairingCode('abcdefghijk'), 'ABCDEFGH')
  assert.equal(normalizePairingCode(null), '')
  assert.equal(
    deviceName('Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 Version/17.0 Mobile/15E148 Safari/604.1'),
    'iPhone Safari',
  )
  assert.equal(deviceName(undefined), '浏览器')
})

test('远程设备只读，管理入口依赖本机会话，请求统一带 cookie', () => {
  const app = new URL('../../viewer/app/', import.meta.url)
  const readApp = (name) => readFileSync(new URL(name, app), 'utf8')
  assert.match(readApp('pages/panel/index.html'), /远程设备只读观看；设置与访问控制仅限本机/u)
  for (const name of [
    'pages/panel/page.js', 'core/panel.js', 'core/downloads.js', 'core/app-list.js',
  ]) {
    assert.doesNotMatch(
      readApp(name),
      /credentials:\s*['"]omit['"]/u,
      name + ' 仍在使用 credentials: omit',
    )
  }
})
