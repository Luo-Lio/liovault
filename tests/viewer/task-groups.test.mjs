import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import {
  UNKNOWN_GAME, groupTasks, isActiveTask, scopeSummary,
} from '../../viewer/app/core/task-groups.js'

const nameOf = (id) => ({ tskx: '闪耀星骑士', aoharu: '青春女友' }[id] || id)

test('空输入:非数组、空数组与坏条目都返回空分组,不抛异常', () => {
  assert.deepEqual(groupTasks([]), [])
  assert.deepEqual(groupTasks(null), [])
  assert.deepEqual(groupTasks(undefined), [])
  assert.deepEqual(groupTasks([null, undefined, 'bad', 1]), [])
})

test('全进行中:按首次出现顺序分组,组内保持输入顺序,终态为空', () => {
  const tasks = [
    { id: 'a1', game: 'tskx', state: 'running' },
    { id: 'a2', game: 'aoharu', state: 'pending' },
    { id: 'a3', game: 'tskx', state: 'pending' },
  ]
  const groups = groupTasks(tasks, { nameOf })
  assert.deepEqual(groups.map((group) => group.game), ['tskx', 'aoharu'])
  assert.equal(groups[0].name, '闪耀星骑士')
  assert.deepEqual(groups[0].active.map((task) => task.id), ['a1', 'a3'])
  assert.deepEqual(groups[0].terminal, [])
  assert.deepEqual(groups[1].active.map((task) => task.id), ['a2'])
})

test('混合:有进行中任务的分组整体前移,组内先进行中再终态', () => {
  const tasks = [
    { id: 'done-ao', game: 'aoharu', state: 'done', ended_at: '2026-11-10T01:00:00Z' },
    { id: 'run-sk', game: 'tskx', state: 'running', started_at: '2026-11-10T02:00:00Z' },
    { id: 'done-sk', game: 'tskx', state: 'done', ended_at: '2026-11-10T03:00:00Z' },
    { id: 'fail-ao', game: 'aoharu', state: 'failed', ended_at: '2026-11-10T04:00:00Z', error: '网络中断' },
  ]
  const groups = groupTasks(tasks, { nameOf })
  assert.deepEqual(groups.map((group) => group.game), ['tskx', 'aoharu'])
  assert.deepEqual(groups[0].active.map((task) => task.id), ['run-sk'])
  assert.deepEqual(groups[0].terminal.map((task) => task.id), ['done-sk'])
  assert.deepEqual(groups[1].active, [])
  // 终态组内仍是输入顺序,不按时间重排。
  assert.deepEqual(groups[1].terminal.map((task) => task.id), ['done-ao', 'fail-ao'])
})

test('终态裁剪:每组只留最近 5 条,按 ended_at/started_at 倒序挑选后恢复输入顺序', () => {
  const tasks = [
    { id: 'e1', game: 'tskx', state: 'done', ended_at: '2026-11-03T00:00:00Z' },
    { id: 'e2', game: 'tskx', state: 'done', ended_at: '2026-11-07T00:00:00Z' },
    { id: 'e3', game: 'tskx', state: 'done', ended_at: '2026-11-01T00:00:00Z' },
    { id: 'e4', game: 'tskx', state: 'done', ended_at: '2026-11-06T00:00:00Z' },
    { id: 'e5', game: 'tskx', state: 'done', ended_at: '2026-11-05T00:00:00Z' },
    { id: 'e6', game: 'tskx', state: 'done', ended_at: '2026-11-02T00:00:00Z' },
    { id: 'e7', game: 'tskx', state: 'done', ended_at: '2026-11-04T00:00:00Z' },
  ]
  const group = groupTasks(tasks)[0]
  // 最近五条是 e2/e4/e5/e7/e1,展示时回到输入顺序。
  assert.deepEqual(group.terminal.map((task) => task.id), ['e1', 'e2', 'e4', 'e5', 'e7'])
})

