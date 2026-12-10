import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { runInNewContext } from 'node:vm'
import { readSessionLocal } from '../../viewer/app/core/resource-import.js'

import {
  canRetryUpdate,
  dockModeActions,
  dockTaskLabel,
  dockTaskStateText,
  filterGameTasks,
  manifestRefreshNeeded,
  manifestTaskOutcome,
  mountGameUpdateDock,
  pickDockGame,
  retryPayload,
  sortDockTasks,
  taskPercent,
  taskProgressText,
  versionSummary,
  waitingForBackgroundCheck,
} from '../../viewer/app/core/game-update-dock.js'

const GAMES_DOC = {
  checkedAt: '2026-11-16T08:00:00Z',
  games: [
    {
      id: 'tskx',
      name: '星骑士',
      installed: true,
      state: 'available',
      currentVersion: '0.1.0',
      latestVersion: '0.2.0',
      title: '有更新',
      notes: '',
      applyable: true,
      sizeBytes: 1610612736,
      modes: [
        { id: 'light', label: '基础资料', description: '只取角色图' },
        { id: 'full', label: '完整资源', description: '全部资源' },
      ],
      manifestVersion: '0.1.0',
      manifestStale: false,
      canRefreshManifest: true,
      rollbackAvailable: true,
      checkedAt: '2026-11-16T08:00:00Z',
    },
    {
      id: 'aoharu',
      name: '青春女友',
      installed: true,
      state: 'current',
      currentVersion: '2.0.0',
      latestVersion: '2.0.0',
      title: '',
      notes: '',
      applyable: false,
      sizeBytes: null,
      modes: [{ id: 'full', label: '完整资源', description: '' }],
      manifestVersion: '',
      manifestStale: false,
      canRefreshManifest: true,
      rollbackAvailable: false,
    },
  ],
}

test('pickDockGame:没有匹配游戏时返回 null', () => {
  assert.equal(pickDockGame(GAMES_DOC, 'dotabyss'), null)
  assert.equal(pickDockGame(GAMES_DOC, ''), null)
  assert.equal(pickDockGame(null, 'tskx'), null)
  assert.equal(pickDockGame([], 'tskx'), null)
  assert.equal(pickDockGame({ games: 'bad' }, 'tskx'), null)
})

test('pickDockGame:available 状态保留版本、大小、范围与清单字段', () => {
  const game = pickDockGame(GAMES_DOC, 'tskx')
  assert.equal(game.id, 'tskx')
  assert.equal(game.name, '星骑士')
  assert.equal(game.installed, true)
  assert.equal(game.state, 'available')
  assert.equal(game.currentVersion, '0.1.0')
  assert.equal(game.latestVersion, '0.2.0')
  assert.equal(game.sizeBytes, 1610612736)
  assert.equal(game.applyable, true)
  assert.equal(game.manifestVersion, '0.1.0')
  assert.equal(game.manifestStale, false)
  assert.equal(game.canRefreshManifest, true)
  assert.equal(game.rollbackAvailable, true)
  assert.deepEqual(game.modes, [
    { id: 'light', label: '基础资料', description: '只取角色图' },
    { id: 'full', label: '完整资源', description: '全部资源' },
  ])
})

test('pickDockGame:current 状态保留空清单版本与不可应用标记', () => {
  const game = pickDockGame(GAMES_DOC, 'aoharu')
  assert.equal(game.state, 'current')
  assert.equal(game.latestVersion, '2.0.0')
  assert.equal(game.applyable, false)
  assert.equal(game.manifestVersion, '')
  assert.equal(game.canRefreshManifest, true)
})

