import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import {
  SIZE_UNKNOWN, appRollbackNotice, appStatusText, appUpdateAction, canInstallApp,
  canReinstallApp, canRollbackApp,
  compareVersions, downloadPercent, formatBytes, gameSizeText, gameStatusText,
  hasPendingAppUpdate, isNewerVersion, parseAppUpdate, parseGameUpdates,
  parseReleaseInline, parseReleaseMarkdown, releaseNotesLines,
} from '../../viewer/app/core/update-center.js'

const APP_DOC = {
  enabled: true,
  repo: 'owner/repo',
  currentVersion: '0.1.0',
  kind: 'source',
  installRoot: 'E:\\LioVault',
  state: 'available',
  checkedAt: '2026-11-13T06:00:00Z',
  release: {
    version: '0.2.0',
    notes: '新增更新中心\n\n修复回滚后索引指针未切换',
    publishedAt: '2026-11-12T00:00:00Z',
    destructive: true,
    minVersion: '0.1.0',
    assetName: 'liovault-0.2.0-source.zip',
    bytes: 10485760,
    pageUrl: 'https://github.com/owner/repo/releases/tag/v0.2.0',
  },
  download: { state: 'downloaded', done: 10485760, total: 10485760, error: null },
  backup: { available: true, version: '0.1.0', kind: 'source', path: 'E:\\backup' },
  lastResult: { ok: true, mode: 'install', version: '0.1.0', message: '', at: '2026-11-01T00:00:00Z' },
  error: null,
}

const EMPTY_APP = {
  enabled: false,
  repo: '',
  currentVersion: '',
  kind: '',
  installRoot: '',
  state: 'idle',
  checkedAt: null,
  release: null,
  download: { state: 'none', done: 0, total: 0, error: null },
  backup: null,
  lastResult: null,
  installStartedAt: null,
  error: null,
}

const GAMES_DOC = {
  checkedAt: '2026-11-13T05:00:00Z',
  games: [
    {
      id: 'tskx', name: '星骑士', installed: true, state: 'available',
      currentVersion: '0.1.0', latestVersion: '0.2.0', title: '有更新',
      notes: '补了两个单位\n\n修复称号', destructive: true, applyable: true,
      sizeBytes: 1610612736, sizeSource: 'download-delta',
      reason: null, checkedAt: '2026-11-13T05:00:00Z',
    },
    {
      id: 'aoharu', name: '青春女友', installed: false, state: 'not-installed',
      currentVersion: '', latestVersion: '', title: '', notes: '',
      destructive: false, applyable: false, reason: '本机没有下载清单', checkedAt: null,
    },
  ],
}

/**
 * 以 APP_DOC 为底，覆盖指定字段后解析。
 * @param {Record<string, unknown>} overrides - 要覆盖的顶层字段。
 * @returns {ReturnType<typeof parseAppUpdate>} 解析结果。
 */
function appWith(overrides) {
  return parseAppUpdate(Object.assign({}, APP_DOC, overrides))
}

test('parseAppUpdate:正常文档保留版本、发布说明与下载/回滚字段', () => {
  assert.deepEqual(parseAppUpdate(APP_DOC), {
    enabled: true,
    repo: 'owner/repo',
    currentVersion: '0.1.0',
    kind: 'source',
    installRoot: 'E:\\LioVault',
    state: 'available',
    checkedAt: '2026-11-13T06:00:00Z',
    release: {
      version: '0.2.0',
      notes: '新增更新中心\n\n修复回滚后索引指针未切换',
      publishedAt: '2026-11-12T00:00:00Z',
      destructive: true,
      minVersion: '0.1.0',
      assetName: 'liovault-0.2.0-source.zip',
      bytes: 10485760,
      pageUrl: 'https://github.com/owner/repo/releases/tag/v0.2.0',
    },
    download: { state: 'downloaded', done: 10485760, total: 10485760, error: null },
    backup: { available: true, version: '0.1.0', kind: 'source', path: 'E:\\backup' },
    lastResult: { ok: true, mode: 'install', version: '0.1.0', message: '', at: '2026-11-01T00:00:00Z' },
    installStartedAt: null,
    error: null,
  })
})

test('parseAppUpdate:安装开始时间只在是字符串时保留', () => {
  assert.equal(
    appWith({ state: 'installing', installStartedAt: '2026-11-13T06:10:00Z' }).installStartedAt,
    '2026-11-13T06:10:00Z',
  )
  for (const bad of [null, 5, {}, [], '   ']) {
    assert.equal(appWith({ installStartedAt: bad }).installStartedAt, null)
  }
})

