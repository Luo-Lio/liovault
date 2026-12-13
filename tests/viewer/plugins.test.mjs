import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import {
  comparePluginVersions, fetchPluginJobs, fetchPlugins, installPlugin, installRemotePlugin,
  parsePluginList, pickPluginPackage, pluginStatusText, remotePluginAction,
  remoteVersionOptions, removePlugin,
} from '../../viewer/app/core/plugins.js'
import { createPluginSettings } from '../../viewer/app/settings-plugins.js'

function jsonResponse(status, body) {
  return { status, json: async () => body }
}

function textResponse(status, body) {
  return { status, text: async () => body }
}

function pluginJob(pluginId = 'dotabyss', pluginVersion = '1.0.2', overrides = {}) {
  return {
    id: 'job-' + pluginId,
    pluginId,
    version: pluginVersion,
    state: 'running',
    phase: 'checking',
    bytesDone: 0,
    bytesTotal: null,
    error: null,
    startedAt: '2026-12-10T00:00:00Z',
    endedAt: null,
    ...overrides,
  }
}

function completedJob(pluginId = 'dotabyss', pluginVersion = '1.0.2') {
  return pluginJob(pluginId, pluginVersion, {
    state: 'done',
    phase: 'done',
    bytesDone: 123,
    bytesTotal: 123,
    endedAt: '2026-12-10T00:00:01Z',
  })
}

function hasClass(node, className) {
  return String(node.className || '').split(/\s+/u).includes(className)
}

function findByClass(node, className) {
  if (hasClass(node, className)) return node
  for (const child of node.children) {
    const found = findByClass(child, className)
    if (found) return found
  }
  return null
}

function countByClass(node, className) {
  const own = hasClass(node, className) ? 1 : 0
  return own + node.children.reduce((sum, child) => sum + countByClass(child, className), 0)
}

async function flushAsync() {
  await new Promise((resolve) => setImmediate(resolve))
  await new Promise((resolve) => setImmediate(resolve))
  await new Promise((resolve) => setImmediate(resolve))
}

const PLUGIN = {
  id: 'dotabyss',
  name: 'DOTABYSS',
  bundledVersion: '1.0.0',
  installedVersion: '1.0.1',
  activeVersion: '1.0.1',
  activeSource: 'installed',
  pendingRestart: false,
  note: null,
}

const REMOTE_PLUGIN = {
  id: 'dotabyss',
  name: 'DOTABYSS',
  version: '1.0.2',
  apiVersion: 1,
  minAppVersion: '0.7.21',
  url: 'https://example.test/dotabyss-1.0.2.zip',
  sha256: 'a'.repeat(64),
  size: 123,
  notes: null,
  status: 'released',
  compatible: true,
  reason: null,
}

const REPOSITORY = {
  url: 'https://github.com/Luo-Lio/liovault/releases/download/plugins/plugins.json',
  fetchedAt: '2026-12-07T00:00:00Z',
  stale: false,
  error: null,
  plugins: [REMOTE_PLUGIN],
}

test('parsePluginList:规范化合法文档并保留 local、版本、状态与问题', () => {
  assert.deepEqual(parsePluginList({
    local: true,
    appVersion: '0.7.21',
    plugins: [PLUGIN],
    errors: ['一个插件无法载入'],
  }), {
    local: true,
    appVersion: '0.7.21',
    plugins: [PLUGIN],
    errors: ['一个插件无法载入'],
    repository: null,
  })
})

test('parsePluginList:坏文档、错类型、null 与重复 id 安全回落', () => {
  const empty = { local: false, appVersion: null, plugins: [], errors: [], repository: null }
  for (const value of [null, undefined, 'bad', 4, []]) assert.deepEqual(parsePluginList(value), empty)

  const parsed = parsePluginList({
    local: 'yes',
    appVersion: null,
    plugins: [
      null,
      'bad',
      { id: 3 },
      { id: '  ' },
      { id: 'x', name: 4, bundledVersion: {}, installedVersion: false, activeVersion: 1, activeSource: 'remote', pendingRestart: 'yes', note: 3 },
      { id: 'x', name: '重复项' },
      { id: 'y', bundledVersion: null, installedVersion: null, activeVersion: null, activeSource: null, pendingRestart: false, note: null },
    ],
    errors: null,
  })

  assert.equal(parsed.local, false, '只有明确 true 才允许写操作')
  assert.equal(parsed.appVersion, null)
  assert.deepEqual(parsed.errors, [])
  assert.deepEqual(parsed.plugins, [
    {
      id: 'x', name: 'x', bundledVersion: null, installedVersion: null,
      activeVersion: null, activeSource: null, pendingRestart: false, note: null,
    },
    {
      id: 'y', name: 'y', bundledVersion: null, installedVersion: null,
      activeVersion: null, activeSource: null, pendingRestart: false, note: null,
    },
  ])
})

test('parsePluginList:兼容缺省与不同形状的 errors', () => {
  assert.deepEqual(parsePluginList({ local: false, plugins: [] }), {
    local: false, appVersion: null, plugins: [], errors: [], repository: null,
  })
  assert.deepEqual(parsePluginList({
    local: true,
    plugins: [],
    errors: ['  扫描失败  ', null, { message: '  签名无效 ' }, { detail: '目录不可读' }, 7, {}],
  }).errors, ['扫描失败', '签名无效', '目录不可读'])
  assert.deepEqual(parsePluginList({ errors: '旧版错误文案' }).errors, ['旧版错误文案'])
  assert.equal(parsePluginList({
    repository: { ...REPOSITORY, plugins: [{ ...REMOTE_PLUGIN, size: '123' }] },
  }).repository, null)
  assert.deepEqual(parsePluginList({ repository: REPOSITORY }).repository, REPOSITORY)
})

test('comparePluginVersions 与 pluginStatusText:覆盖使用、待重新载入、低版本与移除', () => {
  assert.equal(comparePluginVersions('1.0.1', '1.0.0'), 1)
  assert.equal(comparePluginVersions('1.2.0', '1.2.0'), 0)
  assert.equal(comparePluginVersions('1.2.0', '1.10.0'), -1)
  assert.equal(comparePluginVersions('invalid', '1.0.0'), null)

  assert.equal(pluginStatusText(PLUGIN), '使用中')
  assert.equal(pluginStatusText({ ...PLUGIN, pendingRestart: true }), '等待重新载入')
  assert.equal(pluginStatusText({
    ...PLUGIN, installedVersion: '0.9.9', activeVersion: '1.0.0', activeSource: 'bundled',
  }), '已安装但低于内置版本（未启用）')
  assert.equal(pluginStatusText({
    ...PLUGIN, installedVersion: null, activeVersion: '1.0.1', activeSource: 'installed', pendingRestart: true,
  }), '已移除，等待恢复内置版本')
  assert.equal(pluginStatusText({
    ...PLUGIN, installedVersion: null, activeVersion: '1.0.0', activeSource: 'bundled',
  }), '使用中')
})

