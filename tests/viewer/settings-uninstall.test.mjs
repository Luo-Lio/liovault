import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { runInNewContext } from 'node:vm'

const html = readFileSync(new URL('../../viewer/index.html', import.meta.url), 'utf8')
const js = readFileSync(new URL('../../viewer/app/home.js', import.meta.url), 'utf8')
const css = readFileSync(new URL('../../viewer/app/home.css', import.meta.url), 'utf8')

function sourceOf(name) {
  const source = js.match(new RegExp(`function ${name}\\([^]*?\\n  \\}`, 'u'))?.[0]
  assert.ok(source, `缺少函数 ${name}`)
  return source
}

function option() {
  return { value: '', textContent: '' }
}

function selectControl() {
  let current = ''
  return {
    disabled: true,
    options: [],
    addEventListener() {},
    appendChild(item) {
      this.options.push(item)
      if (this.options.length === 1 && !current) current = item.value
    },
    set textContent(value) {
      if (value === '') this.options = []
    },
    get value() { return current },
    set value(value) {
      current = this.options.some(item => item.value === value) ? value : ''
    },
  }
}

function storageControls() {
  return {
    row: { hidden: true },
    select: selectControl(),
    button: { disabled: true },
    note: { textContent: '' },
  }
}

test('存储设置:入口有可读标签并仅为本机交互', () => {
  const row = html.match(/<div class="setting-row storage-uninstall-row"[\s\S]*?<\/div>\s*<\/div>/u)?.[0]
  assert.ok(row)
  assert.match(row, /删除某个游戏的全部资源/u)
  assert.match(row, /<select[^>]*aria-label="选择要删除资源的游戏"[^>]*disabled/u)
  assert.match(row, /<button[^>]*id="storageUninstallButton"[^>]*disabled>删除全部资源/u)

  const controls = storageControls()
  const sync = sourceOf('syncStorageUninstallEntry')
  const eligible = sourceOf('isUninstallEligible')
  const updateButton = sourceOf('syncStorageUninstallButton')
  const cards = [{ dataset: { gameId: 'game-a', game: '游戏 A' } }]
  runInNewContext(`${eligible}\n${updateButton}\n${sync}\nsyncStorageUninstallEntry();`, {
    sessionIsLocal: false,
    statsLoaded: true,
    statsLoadFailed: false,
    statsById: { 'game-a': { available: true } },
    gameCards: () => cards,
    cardGameId: card => card.dataset.gameId,
    document: { createElement: option },
    storageUninstallRow: controls.row,
    storageUninstallSelect: controls.select,
    storageUninstallButton: controls.button,
    storageUninstallNote: controls.note,
  })
  assert.equal(controls.row.hidden, true)
  assert.equal(controls.select.disabled, true)
  assert.equal(controls.button.disabled, true)
})

test('存储设置:无激活代际时禁用并说明原因', () => {
  const controls = storageControls()
  const sync = sourceOf('syncStorageUninstallEntry')
  const eligible = sourceOf('isUninstallEligible')
  const updateButton = sourceOf('syncStorageUninstallButton')
  const cards = [
    { dataset: { gameId: 'not-ready', game: '未安装游戏' } },
    { dataset: { gameId: 'broken', game: '无效游戏', gameError: 'invalid' } },
  ]
  runInNewContext(`${eligible}\n${updateButton}\n${sync}\nsyncStorageUninstallEntry();`, {
    sessionIsLocal: true,
    statsLoaded: true,
    statsLoadFailed: false,
    statsById: { 'not-ready': { available: false }, broken: { available: true } },
    gameCards: () => cards,
    cardGameId: card => card.dataset.gameId,
    document: { createElement: option },
    storageUninstallRow: controls.row,
    storageUninstallSelect: controls.select,
    storageUninstallButton: controls.button,
    storageUninstallNote: controls.note,
  })
  assert.equal(controls.row.hidden, false)
  assert.equal(controls.select.disabled, true)
  assert.equal(controls.button.disabled, true)
  assert.match(controls.note.textContent, /当前没有已安装且存在激活代际的游戏资源可删除/u)
})

test('存储设置:没有注册游戏时删除入口保持禁用并说明空态', () => {
  const controls = storageControls()
  const sync = sourceOf('syncStorageUninstallEntry')
  const eligible = sourceOf('isUninstallEligible')
  const updateButton = sourceOf('syncStorageUninstallButton')
  runInNewContext(`${eligible}\n${updateButton}\n${sync}\nsyncStorageUninstallEntry();`, {
    sessionIsLocal: true,
    statsLoaded: true,
    statsLoadFailed: false,
    statsById: {},
    gameCards: () => [],
    cardGameId: card => card.dataset.gameId,
    document: { createElement: option },
    storageUninstallRow: controls.row,
    storageUninstallSelect: controls.select,
    storageUninstallButton: controls.button,
    storageUninstallNote: controls.note,
  })
  assert.equal(controls.row.hidden, false)
  assert.equal(controls.select.disabled, true)
  assert.equal(controls.button.disabled, true)
  assert.match(controls.note.textContent, /当前没有已安装且存在激活代际的游戏资源可删除/u)
})

