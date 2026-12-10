import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import {
  IMPORT_CATEGORIES, IMPORT_PROFILES, IMPORT_STORY_GROUPS, IMPORT_UI_GROUP,
  createResourceImport, importSelection, importSummary, profileFor, readSessionLocal,
} from '../../viewer/app/core/resource-import.js'

test('IMPORT_CATEGORIES:与 DOTABYSS 批量下载同一套四分类,仅 R18 挂在剧情下', () => {
  assert.deepEqual(IMPORT_CATEGORIES.map((item) => item.id), [
    'sprites', 'voice', 'story', 'r18',
  ])
  assert.equal(IMPORT_CATEGORIES.find((item) => item.id === 'r18').parent, 'story')
  assert.equal(IMPORT_CATEGORIES.find((item) => item.id === 'story').parent, undefined)
  assert.equal(
    IMPORT_CATEGORIES.find((item) => item.id === 'story').description,
    '角色剧情及其引用素材（含日常与 R18）',
  )
  assert.equal(
    IMPORT_CATEGORIES.find((item) => item.id === 'r18').description,
    '只取角色剧情中的 R18 部分',
  )
})

test('IMPORT_STORY_GROUPS:主线在前、支线在后,界面素材独立成组', () => {
  assert.deepEqual(IMPORT_STORY_GROUPS.map((group) => group.id), ['main', 'side'])
  assert.deepEqual(IMPORT_STORY_GROUPS.map((group) => group.label), ['主线剧情', '支线剧情'])
  assert.deepEqual(IMPORT_UI_GROUP, {
    id: 'ui', label: '界面素材', description: '剧情窗口与界面',
  })
})

test('IMPORT_PROFILES:每款游戏一套分类与分组,未列出的游戏按 DOTABYSS', () => {
  const dotabyss = profileFor('dotabyss')
  assert.deepEqual(dotabyss.categories.map((item) => item.id), [
    'sprites', 'voice', 'story', 'r18',
  ])
  assert.deepEqual(dotabyss.storyGroups.map((group) => group.id), ['main', 'side'])
  assert.equal(dotabyss.ui, true)

  const tskx = profileFor('tskx')
  assert.deepEqual(tskx.categories.map((item) => item.id), ['sprites', 'voice', 'story'])
  assert.ok(!tskx.categories.some((item) => item.id === 'r18'), 'TSKX 不提供仅 R18')
  assert.deepEqual(tskx.storyGroups.map((group) => group.id), ['main', 'event'])
  assert.deepEqual(tskx.storyGroups.map((group) => group.label), ['主线剧情', '活动剧情'])
  assert.equal(tskx.ui, false)

  const aoharu = profileFor('aoharu')
  assert.deepEqual(aoharu.categories.map((item) => item.id), ['story', 'card', 'photo'])
  assert.deepEqual(aoharu.categories.map((item) => item.label), ['剧情', '卡片', '剧照'])
  assert.deepEqual(aoharu.storyGroups, [])
  assert.equal(aoharu.ui, false)

  assert.equal(profileFor('unknown'), IMPORT_PROFILES.dotabyss)
  assert.equal(profileFor(), IMPORT_PROFILES.dotabyss)
})

test('importSelection:只保留已知分类,重复角色合并分类,分组按主线支线排序', () => {
  assert.deepEqual(importSelection([
    { id: 'c1', categories: ['voice', 'nope', 'voice'] },
    { id: 'c1', categories: ['story'] },
    null,
    { id: '', categories: ['voice'] },
    { id: 'c2', categories: [] },
  ], { side: true, main: true, ui: true, unknown: true }), {
    characters: [
      { id: 'c1', categories: ['voice', 'story'] },
    ],
    story_groups: ['main', 'side'],
    ui: true,
  })
})

test('importSelection:空选择与缺省分组保持空数组与 false', () => {
  assert.deepEqual(importSelection(null, undefined), {
    characters: [], story_groups: [], ui: false,
  })
  assert.deepEqual(importSelection([], { main: 'yes', ui: 1 }), {
    characters: [], story_groups: [], ui: false,
  })
  assert.deepEqual(importSelection([], { side: true }), {
    characters: [], story_groups: ['side'], ui: false,
  })
})

test('importSelection:TSKX 过滤仅 R18,分组只认主线与活动', () => {
  assert.deepEqual(importSelection([
    { id: 'u1', categories: ['sprites', 'r18', 'story'] },
    { id: 'u2', categories: ['voice', 'card'] },
  ], { main: true, side: true, event: true, ui: true }, 'tskx'), {
    characters: [
      { id: 'u1', categories: ['sprites', 'story'] },
      { id: 'u2', categories: ['voice'] },
    ],
    story_groups: ['main', 'event'],
    ui: false,
  })
})