test('开发目录来源:保留状态并禁用在线安装', () => {
  const dev = {
    ...PLUGIN,
    bundledVersion: null,
    installedVersion: null,
    activeVersion: '1.2.3',
    activeSource: 'dev',
    pendingRestart: false,
    note: '从开发目录加载，不参与安装与移除。',
  }
  assert.equal(parsePluginList({ plugins: [dev] }).plugins[0].activeSource, 'dev')
  assert.equal(pluginStatusText(dev), '使用中（开发目录）')
  assert.deepEqual(remotePluginAction(dev, REMOTE_PLUGIN), {
    disabled: true,
    label: '开发目录已加载',
    reason: '当前版本从开发目录加载；移除 --plugin-dir 后再安装发布版本。',
  })
})

test('fetchPlugins:发送同源无缓存 GET、支持强制刷新并解析响应；错误转为中文', async () => {
  const calls = []
  const result = await fetchPlugins(async (url, options) => {
    calls.push({ url, options })
    return jsonResponse(200, { local: true, plugins: [PLUGIN] })
  })
  assert.equal(calls[0].url, '/api/plugins')
  assert.equal(calls[0].options.method, 'GET')
  assert.equal(calls[0].options.cache, 'no-store')
  assert.equal(calls[0].options.credentials, 'same-origin')
  assert.equal(result.plugins[0].id, 'dotabyss')
  await fetchPlugins(async (url) => {
    assert.equal(url, '/api/plugins?refresh=1')
    return jsonResponse(200, { repository: REPOSITORY })
  }, true)

  await assert.rejects(
    fetchPlugins(async () => textResponse(503, '503 插件服务暂不可用')),
    /插件服务暂不可用/u,
  )
  await assert.rejects(fetchPlugins(async () => { throw new Error('offline') }), /连接服务失败/u)
  assert.deepEqual(await fetchPlugins(async () => jsonResponse(200, null)), {
    local: false, appVersion: null, plugins: [], errors: [], repository: null,
  })
})

test('fetchPluginJobs:读取并过滤安装任务快照', async () => {
  const valid = pluginJob('demo', '1.2.3', { phase: 'downloading', bytesDone: 12, bytesTotal: 52 })
  const calls = []
  const jobs = await fetchPluginJobs(async (url, options) => {
    calls.push({ url, options })
    return jsonResponse(200, { jobs: [valid, { ...valid, pluginId: '../bad' }, null] })
  })
  assert.deepEqual(jobs, [valid])
  assert.equal(calls[0].url, '/api/plugins/jobs')
  assert.equal(calls[0].options.method, 'GET')
  assert.equal(calls[0].options.cache, 'no-store')
  await assert.rejects(fetchPluginJobs(async () => jsonResponse(200, {})), /格式不正确/u)
})

test('remotePluginAction:按内置与安装版本决策安装、更新、不兼容与最新状态', () => {
  assert.deepEqual(remotePluginAction(null, REMOTE_PLUGIN), { label: '安装 v1.0.2' })
  assert.deepEqual(remotePluginAction(PLUGIN, REMOTE_PLUGIN), { label: '更新到 v1.0.2' })
  assert.deepEqual(remotePluginAction({ bundledVersion: '1.0.3' }, REMOTE_PLUGIN), {
    disabled: true, label: '已是最新', reason: '当前已是在线最新版本。',
  })
  assert.deepEqual(remotePluginAction(null, {
    ...REMOTE_PLUGIN, compatible: false, minAppVersion: '0.8.0', reason: '需要主程序 0.8.0 或更高版本',
  }), {
    disabled: true, label: '需要主程序 0.8.0', reason: '需要主程序 0.8.0 或更高版本',
  })
  assert.equal(remotePluginAction(PLUGIN, null), null)
})

test('remotePluginAction:暂停发布时禁用安装与更新', () => {
  assert.deepEqual(remotePluginAction(PLUGIN, {
    ...REMOTE_PLUGIN,
    status: 'paused',
    statusNote: '等待验收',
  }), {
    disabled: true,
    label: '暂停发布',
    reason: '等待验收',
  })
  assert.deepEqual(remotePluginAction(null, {
    ...REMOTE_PLUGIN,
    status: 'paused',
  }), {
    disabled: true,
    label: '暂停发布',
    reason: '该插件当前暂不可安装。',
  })
  assert.deepEqual(remotePluginAction(PLUGIN, {
    ...REMOTE_PLUGIN,
    status: 'paused',
    statusText: '待发布',
    statusNote: '正式发布前不可下载安装。',
  }), {
    disabled: true,
    label: '待发布',
    reason: '正式发布前不可下载安装。',
  })
})

test('parsePluginList:解析版本历史并保留测试版与撤回标记', () => {
  const versioned = {
    ...REMOTE_PLUGIN,
    versions: [
      { ...REMOTE_PLUGIN },
      {
        ...REMOTE_PLUGIN,
        version: '1.0.1',
        url: 'https://example.test/dotabyss-1.0.1.zip',
        sha256: 'b'.repeat(64),
        channel: 'canary',
        notes: '内测',
      },
      {
        ...REMOTE_PLUGIN,
        version: '1.0.0',
        url: 'https://example.test/dotabyss-1.0.0.zip',
        sha256: 'c'.repeat(64),
        yanked: true,
        yankedReason: '启动崩溃',
      },
    ],
  }
  const parsed = parsePluginList({
    repository: { ...REPOSITORY, plugins: [versioned] },
  }).repository.plugins[0]

  assert.deepEqual(parsed.versions.map((item) => item.version), ['1.0.2', '1.0.1', '1.0.0'])
  assert.equal(parsed.versions[1].channel, 'canary')
  assert.equal(parsed.versions[1].notes, '内测')
  assert.equal(parsed.versions[2].yanked, true)
  assert.equal(parsed.versions[2].yankedReason, '启动崩溃')
  assert.deepEqual(
    remoteVersionOptions(parsed).map((item) => item.version),
    ['1.0.2', '1.0.1', '1.0.0'],
  )
  assert.deepEqual(remoteVersionOptions(REMOTE_PLUGIN), [REMOTE_PLUGIN])
})