test('存储设置:候选只含本机已安装且有激活代际的游戏', () => {
  const controls = storageControls()
  const sync = sourceOf('syncStorageUninstallEntry')
  const eligible = sourceOf('isUninstallEligible')
  const updateButton = sourceOf('syncStorageUninstallButton')
  const cards = [
    { dataset: { gameId: 'game-a', game: '游戏 A' } },
    { dataset: { gameId: 'not-ready', game: '未安装游戏' } },
    { dataset: { gameId: 'broken', game: '无效游戏', gameError: 'invalid' } },
  ]
  runInNewContext(`${eligible}\n${updateButton}\n${sync}\nsyncStorageUninstallEntry();`, {
    sessionIsLocal: true,
    statsLoaded: true,
    statsLoadFailed: false,
    statsById: {
      'game-a': { available: true },
      'not-ready': { available: false },
      broken: { available: true },
    },
    gameCards: () => cards,
    cardGameId: card => card.dataset.gameId,
    document: { createElement: option },
    storageUninstallRow: controls.row,
    storageUninstallSelect: controls.select,
    storageUninstallButton: controls.button,
    storageUninstallNote: controls.note,
  })
  assert.deepEqual(controls.select.options.map(item => item.value), ['', 'game-a'])
  assert.equal(controls.select.disabled, false)
  assert.equal(controls.button.disabled, true)
  controls.select.value = 'game-a'
  runInNewContext(`${updateButton}\nsyncStorageUninstallButton();`, {
    sessionIsLocal: true,
    storageUninstallSelect: controls.select,
    storageUninstallButton: controls.button,
  })
  assert.equal(controls.button.disabled, false)
})