test('importSelection:Aoharu 只认剧情、卡片与剧照,不产生分组与界面素材', () => {
  assert.deepEqual(importSelection([
    { id: 'yui', categories: ['card', 'photo'] },
    { id: 'rio', categories: ['story', 'sprites'] },
  ], { main: true, ui: true }, 'aoharu'), {
    characters: [
      { id: 'yui', categories: ['card', 'photo'] },
      { id: 'rio', categories: ['story'] },
    ],
    story_groups: [],
    ui: false,
  })
})

test('importSummary:按分类统计人数,分组返回标签列表', () => {
  const summary = importSummary([
    { id: 'c1', categories: ['sprites', 'story'] },
    { id: 'c2', categories: ['voice', 'story'] },
    { id: 'c1', categories: ['voice'] },
  ], { main: true, side: true, ui: true })
  assert.equal(summary.characters, 2)
  assert.deepEqual(summary.storyGroups, [
    { id: 'main', label: '主线剧情' },
    { id: 'side', label: '支线剧情' },
  ])
  assert.deepEqual(summary.groupLabels, ['主线剧情', '支线剧情', '界面素材'])
  assert.equal(summary.ui, true)
  assert.deepEqual(summary.categories, [
    { id: 'sprites', label: '立绘', characters: 1 },
    { id: 'voice', label: '语音', characters: 2 },
    { id: 'story', label: '剧情', characters: 2 },
    { id: 'r18', label: '仅 R18', characters: 0 },
  ])
})

test('importSummary:空选择返回四个零计数与空分组', () => {
  const summary = importSummary([], undefined)
  assert.equal(summary.characters, 0)
  assert.deepEqual(summary.storyGroups, [])
  assert.deepEqual(summary.groupLabels, [])
  assert.equal(summary.ui, false)
  assert.equal(summary.categories.length, 4)
  assert.ok(summary.categories.every((item) => item.characters === 0))
})

test('importSummary:只勾分组时也能汇总出标签', () => {
  const summary = importSummary([], { main: true })
  assert.equal(summary.characters, 0)
  assert.deepEqual(summary.groupLabels, ['主线剧情'])
})

test('importSummary:TSKX 只汇总三类,分组标签按主线与活动', () => {
  const summary = importSummary([
    { id: 'u1', categories: ['sprites', 'story'] },
    { id: 'u2', categories: ['voice'] },
  ], { event: true, main: true }, 'tskx')
  assert.equal(summary.characters, 2)
  assert.deepEqual(summary.storyGroups, [
    { id: 'main', label: '主线剧情' },
    { id: 'event', label: '活动剧情' },
  ])
  assert.deepEqual(summary.groupLabels, ['主线剧情', '活动剧情'])
  assert.equal(summary.ui, false)
  assert.deepEqual(summary.categories, [
    { id: 'sprites', label: '立绘', characters: 1 },
    { id: 'voice', label: '语音', characters: 1 },
    { id: 'story', label: '剧情', characters: 1 },
  ])
})

test('importSummary:Aoharu 三类按角色计数,分组与界面素材为空', () => {
  const summary = importSummary([
    { id: 'yui', categories: ['card', 'photo', 'story'] },
    { id: 'yui', categories: ['card'] },
    { id: 'rio', categories: ['photo'] },
  ], { main: true, ui: true }, 'aoharu')
  assert.equal(summary.characters, 2)
  assert.deepEqual(summary.storyGroups, [])
  assert.deepEqual(summary.groupLabels, [])
  assert.equal(summary.ui, false)
  assert.deepEqual(summary.categories, [
    { id: 'story', label: '剧情', characters: 1 },
    { id: 'card', label: '卡片', characters: 1 },
    { id: 'photo', label: '剧照', characters: 2 },
  ])
})

test('createResourceImport:Node 环境没有 document 时返回 null', () => {
  assert.equal(createResourceImport({ game: 'dotabyss' }), null)
  assert.equal(createResourceImport({ game: 'tskx' }), null)
  assert.equal(createResourceImport({ game: 'aoharu' }), null)
  assert.equal(createResourceImport({ game: '', onPick: () => 'x' }), null)
})

