import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import {
  SIZE_UNKNOWN, createInstaller, fetchApps, formatBytes, installErrorText,
  isInstalled, isOpenable, parseApps, requestInstall, spaceErrorText, spaceShortfall,
  statusText,
} from '../../viewer/app/core/app-list.js'

const GIB = 1024 ** 3
const MIB = 1024 ** 2

const DOC = {
  apps: [
    {
      id: 'tskx', name: '星骑士', installed: true, generation: 'g0062',
      entries: 222581, complete: false, estimateBytes: 17179869184, estimateSource: 'cache',
      installable: false, installableReason: null,
    },
    {
      id: 'aoharu', name: '青春女友', installed: false, generation: null,
      entries: null, complete: null, estimateBytes: 3382286745, estimateSource: 'cache',
      installable: true, installableReason: null,
    },
  ],
  freeBytes: 123456789012,
  libraryRoot: 'D:/lib',
}

/** 造一个 JSON 响应；测试只依赖 requestInstall/fetchApps 用到的方法。 */
function jsonResponse(status, doc) {
  return { ok: status >= 200 && status < 300, status, json: async () => doc }
}

/** 造一个纯文本失败响应，正文形如「507 原因」。 */
function textResponse(status, body) {
  return { ok: false, status, text: async () => body }
}

test('parseApps:正常文档保留顺序与字段,缺省项回落到安全值', () => {
  assert.deepEqual(parseApps(DOC), {
    apps: [
      {
        id: 'tskx', name: '星骑士', installed: true, metadata: false, generation: 'g0062',
        entries: 222581, complete: false, estimateBytes: 17179869184, estimateSource: 'cache',
        installable: false, installableReason: null,
      },
      {
        id: 'aoharu', name: '青春女友', installed: false, metadata: false, generation: null,
        entries: null, complete: null, estimateBytes: 3382286745, estimateSource: 'cache',
        installable: true, installableReason: null,
      },
    ],
    freeBytes: 123456789012,
    libraryRoot: 'D:/lib',
  })
})

test('parseApps:坏文档、坏条目与重复 id 都安全处理', () => {
  const empty = { apps: [], freeBytes: null, libraryRoot: '' }
  assert.deepEqual(parseApps(null), empty)
  assert.deepEqual(parseApps(undefined), empty)
  assert.deepEqual(parseApps('bad'), empty)
  assert.deepEqual(parseApps({ apps: 'bad' }), empty)
  assert.deepEqual(parseApps({ apps: [null, 'bad', 1, { name: '无 id' }, { id: '  ' }] }), empty)

  const doc = parseApps({
    apps: [
      {
        id: 'x', name: '  ', installed: 'yes', entries: -2, estimateBytes: -1,
        estimateSource: 'weird', installable: 'true', installableReason: 42,
      },
      { id: 'x', name: '后一条' },
    ],
    freeBytes: -1,
    libraryRoot: '   ',
  })
  assert.equal(doc.apps.length, 1, '重复 id 只留第一条')
  assert.deepEqual(doc.apps[0], {
    id: 'x', name: 'x', installed: false, metadata: false, generation: null, entries: null,
    complete: null, estimateBytes: null, estimateSource: 'unknown',
    installable: false, installableReason: null,
  })
  assert.equal(doc.freeBytes, null)
  assert.equal(doc.libraryRoot, '')
})

test('parseApps:installable 只认 true,原因去空白,缺字段按不可安装', () => {
  const doc = parseApps({
    apps: [
      { id: 'a', installable: true, installableReason: '  可以安装  ' },
      { id: 'b', installable: false, installableReason: '还没有下载清单' },
      { id: 'c' },
    ],
  })
  assert.deepEqual(doc.apps.map((app) => [app.id, app.installable, app.installableReason]), [
    ['a', true, '可以安装'],
    ['b', false, '还没有下载清单'],
    ['c', false, null],
  ])
})

test('fetchApps:读取 /api/apps 并规范化,失败抛中文错误', async () => {
  const calls = []
  const doc = await fetchApps(async (url, options) => {
    calls.push({ url, options })
    return jsonResponse(200, DOC)
  })
  assert.equal(calls.length, 1)
  assert.equal(calls[0].url, '/api/apps')
  assert.equal(calls[0].options.cache, 'no-store')
  assert.equal(doc.apps.length, 2)

  await assert.rejects(
    fetchApps(async () => textResponse(500, '500 内部错误')),
    /应用列表读取失败（500）/u,
  )
  await assert.rejects(
    fetchApps(async () => ({ ok: true, status: 200, json: async () => { throw new SyntaxError('bad json') } })),
    /响应格式不对/u,
  )
  await assert.rejects(
    fetchApps(async () => { throw new Error('offline') }),
    /连接服务失败/u,
  )
})

