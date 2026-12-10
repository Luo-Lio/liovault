import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'

const html = readFileSync(new URL('../../viewer/index.html', import.meta.url), 'utf8')
const js = readFileSync(new URL('../../viewer/app/home.js', import.meta.url), 'utf8')

test('主页:完整性面板与游戏页缺口块已移除', () => {
  assert.doesNotMatch(html, /id="integrityPanel"/u)
  assert.doesNotMatch(html, /id="integrityList"/u)
  assert.doesNotMatch(html, /id="gameGaps"/u)
  assert.doesNotMatch(html, /id="gameGapsSummary"/u)
  assert.doesNotMatch(js, /integrity-kinds\.js/u)
  assert.doesNotMatch(js, /function renderIntegrity/u)
  assert.doesNotMatch(js, /buildIntegrityRow/u)
  assert.doesNotMatch(js, /gapKindsText|gapReasonText|renderGapList/u)
  assert.doesNotMatch(js, /kindRows\(game\.kindProgress/u)
})

test('主页:卡片标记只保留未安装,不再画资源完整与缺口徽标', () => {
  assert.match(js, /function renderGapFlag\(card, stats\)/u)
  assert.match(js, /flag\.textContent = "未安装"/u)
  assert.doesNotMatch(js, /资源完整/u)
  assert.doesNotMatch(js, /is-gap|is-complete/u)
  assert.doesNotMatch(js, /缺口 "/u)
})

test('主页:游戏概况只写体积、更新时间与未安装', () => {
  assert.match(js, /gameSub\.textContent = sub/u)
  assert.doesNotMatch(js, /gameSub\.textContent = sub \+/u)
  assert.match(js, /stats && stats\.installed === false\) sub \+= " · 未安装"/u)
})

test('主页:不再承担游戏更新与批量下载,入口交给各游戏页', () => {
  // 游戏资源更新面板与批量下载不再放主页;对应功能在各游戏页的更新坞里。
  assert.doesNotMatch(js, /BATCH_URLS/u)
  assert.doesNotMatch(js, /trackUpdateTask/u)
  assert.doesNotMatch(js, /applyGameUpdate/u)
  assert.doesNotMatch(js, /refresh-manifest/u)
  assert.doesNotMatch(js, /updatePanel/u)
})

test('主页:目录快照给按需下载入口,整包下载单独标名', () => {
  assert.match(js, /function appBatchHref\(id\)/u)
  assert.match(js, /"batch=1"/u)
  assert.match(js, /onDemand\.textContent = "按需下载"/u)
  assert.match(js, /needsResources = app\.complete !== true/u)
  assert.match(js, /function downloadAllLabel\(app\)/u)
  assert.match(js, /"下载全部资源"/u)
  assert.match(js, /installableReason \|\| "暂时无法下载"/u)
})

test('主页:侧栏页脚反馈入口带文字,版本号单独一行且没有「本机」', () => {
  assert.match(html, /class="side-feedback"[^>]*aria-label="反馈与建议"/u)
  assert.match(html, /<span>反馈<\/span>/u)
  assert.match(html, /class="side-version" id="sideVersion"/u)
  assert.doesNotMatch(html, /<span>本机<\/span>/u)
})

test('主页:版本号取程序版本而不是资源格式版本', () => {
  assert.match(js, /info\.appVersion \|\| info\.version/u)
})

test('主页:列表模式显示游戏标志胶囊而不是小图标', () => {
  const css = readFileSync(new URL('../../viewer/app/home.css', import.meta.url), 'utf8')
  assert.match(css, /\.game-grid\.is-list \.game \{[\s\S]*?grid-template-columns: 168px/u)
  assert.match(css, /\.game-grid\.is-list \.cover-sk-logo/u)
  assert.match(css, /\.game-grid\.is-list \.cover-da-logo/u)
  assert.match(css, /\.game-grid\.is-list \.cover-icon \{ display: none; \}/u)
  assert.match(css, /\.game-grid\.is-list \.cover-name \{ font-size: 17px/u)
})