test('会话判定只接受明确的 local:true，失败时保持只读', async () => {
  for (const session of [{ local: true }, { local: false }, {}, null, { local: 'true' }]) {
    const calls = []
    const local = await readSessionLocal(async (url, options) => {
      calls.push({ url, options })
      return { ok: true, json: async () => session }
    })
    assert.equal(local, session?.local === true)
    assert.equal(calls.length, 1)
    assert.equal(calls[0].url, '/api/session')
    assert.equal(calls[0].options.credentials, 'same-origin')
    assert.equal(calls[0].options.cache, 'no-store')
  }
  assert.equal(await readSessionLocal(async () => ({ ok: false })), false)
  assert.equal(await readSessionLocal(async () => { throw new Error('网络失败') }), false)
  assert.equal(await readSessionLocal(async () => ({ ok: true, json: async () => { throw new Error('无效 JSON') } })), false)
})

test('导入弹窗复用页面会话，远程不发送请求，本机可选包、扫描和提交', async (t) => {
  class Element extends EventTarget {
    children = []
    dataset = {}
    classList = new Set()
    hidden = false
    value = ''
    className = ''
    attributes = new Map()
    append(...elements) { this.children.push(...elements) }
    appendChild(element) { this.append(element); return element }
    setAttribute(name, value) { this.attributes.set(name, value) }
    removeAttribute(name) { this.attributes.delete(name) }
    focus() {}
  }
  function find(node, predicate) {
    return predicate(node) ? node : node.children.map((child) => find(child, predicate)).find(Boolean)
  }
  const body = new Element()
  body.classList.remove = body.classList.delete
  const activeElement = Object.assign(new Element(), { isConnected: true })
  const documentElement = { dataset: { remote: '1' } }
  const document = Object.assign(new EventTarget(), {
    body, activeElement, documentElement, createElement: () => new Element(),
  })
  globalThis.document = document
  globalThis.window = { setTimeout() {} }
  t.after(() => {
    delete globalThis.document
    delete globalThis.window
  })
  const requests = []
  const replies = {
    '/api/session': { local: false },
    '/api/import/pick': { path: 'D:\\archive' },
    '/api/import/scan': { path: 'D:\\archive', kind: 'directory', characters: [{ id: '1', name: '角色', categories: ['card'] }] },
    '/api/tasks': { id: 'import-1' },
  }
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    requests.push([url, options.body && JSON.parse(options.body)])
    return { ok: true, json: async () => replies[url], text: async () => JSON.stringify(replies[url]) }
  })
  const started = []
  const importer = createResourceImport({ game: 'aoharu', onStarted: (id) => started.push(id) })
  const [root] = body.children
  const byName = (name) => find(root, (element) => element.name === name)
  const byText = (text) => find(root, (element) => element.textContent === text)
  const click = (element) => element.dispatchEvent(new Event('click'))
  const flush = () => new Promise((resolve) => setImmediate(resolve))

  importer.open('D:\\archive')
  byName('package-path').value = 'D:\\archive'
  click(byText('扫描资源包'))
  click(byText('选择 ZIP…'))
  click(byText('开始导入'))
  await flush()
  assert.equal(root.hidden, true)
  assert.equal(activeElement.hidden, false)
  assert.deepEqual(requests, [])

  documentElement.dataset.remote = '0'
  importer.open()
  assert.equal(root.hidden, false, '已有本机会话时同步打开')
  click(byText('选择文件夹…'))
  await flush()
  const card = byName('ri-1-card')
  card.checked = true
  card.dispatchEvent(new Event('change'))
  const start = byText('开始导入')
  assert.equal(start.disabled, false)
  click(start)
  await flush()
  assert.deepEqual(requests.map(([url]) => url), ['/api/import/pick', '/api/import/scan', '/api/tasks'])
  assert.equal(requests[2][1].package_path, 'D:\\archive')
  assert.deepEqual(started, ['import-1'])
  assert.equal(root.hidden, true)

  delete documentElement.dataset.remote
  importer.open()
  importer.open()
  await flush()
  assert.equal(root.hidden, true)
  assert.deepEqual(requests.slice(3).map(([url]) => url), ['/api/session'])
})

const importSource = readFileSync(
  new URL('../../viewer/app/core/resource-import.js', import.meta.url), 'utf8',
)
const importStyle = readFileSync(
  new URL('../../viewer/app/core/resource-import.css', import.meta.url), 'utf8',
)