test('parseAppUpdate:null、数组、坏字段与坏 release 都回落到安全默认值', () => {
  assert.deepEqual(parseAppUpdate(null), EMPTY_APP)
  assert.deepEqual(parseAppUpdate(undefined), EMPTY_APP)
  assert.deepEqual(parseAppUpdate([]), EMPTY_APP)
  assert.deepEqual(parseAppUpdate('bad'), EMPTY_APP)
  assert.deepEqual(parseAppUpdate({
    enabled: 'yes', repo: 7, currentVersion: null, kind: 'binary', state: 'weird',
    checkedAt: 5, release: [], download: 'bad', backup: [], lastResult: [], error: 0,
  }), EMPTY_APP)

  const doc = parseAppUpdate({
    enabled: true,
    repo: 'o/r',
    currentVersion: '1.0.0',
    state: 'available',
    release: { version: '2.0.0', bytes: -5, destructive: 'true', notes: 5, publishedAt: 7 },
    download: { state: 'downloaded', done: -1, total: -2, error: 42 },
    backup: { available: 'true', version: '1.0.0' },
    lastResult: { ok: 'true', mode: 'weird' },
  })
  assert.ok(doc.release)
  assert.equal(doc.release.bytes, null, '负数字节回落为未知')
  assert.equal(doc.release.destructive, false, '非布尔值不当作破坏性更新')
  assert.equal(doc.release.notes, '')
  assert.equal(doc.release.publishedAt, null)
  assert.deepEqual(doc.download, { state: 'downloaded', done: 0, total: 0, error: null })
  assert.equal(doc.backup, null, 'available 不是 true 时不提供回滚')
  assert.equal(doc.lastResult, null)
  assert.equal(parseAppUpdate({ release: { notes: '没有版本号' } }).release, null)
})

test('parseAppUpdate:destructive 真假原样保留', () => {
  const on = Object.assign({}, APP_DOC, {
    release: Object.assign({}, APP_DOC.release, { destructive: true }),
  })
  const off = Object.assign({}, APP_DOC, {
    release: Object.assign({}, APP_DOC.release, { destructive: false }),
  })
  assert.equal(parseAppUpdate(on).release.destructive, true)
  assert.equal(parseAppUpdate(off).release.destructive, false)
})

test('版本比较:0.7.22 低于 0.7.23,不会当成新版本', () => {
  assert.equal(compareVersions('0.7.22', '0.7.23'), -1)
  assert.equal(compareVersions('0.7.23', '0.7.22'), 1)
  assert.equal(compareVersions('0.7.23', '0.7.23'), 0)
  assert.equal(compareVersions('v0.7.23', '0.7.23'), 0)
  assert.equal(isNewerVersion('0.7.24', '0.7.23'), true)
  assert.equal(isNewerVersion('0.7.22', '0.7.23'), false)
  assert.equal(isNewerVersion('0.7.23', '0.7.23'), false)
  assert.equal(isNewerVersion('0.7.23-rc.1', '0.7.23'), false)
  assert.equal(isNewerVersion('0.7.23', '0.7.23-rc.1'), true)
  assert.equal(isNewerVersion('0.8', '0.7.23'), true, '缺段按 0 补')
  assert.equal(isNewerVersion('bad', '0.7.23'), false, '坏版本不触发更新')
  assert.equal(isNewerVersion('0.7.23', null), false)
})

test('formatBytes:字节、KB、MB、GB 与非法值', () => {
  assert.equal(formatBytes(0), '0 B')
  assert.equal(formatBytes(512), '512 B')
  assert.equal(formatBytes(1024), '1 KB')
  assert.equal(formatBytes(10485760), '10 MB')
  assert.equal(formatBytes(1610612736), '1.5 GB')
  assert.equal(formatBytes(-1), SIZE_UNKNOWN)
  assert.equal(formatBytes(null), SIZE_UNKNOWN)
  assert.equal(formatBytes(Number.NaN), SIZE_UNKNOWN)
})

test('downloadPercent:0、50、100、溢出与未知', () => {
  assert.equal(downloadPercent({ download: { done: 0, total: 200 } }), 0)
  assert.equal(downloadPercent({ download: { done: 100, total: 200 } }), 50)
  assert.equal(downloadPercent({ download: { done: 200, total: 200 } }), 100)
  assert.equal(downloadPercent({ download: { done: 250, total: 200 } }), 100)
  assert.equal(downloadPercent({ download: { done: 1, total: 3 } }), 33)
  assert.equal(downloadPercent({ download: { done: -5, total: 100 } }), 0)
  assert.equal(downloadPercent({ download: { done: 5, total: 0 } }), null)
  assert.equal(downloadPercent({ download: { done: 5, total: -1 } }), null)
  assert.equal(downloadPercent({ download: {} }), null)
  assert.equal(downloadPercent({}), null)
  assert.equal(downloadPercent(null), null)
})

