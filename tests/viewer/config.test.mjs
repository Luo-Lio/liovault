import assert from 'node:assert/strict'
import test from 'node:test'
import { fetchJson, loadConfig } from '../../viewer/app/core/config.js'
import { loadRegistry } from '../../viewer/app/core/games.js'
import { loadGeneration } from '../../viewer/app/core/library.js'
import { res } from './helpers.mjs'

test('loadConfig:当前服务端配置不含 wizard 时正常加载', async () => {
  assert.deepEqual(await loadConfig({ fetchImpl: async () => res({ schema: 1, libraryRoot: '/lib' }) }), {
    schema: 1, libraryRoot: '/lib',
  })
})
test('loadGeneration:只在稳定索引 URL 中编码游戏,不包含代际号', async () => {
  const urls = []
  await loadGeneration('/lib', 'a b', 'g1', { fetchImpl: async (u) => (urls.push(u), res({ schema: 1, entries: [] })) })
  assert.equal(urls[0], '/lib/derived/a%20b/index.json')
})
test('loadRegistry:库不兼容时带 libraryError,不静默空', async () => {
  assert.equal((await loadRegistry({ fetchImpl: async () => res({ games: [], installed: {}, libraryError: 'schema=2' }) })).libraryError, 'schema=2')
})

test('fetchJson:200 和 299 为成功,199/300/404/500 均报原 HTTP 状态', async () => {
  for (const status of [200, 299]) {
    assert.deepEqual(await fetchJson('/test', { fetchImpl: async () => res({ value: 1 }, status) }), { value: 1 })
  }
  for (const status of [199, 300, 404, 500]) {
    await assert.rejects(fetchJson('/test', { fetchImpl: async () => res({}, status) }), {
      message: 'HTTP ' + status,
    })
  }
})

test('fetchJson:网络、JSON 与畸形响应错误不被吞掉', async () => {
  await assert.rejects(fetchJson('', { fetchImpl: async () => { throw new Error('offline') } }), /offline/)
  await assert.rejects(fetchJson('/bad-json', { fetchImpl: async () => ({ ok: true, status: 200,
    json: async () => { throw new SyntaxError('invalid json') } }) }), /invalid json/)
  for (const response of [null, {}, { ok: true, status: 200 }, { status: '200', json: async () => ({}) }]) {
    await assert.rejects(fetchJson('/broken', { fetchImpl: async () => response }))
  }
})

test('fetchJson:默认 fetch 可被替换,不会绕过注入依赖', async () => {
  const previous = globalThis.fetch
  try {
    globalThis.fetch = async () => res({ injected: true })
    assert.deepEqual(await fetchJson('/test'), { injected: true })
  } finally {
    globalThis.fetch = previous
  }
})

test('loadConfig:请求固定路径,保留 schema/libraryId,忽略未知字段', async () => {
  const result = await loadConfig({ fetchImpl: async (url) => {
    assert.equal(url, '/config.json')
    return res({ schema: 1, libraryRoot: '/lib/', libraryId: 'local-1', extra: 'no' })
  } })
  assert.deepEqual(result, { schema: 1, libraryRoot: '/lib', libraryId: 'local-1' })
})

test('loadConfig:必需字段、schema、根路径和 libraryId 异常时显式拒绝', async () => {
  const invalid = [null, '', {}, { libraryRoot: '/lib' }, { schema: 1 },
    { schema: 0, libraryRoot: '/lib' }, { schema: 2, libraryRoot: '/lib' },
    { schema: '1', libraryRoot: '/lib' }, { schema: null, libraryRoot: '/lib' },
    { schema: 1, libraryRoot: '' }, { schema: 1, libraryRoot: null },
    { schema: 1, libraryRoot: '//remote/lib' }, { schema: 1, libraryRoot: '/lib/../private' },
    { schema: 1, libraryRoot: '/lib/%2e%2e' }, { schema: 1, libraryRoot: '/lib?query' },
    { schema: 1, libraryRoot: '/lib', libraryId: '' },
    { schema: 1, libraryRoot: '/lib', libraryId: null },
    { schema: 1, libraryRoot: '/lib', libraryId: 1 },
  ]
  for (const doc of invalid) {
    await assert.rejects(loadConfig({ fetchImpl: async () => res(doc) }))
  }
  await assert.rejects(loadConfig({ fetchImpl: async () => res({}, 503) }), /HTTP 503/)
})

test('loadConfig:根目录合法,无效编码和点路径显式拒绝', async () => {
  assert.equal((await loadConfig({ fetchImpl: async () => res({ schema: 1, libraryRoot: '/' }) })).libraryRoot, '/')
  for (const root of ['relative', '/lib\\file', '/lib#fragment', '/lib/%ZZ', '/lib//nested', '/lib/./x', '/lib/%2Fx', '/lib/%00']) {
    await assert.rejects(loadConfig({ fetchImpl: async () => res({ schema: 1, libraryRoot: root }) }), /libraryRoot/)
  }
  await assert.rejects(loadConfig({ fetchImpl: async () => res([]) }))
})

