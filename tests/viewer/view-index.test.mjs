/**
 * 观看层统一数据入口用例。
 *
 * 覆盖:有分片时按 kind 逐片取并拼成条目表、`kinds` 只取指定类别、分片身份不符
 * 时退回完整索引、端点不可用时改读库内分片清单、旧代际(service 说 full)退回
 * 完整索引、分片声明越界被过滤、坏分片显式报错。
 */
import assert from 'node:assert/strict'
import test from 'node:test'
import { loadViewIndex, loadViewVoiceEntries, voiceSelector } from '../../viewer/app/core/view-index.js'
import { res } from './helpers.mjs'

const ROOT = '/lib'
const GAME = 'tskx'
const GEN = 'g0051'

/** 造一条分片条目(观看层只读这几个字段)。 @param {string} key - 条目 key。 @returns {object} 条目。 */
const entry = (key) => ({ key, kind: 'chara', group: 'g', tags: [], files: [{ role: 'texture', path: `assets/${key}.png` }] })

/**
 * 造一个按 URL 查表的假 fetch。
 * @param {Record<string, any>} table - URL → JSON 文档(值为 Error 时模拟网络失败)。
 * @param {string[]} [seen] - 记录请求过的 URL。
 * @returns {(url: string) => Promise<object>} fetch 替身。
 */
function fakeFetch(table, seen = []) {
  return async (url) => {
    seen.push(url)
    if (!Object.hasOwn(table, url)) return res({ error: 'not found' }, 404)
    const value = table[url]
    if (value instanceof Error) throw value
    return res(value)
  }
}

/** 一份"服务端说这一代有分片"的清单。 @param {object[]} [shards] - 分片声明。 @returns {object} 清单。 */
function manifest(shards = [
  { kind: 'chara', path: `derived/${GAME}/view/chara.json`, entries: 2 },
  { kind: 'voice', path: `derived/${GAME}/view/voice.json`, entries: 1 },
]) {
  return { schema: 1, game: GAME, generation: GEN, source: 'split', counts: { entries: 3, kinds: {} }, shards }
}

test('有分片:逐片取回并拼成条目表,顺序沿用清单', async () => {
  const seen = []
  const fetchImpl = fakeFetch({
    [`/api/games/${GAME}/view`]: manifest(),
    [`${ROOT}/derived/${GAME}/view/chara.json`]: { schema: 1, game: GAME, generation: GEN, kind: 'chara', entries: [entry('a'), entry('b')] },
    [`${ROOT}/derived/${GAME}/view/voice.json`]: { schema: 1, game: GAME, generation: GEN, kind: 'voice', entries: [entry('c')] },
  }, seen)

  const view = await loadViewIndex(ROOT, GAME, GEN, { fetchImpl })
  assert.equal(view.source, 'split')
  assert.deepEqual(view.entries.map((row) => row.key), ['a', 'b', 'c'])
  assert.deepEqual(view.counts, { entries: 3, kinds: { chara: 2, voice: 1 } })
  // 端点先问,再按清单顺序串行取片。
  assert.deepEqual(seen, [
    `/api/games/${GAME}/view`,
    `${ROOT}/derived/${GAME}/view/chara.json`,
    `${ROOT}/derived/${GAME}/view/voice.json`,
  ])
})

test('entryState:带来源身份,并按不完整键还原 complete', async () => {
  const seen = []
  const fetchImpl = fakeFetch({
    [`/api/games/${GAME}/view?entryState=1`]: {
      ...manifest([{ kind: 'chara', path: `derived/${GAME}/view/chara.json`, entries: 2 }]),
      sourceIdentity: { asset_version: 'v1', catalog_hash: 'h1' },
      incomplete: ['b'],
    },
    [`${ROOT}/derived/${GAME}/view/chara.json`]: {
      schema: 1, game: GAME, generation: GEN, kind: 'chara', entries: [entry('a'), entry('b')],
    },
  }, seen)

  const view = await loadViewIndex(ROOT, GAME, GEN, { fetchImpl, entryState: true })
  assert.equal(seen[0], `/api/games/${GAME}/view?entryState=1`)
  assert.deepEqual(view.sourceIdentity, { asset_version: 'v1', catalog_hash: 'h1' })
  assert.equal(view.entryState, true)
  assert.deepEqual(view.entries.map((row) => [row.key, row.complete]), [['a', true], ['b', false]])
})