test('canInstallApp:只在本机、已下载、有发布且版本不同时放行', () => {
  assert.equal(canInstallApp(appWith({}), true), true)
  assert.equal(canInstallApp(appWith({}), false), false, '局域网设备不可安装')
  assert.equal(canInstallApp(appWith({ enabled: false }), true), false)
  assert.equal(canInstallApp(appWith({ release: null }), true), false)
  assert.equal(canInstallApp(appWith({ currentVersion: '0.2.0' }), true), false)
  assert.equal(canInstallApp(appWith({ currentVersion: '0.3.0' }), true), false, '更低版本不可安装')
  assert.equal(canInstallApp(appWith({ download: { state: 'downloading', done: 1, total: 2 } }), true), false)
  assert.equal(canInstallApp(appWith({ download: { state: 'failed' } }), true), false)
  assert.equal(canInstallApp(appWith({ state: 'installing' }), true), false)
  assert.equal(canInstallApp(null, true), false)
})

test('canRollbackApp:备份可用且上次安装失败时才放行', () => {
  assert.equal(canRollbackApp(appWith({})), false, '正常拿到新版本不显示回滚')
  assert.equal(canRollbackApp(appWith({
    state: 'downloaded',
    lastResult: { ok: true, mode: 'install', version: '0.1.0' },
  })), false, '已下载待安装不显示回滚')
  assert.equal(canRollbackApp(appWith({ state: 'error' })), false, '检查失败不显示回滚')
  assert.equal(canRollbackApp(appWith({
    state: 'current',
    lastResult: { ok: false, mode: 'install', version: '0.2.0', message: '写入失败' },
  })), true, '上次安装失败时提供回滚')
  assert.equal(canRollbackApp(appWith({
    state: 'current',
    lastResult: { ok: true, mode: 'install', version: '0.2.0' },
  })), false, '上次安装成功不显示回滚')
  assert.equal(canRollbackApp(appWith({
    state: 'current',
    lastResult: { ok: false, mode: 'rollback', version: '0.1.0' },
  })), false, '失败的是回滚本身，不再提供回滚')
  assert.equal(canRollbackApp(appWith({ state: 'error', backup: { available: false } })), false)
  assert.equal(canRollbackApp(appWith({ state: 'error', backup: null })), false)
  assert.equal(canRollbackApp(null), false)
})

test('appRollbackNotice:只在可回滚时给出版本', () => {
  assert.equal(appRollbackNotice(appWith({})), '')
  assert.equal(appRollbackNotice(appWith({ state: 'error' })), '', '检查失败不提示回滚')
  assert.equal(appRollbackNotice(appWith({
    state: 'error',
    lastResult: { ok: false, mode: 'install', version: '0.2.0' },
  })), '上次安装没有成功，可以回滚到 0.1.0')
  assert.equal(appRollbackNotice(appWith({
    state: 'error',
    lastResult: { ok: false, mode: 'install', version: '0.2.0' },
    backup: { available: true, version: '' },
  })), '上次安装没有成功，可以回滚到 上一版')
  assert.equal(appRollbackNotice(null), '')
})

test('releaseNotesLines:保留空行、换行与行尾空行', () => {
  assert.deepEqual(releaseNotesLines('第一行\n\n第二行\n第三行'), ['第一行', '', '第二行', '第三行'])
  assert.deepEqual(releaseNotesLines('a\r\nb\rc'), ['a', 'b', 'c'])
  assert.deepEqual(releaseNotesLines('行尾\n'), ['行尾', ''])
  assert.deepEqual(releaseNotesLines(''), [])
  assert.deepEqual(releaseNotesLines('   \n  '), [])
  assert.deepEqual(releaseNotesLines(null), [])
})

test('parseGameUpdates:正常文档保留字段,可回滚按已安装判断', () => {
  const doc = parseGameUpdates(GAMES_DOC)
  assert.equal(doc.checkedAt, '2026-11-13T05:00:00Z')
  assert.deepEqual(doc.games, [
    {
      id: 'tskx', name: '星骑士', installed: true, state: 'available',
      currentVersion: '0.1.0', latestVersion: '0.2.0', title: '有更新',
      notes: '补了两个单位\n\n修复称号', destructive: true, applyable: true,
      sizeBytes: 1610612736, sizeSource: 'download-delta',
      reason: null, rollbackAvailable: true, modes: [],
      manifestVersion: '', manifestStale: false, canRefreshManifest: false,
      checkedAt: '2026-11-13T05:00:00Z',
    },
    {
      id: 'aoharu', name: '青春女友', installed: false, state: 'not-installed',
      currentVersion: '', latestVersion: '', title: '', notes: '',
      destructive: false, applyable: false, sizeBytes: null, sizeSource: null,
      reason: '本机没有下载清单', rollbackAvailable: false, modes: [],
      manifestVersion: '', manifestStale: false, canRefreshManifest: false,
      checkedAt: null,
    },
  ])
})

