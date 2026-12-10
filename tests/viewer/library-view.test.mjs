import assert from 'node:assert/strict'
import test from 'node:test'
import { sectionsFor, buildGroups, groupState, entryUrl, matchesQuery } from '../../viewer/app/core/library-view.js'

test('声明优先;最长 keyPrefix 命中;重叠时取更长', () => {
  const e = (key) => ({ key, kind: 'voice', group: 'g', tags: [], files: [], ext: {} })
  const entries = [e('Sound/Bgm/a.ogg'), e('Sound/Se/b.ogg'), e('Stills/x.png')]
  const declared = [{ id: 'sound', label: '音频', keyPrefix: 'Sound/' },
                    { id: 'bgm', label: 'BGM', keyPrefix: 'Sound/Bgm/' },
                    { id: 'stills', label: '立绘', keyPrefix: 'Stills/' }]
  const secs = sectionsFor(entries, declared)
  assert.deepEqual(secs.map((s) => [s.id, s.entries.length]), [['sound', 1], ['bgm', 1], ['stills', 1]])
})
test('无 keyPrefix 的声明按 kinds 命中;未命中进 other;声明顺序定序', () => {
  const entries = [{ key: 'x', kind: 'spine', group: 'g', tags: [], files: [], ext: {} },
                   { key: 'y', kind: 'weird', group: 'g', tags: [], files: [], ext: {} }]
  const declared = [{ id: 'sp', label: 'Spine', kinds: ['spine'] }, { id: 'bg', label: '背景', kinds: ['bg'] }]
  const secs = sectionsFor(entries, declared)
  assert.deepEqual(secs.map((s) => [s.id, s.entries.length]), [['sp', 1], ['bg', 0], ['other', 1]])
  assert.equal(secs.flatMap((s) => s.entries).length, entries.length)      // 不丢条目
})
test('缺声明退化为按 kind;空集合', () => {
  const entries = [{ key: 'x', kind: 'spine', group: 'g', tags: [], files: [], ext: {} }]
  assert.deepEqual(sectionsFor(entries).map((s) => s.id), ['spine'])
  assert.deepEqual(sectionsFor([]), [])
})
test('派生条目不进 sections/groups', () => {
  const entries = [{ key: 'viewer-ext/tskx-ui.json', kind: 'other', group: 'viewer-ext', tags: ['viewer-ext'], files: [], ext: {} }]
  assert.deepEqual(sectionsFor(entries), [])
  assert.deepEqual(buildGroups(entries, { filter: 'all', query: '' }), [])
})
test('状态与筛选、搜索边界', () => {
  const entries = [{ key: 'k1', kind: 'spine', group: 'g', tags: [], files: [{ path: 'a', role: 'texture', bytes: 1, sha256: 'a'.repeat(64) }], ext: {} },
                   { key: 'k2', kind: 'spine', group: 'g', tags: [], files: [], ext: {} }]
  const [grp] = buildGroups(entries, { filter: 'all', query: '' })
  assert.deepEqual([grp.total, grp.downloaded, grp.state], [2, 1, 'partial'])
  assert.equal(matchesQuery(entries[0], 'K1'), true)
  assert.equal(matchesQuery(entries[0], 'zzz'), false)
  assert.deepEqual(buildGroups([], { filter: 'downloaded', query: '' }), [])
  assert.throws(() => buildGroups([], { filter: 'nope', query: '' }), /未知筛选/)
})
test('entryUrl:0 条报缺、>1 条报歧义', () => {
  assert.throws(() => entryUrl('/lib', { key: 'k', files: [] }, 'texture'), /缺文件/)
  assert.throws(() => entryUrl('/lib', { key: 'k', files: [{ path: 'a', role: 'texture' }, { path: 'b', role: 'texture' }] }, 'texture'), /歧义/)
})
/** 创建完整的轻量条目。@param {string} key - 素材键。@param {object} [overrides] - 字段覆盖。@returns {object} 索引条目。 */
function entry(key, overrides = {}) {
  return { key, kind: 'bg', group: 'g', tags: [], files: [], source_bundles: [], depends_on: [], complete: false, ext: {}, ...overrides }
}

// 覆盖前缀优先级、等长/种类冲突、无声明与显式空声明，防止遗漏或重复归组。
test('前缀优先于 kinds,等长前缀与重复 kinds 都取声明在前者', () => {
  const entries = [entry('a/x', { kind: 'voice' }), entry('b/y', { kind: 'voice' })]
  const sections = sectionsFor(entries, [
    { id: 'kinds', label: '声音', kinds: ['voice'] },
    { id: 'first', label: '首个', keyPrefix: 'a/' },
    { id: 'second', label: '后个', keyPrefix: 'a/' },
    { id: 'last', label: '另一个声音', kinds: ['voice'] },
  ])
  assert.deepEqual(sections.map((s) => [s.id, s.entries.map((e) => e.key), s.empty]), [
    ['kinds', ['b/y'], false], ['first', ['a/x'], false], ['second', [], true], ['last', [], true],
  ])
})

test('kind 首次出现顺序、显式空声明和带声明的空素材库', () => {
  const entries = [entry('a', { kind: 'voice' }), entry('b'), entry('c', { kind: 'voice' })]
  assert.deepEqual(sectionsFor(entries, null).map((s) => [s.id, s.label, s.entries.length, s.empty]), [
    ['voice', 'voice', 2, false], ['bg', 'bg', 1, false],
  ])
  assert.deepEqual(sectionsFor(entries, []).map((s) => [s.id, s.label, s.entries.length]), [['other', '其他', 3]])
  assert.deepEqual(sectionsFor([], [{ id: 'bg', label: '背景', kinds: ['bg'] }]), [])
})