test('dockModeActions:available 只给完整资源与导入入口,基础资料不再出现', () => {
  const game = pickDockGame(GAMES_DOC, 'tskx')
  const importAction = {
    id: 'import',
    label: '导入资源包',
    description: '从维护者分发的 ZIP 或解压目录按角色与分类导入。',
    enabled: true,
  }
  assert.deepEqual(dockModeActions(game), [
    {
      id: 'full',
      label: '完整资源',
      description: '全部资源',
      enabled: true,
    },
    importAction,
  ])

  game.applyable = false
  assert.deepEqual(
    dockModeActions(game).map((mode) => mode.enabled),
    [false, true],
  )

  const onlyLegacyLight = { ...game, applyable: true, modes: [game.modes[0]] }
  assert.deepEqual(
    dockModeActions(onlyLegacyLight).map((mode) => mode.id),
    ['import'],
    '只剩基础资料时不再给手动入口',
  )

  const other = { ...game, id: 'sample', applyable: true }
  assert.deepEqual(dockModeActions(other).map((mode) => mode.id), ['full'])
  assert.deepEqual(dockModeActions(other).map((mode) => mode.label), ['完整资源'])

  const js = readFileSync(new URL('../../viewer/app/core/game-update-dock.js', import.meta.url), 'utf8')
  assert.doesNotMatch(js, /findMode\("light"\)/u, '更新坞不再构造基础资料入口')
  assert.match(js, /scope\.update_mode === "light"\) return "资源更新 · 基础资料"/u,
    '自动发起的基础资料任务仍沿用原标签')
})

test('dockModeActions:current 只给批量下载与导入入口,基础资料不再出现', () => {
  const current = pickDockGame(GAMES_DOC, 'aoharu')
  const batch = {
    id: 'batch',
    label: '批量下载资源',
    description: '按角色挑选要补的资源，只下载本机缺少的部分。',
    enabled: true,
  }
  const importAction = {
    id: 'import',
    label: '导入资源包',
    description: '从维护者分发的 ZIP 或解压目录按角色与分类导入。',
    enabled: true,
  }
  assert.deepEqual(dockModeActions(current), [batch, importAction])

  // 同版本不再手动补基础资料；完整资源仍不回来。
  const withLight = {
    ...current,
    modes: [{ id: 'light', label: '基础资料', description: '只取角色图' }, ...current.modes],
  }
  assert.deepEqual(dockModeActions(withLight), [batch, importAction])

  const noModes = { ...current, modes: [] }
  assert.deepEqual(dockModeActions(noModes), [batch, importAction])

  const installAction = {
    id: 'install',
    label: '下载全部资源',
    description: '从官方源一次下载完整资源，首次安装耗时较长；已有资源包时优先导入。',
    enabled: true,
  }
  const onDemandAction = {
    id: 'batch',
    label: '按需下载',
    description: '先挑剧情或角色，只下载本机缺少的素材；目录快照已能浏览章节与角色。',
    enabled: true,
  }
  assert.deepEqual(
    dockModeActions({ ...current, installed: false, state: 'not-installed' }),
    [onDemandAction, installAction, importAction],
  )
  assert.deepEqual(dockModeActions({ ...current, state: 'unsupported' }), [])
  assert.deepEqual(dockModeActions(null), [])

  const other = { ...current, id: 'sample' }
  assert.deepEqual(dockModeActions(other), [batch])
})

test('dockModeActions:三款游戏都有导入资源包入口,其他游戏不提供', () => {
  const dotabyss = {
    id: 'dotabyss', installed: true, state: 'current', applyable: false, modes: [],
  }
  assert.deepEqual(dockModeActions(dotabyss).map((mode) => mode.id), ['batch', 'import'])
  assert.equal(dockModeActions(dotabyss)[1].label, '导入资源包')

  const available = {
    ...dotabyss,
    state: 'available',
    applyable: true,
    modes: [{ id: 'light', label: '基础资料' }, { id: 'full', label: '完整资源' }],
  }
  assert.deepEqual(dockModeActions(available).map((mode) => mode.id), ['full', 'import'])
  assert.deepEqual(
    dockModeActions({ ...available, modes: [{ id: 'light', label: '基础资料' }] }).map((mode) => mode.id),
    ['import'],
    '只有基础资料时不再给手动入口',
  )
  assert.deepEqual(
    dockModeActions({ ...dotabyss, installed: false }).map((mode) => mode.id),
    ['batch', 'install', 'import'],
    '未安装时先给按需下载，再给完整下载与导入',
  )

  for (const id of ['tskx', 'aoharu']) {
    assert.deepEqual(
      dockModeActions({ ...dotabyss, id, installed: false }).map((mode) => mode.id),
      ['batch', 'install', 'import'],
      id + ' 未安装时也能按需下载或直接开始完整下载',
    )
    assert.deepEqual(
      dockModeActions({ ...dotabyss, id }).map((mode) => mode.id),
      ['batch', 'import'],
      id + ' 已安装时保留批量下载与导入',
    )
  }

  assert.deepEqual(
    dockModeActions({ ...dotabyss, id: 'sample', installed: false }).map((mode) => mode.id),
    ['batch', 'install'],
    '不在导入名单里的游戏也能从游戏页按需或完整下载',
  )
})

