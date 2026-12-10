import assert from 'node:assert/strict'
import test from 'node:test'
import { cardModel, catalogMap, defaultCatalog } from '../../viewer/app/core/game-catalog.js'

test('defaultCatalog:按 id 与 name 生成后端一致的缺省项', () => {
  assert.deepEqual(defaultCatalog({ id: 'demo', name: '示例游戏' }), {
    title: '示例游戏', tagline: '', icon: 'app/assets/games/demo/icon.png',
    cover: 'cover-default', stats: ['剧情', '角色'], import: false, href: '/demo',
  })
  assert.equal(defaultCatalog(null), null)
  assert.equal(defaultCatalog({ id: 'demo', name: '' }), null)
})

test('cardModel:合并部分覆盖并独立复制 stats', () => {
  const game = {
    id: 'demo', name: '原名', catalog: {
      title: '卡片名称', tagline: '剧情档案', icon: 'app/assets/demo/mark.svg',
      cover: 'cover-demo', stats: ['章节', '人物'], import: true, href: '/archive/demo', tag: '档案',
    },
  }
  const model = cardModel(game)
  assert.deepEqual(model, {
    id: 'demo', title: '卡片名称', tagline: '剧情档案', icon: 'app/assets/demo/mark.svg',
    cover: 'cover-demo', stats: ['章节', '人物'], import: true, href: '/archive/demo', tag: '档案',
  })
  model.stats[0] = '修改'
  assert.deepEqual(game.catalog.stats, ['章节', '人物'])

  assert.deepEqual(cardModel({ id: 'basic', name: '默认游戏', catalog: { tagline: '说明' } }), {
    id: 'basic', title: '默认游戏', tagline: '说明', icon: 'app/assets/games/basic/icon.png',
    cover: 'cover-default', stats: ['剧情', '角色'], import: false, href: '/basic', tag: undefined,
  })
})

test('catalogMap:缺失 catalog 使用缺省值，gameError 条目仍可保留给应用列表', () => {
  const map = catalogMap({ games: [
    { id: 'plain', name: '普通游戏' },
    { id: 'broken', name: '损坏游戏', gameError: '缺少 game.json' },
  ] })
  assert.deepEqual(map.plain, defaultCatalog({ id: 'plain', name: '普通游戏' }))
  assert.deepEqual(map.broken, defaultCatalog({ id: 'broken', name: '损坏游戏' }))
})

test('catalogMap:跳过无效条目、重复 id 与无效 catalog', () => {
  const map = catalogMap({ games: [
    null,
    { id: 'missing-name' },
    { id: 'bad-catalog', name: '无效', catalog: [] },
    { id: 'same', name: '首条', catalog: { title: '首条覆盖' } },
    { id: 'same', name: '重复', catalog: { title: '不应覆盖' } },
  ] })
  assert.deepEqual(Object.keys(map), ['same'])
  assert.equal(map.same.title, '首条覆盖')
  assert.equal(Object.hasOwn(map, 'bad-catalog'), false)
  assert.deepEqual(Object.keys(catalogMap(null)), [])
})

test('stats 防御:字段缺失、长度错误或内容无效时回落到两个缺省标签', () => {
  for (const stats of [undefined, null, '剧情', [], ['章节'], ['章节', ''], ['章节', null], ['章节', '角色', '语音']]) {
    const model = cardModel({ id: 'demo', name: '示例', catalog: { stats } })
    assert.deepEqual(model.stats, ['剧情', '角色'])
  }
  assert.deepEqual(cardModel({ id: 'demo', name: '示例', catalog: { stats: ['章节', '人物'] } }).stats,
    ['章节', '人物'])
})