test('parseGameUpdates:保留 light/full 两种更新范围并过滤坏模式', () => {
  const doc = parseGameUpdates({
    games: [
      {
        id: 'tskx', name: '星骑士', installed: true, state: 'available',
        modes: [
          { id: 'light', label: '基础资料', description: '只取角色头像' },
          { id: 'full', label: '完整资源' },
          { id: 'partial', label: '半量' },
          { id: 'light', label: '重复' },
          null,
          'bad',
        ],
      },
      { id: 'dotabyss', installed: true, modes: 'bad' },
    ],
  })
  assert.deepEqual(doc.games[0].modes, [
    { id: 'light', label: '基础资料', description: '只取角色头像' },
    { id: 'full', label: '完整资源', description: '' },
  ])
  assert.deepEqual(doc.games[1].modes, [])
})

test('parseGameUpdates:显式回滚字段与备份字段优先', () => {
  const doc = parseGameUpdates({
    games: [
      { id: 'a', installed: true, rollbackAvailable: false },
      { id: 'b', installed: true, backup: { available: true } },
      { id: 'c', installed: true, canRollback: false },
      { id: 'd', installed: true, backup: { available: false } },
    ],
  })
  assert.equal(doc.games[0].rollbackAvailable, false)
  assert.equal(doc.games[1].rollbackAvailable, true)
  assert.equal(doc.games[2].rollbackAvailable, false)
  assert.equal(doc.games[3].rollbackAvailable, false)
})

test('parseGameUpdates:下载清单字段按接口契约保留', () => {
  const doc = parseGameUpdates({
    games: [
      {
        id: 'tskx', installed: true, state: 'current',
        manifestVersion: 'v2026.11.10', manifestStale: true, canRefreshManifest: true,
      },
      {
        id: 'aoharu', installed: true, state: 'current',
        manifestVersion: '', manifestStale: 'yes', canRefreshManifest: 1,
      },
      { id: 'dotabyss', installed: true },
    ],
  })
  assert.equal(doc.games[0].manifestVersion, 'v2026.11.10')
  assert.equal(doc.games[0].manifestStale, true)
  assert.equal(doc.games[0].canRefreshManifest, true)
  assert.equal(doc.games[1].manifestVersion, '')
  assert.equal(doc.games[1].manifestStale, false, '非布尔值不当作清单陈旧')
  assert.equal(doc.games[1].canRefreshManifest, false)
  assert.equal(doc.games[2].manifestVersion, '')
  assert.equal(doc.games[2].manifestStale, false)
  assert.equal(doc.games[2].canRefreshManifest, false)
})

test('parseGameUpdates:坏文档、坏条目与重复 id 安全处理', () => {
  const empty = { games: [], checkedAt: null }
  assert.deepEqual(parseGameUpdates(null), empty)
  assert.deepEqual(parseGameUpdates(undefined), empty)
  assert.deepEqual(parseGameUpdates([]), empty)
  assert.deepEqual(parseGameUpdates({ games: 'bad' }), empty)
  assert.deepEqual(parseGameUpdates({ games: [null, 'bad', 1, { name: '无 id' }, { id: '  ' }] }), empty)

  const bad = parseGameUpdates({
    games: [
      {
        id: 'x', name: '  ', installed: 'yes', state: 'weird', currentVersion: 1,
        latestVersion: null, title: 2, notes: 3, destructive: 'yes',
        applyable: 'true', sizeBytes: -1, sizeSource: 9, reason: 4,
      },
      { id: 'x', name: '后一条' },
    ],
  })
  assert.equal(bad.games.length, 1, '重复 id 只留第一条')
  assert.deepEqual(bad.games[0], {
    id: 'x', name: 'x', installed: false, state: 'unknown',
    currentVersion: '', latestVersion: '', title: '', notes: '',
    destructive: false, applyable: false, sizeBytes: null, sizeSource: null,
    reason: null, rollbackAvailable: false, modes: [],
    manifestVersion: '', manifestStale: false, canRefreshManifest: false,
    checkedAt: null,
  })
})