test('formatBytes:GB 与 MB 的边界、小数位与去零', () => {
  assert.equal(formatBytes(0), '0 MB')
  assert.equal(formatBytes(1024), '1 MB')
  assert.equal(formatBytes(1572864), '1.5 MB')
  assert.equal(formatBytes(10 * MIB), '10 MB')
  assert.equal(formatBytes(GIB), '1 GB')
  assert.equal(formatBytes(10 * GIB), '10 GB')
  assert.equal(formatBytes(100 * GIB), '100 GB')
  assert.equal(formatBytes(17179869184), '16 GB')
  assert.equal(formatBytes(3382286745), '3.15 GB')
  assert.equal(formatBytes(123456789012), '115 GB')
})

test('formatBytes:未知体积统一显示「体积未知」', () => {
  for (const value of [null, undefined, NaN, Infinity, -1, '16 GB', {}]) {
    assert.equal(formatBytes(value), SIZE_UNKNOWN)
  }
})

test('isInstalled/statusText:已安装带条目数,未安装只写未安装', () => {
  assert.equal(isInstalled({ installed: true }), true)
  assert.equal(isInstalled({ installed: false }), false)
  assert.equal(isInstalled({}), false)
  assert.equal(isInstalled(null), false)

  assert.equal(statusText({ installed: false }), '未安装')
  assert.equal(statusText({ installed: true, entries: 222581 }), '已安装 · 222,581 项')
  assert.equal(statusText({ installed: true, entries: 0 }), '已安装 · 0 项')
  assert.equal(statusText({ installed: true, entries: null }), '已安装')
})

test('目录快照可打开,状态按可按需下载显示', () => {
  assert.equal(isOpenable({ installed: true }), true)
  assert.equal(isOpenable({ installed: false, metadata: true }), true)
  assert.equal(isOpenable({ installed: false }), false)
  assert.equal(isOpenable(null), false)

  assert.equal(statusText({ installed: false, metadata: true }), '目录已就绪 · 可按需下载')
  const doc = parseApps({
    apps: [{ id: 'dotabyss', name: '像素深渊', installed: false, metadata: true }],
  })
  assert.equal(doc.apps[0].metadata, true)
  assert.equal(doc.apps[0].installed, false)
})

test('spaceShortfall/spaceErrorText:差额向上取整,未知与够用分开', () => {
  assert.equal(spaceShortfall(GIB, 3 * GIB), 2 * GIB)
  assert.equal(spaceShortfall(3 * GIB, GIB), 0)
  assert.equal(spaceShortfall(100.5, 200.2), 100)
  assert.equal(spaceShortfall(null, GIB), null)
  assert.equal(spaceShortfall(GIB, null), null)
  assert.equal(spaceShortfall(-1, GIB), null)
  assert.equal(spaceShortfall(GIB, -1), null)

  assert.equal(spaceErrorText(2 * GIB), '空间不足，无法开始下载，还差 2 GB。')
  assert.equal(spaceErrorText(0), '空间不足，无法开始下载。')
  assert.equal(spaceErrorText(null), '空间不足，无法开始下载。')
})

test('requestInstall:202 读 JSON,按 id 编码 URL 并带空对象请求体', async () => {
  const calls = []
  const ok = await requestInstall('tskx', async (url, options) => {
    calls.push({ url, options })
    return jsonResponse(202, { id: 'task-9' })
  })
  assert.deepEqual(ok, { ok: true, status: 202, taskId: 'task-9' })
  assert.equal(calls[0].url, '/api/apps/tskx/install')
  assert.equal(calls[0].options.method, 'POST')
  assert.equal(calls[0].options.body, '{}')
  assert.match(calls[0].options.headers['Content-Type'], /application\/json/u)

  const encoded = await requestInstall('a b', async (url) => {
    assert.equal(url, '/api/apps/a%20b/install')
    return jsonResponse(202, {})
  })
  assert.deepEqual(encoded, { ok: true, status: 202, taskId: '' })
})

test('requestInstall:409/400 读纯文本并去掉开头的状态码', async () => {
  const conflict = await requestInstall('aoharu', async () =>
    textResponse(409, '409 已有下载任务:aoharu\n'))
  assert.deepEqual(conflict, { ok: false, status: 409, error: '已有下载任务:aoharu' })

  const unknown = await requestInstall('zzz', async () =>
    textResponse(400, '400 未知游戏:zzz\n'))
  assert.deepEqual(unknown, { ok: false, status: 400, error: '未知游戏:zzz' })
})