test('entryState 形状不对:忽略状态字段,分片照常可用', async () => {
  const fetchImpl = fakeFetch({
    [`/api/games/${GAME}/view?entryState=1`]: {
      ...manifest([{ kind: 'chara', path: `derived/${GAME}/view/chara.json`, entries: 1 }]),
      sourceIdentity: { asset_version: '', catalog_hash: 'h1' },
      incomplete: 'b',
    },
    [`${ROOT}/derived/${GAME}/view/chara.json`]: {
      schema: 1, game: GAME, generation: GEN, kind: 'chara', entries: [entry('a')],
    },
  })

  const view = await loadViewIndex(ROOT, GAME, GEN, { fetchImpl, entryState: true })
  assert.equal(view.source, 'split')
  assert.equal(view.sourceIdentity, undefined)
  assert.equal(view.entryState, undefined)
  assert.equal(Object.hasOwn(view.entries[0], 'complete'), false)
})

test('同类多片(语音按前缀拆):counts 按 kind 累加', async () => {
  const shards = [
    { kind: 'chara', path: `derived/${GAME}/view/chara.json`, entries: 1 },
    { kind: 'voice', path: `derived/${GAME}/view/voice-a014.json`, entries: 2, selector: 'a014' },
    { kind: 'voice', path: `derived/${GAME}/view/voice-a015.json`, entries: 1, selector: 'a015' },
  ]
  const fetchImpl = fakeFetch({
    [`/api/games/${GAME}/view`]: manifest(shards),
    [`${ROOT}/derived/${GAME}/view/chara.json`]: {
      schema: 1, game: GAME, generation: GEN, kind: 'chara', entries: [entry('a')],
    },
    [`${ROOT}/derived/${GAME}/view/voice-a014.json`]: {
      schema: 1, game: GAME, generation: GEN, kind: 'voice', selector: 'a014', entries: [entry('v1'), entry('v2')],
    },
    [`${ROOT}/derived/${GAME}/view/voice-a015.json`]: {
      schema: 1, game: GAME, generation: GEN, kind: 'voice', selector: 'a015', entries: [entry('v3')],
    },
  })

  const view = await loadViewIndex(ROOT, GAME, GEN, { fetchImpl })
  assert.deepEqual(view.counts.kinds, { chara: 1, voice: 3 })
  assert.deepEqual(view.entries.map((row) => row.key), ['a', 'v1', 'v2', 'v3'])
})

test('kinds:只取指定类别,不把其余分片也拉下来', async () => {
  const seen = []
  const fetchImpl = fakeFetch({
    [`/api/games/${GAME}/view`]: manifest(),
    [`${ROOT}/derived/${GAME}/view/voice.json`]: { schema: 1, game: GAME, generation: GEN, kind: 'voice', entries: [entry('c')] },
  }, seen)

  const view = await loadViewIndex(ROOT, GAME, GEN, { fetchImpl, kinds: ['voice'] })
  assert.deepEqual(view.entries.map((row) => row.key), ['c'])
  assert.deepEqual(view.counts.kinds, { voice: 1 })
  assert.equal(seen.filter((url) => url.endsWith('chara.json')).length, 0)
})

test('kinds 过滤掉全部分片时返回空的 split,不退回完整索引', async () => {
  const fetchImpl = fakeFetch({ [`/api/games/${GAME}/view`]: manifest() })
  const view = await loadViewIndex(ROOT, GAME, GEN, { fetchImpl, kinds: ['story'] })
  assert.equal(view.source, 'split')
  assert.deepEqual(view.entries, [])
  assert.deepEqual(view.counts.kinds, {})
})

test('分片属于别的代际:整份清单不认,退回完整索引', async () => {
  const fetchImpl = fakeFetch({
    [`/api/games/${GAME}/view`]: { ...manifest(), generation: 'g0001' },
    [`${ROOT}/derived/${GAME}/index.json`]: { schema: 1, game: GAME, generation: GEN, entries: [] },
  })
  const view = await loadViewIndex(ROOT, GAME, GEN, { fetchImpl })
  assert.equal(view.source, 'full')
})

test('服务端说 full(旧代际):退回完整索引', async () => {
  const fetchImpl = fakeFetch({
    [`/api/games/${GAME}/view`]: { schema: 1, game: GAME, generation: GEN, source: 'full', indexPath: `derived/${GAME}/index.json`, counts: { entries: 0, kinds: {} }, shards: [] },
    [`${ROOT}/derived/${GAME}/index.json`]: {
      schema: 1, game: GAME, generation: GEN,
      entries: [{ key: 'k', kind: 'bg', group: 'g', tags: [], files: [], source_bundles: [], depends_on: [], complete: true, ext: {} }],
    },
  })
  const view = await loadViewIndex(ROOT, GAME, GEN, { fetchImpl })
  assert.equal(view.source, 'full')
  assert.deepEqual(view.entries.map((row) => row.key), ['k'])
})

