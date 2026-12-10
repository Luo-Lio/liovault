import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import {
  batchPickList, batchSummary, createBatchDownload, orderCategories,
} from '../../viewer/app/core/batch-download.js'

const characters = [
  { id: 'c1', name: '角色一' },
  { id: 'c2', name: '角色二' },
  { id: 'c1', name: '重复角色' },
]

const categories = [
  { id: 'story', label: '剧情' },
  { id: 'card', label: '卡片' },
  { id: 'photo', label: 'スチル' },
]

test('batchPickList:空选择返回空数组,不把角色当成已选', () => {
  assert.deepEqual(batchPickList(characters, categories, new Map()), [])
  assert.deepEqual(batchPickList(characters, categories, null), [])
  assert.deepEqual(batchPickList(characters, categories, {}), [])
})

test('batchPickList:按角色去重,分类顺序跟随声明,未知分类丢弃', () => {
  const selection = new Map([
    ['c1', new Set(['photo', 'story', 'unknown'])],
    ['c2', new Set(['card', 'story'])],
  ])

  assert.deepEqual(batchPickList(characters, categories, selection), [
    { id: 'c1', categories: ['story', 'photo'] },
    { id: 'c2', categories: ['story', 'card'] },
  ])
})

test('batchPickList:接受普通对象,跳过没有选择与非法角色', () => {
  const picks = batchPickList(
    [...characters, null, { name: '没有 id' }, { id: '' }],
    categories,
    { c2: ['card'] },
  )
  assert.deepEqual(picks, [{ id: 'c2', categories: ['card'] }])
})

test('batchSummary:每类人数与任务数按分类各算一个任务', () => {
  const picks = [
    { id: 'c1', categories: ['story', 'card'] },
    { id: 'c2', categories: ['card'] },
  ]
  assert.deepEqual(batchSummary(picks, categories), {
    characters: 2,
    tasks: 2,
    categories: [
      { id: 'story', label: '剧情', characters: 1 },
      { id: 'card', label: '卡片', characters: 2 },
      { id: 'photo', label: 'スチル', characters: 0 },
    ],
  })
})

test('batchSummary:重复 pick、重复分类与重复角色都不重复计数', () => {
  const picks = [
    { id: 'c1', categories: ['story', 'story', 'story'] },
    { id: 'c1', categories: ['story', 'card'] },
    { id: 'c2', categories: ['card', 'card'] },
  ]
  assert.deepEqual(batchSummary(picks, categories), {
    characters: 2,
    tasks: 2,
    categories: [
      { id: 'story', label: '剧情', characters: 1 },
      { id: 'card', label: '卡片', characters: 2 },
      { id: 'photo', label: 'スチル', characters: 0 },
    ],
  })
})

test('batchSummary:空选择与未知分类不计入汇总', () => {
  assert.deepEqual(batchSummary([], categories), {
    characters: 0,
    tasks: 0,
    categories: [
      { id: 'story', label: '剧情', characters: 0 },
      { id: 'card', label: '卡片', characters: 0 },
      { id: 'photo', label: 'スチル', characters: 0 },
    ],
  })
  assert.deepEqual(batchSummary([{ id: 'c1', categories: ['nope'] }], categories).characters, 0)
})

test('createBatchDownload:Node 环境没有 document 时返回 null', () => {
  assert.equal(createBatchDownload({
    title: '批量下载', characters, categories,
    buildPayloads: () => [],
    onStart: async () => {},
  }), null)
})

test('orderCategories:子项紧跟父项,父项声明在后也排在前面', () => {
  assert.deepEqual(
    orderCategories([
      { id: 'story', label: '剧情' },
      { id: 'card', label: '卡片' },
      { id: 'r18', label: '仅 R18', parent: 'story' },
    ]).map((category) => category.id),
    ['story', 'r18', 'card'],
  )
  assert.deepEqual(
    orderCategories([
      { id: 'r18', parent: 'story' },
      { id: 'story' },
      { id: 'voice' },
    ]).map((category) => category.id),
    ['story', 'r18', 'voice'],
  )
})

test('orderCategories:没有 parent 的分类保持原样,悬空或自指父项按顶层处理', () => {
  assert.deepEqual(
    orderCategories(categories).map((category) => category.id),
    categories.map((category) => category.id),
  )
  assert.deepEqual(
    orderCategories([
      { id: 'card' },
      { id: 'ghost', parent: 'missing' },
      { id: 'self', parent: 'self' },
    ]).map((category) => category.id),
    ['card', 'ghost', 'self'],
  )
  assert.deepEqual(orderCategories(null), [])
})

test('弹窗:子分类带 ↳ 标记并缩进,样式与父项区分', () => {
  const source = readFileSync(
    new URL('../../viewer/app/core/batch-download.js', import.meta.url), 'utf8',
  )
  const css = readFileSync(
    new URL('../../viewer/app/core/batch-download.css', import.meta.url), 'utf8',
  )
  assert.match(source, /category\.parent/u)
  assert.match(source, /'↳'/u)
  assert.match(source, /batchdl-cat-mark/u)
  assert.match(source, /batchdl-child-mark/u)
  assert.match(source, /classList\.add\('is-child'\)/u)
  assert.match(css, /\.batchdl-cat\.is-child\s*\{[^}]*margin-inline-start/u)
  assert.match(css, /\.batchdl-check\.is-child\s*\{[^}]*margin-inline-start/u)
  assert.match(css, /\.batchdl-check\.is-child \.batchdl-check-chip\s*\{[^}]*font-weight:\s*400/u)
})