test('空前缀作为明确的全匹配声明,仍让位于更长的前缀', () => {
  const sections = sectionsFor([entry('a/x'), entry('b/y')], [
    { id: 'fallback', label: '通用', keyPrefix: '' }, { id: 'specific', label: '特定', keyPrefix: 'a/' },
  ])
  assert.deepEqual(sections.map((s) => [s.id, s.entries.map((e) => e.key)]), [['fallback', ['b/y']], ['specific', ['a/x']]])
})

test('混合素材中只过滤标签,不凭 key/group 猜派生数据,不污染计数和搜索', () => {
  const entries = [entry('viewer-ext/not-derived'), entry('hidden', { tags: ['x', 'viewer-ext'], files: [{ role: 'text', path: 'x' }] }),
    entry('z', { group: 'viewer-ext' })]
  assert.deepEqual(sectionsFor(entries).flatMap((s) => s.entries).map((e) => e.key), ['viewer-ext/not-derived', 'z'])
  assert.deepEqual(buildGroups(entries).map((g) => [g.group, g.total, g.downloaded]), [['g', 1, 0], ['viewer-ext', 1, 0]])
  assert.deepEqual(buildGroups(entries, { query: 'hidden' }), [])
})

test('组状态:空、全未下载、部分和全部已下载,畸形计数不伪装成状态', () => {
  for (const [total, downloaded, expected] of [[0, 0, 'none'], [1, 0, 'none'], [2, 1, 'partial'], [1, 1, 'done'], [10, 10, 'done']]) {
    assert.equal(groupState({ total, downloaded }), expected)
  }
  for (const group of [null, {}, { total: -1, downloaded: 0 }, { total: 1, downloaded: 2 }]) assert.throws(() => groupState(group))
})

test('筛选与搜索只改变展示条目,不把部分组的真实状态改成全部已下载', () => {
  const entries = [entry('A-one', { files: [{ role: 'texture', path: 'one' }] }), entry('B-two'), entry('C-three', { group: 'h' })]
  const [downloaded] = buildGroups(entries, { filter: 'downloaded' })
  assert.deepEqual([downloaded.entries.map((e) => e.key), downloaded.total, downloaded.downloaded, downloaded.state], [['A-one'], 2, 1, 'partial'])
  assert.deepEqual(buildGroups(entries, { filter: 'not-downloaded' }).map((g) => g.entries.map((e) => e.key)), [['B-two'], ['C-three']])
  assert.deepEqual(buildGroups(entries, { filter: 'downloaded', query: 'two' }), [])
  assert.deepEqual(buildGroups(entries, { query: 'THREE' }).map((g) => [g.group, g.state]), [['h', 'none']])
  assert.deepEqual(buildGroups([], {}), [])
  for (const filter of ['', null, 'ALL', 0]) assert.throws(() => buildGroups([], { filter }), { message: `未知筛选: ${filter}` })
})

test('搜索:空串/空白、大小写、组、标签、源包和文件路径均可命中', () => {
  const item = entry('a', { group: 'ch 001', tags: ['Portrait'], source_bundles: [{ name: 'Bundle-Z', sha256: 'b'.repeat(64) }],
    files: [{ role: 'texture', path: 'assets/Bg.png', sha256: 'a'.repeat(64) }] })
  for (const query of ['', '  \t ', ' A ', 'CH 001', 'portrait', 'bundle-z', 'ASSETS/BG.PNG', 'bg']) assert.equal(matchesQuery(item, query), true, query)
  assert.equal(matchesQuery(item, 'missing'), false)
  assert.equal(matchesQuery(entry(''), ''), true)
  assert.throws(() => matchesQuery(item, null))
})

test('URL:保留稳定游戏根,路径按段编码,尾斜杠兼容,只按指定 role 唯一匹配', () => {
  const item = entry('k', { files: [{ role: 'texture', path: 'assets/a b/图#?%.png' }, { role: 'audio', path: 'other' }] })
  assert.equal(entryUrl('/lib/a%20b/', item, 'texture'), '/lib/a%20b/assets/a%20b/%E5%9B%BE%23%3F%25.png')
  assert.equal(entryUrl('/lib', item, 'audio'), '/lib/other')
  assert.equal(entryUrl('/', entry('k', { files: [{ role: 'text', path: 'a' }] }), 'text'), '/a')
  assert.throws(() => entryUrl('/lib', entry('key'), 'texture'), { message: '缺文件: key role=texture' })
  assert.throws(() => entryUrl('/lib', entry('key', { files: [{ role: 'texture', path: 'same' }, { role: 'texture', path: 'same' }] }), 'texture'),
    { message: '歧义: key role=texture' })
})

test('URL:空路径、绝对路径和穿越不能逃出库根,非法参数显式拒绝', () => {
  for (const path of ['', '/a', '../a', 'a/../b', 'a//b', 'a\\b', 'https://remote/a', 'a/./b']) {
    assert.throws(() => entryUrl('/lib', entry('k', { files: [{ role: 'texture', path }] }), 'texture'))
  }
  for (const root of ['', null, '//remote', 'https://remote', '/lib/../secret']) {
    assert.throws(() => entryUrl(root, entry('k', { files: [{ role: 'texture', path: 'a' }] }), 'texture'))
  }
})

test('集合参数:null/对象不被当成空库,畸形声明不静默失效', () => {
  for (const entries of [null, {}, '']) {
    assert.throws(() => sectionsFor(entries))
    assert.throws(() => buildGroups(entries))
  }
  for (const declared of [{}, '', [{ id: 'a' }], [{ id: 'a', label: 'A', kinds: null }]]) {
    assert.throws(() => sectionsFor([entry('k')], declared))
  }
})
