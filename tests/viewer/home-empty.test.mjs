import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { runInNewContext } from 'node:vm'

const html = readFileSync(new URL('../../viewer/index.html', import.meta.url), 'utf8')
const js = readFileSync(new URL('../../viewer/app/home.js', import.meta.url), 'utf8')
const css = readFileSync(new URL('../../viewer/app/home.css', import.meta.url), 'utf8')

const applyFilterSource = js.match(/function applyFilter\(\) \{[\s\S]*?\n  \}/u)?.[0]
assert.ok(applyFilterSource)
const syncCardsSource = js.match(/function syncCards\(games\) \{[\s\S]*?\n  \}/u)?.[0]
assert.ok(syncCardsSource)
const renderSummarySource = js.match(/function renderSummary\(games\) \{[\s\S]*?\n  \}/u)?.[0]
assert.ok(renderSummarySource)

function filterState(query, names) {
  const cards = names.map((name) => ({
    dataset: { game: name },
    hidden: false,
  }))
  const state = {
    searchInput: { value: query },
    libraryEmpty: { hidden: true },
    gridEmpty: { hidden: true },
    libraryCount: { textContent: '' },
  }
  runInNewContext(`${applyFilterSource}\napplyFilter();`, {
    ...state,
    gameCards: () => cards,
  })
  return { ...state, cards }
}

test('主页:零游戏时显示插件安装空态', () => {
  assert.match(html, /id="libraryEmpty"[^>]*role="status"/u)
  assert.match(html, /id="libraryEmptyTitle">还没有安装游戏插件/u)
  assert.match(html, /在线插件仓库是主入口；离线时也可以在设置中导入同源签名包/u)
  assert.match(html, /id="browsePlugins" hidden>浏览插件<\/button>/u)
  const state = filterState('', [])
  assert.equal(state.libraryEmpty.hidden, false)
  assert.equal(state.gridEmpty.hidden, true)

  const cards = [{ dataset: { gameId: 'stale' }, remove() { this.removed = true } }]
  runInNewContext(`${syncCardsSource}\nsyncCards([]);`, { gameCards: () => cards })
  assert.equal(cards[0].removed, true)
  assert.match(js, /syncCards\(registry\.games\);\s*ensureCards\(registry\.games\)/u)

  const summary = { textContent: '' }
  runInNewContext(`${renderSummarySource}\nrenderSummary([]);`, {
    $: () => summary,
    gameCards: () => [],
  })
  assert.equal(summary.textContent, '还没有安装游戏插件')
})

test('主页:搜索无结果文案不与零游戏空态串用', () => {
  const state = filterState('不存在', ['闪耀星骑士'])
  assert.equal(state.libraryEmpty.hidden, true)
  assert.equal(state.gridEmpty.hidden, false)
  assert.equal(state.cards[0].hidden, true)
})

test('主页:有游戏时隐藏安装空态', () => {
  const state = filterState('', ['闪耀星骑士'])
  assert.equal(state.libraryEmpty.hidden, true)
  assert.equal(state.gridEmpty.hidden, true)
  assert.equal(state.cards[0].hidden, false)
})

test('主页:空态按钮复用设置并直接打开插件页', () => {
  assert.match(js, /function openSettings\(opener\) \{\s*if \(!sessionIsLocal\) return;/u)
  assert.match(js, /if \(!sessionIsLocal\) return;\s*openSettings\(browsePlugins\);\s*selectSettingsTab\("plugins"\)/u)
})

test('主页:空态移动端收成单列且不强制横向宽度', () => {
  assert.match(css, /body\.home-page \.library-empty \{[\s\S]*?grid-template-columns: minmax\(0, 1fr\) auto/u)
  assert.match(css, /@media \(max-width: 640px\) \{[\s\S]*?body\.home-page \.library-empty \{ grid-template-columns: 1fr;/u)
})
