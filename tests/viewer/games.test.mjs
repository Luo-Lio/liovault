import assert from 'node:assert/strict'
import test from 'node:test'
import { mergeGames } from '../../viewer/app/core/games.js'
import { parseManifest, parseIndex, userVisibleEntries } from '../../viewer/app/core/library.js'

test('空库:manifest 为 null 时全部未安装,且不抛错', () => {
  assert.equal(mergeGames({ games: [{ id: 'tskx', name: '星騎士' }] }, null)[0].state, 'not-installed')
})
test('已安装:合并出代际与完整度', () => {
  const manifest = { schema: 1, games: [{ id: 'tskx', generation: 'g0001', entry_count: 9, complete: false }] }
  const [g] = mergeGames({ games: [{ id: 'tskx', name: '星騎士' }] }, manifest)
  assert.deepEqual([g.state, g.generation, g.entryCount, g.complete], ['installed', 'g0001', 9, false])
})
test('schema 不兼容:显式报错,不当成空库', () => {
  assert.throws(() => parseManifest({ schema: 2 }), /库格式不兼容/)
  assert.throws(() => parseIndex({ schema: 99 }), /库格式不兼容/)
})
test('派生条目不进用户可见集合', () => {
  const entries = [{ key: 'a', tags: [], files: [], ext: {} }, { key: 'viewer-ext/tskx-ui.json', tags: ['viewer-ext'], files: [], ext: {} }]
  assert.deepEqual(userVisibleEntries(entries).map((e) => e.key), ['a'])
  assert.deepEqual(userVisibleEntries([]), [])
})
test('空集合与空字符串边界', () => {
  assert.deepEqual(mergeGames({ games: [] }, null), [])
  assert.deepEqual(mergeGames({ games: [] }, { schema: 1, games: [] }), [])
})

/** @returns {object} 一个完整的、无真实素材的索引条目，供解析边界测试使用。 */
function entry() {
  return {
    key: '背景/a.png', kind: 'bg', group: 'background', tags: [],
    files: [{ path: 'assets/bg/a.png', role: 'texture', bytes: 0, sha256: 'a'.repeat(64) }],
    source_bundles: [{ name: 'a.bundle', sha256: 'b'.repeat(64) }],
    depends_on: [], complete: true, ext: {}, closure_issues: [],
  }
}

/** @returns {object} 含一个条目的代际索引，不依赖磁盘素材。 */
function index() {
  return {
    schema: 1, game: 'tskx', generation: 'g0001',
    source: { asset_version: 'v1', catalog_hash: 'catalog' }, entries: [entry()],
  }
}

test('mergeGames:注册顺序权威,不显示未注册游戏,不修改输入', () => {
  const registry = { games: [{ id: 'b', name: '乙' }, { id: 'a', name: '甲' }, { id: 'c', name: '丙' }] }
  const manifest = { schema: 1, games: [
    { id: 'a', generation: 'g0001', entry_count: 0, complete: false },
    { id: 'hidden', generation: 'g0002', entry_count: 1, complete: true },
  ] }
  const before = structuredClone({ registry, manifest })
  assert.deepEqual(mergeGames(registry, manifest), [
    { id: 'b', name: '乙', installed: false, generation: null, entryCount: 0, complete: false, state: 'not-installed' },
    { id: 'a', name: '甲', installed: true, generation: 'g0001', entryCount: 0, complete: false, state: 'installed' },
    { id: 'c', name: '丙', installed: false, generation: null, entryCount: 0, complete: false, state: 'not-installed' },
  ])
  assert.deepEqual({ registry, manifest }, before)
})

test('mergeGames:完整代际与游戏错误不会丢失', () => {
  const [game] = mergeGames({ games: [{ id: 'a', name: '甲', gameError: '缺少 game.json' }] }, {
    schema: 1, games: [{ id: 'a', generation: 'g1', entry_count: 1, complete: true }],
  })
  assert.equal(game.complete, true)
  assert.equal(game.gameError, '缺少 game.json')
})

test('mergeGames:非法注册数据或不兼容 manifest 不当作空库', () => {
  for (const registry of [null, {}, { games: null }, { games: [{ id: '', name: '甲' }] },
    { games: [{ id: 'a', name: '' }] }, { games: [{ id: 'a', name: '甲' }, { id: 'a', name: '重复' }] }]) {
    assert.throws(() => mergeGames(registry, null))
  }
  assert.throws(() => mergeGames({ games: [] }, { schema: 2, games: [] }), /库格式不兼容/)
  assert.throws(() => mergeGames({ games: [] }, undefined))
})

test('schema 严格比较:缺失、字符串、null 均拒绝', () => {
  for (const schema of [undefined, null, '1', 0, 2, 99]) {
    assert.throws(() => parseManifest({ schema, games: [] }), /库格式不兼容: schema=/)
    assert.throws(() => parseIndex({ schema, entries: [] }), /库格式不兼容: schema=/)
  }
  for (const doc of [null, '', [], 1]) {
    assert.throws(() => parseManifest(doc))
    assert.throws(() => parseIndex(doc))
  }
})

test('parseManifest:顶层及游戏字段白名单,保留已知元数据', () => {
  const parsed = parseManifest({
    schema: 1, tool_version: '0.1.0', generated_at: '2026-10-15T00:00:00Z', script: 'no',
    games: [{ id: 'a', generation: 'g1', entry_count: 1000000, complete: true,
      path: 'generations/a/g1', source_asset_version: 'v1', script: 'no' }],
  })
  assert.deepEqual(parsed, {
    schema: 1, tool_version: '0.1.0', generated_at: '2026-10-15T00:00:00Z',
    games: [{ id: 'a', generation: 'g1', entry_count: 1000000, complete: true,
      path: 'generations/a/g1', source_asset_version: 'v1' }],
  })
})