test('存储设置:选择游戏后打开共用确认弹窗并提交正确请求', async () => {
  const controls = storageControls()
  const openFor = sourceOf('openUninstallFor')
  const openStorage = sourceOf('openStorageUninstall')
  const submit = sourceOf('submitUninstall')
  const card = { dataset: { gameId: 'game-a', game: '游戏 A' } }
  const dialog = { hidden: true }
  const scrim = { hidden: true }
  const lede = { textContent: '' }
  const note = { textContent: '', classList: { add() {}, remove() {} } }
  const confirm = { disabled: false, textContent: '确认卸载' }
  const cancel = { focus() {} }
  const requests = []
  let closed = false
  const loadCalls = []
  controls.select.options = [{ value: '' }, { value: 'game-a' }]
  controls.select.value = 'game-a'
  controls.select.disabled = false
  controls.button.disabled = false

  runInNewContext(`
    var uninstallTarget = '';
    var uninstallFocus = null;
    ${openFor}
    ${openStorage}
    openStorageUninstall();
  `, {
    sessionIsLocal: true,
    storageUninstallSelect: controls.select,
    storageUninstallButton: controls.button,
    statsById: { 'game-a': { bytes: 3 * 1024 * 1024 } },
    gameCards: () => [card],
    cardGameId: item => item.dataset.gameId,
    document: { activeElement: controls.button },
    uninstallLede: lede,
    uninstallNote: note,
    uninstallScrim: scrim,
    uninstallDialog: dialog,
    uninstallCancel: cancel,
    lockBody() {},
    freedText: () => '3 MB',
  })
  assert.equal(dialog.hidden, false)
  assert.equal(scrim.hidden, false)
  assert.match(lede.textContent, /游戏 A.*全部条目与派生文档/u)
  assert.match(note.textContent, /不可撤销/u)
  assert.match(note.textContent, /可回收约 3 MB/u)
  assert.match(html, /id="uninstallDialog"[^>]*aria-describedby="uninstallLede uninstallNote"/u)
  assert.match(css, /#uninstallDialog\s*\{[^}]*overscroll-behavior:\s*contain/u)

  const cardLede = { textContent: '' }
  const cardNote = { textContent: '' }
  runInNewContext(`
    var uninstallTarget = '';
    var uninstallFocus = null;
    ${openFor}
    openUninstallFor('game-a', { freedBytes: 3 * 1024 * 1024 });
  `, {
    sessionIsLocal: true,
    statsById: { 'game-a': { bytes: 3 * 1024 * 1024 } },
    gameCards: () => [card],
    cardGameId: item => item.dataset.gameId,
    document: { activeElement: controls.button },
    uninstallLede: cardLede,
    uninstallNote: cardNote,
    uninstallScrim: { hidden: true },
    uninstallDialog: { hidden: true },
    uninstallCancel: { focus() {} },
    lockBody() {},
    freedText: () => '3 MB',
  })
  assert.equal(cardLede.textContent, '「游戏 A」已下载的资料与安装记录会被删除。')
  assert.equal(cardNote.textContent, '可回收约 3 MB。模块目录与原始素材不动；卸载不可撤销，重装需要重新采集。')

  const submitContext = {
    uninstallTarget: 'game-a',
    sessionIsLocal: true,
    uninstallConfirm: confirm,
    gameCards: () => [card],
    cardGameId: item => item.dataset.gameId,
    closeUninstall: () => { closed = true },
    toast() {},
    loadStats: () => { loadCalls.push('stats'); return Promise.resolve() },
    loadSettingsForms: () => { loadCalls.push('settings'); return Promise.resolve() },
    loadLocation: () => { loadCalls.push('location'); return Promise.resolve() },
    uninstallNote: note,
    fetch: async (url, options) => {
      requests.push({ url, options })
      return { ok: true, text: async () => JSON.stringify({ removed: ['game-a'] }) }
    },
  }
  const submitUninstall = runInNewContext(`${submit}\nsubmitUninstall;`, submitContext)
  await submitUninstall()
  assert.equal(requests.length, 1)
  assert.equal(requests[0].url, '/api/games/game-a/uninstall')
  assert.equal(requests[0].options.method, 'POST')
  assert.deepEqual(JSON.parse(requests[0].options.body), { confirm: 'game-a' })
  assert.equal(closed, true)
  assert.deepEqual(loadCalls.sort(), ['location', 'settings', 'stats'])
})

test('卸载确认:取消关闭并还焦点，卡片入口仍调用共用弹窗', () => {
  const close = sourceOf('closeUninstall')
  const open = sourceOf('openUninstall')
  const focusTarget = { focusCalled: false, focus() { this.focusCalled = true } }
  const cancelBinding = js.match(/uninstallCancel\.addEventListener\("click", function \(\) \{ closeUninstall\(true\); \}\);/u)?.[0]
  assert.ok(cancelBinding)
  const dialog = { hidden: false }
  const scrim = { hidden: false }
  const note = { textContent: '说明', classList: { remove() {} } }
  const confirm = { disabled: false, textContent: '确认卸载' }
  let cancelHandler = null
  let requests = 0
  runInNewContext(`
    var uninstallTarget = 'game-a';
    var uninstallFocus = focusTarget;
    ${close}
    ${cancelBinding}
  `, {
    focusTarget,
    uninstallCancel: { addEventListener(_type, handler) { cancelHandler = handler } },
    uninstallDialog: dialog,
    uninstallScrim: scrim,
    lockBody() {},
    uninstallNote: note,
    uninstallConfirm: confirm,
    fetch() { requests += 1 },
  })
  cancelHandler()
  assert.equal(dialog.hidden, true)
  assert.equal(scrim.hidden, true)
  assert.equal(focusTarget.focusCalled, true)
  assert.equal(requests, 0)
  assert.match(js, /uninstallCancel\.addEventListener\("click", function \(\) \{ closeUninstall\(true\); \}\)/u)
  assert.match(js, /uninstallScrim\.addEventListener\("click", function \(\) \{ closeUninstall\(true\); \}\)/u)
  assert.match(js, /if \(!uninstallDialog\.hidden\) \{ event\.stopPropagation\(\); closeUninstall\(true\); return; \}/u)

  const card = { dataset: { gameId: 'game-a', game: '游戏 A' } }
  let opened = null
  runInNewContext(`${open}\nopenUninstall(card);`, {
    sessionIsLocal: true,
    card,
    cardGameId: item => item.dataset.gameId,
    statsById: { 'game-a': { bytes: 1024 } },
    openUninstallFor: (gameId, options) => { opened = { gameId, options } },
  })
  assert.equal(opened.gameId, 'game-a')
  assert.equal(opened.options.freedBytes, 1024)
})

test('卸载确认:后端失败时保留弹窗并显示错误', async () => {
  const submit = sourceOf('submitUninstall')
  const note = { textContent: '', classList: { added: false, add() { this.added = true }, remove() {} } }
  const dialog = { hidden: false }
  const confirm = { disabled: false, textContent: '确认卸载' }
  let closed = false
  const submitUninstall = runInNewContext(`${submit}\nsubmitUninstall;`, {
    uninstallTarget: 'game-a',
    sessionIsLocal: true,
    uninstallConfirm: confirm,
    gameCards: () => [],
    cardGameId: card => card.dataset.gameId,
    closeUninstall() { closed = true; dialog.hidden = true },
    toast() {},
    loadStats: () => Promise.resolve(),
    loadSettingsForms: () => Promise.resolve(),
    loadLocation: () => Promise.resolve(),
    uninstallNote: note,
    fetch: async () => ({ ok: false, status: 409, text: async () => '409 游戏状态已变化' }),
  })
  await submitUninstall()
  assert.equal(closed, false)
  assert.equal(dialog.hidden, false)
  assert.equal(confirm.disabled, false)
  assert.equal(note.classList.added, true)
  assert.equal(note.textContent, '游戏状态已变化')
})