test('端点不可用(旧服务):改读库内分片清单', async () => {
  const seen = []
  const fetchImpl = fakeFetch({
    [`${ROOT}/derived/${GAME}/view/index.json`]: { ...manifest(), source: undefined },
    [`${ROOT}/derived/${GAME}/view/chara.json`]: { schema: 1, game: GAME, generation: GEN, kind: 'chara', entries: [entry('a')] },
    [`${ROOT}/derived/${GAME}/view/voice.json`]: { schema: 1, game: GAME, generation: GEN, kind: 'voice', entries: [] },
  }, seen)
  const view = await loadViewIndex(ROOT, GAME, GEN, { fetchImpl })
  assert.equal(view.source, 'split')
  assert.ok(seen[0].startsWith('/api/'))
  assert.ok(seen.includes(`${ROOT}/derived/${GAME}/view/index.json`))
})

test('稳定 view 地址返回旧式视觉索引时退回完整索引', async () => {
  const fetchImpl = fakeFetch({
    [`/api/games/${GAME}/view`]: new Error('endpoint unavailable'),
    [`${ROOT}/derived/${GAME}/view/index.json`]: {
      schema: 1,
      game: GAME,
      generation: GEN,
      counts: { entries: 1 },
      entries: [entry('legacy-view-entry')],
    },
    [`${ROOT}/derived/${GAME}/index.json`]: {
      schema: 1,
      game: GAME,
      generation: GEN,
      entries: [{
        key: 'full-index-entry',
        kind: 'chara',
        group: 'g',
        tags: [],
        files: [],
        source_bundles: [],
        depends_on: [],
        complete: true,
        ext: {},
      }],
    },
  })

  const view = await loadViewIndex(ROOT, GAME, GEN, { fetchImpl })

  assert.equal(view.source, 'full')
  assert.deepEqual(view.entries.map((row) => row.key), ['full-index-entry'])
})

test('两路都拿不到(无端点也无分片):退回完整索引', async () => {
  const fetchImpl = fakeFetch({
    [`${ROOT}/derived/${GAME}/index.json`]: { schema: 1, game: GAME, generation: GEN, entries: [] },
  })
  const view = await loadViewIndex(ROOT, GAME, GEN, { fetchImpl })
  assert.equal(view.source, 'full')
  assert.deepEqual(view.counts, { entries: 0, kinds: {} })
})

test('越界的分片声明被过滤:不许拼出 view/ 之外的路径', async () => {
  const seen = []
  const fetchImpl = fakeFetch({
    [`/api/games/${GAME}/view`]: manifest([
      { kind: 'chara', path: `derived/${GAME}/view/../index.json`, entries: 1 },
      { kind: 'voice', path: `derived/${GAME}/view-old/voice.json`, entries: 1 },
      { kind: 'bg', path: `derived/${GAME}/view/bg.json`, entries: 1 },
    ]),
    [`${ROOT}/derived/${GAME}/view/bg.json`]: { schema: 1, game: GAME, generation: GEN, kind: 'bg', entries: [entry('z')] },
  }, seen)
  const view = await loadViewIndex(ROOT, GAME, GEN, { fetchImpl })
  assert.deepEqual(view.entries.map((row) => row.key), ['z'])
  assert.equal(seen.length, 2)
})

test('分片身份不符(片写的是别的代际)时显式报错,不静默当空', async () => {
  const fetchImpl = fakeFetch({
    [`/api/games/${GAME}/view`]: manifest([{ kind: 'chara', path: `derived/${GAME}/view/chara.json`, entries: 1 }]),
    [`${ROOT}/derived/${GAME}/view/chara.json`]: { schema: 1, game: GAME, generation: 'g0001', kind: 'chara', entries: [] },
  })
  await assert.rejects(loadViewIndex(ROOT, GAME, GEN, { fetchImpl }), /分片身份不匹配/)
})

test('不安全的文件路径在分片校验时被拒绝', async () => {
  const fetchImpl = fakeFetch({
    [`/api/games/${GAME}/view`]: manifest([{ kind: 'chara', path: `derived/${GAME}/view/chara.json`, entries: 1 }]),
    [`${ROOT}/derived/${GAME}/view/chara.json`]: {
      schema: 1, game: GAME, generation: GEN, kind: 'chara',
      entries: [{ key: 'k', kind: 'chara', group: 'g', tags: [], files: [{ role: 'texture', path: '../etc/passwd' }] }],
    },
  })
  await assert.rejects(loadViewIndex(ROOT, GAME, GEN, { fetchImpl }), /安全的相对路径/)
})