test('loadRegistry:固定路径,保留每个 gameError 与 installed 白名单', async () => {
  const stats = ['剧情', '角色']
  const catalog = { title: '目录标题', stats }
  const registry = await loadRegistry({ fetchImpl: async (url) => {
    assert.equal(url, '/registry.json')
    return res({ schema: 1, games: [
      { id: 'a', name: '甲', gameError: '缺少 game.json', catalog, script: 'no' },
      { id: 'b', name: '乙', catalogError: 'catalog.json 无效' },
      { id: 'c', name: '丙', catalog: [] },
    ],
      installed: { a: { id: 'a', generation: 'g1', entry_count: 2, complete: true, script: 'no' } }, extra: 'no' })
  } })
  assert.deepEqual(registry, {
    games: [
      { id: 'a', name: '甲', gameError: '缺少 game.json', catalog: { title: '目录标题', stats: ['剧情', '角色'] } },
      { id: 'b', name: '乙', catalogError: 'catalog.json 无效' },
      { id: 'c', name: '丙' },
    ],
    installed: { a: { id: 'a', generation: 'g1', entry_count: 2, complete: true } },
  })
  assert.notStrictEqual(registry.games[0].catalog, catalog)
  assert.notStrictEqual(registry.games[0].catalog.stats, stats)
  assert.deepEqual(await loadRegistry({ fetchImpl: async () => res({ games: [], installed: {} }) }), {
    games: [], installed: {},
  })
})

test('loadRegistry:坏格式、缺字段和 HTTP 失败不伪装成空库', async () => {
  const validGame = { id: 'a', name: '甲' }
  for (const doc of [null, '', {}, { games: [] }, { games: [], installed: null },
    { schema: 2, games: [], installed: {} }, { games: [validGame, validGame], installed: {} },
    { games: [{ id: 'a' }], installed: {} }, { games: [{ ...validGame, gameError: '' }], installed: {} },
    { games: [{ ...validGame, catalogError: '' }], installed: {} },
    { games: [], installed: { a: {} } },
    { games: [], installed: { a: { id: 'b', generation: 'g1', entry_count: 1, complete: true } } },
    { games: [], installed: {}, libraryError: null }]) {
    await assert.rejects(loadRegistry({ fetchImpl: async () => res(doc) }))
  }
  await assert.rejects(loadRegistry({ fetchImpl: async () => res({}, 404) }), /HTTP 404/)
})

test('loadRegistry:无 id 指针使用映射键,非对象游戏记录被拒绝', async () => {
  assert.deepEqual((await loadRegistry({ fetchImpl: async () => res({ games: [], installed: {
    a: { generation: 'g1', entry_count: 0, complete: false },
  } }) })).installed.a, { id: 'a', generation: 'g1', entry_count: 0, complete: false })
  for (const game of [null, [], '']) {
    await assert.rejects(loadRegistry({ fetchImpl: async () => res({ games: [game], installed: {} }) }))
    await assert.rejects(loadRegistry({ fetchImpl: async () => res({ games: [], installed: { a: game } }) }))
  }
})

test('loadGeneration:请求坐标可补齐精简响应,但不能掩盖显式错误身份', async () => {
  assert.deepEqual(await loadGeneration('/lib/', 'a', 'g1', {
    fetchImpl: async () => res({ schema: 1, entries: [], script: 'no' }),
  }), { game: 'a', generation: 'g1', entries: [] })
  for (const doc of [{ schema: 1, game: 'b', generation: 'g1', entries: [] },
    { schema: 1, game: 'a', generation: 'g2', entries: [] }, { schema: 1, game: null, entries: [] },
    { schema: 1 }, { schema: 2, entries: [] }, null]) {
    await assert.rejects(loadGeneration('/lib', 'a', 'g1', { fetchImpl: async () => res(doc) }))
  }
  await assert.rejects(loadGeneration('/lib', 'a', 'g1', { fetchImpl: async () => res({}, 404) }), /HTTP 404/)
})

test('loadGeneration:透传代际 source 身份,供派生目录做严格校验', async () => {
  const source = { asset_version: 'v1', catalog_hash: 'a'.repeat(64) }
  const result = await loadGeneration('/lib', 'dotabyss', 'g0001', {
    fetchImpl: async () => res({ schema: 1, entries: [], source }),
  })
  assert.deepEqual(result.source, source)
  assert.deepEqual(result, { game: 'dotabyss', generation: 'g0001', entries: [], source })
  for (const bad of [{ asset_version: 'v1' }, { ...source, asset_version: '' }, { ...source, catalog_hash: 7 }, null]) {
    await assert.rejects(loadGeneration('/lib', 'dotabyss', 'g0001', {
      fetchImpl: async () => res({ schema: 1, entries: [], source: bad }),
    }))
  }
})

test('loadGeneration:空值、null 和点路径坐标不能被当成成功索引', async () => {
  for (const args of [['', 'a', 'g1'], [null, 'a', 'g1'], ['/lib', '', 'g1'],
    ['/lib', 'a', ''], ['/lib', null, 'g1'], ['/lib', '..', 'g1'], ['/lib', 'a', '.'],
    ['/lib', 'a/b', 'g1'], ['/lib', 'a', 'g/1'], ['/lib', 'a\\b', 'g1'], ['/lib', 'a', 'g:1']]) {
    await assert.rejects(loadGeneration(...args, { fetchImpl: async () => res({ schema: 1, entries: [] }) }))
  }
})