test('parsePluginList:坏版本历史整份仓库回落，不把坏条目当可安装', () => {
  const cases = [
    [{ ...REMOTE_PLUGIN, versions: [] }],
    [{ ...REMOTE_PLUGIN, versions: [{ ...REMOTE_PLUGIN }, { ...REMOTE_PLUGIN }] }],
    [{
      ...REMOTE_PLUGIN,
      versions: [{ ...REMOTE_PLUGIN, version: '1.0.1' }],
    }],
    [{
      ...REMOTE_PLUGIN,
      versions: [{ ...REMOTE_PLUGIN, yanked: true }],
    }],
    [{
      ...REMOTE_PLUGIN,
      versions: [{ ...REMOTE_PLUGIN, url: 'https://example.test/a.tar' }],
    }],
    [{
      ...REMOTE_PLUGIN,
      versions: [{ ...REMOTE_PLUGIN, yanked: 'yes' }],
    }],
    [{
      ...REMOTE_PLUGIN,
      versions: [{ ...REMOTE_PLUGIN, channel: 'beta' }],
    }],
  ]
  for (const plugins of cases) {
    assert.equal(
      parsePluginList({ repository: { ...REPOSITORY, plugins } }).repository,
      null,
    )
  }
})

test('remotePluginAction:选定旧版本时给出回滚、已安装与低于内置版本的决策', () => {
  const old = {
    ...REMOTE_PLUGIN,
    version: '1.0.1',
    url: 'https://example.test/dotabyss-1.0.1.zip',
    sha256: 'b'.repeat(64),
  }
  assert.deepEqual(
    remotePluginAction({ ...PLUGIN, installedVersion: '1.0.2', activeVersion: '1.0.2' }, REMOTE_PLUGIN, old),
    { label: '回滚到 v1.0.1' },
  )
  assert.deepEqual(
    remotePluginAction({ ...PLUGIN, installedVersion: '1.0.2' }, REMOTE_PLUGIN, { ...REMOTE_PLUGIN, version: '1.0.2' }),
    { disabled: true, label: '已安装 v1.0.2', reason: '当前已安装该版本。' },
  )
  assert.deepEqual(
    remotePluginAction({ ...PLUGIN, installedVersion: '1.0.2', bundledVersion: '1.1.0' }, REMOTE_PLUGIN, old),
    {
      disabled: true,
      label: '低于内置版本',
      reason: '内置版本 v1.1.0 已不低于此版本，安装不会生效。',
    },
  )
  assert.deepEqual(
    remotePluginAction(null, REMOTE_PLUGIN, { ...old, channel: 'canary' }),
    { label: '安装测试版 v1.0.1' },
  )
  assert.deepEqual(
    remotePluginAction(null, REMOTE_PLUGIN, {
      ...old,
      yanked: true,
      yankedReason: '启动崩溃',
    }),
    { disabled: true, label: '已撤回', reason: '启动崩溃' },
  )
})

test('parsePluginList 与 remotePluginAction:未知 API 版本保留为不兼容记录', () => {
  const future = {
    ...REMOTE_PLUGIN,
    apiVersion: 2,
    compatible: false,
    reason: '插件 API 版本 2 与当前主程序不兼容（当前支持 1）',
  }
  const parsed = parsePluginList({ repository: { ...REPOSITORY, plugins: [future] } })
  assert.equal(parsed.repository.plugins[0].apiVersion, 2)
  assert.deepEqual(remotePluginAction(null, future), {
    disabled: true,
    label: '需要支持插件 API 2 的主程序',
    reason: future.reason,
  })
  assert.equal(parsePluginList({
    repository: { ...REPOSITORY, plugins: [{ ...REMOTE_PLUGIN, apiVersion: 0 }] },
  }).repository, null)
})

test('在线仓库状态:缺省、暂停说明与非法字段', () => {
  const legacy = { ...REMOTE_PLUGIN }
  delete legacy.status
  const parsedLegacy = parsePluginList({ repository: { ...REPOSITORY, plugins: [legacy] } })
  assert.equal(parsedLegacy.repository.plugins[0].status, 'released')
  assert.equal('statusNote' in parsedLegacy.repository.plugins[0], false)
  assert.equal('statusText' in parsedLegacy.repository.plugins[0], false)

  const paused = {
    ...REMOTE_PLUGIN,
    status: 'paused',
    statusNote: '等待验收',
    statusText: '暂不可下载',
  }
  const parsedPaused = parsePluginList({ repository: { ...REPOSITORY, plugins: [paused] } })
  assert.equal(parsedPaused.repository.plugins[0].status, 'paused')
  assert.equal(parsedPaused.repository.plugins[0].statusNote, '等待验收')
  assert.equal(parsedPaused.repository.plugins[0].statusText, '暂不可下载')
  for (const invalid of [
    { ...REMOTE_PLUGIN, status: 'pending' },
    { ...REMOTE_PLUGIN, statusNote: '' },
    { ...REMOTE_PLUGIN, statusNote: null },
    { ...REMOTE_PLUGIN, statusText: '' },
    { ...REMOTE_PLUGIN, statusText: 4 },
  ]) {
    assert.equal(
      parsePluginList({ repository: { ...REPOSITORY, plugins: [invalid] } }).repository,
      null,
    )
  }
})

test('pickPluginPackage:POST 空对象，空路径表示取消', async () => {
  const calls = []
  const path = await pickPluginPackage(async (url, options) => {
    calls.push({ url, options })
    return jsonResponse(200, { ok: true, path: 'C:/packages/dotabyss.zip' })
  })
  assert.equal(path, 'C:/packages/dotabyss.zip')
  assert.equal(calls[0].url, '/api/plugins/pick')
  assert.equal(calls[0].options.method, 'POST')
  assert.equal(calls[0].options.body, '{}')
  assert.equal(await pickPluginPackage(async () => jsonResponse(200, { ok: true, path: '' })), '')
  await assert.rejects(pickPluginPackage(async () => textResponse(403, '403 只能在本机选择')), /只能在本机选择/u)
  await assert.rejects(pickPluginPackage(async () => { throw new Error('offline') }), /连接服务失败/u)
})

test('installPlugin:POST JSON 路径并读取结果；错误保留服务端原因', async () => {
  const calls = []
  const result = await installPlugin('C:/packages/dotabyss.zip', async (url, options) => {
    calls.push({ url, options })
    return jsonResponse(200, {
      ok: true, id: 'dotabyss', version: '1.0.2', restartRequired: true,
      source: 'offline', keyId: 'ed25519:ed1a7d933783a4ed',
    })
  })
  assert.deepEqual(result, {
    ok: true, id: 'dotabyss', version: '1.0.2', restartRequired: true,
    source: 'offline', keyId: 'ed25519:ed1a7d933783a4ed',
  })
  assert.equal(calls[0].url, '/api/plugins/install')
  assert.equal(calls[0].options.method, 'POST')
  assert.equal(calls[0].options.body, JSON.stringify({ path: 'C:/packages/dotabyss.zip' }))
  assert.match(calls[0].options.headers['Content-Type'], /application\/json/u)
  await assert.rejects(installPlugin('x.zip', async () => textResponse(400, '400 签名无效')), /签名无效/u)
  await assert.rejects(installPlugin('x.zip', async () => { throw new Error('offline') }), /连接服务失败/u)
  await assert.rejects(installPlugin('', async () => assert.fail('空路径不能发请求')), /请选择插件包/u)
})