test('终态排序:缺 ended_at 时用 started_at 兜底,坏时间排最后', () => {
  const tasks = [
    { id: 'a', game: 'tskx', state: 'done', started_at: '2026-11-01T00:00:00Z' },
    { id: 'b', game: 'tskx', state: 'done', ended_at: '2026-11-03T00:00:00Z' },
    { id: 'c', game: 'tskx', state: 'done' },
    { id: 'd', game: 'tskx', state: 'done', started_at: '2026-11-02T00:00:00Z' },
  ]
  assert.deepEqual(
    groupTasks(tasks, { terminalLimit: 2 })[0].terminal.map((task) => task.id),
    ['b', 'd'],
  )
})

test('终态裁剪:不足 5 条全保留,terminalLimit 可收紧或清零', () => {  const tasks = [
    { id: 't1', game: 'tskx', state: 'done', ended_at: '2026-11-01T00:00:00Z' },
    { id: 't2', game: 'tskx', state: 'failed', ended_at: '2026-11-02T00:00:00Z' },
    { id: 't3', game: 'tskx', state: 'cancelled', ended_at: '2026-11-03T00:00:00Z' },
  ]
  assert.deepEqual(groupTasks(tasks)[0].terminal.map((task) => task.id), ['t1', 't2', 't3'])
  assert.deepEqual(
    groupTasks(tasks, { terminalLimit: 2 })[0].terminal.map((task) => task.id),
    ['t2', 't3'],
  )
  assert.deepEqual(groupTasks(tasks, { terminalLimit: 0 })[0].terminal, [])
  // 非法上限回落到默认 5,不静默清空。
  assert.deepEqual(groupTasks(tasks, { terminalLimit: 'bad' })[0].terminal.length, 3)
})

test('缺 game:null、空串与空白都归到未知游戏,进行中仍优先', () => {
  const tasks = [
    { id: 'x1', state: 'running' },
    { id: 'x2', game: null, state: 'done', ended_at: '2026-11-10T01:00:00Z' },
    { id: 'x3', game: '   ', state: 'failed', ended_at: '2026-11-10T02:00:00Z' },
  ]
  const groups = groupTasks(tasks)
  assert.equal(groups.length, 1)
  assert.equal(groups[0].game, UNKNOWN_GAME)
  assert.equal(groups[0].name, UNKNOWN_GAME)
  assert.deepEqual(groups[0].active.map((task) => task.id), ['x1'])
  assert.deepEqual(groups[0].terminal.map((task) => task.id), ['x2', 'x3'])
})

test('显示名:nameOf 返回值优先,空返回值与缺省都回落到游戏 id', () => {
  const tasks = [{ id: 't1', game: 'mystery', state: 'done', ended_at: '2026-11-10T01:00:00Z' }]
  assert.equal(groupTasks(tasks, { nameOf: () => '神秘游戏' })[0].name, '神秘游戏')
  assert.equal(groupTasks(tasks, { nameOf: () => '' })[0].name, 'mystery')
  assert.equal(groupTasks(tasks)[0].name, 'mystery')
})

test('isActiveTask:只认 pending/running,空值与终态一律 false', () => {
  for (const state of ['pending', 'running']) assert.equal(isActiveTask({ state }), true)
  for (const state of ['done', 'failed', 'cancelled', 'weird', '']) {
    assert.equal(isActiveTask({ state }), false)
  }
  assert.equal(isActiveTask(null), false)
  assert.equal(isActiveTask(undefined), false)
  assert.equal(isActiveTask('running'), false)
})

test('scopeSummary:章节/角色/分组/分区/类型/前缀按上限截断,空值返回空串', () => {
  assert.equal(scopeSummary(null), '')
  assert.equal(scopeSummary(''), '')
  assert.equal(scopeSummary({}), '')
  assert.equal(scopeSummary({ chapter: [] }), '')

  assert.equal(scopeSummary({ chapter: '1001001' }), '范围 章节 1001001')
  assert.equal(scopeSummary({ chapters: ['1001001', '1001002', '1001003'] }), '范围 章节 1001001、1001002+1')
  assert.equal(scopeSummary({ chara: ['1001001', '1001002'] }), '范围 角色 1001001、1001002')
  assert.equal(scopeSummary({ kind: ['a', 'b', 'c', 'd'] }), '范围 类型 a、b、c+1')
  assert.equal(scopeSummary({ prefix: ['a', 'b', 'c'] }), '范围 前缀 3 个')
  assert.equal(
    scopeSummary({ chapter: 'c1', chara: ['x', 'y'], prefix: 'p', groups: 'g1' }),
    '范围 章节 c1 · 角色 x、y · 分组 g1 · 前缀 1 个',
  )
  // 空项被过滤,不产生多余分隔符。
  assert.equal(scopeSummary({ chapter: ['', null, 'c1'] }), '范围 章节 c1')
})

