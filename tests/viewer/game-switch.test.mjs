import assert from 'node:assert/strict'
import test from 'node:test'
import { mountGameSwitch, switchItems } from '../../viewer/app/core/game-switch.js'

test('switchItems:按注册顺序读取 catalog 并排除当前游戏与错误项', () => {
  const registry = {
    games: [
      { id: 'first', name: '旧名称', catalog: {
        title: '目录名称', tagline: '目录说明', icon: 'app/assets/games/first/cover.webp', href: '/library/first',
      } },
      { id: 'current', name: '当前游戏' },
      { id: 'broken', name: '不可用游戏', gameError: '缺少 game.json' },
      { id: 'last', name: '最后一个' },
      { id: 'not-installed', name: '未安装', catalog: { title: '未安装游戏', icon: 'app/assets/games/not-installed/icon.png', href: '/not-installed' } },
    ],
    installed: { first: {}, current: {}, broken: {}, last: {} },
  }
  const before = structuredClone(registry)

  assert.deepEqual(switchItems(registry, 'current'), [
    { id: 'first', title: '目录名称', tagline: '目录说明', icon: '/app/assets/games/first/cover.webp', href: '/library/first' },
    { id: 'last', title: '最后一个', tagline: '', icon: '/app/assets/games/last/icon.png', href: '/last' },
  ])
  assert.deepEqual(registry, before)
})

test('switchItems:缺少或非法 catalog 字段时使用游戏名称与本地默认路径', () => {
  assert.deepEqual(switchItems({ games: [
    { id: 'new-game', name: '新游戏' },
    { id: 'partial', name: '部分配置', catalog: { title: '', tagline: ' 说明 ', icon: 'https://example.invalid/icon.png', href: '//example.invalid' } },
  ], installed: { 'new-game': {}, partial: {} } }, 'other'), [
    { id: 'new-game', title: '新游戏', tagline: '', icon: '/app/assets/games/new-game/icon.png', href: '/new-game' },
    { id: 'partial', title: '部分配置', tagline: '说明', icon: '/app/assets/games/partial/icon.png', href: '/partial' },
  ])
})

test('switchItems:只返回已安装游戏，当前游戏即使已安装也跳过', () => {
  const registry = {
    games: [
      { id: 'installed', name: '已安装', catalog: { title: '已安装标题' } },
      { id: 'current', name: '当前游戏', catalog: { title: '当前标题' } },
      { id: 'not-installed', name: '未安装', catalog: { title: '未安装标题' } },
    ],
    installed: { installed: {}, current: {} },
  }

  assert.deepEqual(switchItems(registry, 'current'), [
    { id: 'installed', title: '已安装标题', tagline: '', icon: '/app/assets/games/installed/icon.png', href: '/installed' },
  ])
  assert.deepEqual(switchItems({ games: registry.games }, 'current'), [])
  assert.deepEqual(switchItems({ ...registry, installed: [] }, 'current'), [])
})

test('switchItems:坏响应与无效记录返回空列表或跳过，不抛错', () => {
  assert.deepEqual(switchItems(null, 'current'), [])
  assert.deepEqual(switchItems({ games: null, installed: {} }, 'current'), [])
  assert.deepEqual(switchItems({ games: [null, {}, { id: '', name: '无 id' }, { id: 'failed', gameError: null }], installed: { failed: {} } }, 'current'), [])
})

class FakeElement {
  constructor(tagName, ownerDocument) {
    this.tagName = tagName
    this.ownerDocument = ownerDocument
    this.attributes = new Map()
    this.children = []
    this.hidden = false
    this.parentElement = null
    this.className = ''
    this._text = ''
  }