test('requestInstall:507 保留服务端原因,页面按本地体积算差额', async () => {
  const result = await requestInstall('tskx', async () =>
    textResponse(507, '507 空间不足:需要约 23.4 GB,当前可用 10.1 GB\n'))
  assert.deepEqual(result, {
    ok: false,
    status: 507,
    error: '空间不足:需要约 23.4 GB,当前可用 10.1 GB',
  })
  assert.equal(
    installErrorText(result, { freeBytes: 10 * GIB, estimateBytes: 23 * GIB }),
    '空间不足，无法开始下载，还差 13 GB。',
  )
  assert.equal(
    installErrorText(result, { freeBytes: null, estimateBytes: null }),
    '空间不足，无法开始下载。',
  )
})

test('requestInstall:空正文回落到状态码文案,网络失败用 status 0', async () => {
  const conflict = await requestInstall('x', async () => textResponse(409, ''))
  assert.deepEqual(conflict, {
    ok: false, status: 409, error: '已有下载任务或这个游戏暂时不能安装。',
  })

  const server = await requestInstall('x', async () => textResponse(500, '\n'))
  assert.deepEqual(server, { ok: false, status: 500, error: '开始下载失败（500）。' })

  const offline = await requestInstall('x', async () => { throw new Error('offline') })
  assert.deepEqual(offline, { ok: false, status: 0, error: '连接服务失败，请稍后再试。' })
})

test('installErrorText:非 507 优先用服务端原因,缺省按状态码补', () => {
  assert.equal(installErrorText({ status: 409, error: '已有任务' }), '已有任务')
  assert.equal(installErrorText({ status: 409, error: '' }), '已有下载任务或这个游戏暂时不能安装。')
  assert.equal(installErrorText({ status: 400, error: '' }), '未知游戏。')
  assert.equal(installErrorText({ status: 500, error: '' }), '开始下载失败（500）。')
  assert.equal(installErrorText({ status: 0, error: '' }), '连接服务失败，请稍后再试。')
})

test('createInstaller:同一 id 在途只发一次请求,结束后才允许重试', async () => {
  let calls = 0
  const installer = createInstaller({
    fetchImpl: async () => {
      calls += 1
      return jsonResponse(202, { id: 'task-' + calls })
    },
  })

  const first = installer.install('tskx')
  const second = installer.install(' tskx ')
  assert.equal(first, second, '在途请求复用同一个 Promise')
  assert.equal(installer.isPending('tskx'), true)
  assert.equal(calls, 1)

  const [one, two] = await Promise.all([first, second])
  assert.deepEqual(one, two)
  assert.equal(installer.isPending('tskx'), false)

  const retry = installer.install('tskx')
  assert.notEqual(retry, first)
  await retry
  assert.equal(calls, 2)
})

test('createInstaller:不同 id 并行发请求,空 id 直接拒绝', async () => {
  const pending = []
  const installer = createInstaller({
    fetchImpl: (url) => new Promise((resolve) => pending.push({ url, resolve })),
  })

  const one = installer.install('a')
  const two = installer.install('b')
  assert.equal(pending.length, 2)
  pending[0].resolve(jsonResponse(202, { id: 'ta' }))
  pending[1].resolve(jsonResponse(202, { id: 'tb' }))
  const results = await Promise.all([one, two])
  assert.deepEqual(results.map((result) => result.taskId), ['ta', 'tb'])

  const before = pending.length
  const empty = await installer.install('  ')
  assert.deepEqual(empty, { ok: false, status: 400, error: '缺少游戏 id。' })
  assert.equal(pending.length, before, '空 id 不发请求')
})

test('页面:首页「添加」挂应用列表抽屉,不再保留旧的添加表单', () => {
  const html = readFileSync(new URL('../../viewer/index.html', import.meta.url), 'utf8')
  const js = readFileSync(new URL('../../viewer/app/home.js', import.meta.url), 'utf8')
  const css = readFileSync(new URL('../../viewer/app/home.css', import.meta.url), 'utf8')

  assert.match(html, /id="appsDrawer"/u)
  assert.match(html, /id="appsList"/u)
  assert.match(html, /aria-controls="appsDrawer"/u)
  assert.doesNotMatch(html, /id="addForm"/u, '旧的添加表单应已移除')

  assert.match(js, /from "\.\/core\/app-list\.js"/u)
  assert.match(js, /createInstaller\(/u)
  assert.match(js, /fetchApps\(/u)
  assert.match(js, /installableReason/u)
  assert.match(js, /openTasks\(\)/u)
  assert.doesNotMatch(js, /createGameCard/u)

  assert.match(css, /\.apps-list\s*\{/u)
  assert.match(css, /\.app-item-size\s*\{/u)
  assert.match(css, /\.app-item-reason\s*\{/u)
  assert.match(css, /\.app-item-error\s*\{/u)
})