test('下载全部资源:走应用安装接口,完成后回读游戏状态', () => {
  const js = readFileSync(new URL('../../viewer/app/core/game-update-dock.js', import.meta.url), 'utf8')
  assert.match(js, /"\/api\/apps\/" \+ encodeURIComponent\(gameId\) \+ "\/install"/u)
  assert.match(js, /startInstallWatch\(taskId\)/u)
  assert.match(js, /checkInstallTask\(\)/u)
  assert.match(js, /游戏资源已下载完成，正在刷新页面状态/u)
  assert.match(js, /void loadGames\(true\)/u)
  assert.match(js, /安装进行中/u)
  assert.match(js, /task\.scope\.action === "install"/u)
  assert.match(js, /adoptInstallTask\(\)/u)
  assert.match(js, /资源下载已取消/u)
  assert.match(js, /state\.tasksLoaded = true[\s\S]{0,160}render\(\)/u)
  assert.match(js, /已有安装任务在运行/u)
  assert.doesNotMatch(js, /先在片库完成安装/u, '未安装提示不再把用户赶回片库')
  assert.match(js, /requestJSON\("\/api\/apps"\)/u)
  assert.match(js, /插件已安装，剧情与角色目录已经可用，素材还没下载/u)
  assert.match(js, /素材已有部分下载。继续用「按需下载」/u)
  assert.match(js, /mode\.id === "install" && appInstalled/u)
  assert.match(js, /estimateBytes/u)
  assert.match(js, /installableReason/u)
})

test('manifestRefreshNeeded:清单陈旧或没有清单版本时显示入口', () => {
  assert.equal(manifestRefreshNeeded({ manifestStale: true, canRefreshManifest: false }), true)
  assert.equal(manifestRefreshNeeded({ manifestStale: false, canRefreshManifest: true, manifestVersion: '' }), true)
  assert.equal(manifestRefreshNeeded({ manifestStale: false, canRefreshManifest: true, manifestVersion: '1.0.0' }), false)
  assert.equal(manifestRefreshNeeded({ manifestStale: false, canRefreshManifest: false, manifestVersion: '' }), false)
  assert.equal(manifestRefreshNeeded(null), false)
})

test('waitingForBackgroundCheck:后台检查未出结果时等待,不误报缺少信息', () => {
  assert.equal(waitingForBackgroundCheck({ busy: true, games: [] }, null), true)
  assert.equal(waitingForBackgroundCheck({ busy: true }, { id: 'tskx' }), false)
  assert.equal(waitingForBackgroundCheck({ busy: false, games: [] }, null), false)
  assert.equal(waitingForBackgroundCheck({ games: [] }, null), false)
  assert.equal(waitingForBackgroundCheck(null, null), false)
})

test('versionSummary:当前到最新、相同版本与缺版本', () => {
  assert.equal(versionSummary({ currentVersion: '0.1.0', latestVersion: '0.2.0' }), '0.1.0 → 0.2.0')
  assert.equal(versionSummary({ currentVersion: '0.2.0', latestVersion: '0.2.0' }), '0.2.0')
  assert.equal(versionSummary({ currentVersion: '', latestVersion: '0.2.0' }), '最新 0.2.0')
  assert.equal(versionSummary({ currentVersion: '0.2.0', latestVersion: '' }), '0.2.0')
  assert.equal(versionSummary({}), '')
  assert.equal(versionSummary(null), '')
})