test('installRemotePlugin:POST 插件 id 与版本并校验安装响应', async () => {
  const calls = []
  const result = await installRemotePlugin('dotabyss', '1.0.2', async (url, options) => {
    calls.push({ url, options })
    return jsonResponse(202, { ok: true, job: pluginJob() })
  })
  assert.deepEqual(result, { ok: true, job: pluginJob() })
  assert.equal(calls[0].url, '/api/plugins/install')
  assert.equal(calls[0].options.body, JSON.stringify({ id: 'dotabyss', version: '1.0.2' }))
  await assert.rejects(
    installRemotePlugin('bad/id', '1.0.2', async () => assert.fail('非法 id 不能请求')),
    /格式无效/u,
  )
  await assert.rejects(
    installRemotePlugin('dotabyss', '1.0', async () => assert.fail('非法版本不能请求')),
    /格式无效/u,
  )
  await assert.rejects(
    installRemotePlugin('dotabyss', '1.0.2', async () => jsonResponse(200, {})),
    /HTTP 200/u,
  )
})

test('removePlugin:POST 插件 id 并读取结果；错误保留服务端原因', async () => {
  const calls = []
  const result = await removePlugin('dotabyss', async (url, options) => {
    calls.push({ url, options })
    return jsonResponse(200, { ok: true, id: 'dotabyss', restartRequired: true })
  })
  assert.deepEqual(result, { ok: true, id: 'dotabyss', restartRequired: true })
  assert.equal(calls[0].url, '/api/plugins/remove')
  assert.equal(calls[0].options.method, 'POST')
  assert.equal(calls[0].options.body, JSON.stringify({ id: 'dotabyss' }))
  await assert.rejects(removePlugin('dotabyss', async () => textResponse(404, '404 未安装')), /未安装/u)
  await assert.rejects(removePlugin('dotabyss', async () => { throw new Error('offline') }), /连接服务失败/u)
  await assert.rejects(removePlugin(' ', async () => assert.fail('空 id 不能发请求')), /缺少插件 id/u)
})

class FakeElement {
  constructor(tagName) {
    this.tagName = tagName.toUpperCase()
    this.children = []
    this.dataset = {}
    this.attributes = {}
    this.events = {}
    this.disabled = false
    this.hidden = false
    this.focused = false
    this.className = ''
    this.classes = new Set()
    this.classList = {
      toggle: (name, force) => {
        if (force) this.classes.add(name)
        else this.classes.delete(name)
        const tokens = new Set(String(this.className || '').split(/\s+/u).filter(Boolean))
        if (force) tokens.add(name)
        else tokens.delete(name)
        this.className = [...tokens].join(' ')
      },
      contains: (name) => String(this.className || '').split(/\s+/u).includes(name),
    }
    this._textContent = ''
  }

  get textContent() { return this._textContent }

  set textContent(value) {
    this._textContent = String(value)
    this.children = []
  }

  appendChild(child) {
    if (child.isFragment) {
      for (const item of child.children) this.appendChild(item)
      child.children = []
      return child
    }
    this.children.push(child)
    child.parentNode = this
    return child
  }

  removeChild(child) {
    const index = this.children.indexOf(child)
    if (index < 0) throw new Error('not a child')
    this.children.splice(index, 1)
    child.parentNode = null
    return child
  }

  setAttribute(name, value) { this.attributes[name] = String(value) }

  focus() { this.focused = true }

  addEventListener(name, callback) {
    this.events[name] = this.events[name] || []
    this.events[name].push(callback)
  }

  querySelectorAll(selector) {
    if (selector !== 'button[data-plugin-remove]' && selector !== 'button[data-plugin-remote]') return []
    const found = []
    const visit = (node) => {
      for (const child of node.children) {
        if (child.tagName === 'BUTTON' && (
          (selector === 'button[data-plugin-remove]' && child.dataset.pluginRemove) ||
          (selector === 'button[data-plugin-remote]' && child.dataset.pluginRemote)
        )) found.push(child)
        visit(child)
      }
    }
    visit(this)
    return found
  }
}

class FakeDocument {
  constructor(ids) {
    this.elements = new Map(Object.entries(ids).map(([id, node]) => [id, node]))
  }

  getElementById(id) { return this.elements.get(id) || null }

  createElement(tagName) { return new FakeElement(tagName) }

  createDocumentFragment() {
    const fragment = new FakeElement('#fragment')
    fragment.isFragment = true
    return fragment
  }
}

function elementsByTag(node, tagName) {
  const found = []
  const visit = (item) => {
    for (const child of item.children) {
      if (child.tagName === tagName) found.push(child)
      visit(child)
    }
  }
  visit(node)
  return found
}

test('createPluginSettings:绘制列表和移除按钮，local=false 时禁用写操作', async () => {
  const ids = {
    settingsPluginList: new FakeElement('ul'),
    settingsPluginListState: new FakeElement('p'),
    settingsPluginLocalNote: Object.assign(new FakeElement('p'), {
      _textContent: '插件管理只允许在本机操作。',
    }),
    settingsPluginNote: new FakeElement('p'),
    settingsPluginErrors: new FakeElement('ul'),
    settingsPluginRefresh: new FakeElement('button'),
    settingsPluginRefreshLabel: new FakeElement('span'),
    settingsPluginInstall: new FakeElement('button'),
  }
  const controller = createPluginSettings({
    documentImpl: new FakeDocument(ids),
    fetchImpl: async () => jsonResponse(200, {
      local: false,
      appVersion: '0.7.21',
      plugins: [
        { ...PLUGIN, note: '插件存在兼容性提醒' },
        { id: 'other', name: '另一插件', activeVersion: '1.0.0' },
      ],
      errors: [],
    }),
  })

  await controller.refresh()

  assert.equal(ids.settingsPluginList.children.length, 2)
  assert.equal(ids.settingsPluginList.children[0].children.length, 3, '标题、状态与版本，不重复渲染备注')
  assert.equal(ids.settingsPluginList.children[0].children[1].className, 'plugin-status')
  assert.equal(ids.settingsPluginList.children[0].children[1].attributes['data-state'], 'active')
  assert.equal(ids.settingsPluginList.children[1].children[1].attributes['data-state'], 'idle', '缺失来源时保持中性色')
  const removeButtons = ids.settingsPluginList.querySelectorAll('button[data-plugin-remove]')
  assert.equal(removeButtons.length, 1)
  assert.equal(removeButtons[0].disabled, true)
  assert.equal(removeButtons[0].attributes['aria-label'], '移除插件 DOTABYSS（dotabyss）')
  assert.equal(ids.settingsPluginInstall.disabled, true)
  assert.equal(ids.settingsPluginLocalNote.hidden, false)
  assert.equal(ids.settingsPluginLocalNote.textContent, '插件管理只允许在本机操作。')
  assert.equal(ids.settingsPluginList.attributes['aria-busy'], 'false')
})