test('game/generation 不允许点路径', async () => {
  for (const [game, generation] of [['..', GEN], [GAME, '..'], ['a/b', GEN], [GAME, 'g/1']]) {
    await assert.rejects(loadViewIndex(ROOT, game, generation, { fetchImpl: async () => res({}) }), /安全的单段路径/)
  }
})

test('skipKinds:首屏不取语音,其余分片照常', async () => {
  const seen = []
  const fetchImpl = fakeFetch({
    [`/api/games/${GAME}/view`]: manifest(),
    [`${ROOT}/derived/${GAME}/view/chara.json`]: { schema: 1, game: GAME, generation: GEN, kind: 'chara', entries: [entry('a')] },
    [`${ROOT}/derived/${GAME}/view/voice.json`]: { schema: 1, game: GAME, generation: GEN, kind: 'voice', entries: [entry('v')] },
  }, seen)

  const view = await loadViewIndex(ROOT, GAME, GEN, { fetchImpl, skipKinds: ['voice'] })
  assert.deepEqual(view.entries.map((row) => row.key), ['a'])
  assert.equal(seen.some((url) => url.endsWith('voice.json')), false)
})

test('voiceSelector:取第一个下划线之前的部分,非法前缀归 misc', () => {
  assert.equal(voiceSelector('a014_002_0001'), 'a014')
  assert.equal(voiceSelector('Assets/Sound/Voice/MainScenario0001/a014_002_0001.ogg'), 'a014')
  assert.equal(voiceSelector('TSKM03002_000001'), 'TSKM03002')
  assert.equal(voiceSelector('vo_z1051001_0003'), 'vo-z1051001')
  assert.equal(voiceSelector('a@014_1'), 'misc')
  assert.equal(voiceSelector(''), 'misc')
})

test('语音按需:只取剧本前缀对应的子分片', async () => {
  const seen = []
  const voiceManifest = manifest([
    { kind: 'chara', path: `derived/${GAME}/view/chara.json`, entries: 1 },
    { kind: 'voice', path: `derived/${GAME}/view/voice-a014.json`, entries: 1, selector: 'a014' },
    { kind: 'voice', path: `derived/${GAME}/view/voice-a015.json`, entries: 1, selector: 'a015' },
  ])
  const fetchImpl = fakeFetch({
    [`/api/games/${GAME}/view`]: voiceManifest,
    [`${ROOT}/derived/${GAME}/view/voice-a014.json`]: {
      schema: 1, game: GAME, generation: GEN, kind: 'voice', selector: 'a014', entries: [entry('a014_1')],
    },
  }, seen)

  const rows = await loadViewVoiceEntries(ROOT, GAME, GEN, ['a014_002_0001', 'a014_002_0002'], { fetchImpl })
  assert.deepEqual(rows.map((row) => row.key), ['a014_1'])
  assert.deepEqual(seen, [
    `/api/games/${GAME}/view`,
    `${ROOT}/derived/${GAME}/view/voice-a014.json`,
  ])
})

test('旧库整片语音:没有 selector 时整片取回', async () => {
  const fetchImpl = fakeFetch({
    [`/api/games/${GAME}/view`]: manifest(),
    [`${ROOT}/derived/${GAME}/view/voice.json`]: {
      schema: 1, game: GAME, generation: GEN, kind: 'voice', entries: [entry('v1'), entry('v2')],
    },
  })

  const rows = await loadViewVoiceEntries(ROOT, GAME, GEN, ['a014_1'], { fetchImpl })
  assert.deepEqual(rows.map((row) => row.key), ['v1', 'v2'])
})

test('完整索引本来就有语音:不重复取分片', async () => {
  const fetchImpl = fakeFetch({
    [`/api/games/${GAME}/view`]: { schema: 1, game: GAME, generation: GEN, source: 'full', shards: [] },
  })
  assert.equal(await loadViewVoiceEntries(ROOT, GAME, GEN, ['a014_1'], { fetchImpl }), null)
})

test('语音子分片 selector 不符时显式报错', async () => {
  const fetchImpl = fakeFetch({
    [`/api/games/${GAME}/view`]: manifest([
      { kind: 'voice', path: `derived/${GAME}/view/voice-a014.json`, entries: 1, selector: 'a014' },
    ]),
    [`${ROOT}/derived/${GAME}/view/voice-a014.json`]: {
      schema: 1, game: GAME, generation: GEN, kind: 'voice', selector: 'a015', entries: [],
    },
  })
  await assert.rejects(
    loadViewVoiceEntries(ROOT, GAME, GEN, ['a014_1'], { fetchImpl }),
    /分片身份不匹配/,
  )
})