test('弹窗:路径区有本机选择按钮,选中后填路径并自动扫描', () => {
  assert.match(importSource, /requestJSON\('\/api\/import\/pick', \{ kind \}\)/u)
  assert.match(importSource, /'选择 ZIP…'/u)
  assert.match(importSource, /'选择文件夹…'/u)
  assert.match(importSource, /aria-label', '选择 ZIP 资源包文件'/u)
  assert.match(importSource, /aria-label', '选择已解压的资源包文件夹'/u)
  assert.match(importSource, /pathInput\.value = path/u)
  assert.match(importSource, /await readScan\(path\)/u)
  assert.match(importStyle, /\.ri-pick-row/u)
  assert.match(importStyle, /\.ri-pick,/u)
})

test('弹窗:路径占位符与扫描统计按游戏 profile 显示', () => {
  assert.match(importSource, /const profile = profileFor\(gameId\)/u)
  assert.match(importSource, /pathInput\.placeholder = 'D:\\\\下载\\\\' \+ gameId \+ '-full\.zip'/u)
  assert.match(importSource, /stats\.push\('卡片 ' \+ document\.catalog\.cards\)/u)
  assert.match(importSource, /stats\.push\('剧照 ' \+ document\.catalog\.photos\)/u)
})

test('弹窗:扫描后按 profile 渲染剧情分组与界面素材行', () => {
  assert.match(importSource, /for \(const group of storyGroups\)/u)
  assert.match(importSource, /document\.storyGroups/u)
  assert.match(importSource, /IMPORT_UI_GROUP\.description/u)
  assert.match(importSource, /'剧情分组与界面素材'/u)
  assert.match(importSource, /const unit = text\(item && item\.unit\) \|\| '段'/u)
  assert.match(importSource, /count \+ ' ' \+ unit/u)
  assert.match(importSource, /uiRow\.hidden = !hasUI/u)
  assert.match(importStyle, /\.ri-groups-list/u)
  assert.match(importStyle, /\.ri-groups \.ri-group/u)
})

test('弹窗:Aoharu 隐藏分组区,TSKX 不渲染界面素材行', () => {
  assert.match(importSource, /const hasGroups = storyGroups\.length > 0/u)
  assert.match(importSource, /groupBox\.hidden = !hasGroups && !showUi/u)
  assert.match(importSource, /const showUi = profile\.ui/u)
  assert.match(importSource, /if \(showUi\) groupList\.appendChild\(uiRow\)/u)
  assert.match(importSource, /const hasUI = showUi && document\.ui === true/u)
})

test('弹窗:仅 R18 作为剧情的子项渲染,汇总含分组与任务数', () => {
  assert.match(importSource, /orderCategories\(categories\)/u)
  assert.match(importSource, /category\.parent/u)
  assert.match(importSource, /batchdl-child-mark/u)
  assert.match(importSource, /summary\.characters \+ ' 个角色'/u)
  assert.match(importSource, /'共 1 个任务'/u)
  assert.match(importSource, /storyGroups\.some\(\(group\) => groups\[group\.id\]\)/u)
})

test('弹窗:提交选择按当前游戏过滤,不写死 dotabyss', () => {
  assert.match(importSource, /importSelection\(picks, groups, gameId\)/u)
  assert.match(importSource, /importSummary\(picks, groupState\(\), gameId\)/u)
  assert.match(importSource, /requestJSON\('\/api\/import\/scan', \{ game: gameId, path \}\)/u)
  assert.doesNotMatch(importSource, /createResourceImport\(\{\s*game: ['"]dotabyss['"]/u)
})

test('页面:主页保留导入入口并加载弹窗样式', () => {
  const homeHtml = readFileSync(new URL('../../viewer/index.html', import.meta.url), 'utf8')
  const homeJs = readFileSync(new URL('../../viewer/app/home.js', import.meta.url), 'utf8')
  assert.match(homeHtml, /href="\.\/app\/core\/resource-import\.css"/u)
  assert.match(homeHtml, /href="\.\/app\/core\/batch-download\.css"/u)
  assert.match(homeJs, /import \{ createResourceImport \} from "\.\/core\/resource-import\.js"/u)
  assert.match(homeJs, /var resourceImportDialogs = \{\}/u)
  assert.match(homeJs, /createResourceImport\(\{\s*game: gameId,/u)
  assert.match(homeJs, /if \(sessionIsLocal && IMPORT_GAMES\[app\.id\]\)/u)
  assert.match(homeJs, /openResourceImport\(app\.id\)/u)
  assert.match(homeJs, /导入资源包/u)
  assert.match(homeJs, /if \(isOpenable\(app\)\) \{[\s\S]*IMPORT_GAMES\[app\.id\][\s\S]*?openResourceImport\(app\.id\)/u)
})