test('parseManifest:必需字段缺失、计数边界、重复 id 显式拒绝', () => {
  const valid = { id: 'a', generation: 'g1', entry_count: 1, complete: false }
  for (const field of ['id', 'generation', 'entry_count', 'complete']) {
    const game = { ...valid }
    delete game[field]
    assert.throws(() => parseManifest({ schema: 1, games: [game] }), new RegExp(field))
  }
  for (const count of [-1, 0.5, '1', null, Number.MAX_SAFE_INTEGER + 1]) {
    assert.throws(() => parseManifest({ schema: 1, games: [{ ...valid, entry_count: count }] }), /entry_count/)
  }
  for (const games of [undefined, null, {}, '']) {
    assert.throws(() => parseManifest({ schema: 1, games }), /games/)
  }
  assert.throws(() => parseManifest({ schema: 1, games: [valid, valid] }), /重复/)
  assert.throws(() => parseManifest({ schema: 1, games: [{ ...valid, complete: 'false' }] }), /complete/)
})

test('parseIndex:深层白名单不透传可执行字段,不修改原文档', () => {
  const doc = index()
  doc.script = 'no'
  doc.source.script = 'no'
  doc.entries[0].script = 'no'
  doc.entries[0].files[0].script = 'no'
  doc.entries[0].source_bundles[0].script = 'no'
  doc.entries[0].ext = { id: 'test-ui', min_version: 1, script: 'no' }
  const parsed = parseIndex(doc)
  assert.equal(parsed.script, undefined)
  assert.deepEqual(parsed.source, { asset_version: 'v1', catalog_hash: 'catalog' })
  assert.deepEqual(parsed.entries[0], { ...entry(), ext: { id: 'test-ui', min_version: 1 } })
  assert.equal(doc.entries[0].files[0].script, 'no')
  assert.notEqual(parsed.entries[0].files, doc.entries[0].files)
})

test('parseIndex:空代际合法,缺少所消费字段与重复 key 不合法', () => {
  assert.deepEqual(parseIndex({ schema: 1, game: 'a', generation: 'g1', entries: [] }), {
    schema: 1, game: 'a', generation: 'g1', entries: [],
  })
  for (const field of ['game', 'generation', 'entries']) {
    const doc = index()
    delete doc[field]
    assert.throws(() => parseIndex(doc), new RegExp(field))
  }
  for (const field of ['key', 'kind', 'group', 'tags', 'files', 'source_bundles', 'depends_on', 'complete', 'ext']) {
    const doc = index()
    delete doc.entries[0][field]
    assert.throws(() => parseIndex(doc), new RegExp(field))
  }
  const doc = index()
  doc.entries.push(entry())
  assert.throws(() => parseIndex(doc), /重复/)
})

test('parseIndex:未知 kind、畸形嵌套字段与不安全文件路径显式拒绝', () => {
  const invalid = [
    ['kind', 'unknown'], ['key', ''], ['group', null], ['tags', null], ['tags', ['']],
    ['files', {}], ['files', [null]], ['source_bundles', null], ['depends_on', [null]],
    ['complete', 1], ['ext', null], ['ext', { id: 'x' }], ['ext', { min_version: 1 }],
    ['ext', { id: 'x', min_version: 0 }], ['closure_issues', 'bad'],
  ]
  for (const [field, value] of invalid) {
    const doc = index()
    doc.entries[0][field] = value
    assert.throws(() => parseIndex(doc), new RegExp(field))
  }
  for (const path of ['', '/absolute', '../escape', 'assets/../escape', 'C:/file', 'assets\\file', 'assets//file']) {
    const doc = index()
    doc.entries[0].files[0].path = path
    assert.throws(() => parseIndex(doc), /path/)
  }
  for (const [field, value] of [['role', ''], ['bytes', -1], ['bytes', null], ['sha256', 'invalid']]) {
    const doc = index()
    doc.entries[0].files[0][field] = value
    assert.throws(() => parseIndex(doc), new RegExp(field))
  }
})

test('parseIndex:已知 kind、空列表、默认 closure_issues 与显式未决项', () => {
  const doc = index()
  doc.entries = ['spine', 'cutin', 'bg', 'icon', 'ui', 'voice', 'bgm', 'bgv', 'se', 'story', 'other'].map((kind) => ({
    ...entry(), key: kind, kind, files: [], complete: false,
  }))
  delete doc.entries[0].closure_issues
  doc.entries[1].closure_issues = ['unresolved:a.bundle']
  const parsed = parseIndex(doc)
  assert.equal(parsed.entries.length, 11)
  assert.deepEqual(parsed.entries[0].closure_issues, [])
  assert.deepEqual(parsed.entries[1].closure_issues, ['unresolved:a.bundle'])
  assert.equal(parsed.entries[10].complete, false)
})

test('按 tags 而非 key 过滤,覆盖首中尾、全派生与不修改输入', () => {
  const regular = { key: 'viewer-ext/not-derived', tags: [], files: [], ext: {} }
  const derived = { key: 'not-a-prefix', tags: ['other', 'viewer-ext'], files: [], ext: {} }
  assert.deepEqual(userVisibleEntries([derived, regular, derived, regular, derived]), [regular, regular])
  assert.deepEqual(userVisibleEntries([derived]), [])
  assert.equal(userVisibleEntries([regular])[0], regular)
  assert.deepEqual(derived.tags, ['other', 'viewer-ext'])
  for (const entries of [null, '', {}, [null], [{}], [{ tags: 'viewer-ext' }], [{ tags: [null] }]]) {
    assert.throws(() => userVisibleEntries(entries))
  }
})