  setAttribute(name, value) { this.attributes.set(name, String(value)) }
  getAttribute(name) { return this.attributes.get(name) ?? null }
  append(...nodes) {
    for (const node of nodes) {
      node.parentElement = this
      this.children.push(node)
    }
  }
  replaceChildren(...nodes) {
    for (const child of this.children) child.parentElement = null
    this.children = []
    this._text = ''
    this.append(...nodes)
  }
  closest(selector) {
    const names = selector.split(',').map((part) => part.trim().replace(/^\./u, ''))
    let node = this
    while (node) {
      if (names.some((name) => String(node.className).split(/\s+/u).includes(name))) return node
      node = node.parentElement
    }
    return null
  }
  set textContent(value) { this.children = []; this._text = String(value) }
  get textContent() { return this._text + this.children.map((node) => node.textContent).join('') }
}

function fakeMenu() {
  const doc = { createElement: (tagName) => new FakeElement(tagName, doc) }
  const menu = doc.createElement('div')
  menu.hidden = true
  const container = doc.createElement('div')
  container.className = 'pa-switch-game'
  container.append(menu)
  return { doc, menu, container }
}

test('mountGameSwitch:读取校验后的注册表，保留 hidden 并使用页面传入的样式类', async () => {
  const { menu } = fakeMenu()
  let requestedUrl = ''
  const nodes = await mountGameSwitch(menu, 'current', {
    item: 'pa-game-item', icon: 'pa-game-icon', copy: 'pa-game-copy',
  }, {
    fetchImpl: async (url) => {
      requestedUrl = url
      return { status: 200, json: async () => ({ games: [
        { id: 'current', name: '当前' },
        { id: 'next', name: '旧名', catalog: { title: '<像素深渊>', tagline: '剧情放映厅', icon: 'app/assets/games/next/icon.ico', href: '/next' } },
      ], installed: {
        current: { generation: 'g1', entry_count: 0, complete: false },
        next: { generation: 'g1', entry_count: 0, complete: false },
      } }) }
    },
  })

  assert.equal(requestedUrl, '/registry.json')
  assert.equal(menu.hidden, true)
  assert.deepEqual(menu.children, nodes)
  assert.equal(nodes.length, 1)
  assert.equal(nodes[0].className, 'pa-game-item')
  assert.equal(nodes[0].getAttribute('role'), 'menuitem')
  assert.equal(nodes[0].getAttribute('href'), '/next')
  assert.equal(nodes[0].children[0].className, 'pa-game-icon')
  assert.equal(nodes[0].children[0].getAttribute('src'), '/app/assets/games/next/icon.ico')
  assert.equal(nodes[0].children[1].className, 'pa-game-copy')
  assert.equal(nodes[0].children[1].children[0].textContent, '<像素深渊>')
  assert.equal(nodes[0].children[1].children[1].textContent, '剧情放映厅')
})

test('mountGameSwitch:没有其他已安装游戏时隐藏切换容器', async () => {
  const { menu, container } = fakeMenu()

  assert.deepEqual(await mountGameSwitch(menu, 'current', {}, {
    fetchImpl: async () => ({ status: 200, json: async () => ({
      games: [{ id: 'current', name: '当前' }, { id: 'new', name: '未安装', catalog: { title: '未安装游戏' } }],
      installed: { current: { generation: 'g1', entry_count: 0, complete: false } },
    }) }),
  }), [])
  assert.equal(container.hidden, true)
  assert.equal(menu.hidden, true)
  assert.deepEqual(menu.children, [])
})

test('mountGameSwitch:请求失败时隐藏容器、警告且不改菜单内容', async () => {
  const { menu, doc, container } = fakeMenu()
  const existing = doc.createElement('a')
  menu.append(existing)
  const warnings = []
  const originalWarn = console.warn
  console.warn = (...args) => warnings.push(args)

  try {
    assert.deepEqual(await mountGameSwitch(menu, 'current', {}, {
      fetchImpl: async () => { throw new Error('offline') },
    }), [])
  } finally {
    console.warn = originalWarn
  }
  assert.deepEqual(menu.children, [existing])
  assert.equal(menu.hidden, true)
  assert.equal(container.hidden, true)
  assert.equal(warnings.length, 1)
  assert.match(warnings[0][0], /游戏切换菜单加载失败/u)
  assert.match(warnings[0][1].message, /offline/u)
})