test('createPluginSettings:确认移除后刷新列表、提示并把焦点交给安装按钮', async () => {
  const ids = {
    settingsPluginList: new FakeElement('ul'),
    settingsPluginListState: new FakeElement('p'),
    settingsPluginLocalNote: new FakeElement('p'),
    settingsPluginNote: new FakeElement('p'),
    settingsPluginErrors: new FakeElement('ul'),
    settingsPluginRefresh: new FakeElement('button'),
    settingsPluginRefreshLabel: new FakeElement('span'),
    settingsPluginInstall: new FakeElement('button'),
  }
  const calls = []
  const toasts = []
  const confirmations = []
  let installed = true
  const controller = createPluginSettings({
    documentImpl: new FakeDocument(ids),
    toast: (message) => toasts.push(message),
    confirmImpl: (message) => {
      confirmations.push(message)
      return true
    },
    fetchImpl: async (url, options) => {
      calls.push({ url, options })
      if (url === '/api/plugins/jobs') return jsonResponse(200, { jobs: [] })
      if (url === '/api/plugins/remove') {
        installed = false
        return jsonResponse(200, { ok: true, id: 'dotabyss', restartRequired: true })
      }
      return jsonResponse(200, {
        local: true,
        plugins: [installed ? PLUGIN : {
          ...PLUGIN, installedVersion: null, activeVersion: '1.0.0', activeSource: 'bundled', pendingRestart: false,
        }],
      })
    },
  })

  await controller.refresh()
  const remove = ids.settingsPluginList.querySelectorAll('button[data-plugin-remove]')[0]
  remove.events.click[0]()
  await new Promise((resolve) => setImmediate(resolve))
  await new Promise((resolve) => setImmediate(resolve))

  assert.deepEqual(confirmations, ['确定移除「DOTABYSS」？移除后将恢复内置版本。'])
  const removeCall = calls.find((call) => call.url === '/api/plugins/remove')
  assert.equal(removeCall.options.body, JSON.stringify({ id: 'dotabyss' }))
  assert.equal(calls.filter((call) => call.url === '/api/plugins').length, 2)
  assert.equal(toasts.length, 1)
  assert.match(toasts[0], /已移除插件「dotabyss」/u)
  assert.equal(ids.settingsPluginInstall.focused, true, '移除后焦点回到安装按钮')
  assert.equal(ids.settingsPluginList.children.length, 1)
  assert.equal(ids.settingsPluginList.children[0].children[1].textContent, '使用中')
})

test('createPluginSettings:零内置时显示在线插件与未安装状态，移除后不提示恢复内置', async () => {
  const ids = {
    settingsPluginList: new FakeElement('ul'),
    settingsPluginRepo: new FakeElement('div'),
    settingsPluginListState: new FakeElement('p'),
    settingsPluginNote: new FakeElement('p'),
    settingsPluginErrors: new FakeElement('ul'),
    settingsPluginRefresh: new FakeElement('button'),
    settingsPluginRefreshLabel: new FakeElement('span'),
    settingsPluginInstall: new FakeElement('button'),
  }
  const confirmations = []
  const toasts = []
  let installed = true
  const localPlugin = {
    ...PLUGIN,
    bundledVersion: null,
    activeVersion: '1.0.2',
    activeSource: 'installed',
  }
  const controller = createPluginSettings({
    documentImpl: new FakeDocument(ids),
    confirmImpl: (message) => { confirmations.push(message); return true },
    toast: (message) => toasts.push(message),
    fetchImpl: async (url) => {
      if (url === '/api/plugins/jobs') return jsonResponse(200, { jobs: [] })
      if (url === '/api/plugins/remove') {
        installed = false
        return jsonResponse(200, { ok: true, id: 'dotabyss', restartRequired: true })
      }
      return jsonResponse(200, {
        local: true,
        plugins: installed ? [localPlugin] : [{
          ...localPlugin,
          installedVersion: null,
          pendingRestart: true,
          note: '已移除；重新载入后不再加载。',
        }],
        repository: REPOSITORY,
      })
    },
  })

  await controller.refresh()
  assert.equal(ids.settingsPluginRepo.textContent.includes(REPOSITORY.url), true)
  assert.equal(ids.settingsPluginListState.textContent, '')
  const pluginRow = ids.settingsPluginList.children[0]
  assert.match(pluginRow.children[1].textContent, /使用中/u)
  assert.equal(pluginRow.children[2].children.some((item) => item.children[0].textContent === '内置版本'), false)
  pluginRow.children[0].children[1].events.click[0]()
  await new Promise((resolve) => setImmediate(resolve))
  await new Promise((resolve) => setImmediate(resolve))

  assert.deepEqual(confirmations, ['确定移除「DOTABYSS」？移除后不再加载这个插件。'])
  assert.match(toasts[0], /移除后不再加载/u)
  assert.doesNotMatch(toasts[0], /恢复内置/u)
  assert.equal(ids.settingsPluginList.children[0].children[1].textContent, '已移除，等待停止加载')
})

test('createPluginSettings:读取失败显示错误和重试方向', async () => {
  const ids = {
    settingsPluginList: new FakeElement('ul'),
    settingsPluginListState: new FakeElement('p'),
    settingsPluginLocalNote: new FakeElement('p'),
    settingsPluginNote: new FakeElement('p'),
    settingsPluginErrors: new FakeElement('ul'),
    settingsPluginRefresh: new FakeElement('button'),
    settingsPluginRefreshLabel: new FakeElement('span'),
    settingsPluginInstall: new FakeElement('button'),
  }
  const controller = createPluginSettings({
    documentImpl: new FakeDocument(ids),
    fetchImpl: async () => { throw new Error('offline') },
  })

  await controller.refresh()

  assert.equal(ids.settingsPluginListState.textContent, '插件列表读取失败，请重试。')
  assert.equal(ids.settingsPluginListState.hidden, false)
  assert.equal(ids.settingsPluginNote.textContent, '连接服务失败，请确认服务仍在运行。')
  assert.equal(ids.settingsPluginNote.classes.has('is-error'), true)
  assert.equal(ids.settingsPluginRefresh.disabled, false)
  assert.equal(ids.settingsPluginInstall.disabled, true)
})

test('createPluginSettings:仓库尚未读取时不误报未装配', async () => {
  const ids = {
    settingsPluginList: new FakeElement('ul'),
    settingsPluginRepo: new FakeElement('div'),
    settingsPluginListState: new FakeElement('p'),
    settingsPluginNote: new FakeElement('p'),
    settingsPluginErrors: new FakeElement('ul'),
    settingsPluginRefresh: new FakeElement('button'),
    settingsPluginRefreshLabel: new FakeElement('span'),
    settingsPluginInstall: new FakeElement('button'),
  }
  const controller = createPluginSettings({
    documentImpl: new FakeDocument(ids),
    fetchImpl: async () => { throw new Error('offline') },
  })

  assert.equal(ids.settingsPluginRepo.textContent, '正在读取在线插件仓库…')

  await controller.refresh()

  assert.equal(ids.settingsPluginRepo.textContent, '在线插件仓库信息读取失败。')
})