test('filterGameTasks:只留本游戏任务,坏输入返回空数组', () => {
  const tasks = [
    { id: 'a', game: 'tskx', state: 'running' },
    { id: 'b', game: 'aoharu', state: 'running' },
    null,
    'bad',
    { id: 'c', game: 'tskx', state: 'done' },
    { id: 'd', state: 'pending' },
  ]
  assert.deepEqual(filterGameTasks(tasks, 'tskx').map((task) => task.id), ['a', 'c'])
  assert.deepEqual(filterGameTasks(tasks, 'aoharu').map((task) => task.id), ['b'])
  assert.deepEqual(filterGameTasks(tasks, 'dotabyss'), [])
  assert.deepEqual(filterGameTasks(null, 'tskx'), [])
  assert.deepEqual(filterGameTasks(tasks, ''), [])
})

test('taskPercent:真实百分比与字节兜底,文件计数不折算整条进度', () => {
  assert.equal(taskPercent({ percent: 42.4 }), 42)
  assert.equal(taskPercent({ percent: -5 }), 0)
  assert.equal(taskPercent({ percent: 150 }), 100)
  assert.equal(taskPercent({ bytesDone: 512, bytesTotal: 1024 }), 50)
  assert.equal(taskPercent({ done: 1, total: 3 }), null)
  assert.equal(taskPercent({ total: 0, done: 5 }), null)
  assert.equal(taskPercent({ total: -1, done: 5 }), null)
  assert.equal(taskPercent({}), null)
  assert.equal(taskPercent(null), null)
})

test('taskProgressText:百分比与字节,只有文件计数时显示等待进度', () => {
  assert.equal(
    taskProgressText({ progress: { percent: 42, bytesDone: 1048576, bytesTotal: 10485760 } }),
    '42% · 已下载 1 MB / 10 MB',
  )
  assert.equal(taskProgressText({ progress: { percent: 7 } }), '7%')
  assert.equal(
    taskProgressText({ progress: { bytesDone: 1572864, bytesTotal: 3145728 } }),
    '50% · 已下载 1.5 MB / 3 MB',
  )
  assert.equal(taskProgressText({ progress: { done: 5, total: 10 } }), '等待进度')
  assert.equal(taskProgressText({ progress: {} }), '等待进度')
  assert.equal(taskProgressText({}), '等待进度')
  assert.equal(taskProgressText(null), '等待进度')
  assert.equal(
    taskProgressText({
      scope: { action: 'import' },
      progress: { percent: 42, bytesDone: 1048576, bytesTotal: 10485760 },
    }),
    '42% · 已复制 1 MB / 10 MB',
  )
})