test('更新源不再由用户设置，反馈地址与仓库常量一致', () => {
  const html = readFileSync(new URL('../../viewer/index.html', import.meta.url), 'utf8')
  const js = readFileSync(new URL('../../viewer/app/home.js', import.meta.url), 'utf8')
  const identity = readFileSync(new URL('../../core/identity.py', import.meta.url), 'utf8')
  const match = identity.match(/REPOSITORY = "([^"]+)"/)
  assert.ok(match, 'identity.py 必须有 REPOSITORY 常量')
  const repo = match[1]
  const escaped = repo.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  assert.doesNotMatch(html, /id="updateRepoInput"/)
  assert.doesNotMatch(html, /id="updateRepoSave"/)
  assert.doesNotMatch(html, /id="updateRepoHint"/)
  assert.doesNotMatch(js, /updateRepoInput/)
  assert.doesNotMatch(js, /JSON\.stringify\(\{ updateRepo: value \}\)/)
  assert.match(js, new RegExp(`var REPOSITORY = "${escaped}"`))
  assert.ok(js.includes('var ISSUES_URL = "https://github.com/" + REPOSITORY + "/issues";'))
  assert.match(html, /core\/identity\.py/)
})

test('侧栏更新图标打开居中弹窗,包含版本变化、更新内容与下载按钮', () => {
  const html = readFileSync(new URL('../../viewer/index.html', import.meta.url), 'utf8')
  const js = readFileSync(new URL('../../viewer/app/update-center.js', import.meta.url), 'utf8')
  const core = readFileSync(
    new URL('../../viewer/app/core/update-center.js', import.meta.url), 'utf8'
  )
  assert.match(html, /id="updatePrompt"[^>]*hidden/)
  assert.match(html, /id="updatePrompt"[^>]*role="dialog"/)
  assert.match(html, /id="updatePrompt"[^>]*aria-modal="true"/)
  assert.match(html, /id="updatePromptScrim"/)
  assert.match(html, /id="updatePromptCurrent"/)
  assert.match(html, /id="updatePromptNext"/)
  assert.match(html, /id="updatePromptNotes"/)
  assert.match(html, /id="updatePromptNotesDate"/)
  assert.match(html, /id="updatePromptProgress"/)
  assert.match(html, /id="updatePromptDownload"/)
  assert.match(html, /id="updatePromptLater"/)
  assert.match(html, /id="updatePromptRelease"/)
  assert.match(js, /function open\(trigger\)/)
  assert.match(js, /function close\(returnFocus\)/)
  assert.match(js, /function renderModal\(\)/)
  assert.doesNotMatch(js, /\bcloseModal\b/, '状态失效时走已定义的 close')
  assert.match(js, /loadApp\(\)\.then\(\(\) => \{\s*if \(modalOpen\) syncPoll\(\)\s*\}\)/)
  assert.doesNotMatch(js, /openUpdatePopover/)
  assert.doesNotMatch(js, /positionPopover/)
  assert.match(js, /isNewerVersion/)
  assert.match(js, /requestJSON\("\/api\/update\/app\/download"/)
  assert.doesNotMatch(js, /maybePromptAppUpdate/)
  assert.doesNotMatch(js, /cg-update-prompt-/)
  assert.match(js, /scheduleStartupPoll/)
  assert.match(js, /STARTUP_POLL_LIMIT/)
  assert.match(js, /请重新打开程序查看安装结果/)
  assert.match(core, /export function compareVersions/)
  assert.match(core, /export function isNewerVersion/)
  assert.match(core, /export function appUpdateAction/)
})

test('更新主按钮先下载,下载完成后同一按钮改成安装', () => {
  const available = appWith({
    state: 'available',
    download: { state: 'none', done: 0, total: 0, error: null },
  })
  assert.deepEqual(appUpdateAction(available, true), {
    mode: 'download', label: '下载更新', disabled: false,
  })

  const downloading = appWith({
    state: 'downloading',
    download: { state: 'downloading', done: 50, total: 100, error: null },
  })
  assert.deepEqual(appUpdateAction(downloading, true), {
    mode: 'downloading', label: '下载中 50%', disabled: true,
  })

  const downloaded = appWith({ state: 'downloaded' })
  assert.deepEqual(appUpdateAction(downloaded, true), {
    mode: 'install', label: '安装 0.2.0', disabled: false,
  })
  assert.equal(appUpdateAction(downloaded, false).disabled, true, '非本机不能安装')
  assert.equal(appUpdateAction(appWith({ state: 'current' }), true).mode, 'none')
  assert.equal(appUpdateAction(appWith({ release: null }), true).mode, 'none')
  assert.equal(appUpdateAction(null, true).mode, 'none')
})

test('同版本已下载时提供重新安装入口', () => {
  const same = appWith({
    currentVersion: '0.2.0',
    state: 'current',
    release: Object.assign({}, APP_DOC.release, { version: '0.2.0' }),
    download: { state: 'downloaded', done: 10, total: 10, error: null },
  })
  assert.equal(canReinstallApp(same), true)
  assert.deepEqual(appUpdateAction(same, true), {
    mode: 'reinstall', label: '重新安装 0.2.0', disabled: false,
  })
  assert.equal(appUpdateAction(same, false).disabled, true, '非本机不能重新安装')
  assert.equal(canReinstallApp(Object.assign({}, same, { state: 'installing' })), false)
  assert.equal(canReinstallApp(appWith({})), false, '有更高版本时走普通安装')
  assert.equal(canReinstallApp(null), false)
})

test('状态文案覆盖主状态与未知值', () => {
  assert.equal(appStatusText(null), '尚未检查')
  assert.equal(appStatusText({ state: 'downloaded' }), '已下载，待安装')
  assert.equal(appStatusText({ state: 'current' }), '已是最新')
  assert.equal(appStatusText({ state: 'error' }), '检查失败')
  assert.equal(gameStatusText(null), '无法确认')
  assert.equal(gameStatusText({ state: 'available' }), '有新版本')
  assert.equal(gameStatusText({ state: 'not-installed' }), '资源未下载')
})

test('顶栏徽标只反映程序更新', () => {
  assert.equal(hasPendingAppUpdate(appWith({})), true)
  assert.equal(hasPendingAppUpdate(appWith({ state: 'current' })), false)
  assert.equal(hasPendingAppUpdate(appWith({ release: null })), false)
  assert.equal(hasPendingAppUpdate(appWith({ currentVersion: '0.2.0' })), false)
  assert.equal(hasPendingAppUpdate(appWith({ currentVersion: '0.3.0' })), false, '更低版本不亮徽标')
  assert.equal(hasPendingAppUpdate(appWith({ state: 'downloaded' })), true)
  assert.equal(hasPendingAppUpdate(null), false)

  const html = readFileSync(new URL('../../viewer/index.html', import.meta.url), 'utf8')
  const js = readFileSync(new URL('../../viewer/app/update-center.js', import.meta.url), 'utf8')
  assert.match(html, /id="updateBadge"/)
  assert.match(html, /id="settingsUpdateNotes"/)
  assert.match(js, /syncUpdateBadge/)
  assert.match(js, /hasPendingAppUpdate/)
  assert.doesNotMatch(js, /hasPendingGameUpdate/, '侧栏徽标不再看游戏更新')
  assert.doesNotMatch(js, /\/api\/update\/games/, '程序更新界面不再请求游戏更新')
})

test('主页:更新图标默认隐藏,检测到更新才出现在侧栏左下角', () => {
  const html = readFileSync(new URL('../../viewer/index.html', import.meta.url), 'utf8')
  const js = readFileSync(new URL('../../viewer/app/update-center.js', import.meta.url), 'utf8')
  const css = readFileSync(new URL('../../viewer/app/home.css', import.meta.url), 'utf8')

  assert.match(html, /id="updateBtn"[^>]*hidden/u)
  assert.match(html, /class="side-update"[^>]*id="updateBtn"/u)
  assert.match(html, /id="sideVersion"/u)
  assert.match(html, /id="updateBadge"[^>]*hidden/u)
  assert.doesNotMatch(html, /id="updateState"/u)
  assert.match(html, /id="settingsUpdateNotes"/u)
  assert.match(html, /id="updatePromptNotesVersion"/u)
  assert.match(js, /function homeStateText/u)
  assert.match(js, /isNewerVersion\(release\.version, doc\.currentVersion\)/u)
  assert.match(js, /el\.badgeBtn\.hidden = !pending/u)
  assert.match(js, /el\.settingsBanner\.hidden = !release/u)
  assert.doesNotMatch(js, /syncHomeState/u)
  assert.match(css, /body\.home-page \.side-update\s*\{/u)
  assert.match(css, /body\.home-page \.side-update-dot\s*\{[^}]*position: absolute/u)
  assert.doesNotMatch(css, /\.update-popover\s*\{/u)
})

test('程序更新并入设置页与弹窗,不再保留旧抽屉', () => {
  const html = readFileSync(new URL('../../viewer/index.html', import.meta.url), 'utf8')
  const js = readFileSync(new URL('../../viewer/app/update-center.js', import.meta.url), 'utf8')
  assert.doesNotMatch(html, /id="updateDrawer"/)
  assert.doesNotMatch(html, /id="updateScrim"/)
  assert.match(html, /id="settingsUpdateRollback"/)
  assert.match(html, /id="settingsUpdateRollbackNote"/)
  assert.doesNotMatch(html, /id="ucGoGames"/)
  assert.doesNotMatch(html, /id="ucGamesList"/)
  assert.doesNotMatch(html, /id="ucGamesCheckBtn"/)
  assert.doesNotMatch(js, /jumpToGameUpdates/)
  assert.match(js, /appRollbackNotice/)
})

test('游戏资源更新面板已从主页移除,游戏页继续用游戏更新坞', () => {
  const html = readFileSync(new URL('../../viewer/index.html', import.meta.url), 'utf8')
  const js = readFileSync(new URL('../../viewer/app/home.js', import.meta.url), 'utf8')
  const dock = readFileSync(
    new URL('../../viewer/app/core/game-update-dock.js', import.meta.url), 'utf8'
  )
  assert.doesNotMatch(html, /id="updatePanel"/)
  assert.doesNotMatch(html, /id="gameRollbackDialog"/)
  assert.doesNotMatch(js, /updateGames\.forEach/)
  assert.doesNotMatch(js, /\/api\/update\/games/)
  // 游戏资源更新入口在游戏页的更新坞里。
  assert.match(dock, /batch=1|批量下载/)
  assert.match(dock, /refresh-manifest|下载清单/)
})

test('任务抽屉带并发设置入口,并读取下载并发设置', () => {
  const html = readFileSync(new URL('../../viewer/index.html', import.meta.url), 'utf8')
  const js = readFileSync(new URL('../../viewer/app/home.js', import.meta.url), 'utf8')
  assert.match(html, /下载并发/)
  assert.match(html, /min="1" max="32"/)
  assert.match(js, /downloadWorkers/)
  assert.match(js, /function workersText/)
})

test('游戏任务进度只读真实字段,0/0 不画百分比', () => {
  const js = readFileSync(new URL('../../viewer/app/home.js', import.meta.url), 'utf8')
  assert.match(js, /typeof progress\.percent === "number"/)
  assert.match(js, /done !== null && total > 0/)
  assert.match(js, /bytesDone/)
  assert.match(js, /bytesTotal/)
  assert.match(js, /className = "task-bar"/)
  assert.match(js, /pct === null \? "" : pct \+ "%"/)
  assert.doesNotMatch(js, /update-task-bar/)
  assert.doesNotMatch(js, /loadUpdatePanel/)
})


test('发布说明 Markdown:标题、列表、粗体、链接与代码', () => {
  const blocks = parseReleaseMarkdown([
    '# 新增',
    '',
    '- **更新中心**：[说明](https://example.test/notes)',
    '- 修复回滚',
    '',
    '```js',
    'const a = 1 < 2',
    '```',
    '',
    '> 升级前先备份',
    '',
    '---',
    '',
    '普通段落',
  ].join('\n'))
  assert.equal(blocks.length, 6)
  assert.equal(blocks[0].type, 'heading')
  assert.equal(blocks[0].level, 1)
  assert.equal(blocks[1].type, 'list')
  assert.equal(blocks[1].ordered, false)
  assert.equal(blocks[1].items.length, 2)
  assert.equal(blocks[1].items[0][0].type, 'strong')
  assert.equal(blocks[1].items[0][1].type, 'text')
  assert.equal(blocks[1].items[0][2].type, 'link')
  assert.deepEqual(blocks[1].items[0][2].children, [{ type: 'text', text: '说明' }])
  assert.equal(blocks[2].type, 'code')
  assert.equal(blocks[2].text, 'const a = 1 < 2')
  assert.equal(blocks[3].type, 'quote')
  assert.equal(blocks[3].blocks[0].type, 'paragraph')
  assert.equal(blocks[4].type, 'rule')
  assert.equal(blocks[5].type, 'paragraph')
})

test('发布说明 Markdown:不执行原始 HTML,危险链接降级为文字', () => {
  const inline = parseReleaseInline(
    '<script>alert(1)</script> [点我](javascript:alert(1)) <https://example.test/a>'
  )
  assert.equal(inline[0].type, 'text')
  assert.match(inline[0].text, /<script>alert\(1\)<\/script>/u)
  assert.match(inline[0].text, /\[点我\]\(javascript:alert\(1\)\)/u)
  assert.equal(inline[1].type, 'link')
  assert.equal(inline[1].href, 'https://example.test/a')
})

test('发布说明 Markdown:CRLF、空文本与未闭合标记不崩', () => {
  assert.deepEqual(parseReleaseMarkdown(''), [])
  assert.deepEqual(parseReleaseMarkdown(null), [])
  assert.equal(parseReleaseMarkdown('第一行\r\n第二行')[0].children[0].text, '第一行\n第二行')
  assert.deepEqual(parseReleaseInline('**没闭合'), [{ type: 'text', text: '**没闭合' }])
  assert.deepEqual(parseReleaseInline('`x'), [{ type: 'text', text: '`x' }])
  const ordered = parseReleaseMarkdown('1. 一\n2. 二')
  assert.equal(ordered[0].ordered, true)
  assert.equal(ordered[0].items.length, 2)
})

test('更新中心装配函数在模块作用域内', () => {
  const js = readFileSync(new URL('../../viewer/app/update-center.js', import.meta.url), 'utf8')
    .replace(/\r\n/gu, '\n')
  const start = js.indexOf('export function createUpdateCenter')
  assert.ok(start >= 0)
  const body = js.slice(start)
  const end = body.indexOf('\n}\n')
  assert.ok(end > 0, '找不到装配函数的结束位置')
  assert.match(body.slice(0, end), /function syncUpdateBadge\(/)
})

test('游戏更新大小文案区分未知、零字节与正常估算', () => {
  assert.equal(gameSizeText(null), '更新大小未知')
  assert.equal(gameSizeText(undefined), '更新大小未知')
  assert.equal(gameSizeText(0), '无需下载新资源')
  assert.equal(gameSizeText(1024), '预计下载 1 KB')
  assert.equal(gameSizeText(1610612736), '预计下载 1.5 GB')
})

test('主页只保留程序更新入口,不再渲染游戏资源更新面板', () => {
  const html = readFileSync(new URL('../../viewer/index.html', import.meta.url), 'utf8')
  const js = readFileSync(new URL('../../viewer/app/home.js', import.meta.url), 'utf8')
  const core = readFileSync(
    new URL('../../viewer/app/core/update-center.js', import.meta.url), 'utf8'
  )
  assert.match(html, /id="settingsUpdateNotes"/)
  assert.match(html, /id="updatePromptNotes"/)
  // 游戏资源更新挪回各游戏页；主页不再引用更新面板与按游戏的大小文案。
  assert.doesNotMatch(html, /id="updateDrawer"/)
  assert.doesNotMatch(js, /updatePanel/)
  assert.doesNotMatch(js, /gameSizeText\(/)
  assert.match(core, /预计下载/)
  assert.match(core, /更新大小未知/)
  assert.match(core, /无需下载新资源/)
})

test('设置页更新状态由脚本写入真实文案', () => {
  const html = readFileSync(new URL('../../viewer/index.html', import.meta.url), 'utf8')
  const js = readFileSync(new URL('../../viewer/app/update-center.js', import.meta.url), 'utf8')
  assert.match(html, /id="settingsUpdateState">正在读取…/u)
  assert.doesNotMatch(html, /在「更新」里查看/u)
  assert.match(js, /settingsUpdateState: \$\("#settingsUpdateState"\)/u)
  assert.match(js, /function syncSettingsState\(state\)/u)
  assert.match(js, /仅本机可检查/u)
  assert.match(js, /更新状态读取失败/u)
})

test('设置更新页提供版本状态、检查入口、发布说明与下载/安装按钮', () => {
  const html = readFileSync(new URL('../../viewer/index.html', import.meta.url), 'utf8')
  const js = readFileSync(new URL('../../viewer/app/update-center.js', import.meta.url), 'utf8')
  const homeJs = readFileSync(new URL('../../viewer/app/home.js', import.meta.url), 'utf8')
  assert.match(html, /data-panel="update"/u)
  assert.match(html, /id="settingsUpdateBanner"/u)
  assert.match(html, /id="settingsUpdateBannerText"/u)
  assert.match(html, /id="settingsUpdateCheck"/u)
  assert.match(html, /id="settingsUpdateAction"/u)
  assert.match(html, /id="settingsUpdateRelease"/u)
  assert.match(html, /id="settingsUpdateNotesTitle"/u)
  assert.match(js, /settingsBannerText: \$\("#settingsUpdateBannerText"\)/u)
  assert.match(js, /renderReleaseNotes/u)
  assert.match(js, /appUpdateAction\(doc, localValue\)/u)
  assert.match(homeJs, /if \(tab === "update" && updateCenter\) updateCenter\.refresh\(\);/u)
})