test('createPluginSettings:空本地列表显示在线插件、仓库状态和未安装提示并可安装', async () => {
  const ids = {
    settingsPluginList: new FakeElement('ul'),
    settingsPluginRepo: new FakeElement('div'),
    settingsPluginListState: new FakeElement('p'),
    settingsPluginNote: new FakeElement('p'),
    settingsPluginErrors: new FakeElement('ul'),
    settingsPluginRefresh: new FakeElement('button'),
    settingsPluginRefreshLabel: new FakeElement('span'),
    settingsPluginInstall: new FakeElement('button'),
  }
  const calls = []
  const toasts = []
  let installed = false
  const controller = createPluginSettings({
    documentImpl: new FakeDocument(ids),
    toast: (message) => toasts.push(message),
    fetchImpl: async (url, options) => {
      calls.push({ url, options })
      if (url === '/api/plugins/install') {
        return jsonResponse(202, { ok: true, job: pluginJob() })
      }
      if (url === '/api/plugins/jobs') {
        installed = true
        return jsonResponse(200, { jobs: [completedJob()] })
      }
      return jsonResponse(200, {
        local: true,
        plugins: installed ? [{ ...PLUGIN, bundledVersion: null }] : [],
        repository: REPOSITORY,
      })
    },
  })

  await controller.refresh()
  assert.equal(ids.settingsPluginListState.textContent, '尚未安装任何插件。')
  assert.equal(ids.settingsPluginListState.hidden, false)
  assert.match(ids.settingsPluginRepo.textContent, /https:\/\/github\.com/u)
  assert.equal(ids.settingsPluginList.children.length, 1)
  const title = ids.settingsPluginList.children[0].children[0].children[0].children[0]
  assert.equal(title.children[1].className, 'tag tag-success')
  assert.equal(title.children[1].textContent, '已发布')
  const install = ids.settingsPluginList.querySelectorAll('button[data-plugin-remote]')[0]
  assert.equal(install.textContent, '安装 v1.0.2')
  assert.equal(install.disabled, false)
  install.events.click[0]()
  await flushAsync()

  assert.equal(calls.find((call) => call.url === '/api/plugins/install').options.body,
    JSON.stringify({ id: 'dotabyss', version: '1.0.2' }))
  assert.match(toasts[0], /已从插件仓库安装/u)
  assert.equal(calls.filter((call) => call.url === '/api/plugins/jobs').length, 2)
  assert.equal(calls.filter((call) => call.url === '/api/plugins').length, 2)
})

test('createPluginSettings:多版本时可选旧版本并回滚安装', async () => {
  const ids = {
    settingsPluginList: new FakeElement('ul'),
    settingsPluginRepo: new FakeElement('div'),
    settingsPluginListState: new FakeElement('p'),
    settingsPluginNote: new FakeElement('p'),
    settingsPluginErrors: new FakeElement('ul'),
    settingsPluginRefresh: new FakeElement('button'),
    settingsPluginRefreshLabel: new FakeElement('span'),
    settingsPluginInstall: new FakeElement('button'),
  }
  const calls = []
  const toasts = []
  const versioned = {
    ...REMOTE_PLUGIN,
    versions: [
      { ...REMOTE_PLUGIN },
      {
        ...REMOTE_PLUGIN,
        version: '1.0.1',
        url: 'https://example.test/dotabyss-1.0.1.zip',
        sha256: 'b'.repeat(64),
        channel: 'canary',
      },
      {
        ...REMOTE_PLUGIN,
        version: '1.0.0',
        url: 'https://example.test/dotabyss-1.0.0.zip',
        sha256: 'c'.repeat(64),
        yanked: true,
        yankedReason: '启动崩溃',
      },
    ],
  }
  const controller = createPluginSettings({
    documentImpl: new FakeDocument(ids),
    toast: (message) => toasts.push(message),
    fetchImpl: async (url, options) => {
      calls.push({ url, options })
      if (url === '/api/plugins/install') {
        return jsonResponse(202, { ok: true, job: pluginJob('dotabyss', '1.0.1') })
      }
      if (url === '/api/plugins/jobs') {
        return jsonResponse(200, { jobs: [completedJob('dotabyss', '1.0.1')] })
      }
      return jsonResponse(200, {
        local: true,
        plugins: [{ ...PLUGIN, installedVersion: '1.0.2', activeVersion: '1.0.2' }],
        repository: { ...REPOSITORY, plugins: [versioned] },
      })
    },
  })

  await controller.refresh()
  const select = elementsByTag(ids.settingsPluginList, 'SELECT')[0]
  assert.ok(select, '多版本时应渲染版本选择框')
  assert.equal(select.value, '1.0.2')
  assert.deepEqual(
    select.children.map((option) => option.textContent),
    ['v1.0.2', 'v1.0.1（测试版）', 'v1.0.0（已撤回）'],
  )
  assert.equal(select.children[1].disabled, false)
  assert.equal(select.children[2].disabled, true)

  select.value = '1.0.1'
  select.events.change[0]()
  const button = elementsByTag(ids.settingsPluginList, 'BUTTON')
    .find((item) => item.dataset.pluginRemote === 'dotabyss')
  assert.equal(button.textContent, '回滚到测试版 v1.0.1')
  button.events.click[0]()
  await flushAsync()

  assert.equal(calls.find((call) => call.url === '/api/plugins/install').options.body,
    JSON.stringify({ id: 'dotabyss', version: '1.0.1' }))
  assert.match(toasts[0], /dotabyss.*1\.0\.1.*已从插件仓库安装/u)
})