test('任务入口:TSKX 和其他游戏都分派到已提供的页面任务抽屉', () => {
  const js = readFileSync(new URL('../../viewer/app/core/game-update-dock.js', import.meta.url), 'utf8')
  const openTasks = js.slice(js.indexOf('function openTasks'), js.indexOf('function startBadgeWindow'))
  const declaration = openTasks.match(/function openTasks\(\) \{[\s\S]*?\n  \}/u)?.[0]
  assert.ok(declaration, '找到 openTasks 实现')
  assert.doesNotMatch(openTasks, /gameId\s*!==?\s*["']tskx/u, 'TSKX 不再绕过页面任务抽屉')

  for (const gameId of ['tskx', 'aoharu', 'dotabyss']) {
    const calls = []
    const state = { tasks: [{ id: gameId }] }
    const openPanel = () => calls.push('dock-panel')
    const onTasks = (tasks) => calls.push(tasks)
    const open = runInNewContext(`(${declaration})`, { gameId, onTasks, openPanel, state })
    open()
    assert.deepEqual(calls, [[{ id: gameId }]], gameId + ' 应把任务快照交给页面回调')
  }

  assert.match(openTasks, /onTasks\(state\.tasks\.slice\(\)\)/u)
  assert.match(js, /if \(typeof onTasks === "function"\) \{/u)
  assert.match(js, /openPanel\(\)/u, '没有页面回调时仍保留 dock 面板')
  assert.doesNotMatch(js, /tskxUpdateSummary|gud-task-summary/u, 'TSKX 摘要逻辑不留在 dock')
})

test('任务标题与状态文案:更新范围、清单刷新与未知状态', () => {
  assert.equal(
    dockTaskLabel({ game: 'tskx', scope: { action: 'update', update_mode: 'full' } }),
    '资源更新 · 完整资源',
  )
  assert.equal(dockTaskLabel({ scope: { action: 'update', update_mode: 'full' } }), '资源更新 · 完整资源')
  assert.equal(dockTaskLabel({ scope: { action: 'update', update_mode: 'light' } }), '资源更新 · 基础资料')
  assert.equal(
    dockTaskLabel({ game: 'aoharu', scope: { action: 'update', update_mode: 'full' } }),
    '资源更新 · 完整资源',
  )
  assert.equal(dockTaskLabel({ scope: { action: 'refresh_index' } }), '更新下载清单')
  assert.equal(dockTaskLabel({ scope: { action: 'install' } }), '下载全部资源')
  assert.equal(dockTaskLabel({ scope: { action: 'import' } }), '导入资源包')
  assert.equal(dockTaskLabel({ scope: { kinds: ['voice'] } }), '范围 类型 voice')
  assert.equal(dockTaskLabel(null), '资源任务')

  assert.equal(dockTaskStateText('pending'), '等待中')
  assert.equal(dockTaskStateText('running'), '进行中')
  assert.equal(dockTaskStateText('done'), '已完成')
  assert.equal(dockTaskStateText('failed'), '失败')
  assert.equal(dockTaskStateText('cancelled'), '已取消')
  assert.equal(dockTaskStateText('weird'), 'weird')
  assert.equal(dockTaskStateText(''), '未知')
})

test('manifestTaskOutcome:等待/进行中算活动,三种终态分开', () => {
  assert.equal(manifestTaskOutcome({ state: 'pending' }), 'active')
  assert.equal(manifestTaskOutcome({ state: 'running' }), 'active')
  assert.equal(manifestTaskOutcome({ state: 'done' }), 'done')
  assert.equal(manifestTaskOutcome({ state: 'failed' }), 'failed')
  assert.equal(manifestTaskOutcome({ state: 'cancelled' }), 'failed')
  assert.equal(manifestTaskOutcome({ state: 'weird' }), null)
  assert.equal(manifestTaskOutcome(null), null)
})

test('sortDockTasks:进行中与失败排在终态之前,同组保持原顺序', () => {
  const tasks = [
    { id: 'done', state: 'done' },
    { id: 'failed', state: 'failed' },
    { id: 'running', state: 'running' },
    { id: 'pending', state: 'pending' },
    { id: 'cancelled', state: 'cancelled' },
  ]
  assert.deepEqual(sortDockTasks(tasks).map((task) => task.id), [
    'running', 'pending', 'failed', 'done', 'cancelled',
  ])
  assert.deepEqual(sortDockTasks(null), [])
})

test('canRetryUpdate:只允许本游戏失败的更新任务重试', () => {
  const game = { id: 'tskx' }
  const failedUpdate = { id: 'a', game: 'tskx', state: 'failed', scope: { action: 'update' } }
  assert.equal(canRetryUpdate(game, failedUpdate), true)
  assert.equal(canRetryUpdate(game, { ...failedUpdate, state: 'running' }), false)
  assert.equal(canRetryUpdate(game, { ...failedUpdate, game: 'aoharu' }), false)
  assert.equal(canRetryUpdate(game, { ...failedUpdate, scope: { action: 'refresh_index' } }), false)
  assert.equal(canRetryUpdate(game, { ...failedUpdate, scope: { action: 'import' } }), false)
  assert.equal(canRetryUpdate(game, { ...failedUpdate, scope: null }), false)
  assert.equal(canRetryUpdate(game, { ...failedUpdate, scope: undefined }), false)
  assert.equal(canRetryUpdate(null, failedUpdate), false)
  assert.equal(canRetryUpdate({}, failedUpdate), false)
  assert.equal(canRetryUpdate(game, null), false)
})

test('retryPayload:深拷贝原范围并使用目标游戏 id', () => {
  const scope = {
    action: 'update',
    update_mode: 'full',
    selection: { characters: ['yui'], categories: ['story'] },
    game: 'old-game',
  }
  const task = { game: 'tskx', scope }
  const payload = retryPayload('aoharu', task)

  assert.deepEqual(payload, {
    game: 'aoharu',
    action: 'update',
    update_mode: 'full',
    selection: { characters: ['yui'], categories: ['story'] },
  })
  assert.equal(Object.keys(payload).filter((key) => key === 'game').length, 1)
  assert.notEqual(payload.selection, scope.selection)
  assert.notEqual(payload.selection.characters, scope.selection.characters)
  payload.selection.characters.push('new')
  assert.deepEqual(scope.selection.characters, ['yui'])
  assert.equal(scope.game, 'old-game')
  assert.equal(retryPayload('', task), null)
  assert.equal(retryPayload('tskx', null), null)
  assert.equal(retryPayload('tskx', { scope: null }), null)
  assert.equal(retryPayload('tskx', { scope: [] }), null)

  const js = readFileSync(new URL('../../viewer/app/core/game-update-dock.js', import.meta.url), 'utf8')
  assert.match(js, /node\("button", "gud-task-btn", "重试"\)/u)
  assert.match(js, /requestJSON\("\/api\/tasks", \{ method: "POST", body: JSON\.stringify\(payload\) \}\)/u)
  assert.match(js, /setPanelStatus\("已重新提交更新任务。", "ok"\)/u)
  assert.doesNotMatch(js, /canOfferRollback|rollbackBusy|rollbackTaskId|rollbackTimer|armRollback|clearRollbackArm|rollbackGame/u)
  assert.doesNotMatch(js, /\/api\/update\/games\/.*\/rollback/u)
})

test('远程或未确认会话不挂载更新坞', (t) => {
  globalThis.document = { createElement() { assert.fail('不应渲染管理控件') } }
  t.after(() => { delete globalThis.document })
  const container = { appendChild() { assert.fail('不应创建更新坞') } }
  for (const local of [false, undefined, null, 'true']) {
    assert.equal(mountGameUpdateDock({ game: 'tskx', container, local }), null)
  }
})

test('坞的强制回读只在清单任务结束时调用,不在 2 秒轮询里', () => {
  const js = readFileSync(new URL('../../viewer/app/core/game-update-dock.js', import.meta.url), 'utf8')
  const poll = js.slice(js.indexOf('function startPanelPoll'))
  assert.ok(poll.length > 0)
  const panelPollBody = poll.slice(0, poll.indexOf('function stopPanelPoll'))
  assert.doesNotMatch(panelPollBody, /loadGames\(true\)/u)

  const finish = js.slice(js.indexOf('async function finishManifestWatch'))
  assert.match(finish.slice(0, finish.indexOf('function startManifestWatch')), /loadGames\(true\)/u)
})

test('坞:批量按钮交给 onBatch,没有回调才回退 applyMode;更新成功后直接打开任务', () => {
  const js = readFileSync(new URL('../../viewer/app/core/game-update-dock.js', import.meta.url), 'utf8')

  assert.match(js, /onBatch\?: Function/u)
  assert.match(js, /onImport\?: Function/u)
  assert.match(js, /mountGameUpdateDock\(\{ game, container, onTasks, onBatch, onImport, local \} = \{\}\)/u)
  assert.match(js, /if \(mode\.id === "batch"\) \{/u)
  assert.match(js, /typeof onBatch === "function"\) onBatch\(\)/u)
  assert.match(js, /else void applyMode\(mode\)/u)
  assert.match(js, /if \(mode\.id === "import"\) \{/u)
  assert.match(js, /typeof onImport === "function"\) onImport\(\)/u)

  const apply = js.slice(js.indexOf('async function applyMode'), js.indexOf('async function refreshManifest'))
  assert.match(apply, /await loadTasks\(\)/u)
  assert.match(apply, /openTasks\(\)/u)
})

test('坞控制器:只暴露约定方法,getGame 返回当前游戏或 null', () => {
  const js = readFileSync(new URL('../../viewer/app/core/game-update-dock.js', import.meta.url), 'utf8')
  const controller = js.slice(js.lastIndexOf('return {'))
  assert.match(controller, /getGame: \(\) => \(state\.game \? \{ \.\.\.state\.game \} : null\)/u)
  assert.doesNotMatch(controller, /reload/u)
  const methods = [...controller.matchAll(/^ {4}([A-Za-z_$][\w$]*):/gmu)].map((match) => match[1]).sort()
  assert.deepEqual(methods, ['close', 'destroy', 'getGame', 'refresh', 'refreshTasks', 'setTasks'])
  // openTasks 是简写属性,单独确认存在。
  assert.match(controller, /^ {4}openTasks,$/mu)
})