test('页面:home.js 以 module 加载,连接控制并入设置抽屉,抽屉按组渲染并显示失败原因', () => {
  const html = readFileSync(new URL('../../viewer/index.html', import.meta.url), 'utf8')
  const js = readFileSync(new URL('../../viewer/app/home.js', import.meta.url), 'utf8')
  const css = readFileSync(new URL('../../viewer/app/home.css', import.meta.url), 'utf8')

  const scripts = html.match(/<script\b[^>]*>/gu) || []
  assert.equal(scripts.length, 2, '页面只有 R18 前置脚本与 home.js 两个脚本标签')
  /* R18 前置脚本必须早于样式表,避免首屏先闪出未遮罩的封面。 */
  assert.match(scripts[0], /src="\.\/app\/core\/r18-early\.js"/u)
  assert.doesNotMatch(scripts[0], /type="module"/u)
  assert.match(scripts[1], /type="module"/u)
  assert.match(scripts[1], /src="\.\/app\/home\.js"/u)
  assert.ok(html.indexOf(scripts[0]) < html.indexOf('<link rel="stylesheet"'),
    'R18 前置脚本应位于样式表之前')
  assert.doesNotMatch(html, /\son[a-z]+\s*=/iu, '不应存在内联事件处理器')

  // 独立控制面板的入口已移除；访问密码、配对码与设备管理都在设置「连接」里。
  assert.doesNotMatch(html, /href="\/panel"/u)
  assert.doesNotMatch(html, /打开控制面板/u)
  assert.match(html, /id="settingsPasswordForm"/u)
  assert.match(html, /id="settingsPairingCreate"/u)
  assert.match(html, /id="settingsDeviceList"/u)
  assert.match(js, /createConnectionSettings/u)
  assert.match(css, /\.conn-grid\s*\{/u)
  assert.match(css, /\.scrim\.is-blur\s*\{/u)

  assert.match(js, /from "\.\/core\/task-groups\.js"/u)
  assert.match(js, /groupTasks\(all, \{ nameOf: taskGameName \}\)/u)
  assert.match(js, /task-error/u)
  assert.doesNotMatch(js, /renderTasks\(tasks\.filter\(isActiveTask\)\)/u)
  assert.match(css, /\.task-group\s*\{/u)
  assert.match(css, /\.task-error\s*\{/u)
})

test('页面:下载任务抽屉带并发设置,读写 /api/settings 的 downloadWorkers', () => {
  const html = readFileSync(new URL('../../viewer/index.html', import.meta.url), 'utf8')
  const js = readFileSync(new URL('../../viewer/app/home.js', import.meta.url), 'utf8')
  const css = readFileSync(new URL('../../viewer/app/home.css', import.meta.url), 'utf8')

  assert.match(html, /id="tasksWorkers"[^>]*type="number"[^>]*min="1"[^>]*max="32"/u)
  assert.match(html, /id="tasksWorkersSave"/u)
  assert.match(html, /id="tasksRetention"/u)

  // 打开抽屉时读当前值,保存时只提交 downloadWorkers 一个键。
  assert.match(js, /function loadSettingsForms\(\)/u)
  assert.match(js, /loadTasks\(\);\r?\n\s*loadSettingsForms\(\);/u)
  assert.match(js, /saveSettings\(\{ downloadWorkers: workers \}/u)
  assert.match(js, /JSON\.stringify\(patch\)/u)
  // 同源默认带 cookie,远程已认证设备才能保存;不显式 omit。
  assert.doesNotMatch(js, /credentials: "omit"/u)

  assert.match(css, /\.tasks-config\s*\{/u)
})