test('createPluginSettings:分别轮询并发安装，失败恢复按钮，完成只刷新一次列表', async () => {
  const ids = {
    settingsPluginList: new FakeElement('ul'),
    settingsPluginRepo: new FakeElement('div'),
    settingsPluginListState: new FakeElement('p'),
    settingsPluginLocalNote: new FakeElement('p'),
    settingsPluginNote: new FakeElement('p'),
    settingsPluginErrors: new FakeElement('ul'),
    settingsPluginRefresh: new FakeElement('button'),
    settingsPluginRefreshLabel: new FakeElement('span'),
    settingsPluginInstall: new FakeElement('button'),
  }
  const calls = []
  const toasts = []
  const active = new Map()
  const installed = [PLUGIN, {
    ...PLUGIN, id: 'online', name: '在线游戏', bundledVersion: null,
  }]
  let tick
  const secondRemote = { ...REMOTE_PLUGIN, id: 'online', name: '在线游戏' }
  const controller = createPluginSettings({
    documentImpl: new FakeDocument(ids),
    toast: (message) => toasts.push(message),
    setIntervalImpl: (callback, delay) => {
      assert.equal(delay, 750)
      tick = callback
      return 1
    },
    clearIntervalImpl: () => { tick = null },
    fetchImpl: async (url, options) => {
      calls.push({ url, options })
      if (url === '/api/plugins/install') {
        const { id, version } = JSON.parse(options.body)
        const job = pluginJob(id, version, {
          phase: 'downloading',
          bytesDone: id === 'dotabyss' ? 12 * 1024 * 1024 : 3 * 1024 * 1024,
          bytesTotal: 52 * 1024 * 1024,
        })
        active.set(id, job)
        return jsonResponse(202, { ok: true, job })
      }
      if (url === '/api/plugins/jobs') {
        return jsonResponse(200, { jobs: [...active.values()] })
      }
      return jsonResponse(200, {
        local: true,
        plugins: installed,
        repository: { ...REPOSITORY, plugins: [REMOTE_PLUGIN, secondRemote] },
      })
    },
  })

  await controller.refresh()
  assert.equal(ids.settingsPluginList.children.length, 2)
  assert.match(ids.settingsPluginRepo.textContent, /https:\/\/github\.com/u)
  const remoteButtons = ids.settingsPluginList.querySelectorAll('button[data-plugin-remote]')
  assert.equal(remoteButtons.length, 2)
  assert.equal(remoteButtons[0].textContent, '更新到 v1.0.2')
  remoteButtons[0].events.click[0]()
  await flushAsync()

  const buttons = ids.settingsPluginList.querySelectorAll('button[data-plugin-remote]')
  const remove = ids.settingsPluginList.querySelectorAll('button[data-plugin-remove]')
  assert.equal(buttons[0].disabled, true)
  assert.equal(remove[0].disabled, true)
  assert.equal(buttons[1].disabled, false)
  assert.equal(remove[1].disabled, false)
  assert.equal(elementsByTag(ids.settingsPluginList.children[0], 'PROGRESS')[0].value, 12 * 1024 * 1024)
  assert.match(findByClass(ids.settingsPluginList.children[0], 'plugin-install-detail').textContent, /已下载 12 MB \/ 52 MB/u)
  assert.equal(calls.filter((call) => call.url === '/api/plugins').length, 1)

  buttons[1].events.click[0]()
  await flushAsync()
  tick()
  await flushAsync()
  assert.equal(elementsByTag(ids.settingsPluginList.children[1], 'PROGRESS')[0].value, 3 * 1024 * 1024)
  assert.match(findByClass(ids.settingsPluginList.children[1], 'plugin-install-detail').textContent, /已下载 3 MB \/ 52 MB/u)
  assert.equal(calls.filter((call) => call.url === '/api/plugins').length, 1)

  active.set('dotabyss', completedJob())
  active.set('online', pluginJob('online', '1.0.2', {
    state: 'failed', phase: 'failed', error: '在线插件包 SHA-256 摘要不匹配。',
    endedAt: '2026-12-10T00:00:01Z',
  }))
  tick()
  await flushAsync()
  assert.equal(tick, null, '终态任务不再轮询')
  assert.match(toasts[0], /dotabyss.*1\.0\.2.*已从插件仓库安装/u)
  assert.equal(calls.filter((call) => call.url === '/api/plugins').length, 2)
  assert.equal(ids.settingsPluginList.querySelectorAll('button[data-plugin-remote]')[1].disabled, false)
  assert.match(findByClass(ids.settingsPluginList.children[1], 'plugin-install-state').textContent, /SHA-256/u)

  // 终态任务仍留在服务端列表里；再次刷新只应更新同一条状态，不能层层追加。
  await controller.refresh()
  assert.equal(countByClass(ids.settingsPluginList.children[1], 'plugin-install-state'), 1)
  assert.match(findByClass(ids.settingsPluginList.children[1], 'plugin-install-state').textContent, /SHA-256/u)
})

test('createPluginSettings:打开设置时恢复服务端运行中的任务并在完成后刷新列表', async () => {
  const ids = {
    settingsPluginList: new FakeElement('ul'),
    settingsPluginRepo: new FakeElement('div'),
    settingsPluginListState: new FakeElement('p'),
    settingsPluginNote: new FakeElement('p'),
    settingsPluginErrors: new FakeElement('ul'),
    settingsPluginRefresh: new FakeElement('button'),
    settingsPluginRefreshLabel: new FakeElement('span'),
    settingsPluginInstall: new FakeElement('button'),
  }
  let latestJob = pluginJob('dotabyss', '1.0.2', {
    phase: 'downloading', bytesDone: 22 * 1024 * 1024, bytesTotal: 52 * 1024 * 1024,
  })
  let tick
  const calls = []
  const toasts = []
  const controller = createPluginSettings({
    documentImpl: new FakeDocument(ids),
    toast: (message) => toasts.push(message),
    setIntervalImpl: (callback) => { tick = callback; return 1 },
    clearIntervalImpl: () => { tick = null },
    fetchImpl: async (url) => {
      calls.push(url)
      if (url === '/api/plugins/jobs') return jsonResponse(200, { jobs: [latestJob] })
      return jsonResponse(200, {
        local: true,
        plugins: [PLUGIN],
        repository: REPOSITORY,
      })
    },
  })

  await controller.refresh()

  assert.equal(elementsByTag(ids.settingsPluginList, 'PROGRESS')[0].value, 22 * 1024 * 1024)
  assert.equal(ids.settingsPluginList.querySelectorAll('button[data-plugin-remote]')[0].disabled, true)
  assert.equal(calls.filter((url) => url === '/api/plugins').length, 1)
  latestJob = completedJob()
  tick()
  await flushAsync()

  assert.equal(tick, null)
  assert.equal(calls.filter((url) => url === '/api/plugins').length, 2)
  assert.equal(ids.settingsPluginList.querySelectorAll('button[data-plugin-remote]')[0].disabled, false)
  assert.match(toasts[0], /已从插件仓库安装/u)
})

test('createPluginSettings:请求受理前刷新任务列表时忽略旧终态记录', async () => {
  const ids = {
    settingsPluginList: new FakeElement('ul'),
    settingsPluginRepo: new FakeElement('div'),
    settingsPluginListState: new FakeElement('p'),
    settingsPluginNote: new FakeElement('p'),
    settingsPluginErrors: new FakeElement('ul'),
    settingsPluginRefresh: new FakeElement('button'),
    settingsPluginRefreshLabel: new FakeElement('span'),
    settingsPluginInstall: new FakeElement('button'),
  }
  const oldJob = completedJob()
  const newJob = pluginJob('dotabyss', '1.0.2', {
    id: 'job-dotabyss-new', phase: 'downloading', bytesDone: 8, bytesTotal: 100,
  })
  let currentJob = oldJob
  let acceptInstall
  let tick
  const toasts = []
  const controller = createPluginSettings({
    documentImpl: new FakeDocument(ids),
    toast: (message) => toasts.push(message),
    setIntervalImpl: (callback) => { tick = callback; return 1 },
    clearIntervalImpl: () => { tick = null },
    fetchImpl: async (url) => {
      if (url === '/api/plugins/install') {
        return new Promise((resolve) => { acceptInstall = () => resolve(jsonResponse(202, {
          ok: true, job: newJob,
        })) })
      }
      if (url === '/api/plugins/jobs') return jsonResponse(200, { jobs: [currentJob, oldJob] })
      return jsonResponse(200, {
        local: true,
        plugins: [PLUGIN],
        repository: REPOSITORY,
      })
    },
  })

  await controller.refresh()
  ids.settingsPluginList.querySelectorAll('button[data-plugin-remote]')[0].events.click[0]()
  await flushAsync()
  await controller.refresh(true)

  assert.equal(ids.settingsPluginList.querySelectorAll('button[data-plugin-remote]')[0].disabled, true)
  assert.equal(toasts.length, 0)
  currentJob = newJob
  acceptInstall()
  await flushAsync()
  tick()
  await flushAsync()
  assert.equal(elementsByTag(ids.settingsPluginList, 'PROGRESS')[0].value, 8)

  currentJob = completedJob('dotabyss', '1.0.2')
  currentJob = { ...currentJob, id: newJob.id }
  tick()
  await flushAsync()
  assert.equal(tick, null)
  assert.equal(toasts.length, 1)
})

test('插件面板已接入设置标签并使用列表语义与作用域样式', () => {
  const html = readFileSync(new URL('../../viewer/index.html', import.meta.url), 'utf8')
  const home = readFileSync(new URL('../../viewer/app/home.js', import.meta.url), 'utf8')
  const css = readFileSync(new URL('../../viewer/app/home.css', import.meta.url), 'utf8')

  assert.match(html, /data-tab="plugins"/u)
  assert.match(html, /data-panel="plugins"/u)
  assert.match(html, /<ul class="plugin-list" id="settingsPluginList"/u)
  assert.match(html, /id="settingsPluginRepo"[^>]*role="status"/u)
  assert.match(html, /已安装版本可离线使用/u)
  assert.ok(html.indexOf('id="settingsPluginList"') < html.indexOf('id="settingsPluginInstall"'))
  assert.match(html, /只接受插件仓库同源签名包/u)
  assert.match(home, /createPluginSettings\(\{ toast: toast \}\)/u)
  assert.match(home, /if \(tab === "plugins"\) pluginSettings\.refresh\(\)/u)
  assert.match(css, /body\.home-page \.plugin-versions\s*\{/u)
  assert.match(css, /body\.home-page \.plugin-repo\s*\{/u)
  assert.match(css, /body\.home-page \.plugin-remote-action\s*\{/u)
  assert.match(css, /@media \(pointer: coarse\)\s*\{\s*body\.home-page \.plugin-toolbar-actions \.btn,\s*body\.home-page \.plugin-item \.btn\s*\{\s*min-height: 44px;/u)
  assert.match(html, /id="settingsPluginErrors"[^>]*aria-live="polite"/u)
})

test('createPluginSettings:在线暂停条目展示原因并保留移除操作', async () => {
  const ids = {
    settingsPluginList: new FakeElement('ul'),
    settingsPluginRepo: new FakeElement('div'),
    settingsPluginListState: new FakeElement('p'),
    settingsPluginNote: new FakeElement('p'),
    settingsPluginErrors: new FakeElement('ul'),
    settingsPluginRefresh: new FakeElement('button'),
    settingsPluginRefreshLabel: new FakeElement('span'),
    settingsPluginInstall: new FakeElement('button'),
  }
  const reason = '暂停发布，等待本轮页面与资源验收完成。'
  const controller = createPluginSettings({
    documentImpl: new FakeDocument(ids),
    fetchImpl: async () => jsonResponse(200, {
      local: true,
      plugins: [PLUGIN],
      repository: {
        ...REPOSITORY,
        plugins: [{ ...REMOTE_PLUGIN, status: 'paused', statusNote: reason }],
      },
    }),
  })

  await controller.refresh()

  const row = ids.settingsPluginList.children[0]
  const title = row.children[0].children[0].children[0]
  assert.equal(title.children[1].className, 'tag tag-warning')
  assert.equal(title.children[1].textContent, '暂停发布')
  assert.ok(row.children[1].textContent.includes(reason))
  assert.equal(row.children[1].attributes['data-state'], 'paused')
  assert.equal(row.children[1].textContent.includes('在线插件，可安装'), false)
  assert.ok(row.children[3].children[0].textContent.includes(reason))
  const remoteButton = ids.settingsPluginList.querySelectorAll('button[data-plugin-remote]')[0]
  assert.equal(remoteButton.textContent, '暂停发布')
  assert.equal(remoteButton.disabled, true)
  assert.equal(ids.settingsPluginList.querySelectorAll('button[data-plugin-remove]').length, 1)
})

test('createPluginSettings:暂停条目使用自定义状态标签与原因', async () => {
  const ids = {
    settingsPluginList: new FakeElement('ul'),
    settingsPluginRepo: new FakeElement('div'),
    settingsPluginListState: new FakeElement('p'),
    settingsPluginNote: new FakeElement('p'),
    settingsPluginErrors: new FakeElement('ul'),
    settingsPluginRefresh: new FakeElement('button'),
    settingsPluginRefreshLabel: new FakeElement('span'),
    settingsPluginInstall: new FakeElement('button'),
  }
  const reason = '正式发布前不可下载安装。'
  const controller = createPluginSettings({
    documentImpl: new FakeDocument(ids),
    fetchImpl: async () => jsonResponse(200, {
      local: true,
      plugins: [],
      repository: {
        ...REPOSITORY,
        plugins: [{
          ...REMOTE_PLUGIN,
          id: 'aoharu',
          name: '青春女友',
          status: 'paused',
          statusText: '待发布',
          statusNote: reason,
        }],
      },
    }),
  })

  await controller.refresh()

  const row = ids.settingsPluginList.children[0]
  const title = row.children[0].children[0].children[0]
  assert.equal(title.children[1].textContent, '待发布')
  assert.ok(title.children[1].classList.contains('tag-warning'))
  assert.ok(row.children[1].textContent.startsWith('待发布：'))
  assert.ok(row.children[1].textContent.includes(reason))
  assert.equal(row.children[1].attributes['data-state'], 'paused')
  const remoteButton = ids.settingsPluginList.querySelectorAll('button[data-plugin-remote]')[0]
  assert.equal(remoteButton.textContent, '待发布')
  assert.equal(remoteButton.disabled, true)
})
