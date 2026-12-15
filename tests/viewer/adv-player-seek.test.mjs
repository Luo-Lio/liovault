import assert from 'node:assert/strict'
import test from 'node:test'
import { attachPlayer } from '../../viewer/app/core/adv-player.js'

/** 轻量 DOM 节点,仅实现 ADV 播放层访问的接口。 */
class FakeNode {
  constructor(tagName = 'div') {
    this.tagName = tagName.toUpperCase()
    this.style = {}
    this.dataset = {}
    this.attributes = new Map()
    this.children = []
    this.parentElement = null
    this.hidden = false
    this.text = ''
    this.className = ''
    this.listeners = new Map()
    this.classList = {
      add: (...names) => names.forEach((name) => this._classes().add(name)),
      toggle: (name, force) => {
        const classes = this._classes()
        const on = force === undefined ? !classes.has(name) : Boolean(force)
        if (on) classes.add(name)
        else classes.delete(name)
        this.className = [...classes].join(' ')
        return on
      },
    }
  }

  /** @returns {Set<string>} 当前 className 的拆分集合。 */
  _classes() {
    return new Set(String(this.className).split(/\s+/u).filter(Boolean))
  }

  /** @returns {FakeNode|null} 首个子节点。 */
  get firstElementChild() { return this.children[0] ?? null }

  /** @returns {string} 节点自身与子树文本。 */
  get textContent() { return this.text + this.children.map((child) => child.textContent).join('') }

  /** @param {string} value - 新文本。 @returns {void} 清理子节点并设置文本。 */
  set textContent(value) {
    this.replaceChildren()
    this.text = String(value ?? '')
  }

  /** @param {...FakeNode} nodes - 要追加的节点。 @returns {void} */
  append(...nodes) {
    for (const node of nodes) {
      node.remove()
      node.parentElement = this
      this.children.push(node)
    }
  }

  /** @param {...FakeNode} nodes - 要前置的节点。 @returns {void} */
  prepend(...nodes) {
    for (const node of [...nodes].reverse()) {
      node.remove()
      node.parentElement = this
      this.children.unshift(node)
    }
  }

  /** @param {FakeNode} node - 新节点。 @param {FakeNode|null} before - 插入锚点。 @returns {FakeNode} */
  insertBefore(node, before) {
    node.remove()
    const index = this.children.indexOf(before)
    node.parentElement = this
    this.children.splice(index < 0 ? this.children.length : index, 0, node)
    return node
  }

  /** @param {...FakeNode} nodes - 替换为这些节点。 @returns {void} */
  replaceChildren(...nodes) {
    for (const child of this.children) child.parentElement = null
    this.children = []
    this.text = ''
    if (nodes.length) this.append(...nodes)
  }

  /** @returns {void} 从父节点移除。 */
  remove() {
    if (!this.parentElement) return
    const siblings = this.parentElement.children
    const index = siblings.indexOf(this)
    if (index >= 0) siblings.splice(index, 1)
    this.parentElement = null
  }

  /** @param {string} name - 属性名。 @param {string} value - 属性值。 @returns {void} */
  setAttribute(name, value) { this.attributes.set(name, String(value)) }

  /** @param {string} name - 属性名。 @returns {boolean} */
  hasAttribute(name) { return this.attributes.has(name) }

  /** @param {string} name - 属性名。 @returns {string|null} */
  getAttribute(name) { return this.attributes.get(name) ?? null }

  /** @param {string} type - 事件名。 @param {Function} listener - 处理器。 @returns {void} */
  addEventListener(type, listener) {
    if (!this.listeners.has(type)) this.listeners.set(type, [])
    this.listeners.get(type).push(listener)
  }

  /** @param {string} type - 事件名。 @param {Function} listener - 处理器。 @returns {void} */
  removeEventListener(type, listener) {
    const listeners = this.listeners.get(type) ?? []
    this.listeners.set(type, listeners.filter((item) => item !== listener))
  }

  /** @returns {FakeNode[]} 该伪 DOM 不含带状态图层。 */
  querySelectorAll() { return [] }

  /** @param {string} selector - 选择器。 @returns {FakeNode|null} 查找直接子节点。 */
  querySelector(selector) {
    const className = selector.match(/\.([\w-]+)/u)?.[1]
    return className ? this.children.find((node) => this._classesFor(node).has(className)) ?? null : null
  }

  /** @param {FakeNode} node - 待检查节点。 @returns {Set<string>} 类名集合。 */
  _classesFor(node) { return new Set(String(node.className).split(/\s+/u).filter(Boolean)) }

  /** @returns {{width: number, height: number}} 固定 16:9 舞台尺寸。 */
  getBoundingClientRect() { return { width: 1280, height: 720 } }
}

/** @returns {object} 可记录事件的最小文档。 */
function fakeDocument() {
  return {
    createElement: (tag) => new FakeNode(tag),
    createElementNS: (namespace, tag) => new FakeNode(tag),
    addEventListener() {},
    removeEventListener() {},
  }
}

/** @returns {{doc: object, stage: FakeNode, registry: Map<string, FakeNode>, textNode: FakeNode}} 播放器 DOM fixture。 */
function fixture() {
  const doc = fakeDocument()
  const stage = new FakeNode('section')
  const nativeRoot = new FakeNode('div')
  stage.append(nativeRoot)
  const registry = new Map()
  const window = new FakeNode('div')
  const messageText = new FakeNode('div')
  const nameText = new FakeNode('div')
  const nameBg = new FakeNode('div')
  const faceIcon = new FakeNode('div')
  registry.set('MessageWindowManager', new FakeNode('div'))
  registry.set('MessageWindowManager/MessageWindow', window)
  registry.set('MessageWindowManager/MessageWindowFull', new FakeNode('div'))
  registry.set('MessageWindowManager/MessageWindowCenter', new FakeNode('div'))
  registry.set('MessageWindowManager/MessageWindow/RootChildren/MessageTexts/MessageText', messageText)
  registry.set('MessageWindowManager/MessageWindow/RootChildren/NameText', nameText)
  registry.set('MessageWindowManager/MessageWindow/RootChildren/NameBg', nameBg)
  registry.set('MessageWindowManager/MessageWindow/RootChildren/FaceIcon', faceIcon)
  return { doc, stage, registry, textNode: messageText }
}

/** @param {string} op - 操作名。 @param {unknown[]} args - 参数。 @param {number} [line=1] - 行号。 @returns {object} 指令。 */
function instruction(op, args = [], line = 1) {
  return { op, args, line }
}

/** @param {object[]} instructions - 指令表。 @returns {object} 程序。 */
function program(instructions) { return { instructions } }

/** @param {object} [overrides] - 播放器选项覆盖。 @returns {{player: object, fixture: object, lines: object[], cursors: number[], statuses: string[]}} */
function createPlayer(instructions, overrides = {}) {
  const dom = fixture()
  const lines = []
  const cursors = []
  const statuses = []
  const player = attachPlayer({
    ...dom,
    spec: { canvas: { width: 1280, height: 720 } },
    program: program(instructions),
    backgroundOf: (name) => `/bg/${name}.png`,
    audioOf: (name) => `/audio/${name}.m4a`,
    onLine: (line) => lines.push(line),
    onCursor: (index) => cursors.push(index),
    onStatus: (status) => statuses.push(status),
    startAt: instructions.length,
    ...overrides,
  })
  return { player, fixture: dom, lines, cursors, statuses }
}

/** @param {FakeNode} node - 根節點。 @param {string} className - 類名。 @returns {FakeNode[]} 递归匹配节点。 */
function findByClass(node, className) {
  const matches = String(node.className).split(/\s+/u).includes(className) ? [node] : []
  return matches.concat(node.children.flatMap((child) => findByClass(child, className)))
}

/** @param {FakeNode} target - 含 story-text 槽位的原生节点。 @returns {FakeNode|null} 正文槽位。 */
function storyTextSlot(target) { return target.children.find((node) => node.className === 'story-text') ?? null }

/** @param {Map<number, Function>} frames - 挂起的帧回调。@returns {void} 让逐字动画在测试时完成。 */
function flushFrames(frames) {
  let guard = 0
  while (frames.size && guard < 100) {
    const pending = [...frames.values()]
    frames.clear()
    for (const callback of pending) callback(Date.now() + 10000)
    guard += 1
  }
}

/** @param {Function} callback - 同步测试体。 @returns {void} 替换并恢复浏览器计时器。 */
function withClock(callback) {
  const names = ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval', 'requestAnimationFrame', 'cancelAnimationFrame']
  const saved = new Map(names.map((name) => [name, Object.getOwnPropertyDescriptor(globalThis, name)]))
  const calls = { timeout: 0, interval: 0, frame: 0 }
  let nextId = 0
  const frames = new Map()
  globalThis.setTimeout = () => { calls.timeout += 1; return ++nextId }
  globalThis.clearTimeout = () => {}
  globalThis.setInterval = () => { calls.interval += 1; return ++nextId }
  globalThis.clearInterval = () => {}
  globalThis.requestAnimationFrame = (callback) => { calls.frame += 1; const id = ++nextId; frames.set(id, callback); return id }
  globalThis.cancelAnimationFrame = (id) => frames.delete(id)
  try {
    const result = callback({ calls, frames })
    return result
  } finally {
    for (const name of names) {
      const descriptor = saved.get(name)
      if (descriptor) Object.defineProperty(globalThis, name, descriptor)
      else delete globalThis[name]
    }
  }
}

test('seek(0):从指令表开头恢复并正常显示首句', () => {
  withClock(({ frames }) => {
    const { player, fixture: dom, lines } = createPlayer([
      instruction('text', ['春', '开场台词'], 10),
    ])

    player.seek(0)
    flushFrames(frames)

    assert.equal(player.state.cursor, 1)
    assert.equal(storyTextSlot(dom.textNode)?.textContent, '开场台词')
    assert.deepEqual(lines, [{ speaker: '春', text: '开场台词' }])
    player.destroy()
  })
})

test('speakerLabel:只改名字显示,onLine 保留原文', () => {
  withClock(({ frames }) => {
    const { player, fixture: dom, lines } = createPlayer(
      [instruction('text', ['春', '台词'], 1)],
      { speakerLabel: (name) => (name === '春' ? '小春' : name) },
    )

    player.seek(0)
    flushFrames(frames)

    const nameSlot = dom.registry.get('MessageWindowManager/MessageWindow/RootChildren/NameText')
    assert.equal(nameSlot.textContent, '小春')
    assert.deepEqual(lines, [{ speaker: '春', text: '台词' }])
    player.destroy()
  })
})

test('seek 到中间:背景、精灵、旗标和先前台词状态被重建', () => {
  withClock(({ frames }) => {
    const { player, fixture: dom, lines } = createPlayer([
      instruction('bg', ['morning'], 1),
      instruction('sprite', ['spark', '', 'EffectF'], 2),
      instruction('param', ['opened=true'], 3),
      instruction('text', ['春', '当前内容'], 4),
      instruction('waitinput', [], 5),
    ], {
      assets: { spriteOf: () => ({ kind: 'image', url: '/spark.png' }) },
    })

    player.seek(3)
    flushFrames(frames)

    assert.equal(player.state.cursor, 4)
    assert.equal(dom.stage.children.filter((node) => node.className === 'story-bg').length, 2)
    assert.equal(findByClass(dom.stage, 'story-slot').length, 1)
    assert.equal(storyTextSlot(dom.textNode)?.textContent, '当前内容')
    assert.deepEqual(lines, [{ speaker: '春', text: '当前内容' }])
    player.destroy()
  })
})

test('seek 越界收敛到有效范围', () => {
  const { player } = createPlayer([
    instruction('waitinput', []),
  ])

  player.seek(-10)
  assert.equal(player.state.cursor, 1)
  assert.equal(player.state.done, false)

  player.seek(99)
  assert.equal(player.state.cursor, 1)
  assert.equal(player.state.done, true)
  player.destroy()
})

test('连续 seek 清掉旧语音与 BGM,只保留目标行当前音轨', () => {
  withClock(({ calls }) => {
    const priorAudio = globalThis.Audio
    const audios = []
    class FakeAudio {
      constructor(src) {
        this.src = src
        this.volume = 1
        this.paused = true
        this.listeners = new Map()
        audios.push(this)
      }
      addEventListener(type, callback) { this.listeners.set(type, callback) }
      play() { this.paused = false; return Promise.resolve() }
      pause() { this.paused = true }
    }
    globalThis.Audio = FakeAudio
    try {
      const { player, fixture: dom } = createPlayer([
        instruction('bgm', ['theme'], 1),
        instruction('se', ['click'], 2),
        instruction('sprite', ['spark', '', 'EffectF'], 3),
        instruction('text', ['春', '跳过的句子', 'old-voice'], 4),
        instruction('text', ['夏', '目标句', 'target-voice'], 5),
      ], {
        assets: { spriteOf: () => ({ kind: 'image', url: '/spark.png' }) },
      })

      player.seek(4)
      const firstPlayback = audios.filter((audio) => !audio.paused)
      assert.deepEqual(firstPlayback.map((audio) => audio.src).sort(), ['/audio/target-voice.m4a', '/audio/theme.m4a'])
      player.seek(4)
      const active = audios.filter((audio) => !audio.paused)
      assert.equal(active.length, 2)
      assert.deepEqual(active.map((audio) => audio.src).sort(), ['/audio/target-voice.m4a', '/audio/theme.m4a'])
      assert.equal(player.state.cursor, 5)
      assert.equal(findByClass(dom.stage, 'story-slot').length, 1)
      assert.equal(audios.some((audio) => audio.src === '/audio/old-voice.m4a' && !audio.paused), false)
      assert.equal(audios.some((audio) => audio.src === '/audio/click.m4a' && !audio.paused), false)
      assert.equal(calls.interval, 0)
      player.destroy()
    } finally {
      if (priorAudio) globalThis.Audio = priorAudio
      else delete globalThis.Audio
    }
  })
})

test('定位到缺失 BGM 指令时只尝试播放一次', () => {
  withClock(() => {
    const lookups = []
    const { player } = createPlayer([
      instruction('bgm', ['missing-theme'], 1),
      instruction('text', ['春', '目标句'], 2),
    ], {
      audioOf: (name) => {
        lookups.push(name)
        return null
      },
    })

    player.seek(0)

    assert.deepEqual(lookups, ['missing-theme', 'missing-theme_intro', 'missing-theme_loop'])
    player.destroy()
  })
})

test('音频缺失进入缺素材状态并显示资源名称', () => {
  withClock(() => {
    const { player, statuses } = createPlayer([
      instruction('bgm', ['theme']),
      instruction('se', ['click']),
      instruction('bgvoice', ['narration']),
      instruction('bgse', ['room-tone']),
      instruction('ambience', ['rain']),
      instruction('text', ['春', '台词', 'line-voice']),
    ], { audioOf: () => null, startAt: 0 })

    const status = statuses.at(-1)
    assert.match(status, /缺素材:BGM theme/u)
    assert.match(status, /音效 click/u)
    assert.match(status, /背景语音 narration/u)
    assert.match(status, /背景音效 room-tone/u)
    assert.match(status, /环境音 rain/u)
    assert.match(status, /语音 line-voice/u)
    assert.doesNotMatch(status, /未渲染/u)
    player.destroy()
  })
})

test('已解析的音轨起播失败时记录具体资源名', async () => {
  const priorAudio = Object.getOwnPropertyDescriptor(globalThis, 'Audio')
  globalThis.Audio = class {
    addEventListener() {}
    play() { return Promise.reject(new Error('播放失败')) }
    pause() {}
  }
  let player
  try {
    const playback = createPlayer([
      instruction('bgm', ['theme']),
      instruction('se', ['click']),
      instruction('waitinput'),
    ], { startAt: 0 })
    player = playback.player
    await new Promise(setImmediate)
    player.advance()
    const status = playback.statuses.at(-1)
    assert.match(status, /缺素材:/u)
    assert.match(status, /BGM theme/u)
    assert.match(status, /音效 click/u)
    assert.doesNotMatch(status, /未渲染/u)
  } finally {
    player?.destroy()
    if (priorAudio) Object.defineProperty(globalThis, 'Audio', priorAudio)
    else delete globalThis.Audio
  }
})

test('静态图 Delete 保留到 spriteoff,不记作未渲染', () => {
  withClock(() => {
    const { player, fixture: dom, statuses } = createPlayer([
      instruction('sprite', ['spark', '', 'EffectF', 12, 24, '', '', '', '', 'Delete']),
      instruction('waitinput', []),
      instruction('spriteoff', ['', '', 'EffectF', '', '', 0]),
      instruction('waitinput', []),
    ], {
      assets: { spriteOf: () => ({ kind: 'image', url: '/spark.png' }) },
      startAt: 0,
    })

    const image = findByClass(dom.stage, 'story-slot-image')[0]
    assert.ok(image, 'Delete 静态图应直接挂到舞台')
    assert.equal(image.src, '/spark.png')
    assert.equal(statuses.some((status) => /sprite-delete-image|未渲染/u.test(status)), false)

    player.advance()
    assert.equal(findByClass(dom.stage, 'story-slot-image').length, 0, '后续 spriteoff 清理静态图')
    player.destroy()
  })
})

test('真正未实现的指令仍进入未渲染状态', () => {
  const { player, statuses } = createPlayer([
    instruction('future-op'),
    instruction('waitinput', []),
  ], { startAt: 0 })

  assert.match(statuses.at(-1), /未渲染:future-op×1/u)
  player.destroy()
})

test('seek 重放旗标后从当前 Jump 正常走到目标 Label', () => {
  withClock(({ frames }) => {
    const { player, fixture: dom, lines } = createPlayer([
      instruction('param', ['opened=true'], 1),
      instruction('jump', ['destination', 'opened'], 2),
      instruction('text', ['旧路径', '不应显示'], 3),
      instruction('label', ['destination'], 4),
      instruction('text', ['春', '旗标路径'], 5),
    ])

    player.seek(1)
    flushFrames(frames)

    assert.equal(player.state.cursor, 5)
    assert.equal(storyTextSlot(dom.textNode)?.textContent, '旗标路径')
    assert.deepEqual(lines, [{ speaker: '春', text: '旗标路径' }])
    player.destroy()
  })
})

test('seek 重放时也走条件跳转,不执行被跳过的分支', () => {
  withClock(({ frames }) => {
    const { player, fixture: dom } = createPlayer([
      instruction('param', ['opened=true'], 1),
      instruction('jump', ['destination', 'opened'], 2),
      instruction('bg', ['wrong'], 3),
      instruction('label', ['destination'], 4),
      instruction('text', ['春', '目标'], 5),
    ])

    player.seek(5)
    flushFrames(frames)

    const backgrounds = dom.stage.children.filter((node) => node.className === 'story-bg')
    assert.equal(backgrounds.some((node) => String(node.style.backgroundImage).includes('wrong')), false)
    player.destroy()
  })
})

test('演出 CG 缺件时收起角色层,不把上一张立绘当成 CG', () => {
  const { player, fixture: dom } = createPlayer([
    instruction('bgevent', ['st_missing', '', '', '', '', '', '', 'cut_1'], 1),
    instruction('waitinput', [], 2),
  ], { startAt: 0 })

  const charaLayer = dom.stage.children.find((node) => node.className === 'story-chara-layer')
  assert.equal(charaLayer?.style.visibility, 'hidden')
  player.destroy()
})

test('静默重放不启动计时器或逐字动画,auto 状态保持', () => {
  withClock(({ calls }) => {
    const { player } = createPlayer([
      instruction('bg', ['first', 1], 1),
      instruction('wait', [2], 2),
      instruction('fadein', ['', '', '', '', '', 1], 3),
      instruction('text', ['春', '静默行'], 4),
    ])
    player.state.auto = true

    player.seek(4)

    assert.equal(player.state.cursor, 4)
    assert.equal(player.state.auto, true)
    assert.equal(calls.timeout, 0)
    assert.equal(calls.interval, 0)
    assert.equal(calls.frame, 0)
    player.destroy()
  })
})

test('seek 后 advance 仍按手动推进规则完成当前句并进入下一句', () => {
  withClock(({ frames }) => {
    const { player, fixture: dom } = createPlayer([
      instruction('text', ['春', '第一句']),
      instruction('text', ['夏', '第二句']),
      instruction('waitinput', []),
    ])

    player.seek(0)
    player.advance()
    flushFrames(frames)
    assert.equal(storyTextSlot(dom.textNode)?.textContent, '第一句')
    assert.equal(player.state.cursor, 1)
    player.advance()
    flushFrames(frames)
    assert.equal(storyTextSlot(dom.textNode)?.textContent, '第二句')
    assert.equal(player.state.cursor, 2)
    player.destroy()
  })
})

test('seek 直接落到 endscenario 时保持本章结束,不重新打开自动模式', () => {
  withClock(({ calls }) => {
    const { player, statuses } = createPlayer([
      instruction('text', ['春', '第一句']),
      instruction('endscenario'),
      instruction('text', ['夏', '下一集']),
      instruction('endscenario'),
    ], { startAt: 0 })

    player.state.auto = true
    player.state.skip = true
    player.seek(1)
    assert.equal(player.state.done, true)
    assert.equal(player.state.auto, false)
    assert.equal(player.state.skip, false)
    assert.match(statuses.at(-1), /本章结束/u)
    assert.doesNotMatch(statuses.at(-1), /自动播放中|跳过中/u)
    assert.equal(calls.timeout, 0)
    player.destroy()
  })
})

test('集内句数:seek 越过前几集重放时不把别集的台词算进来', () => {
  withClock(({ frames }) => {
    const { player, statuses } = createPlayer([
      instruction('bg', ['opening']),
      instruction('text', ['春', '第一集台词']),
      instruction('endscenario'),
      instruction('bg', ['second']),
      instruction('text', ['夏', '第二集第一句']),
      instruction('text', ['秋', '第二集第二句']),
      instruction('endscenario'),
    ], { startAt: 3 })

    assert.match(statuses.at(-1), /第 1 \/ 2 句/u)
    player.seek(4)
    flushFrames(frames)
    assert.equal(player.state.spoken, 1)
    assert.equal(player.state.cursor, 5)
    assert.match(statuses.at(-1), /第 1 \/ 2 句/u)
    player.destroy()
  })
})

test('seek 打断起播中的旧语音后，旧语音的失败与结束回调不影响新语音', async () => {
  const saved = {}
  const timerNames = ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval',
    'requestAnimationFrame', 'cancelAnimationFrame', 'Audio']
  for (const name of timerNames) saved[name] = Object.getOwnPropertyDescriptor(globalThis, name)
  const timeouts = []
  const frames = new Map()
  let nextId = 0
  globalThis.setTimeout = (callback, delay) => { timeouts.push({ callback, delay }); return ++nextId }
  globalThis.clearTimeout = () => {}
  globalThis.setInterval = () => ++nextId
  globalThis.clearInterval = () => {}
  globalThis.requestAnimationFrame = (callback) => { const id = ++nextId; frames.set(id, callback); return id }
  globalThis.cancelAnimationFrame = (id) => frames.delete(id)
  const audios = []
  class PendingAudio {
    constructor(src) {
      this.src = src
      this.volume = 1
      this.paused = true
      this.loop = false
      this.listeners = new Map()
      this.rejectPlay = null
      audios.push(this)
    }
    addEventListener(type, callback) {
      if (!this.listeners.has(type)) this.listeners.set(type, [])
      this.listeners.get(type).push(callback)
    }
    play() {
      this.paused = false
      return new Promise((resolve, reject) => {
        this.resolvePlay = resolve
        this.rejectPlay = reject
      })
    }
    pause() {
      if (this.paused) return
      this.paused = true
      const reject = this.rejectPlay
      this.rejectPlay = null
      if (reject) reject(Object.assign(new Error('play interrupted'), { name: 'AbortError' }))
    }
    emit(type) {
      for (const callback of this.listeners.get(type) ?? []) callback()
    }
  }
  globalThis.Audio = PendingAudio
  let player = null
  try {
    const { player: created, statuses } = createPlayer([
      instruction('text', ['春', '旧句', 'old-voice'], 1),
      instruction('text', ['夏', '新句', 'new-voice'], 2),
      instruction('waitinput', [], 3),
    ], { startAt: 3 })
    player = created
    player.state.auto = true
    player.seek(0)
    assert.equal(player.state.voicePlaying, true, '旧语音已开始起播')
    player.seek(1)
    assert.equal(player.state.voicePlaying, true, '新语音已开始起播')
    flushFrames(frames)
    await new Promise((resolve) => setImmediate(resolve))
    assert.equal(player.state.voicePlaying, true, '旧语音的起播拒绝不能清掉新语音状态')
    assert.equal(timeouts.length, 0, '旧语音的拒绝不能再安排一次自动推进')
    assert.doesNotMatch(statuses.at(-1), /缺素材:语音 old-voice/u)
    const oldVoice = audios.find((audio) => audio.src === '/audio/old-voice.m4a')
    assert.ok(oldVoice)
    oldVoice.emit('ended')
    assert.equal(timeouts.length, 0, '旧语音迟到的 ended 不能推进当前句')
    assert.equal(player.state.voicePlaying, true)
  } finally {
    player?.destroy()
    await new Promise((resolve) => setImmediate(resolve))
    for (const name of timerNames) {
      if (saved[name]) Object.defineProperty(globalThis, name, saved[name])
      else delete globalThis[name]
    }
  }
})

test('停止或 seek 使 BGM intro 起播被拒时，不会重新拉起旧的循环 loop', async () => {
  const priorAudio = Object.getOwnPropertyDescriptor(globalThis, 'Audio')
  const audios = []
  class PendingAudio {
    constructor(src) {
      this.src = src
      this.volume = 1
      this.paused = true
      this.loop = false
      this.listeners = new Map()
      this.rejectPlay = null
      audios.push(this)
    }
    addEventListener(type, callback) {
      if (!this.listeners.has(type)) this.listeners.set(type, [])
      this.listeners.get(type).push(callback)
    }
    play() {
      this.paused = false
      return new Promise((resolve, reject) => {
        this.resolvePlay = resolve
        this.rejectPlay = reject
      })
    }
    pause() {
      if (this.paused) return
      this.paused = true
      const reject = this.rejectPlay
      this.rejectPlay = null
      if (reject) reject(Object.assign(new Error('play interrupted'), { name: 'AbortError' }))
    }
  }
  globalThis.Audio = PendingAudio
  let player = null
  try {
    const { player: created } = createPlayer([
      instruction('bgm', ['theme'], 1),
      instruction('waitinput', [], 2),
    ], {
      startAt: 0,
      audioOf: (name) => {
        if (name === 'theme_intro') return '/audio/theme_intro.m4a'
        if (name === 'theme_loop') return '/audio/theme_loop.m4a'
        return null
      },
    })
    player = created
    player.seek(0)
    await new Promise((resolve) => setImmediate(resolve))
    assert.equal(audios.filter((audio) => audio.src === '/audio/theme_loop.m4a' && !audio.paused).length, 0,
      '旧 intro 被 seek 停掉后，它的失败回调不能把旧 loop 重新拉起')
    assert.deepEqual(audios.filter((audio) => !audio.paused).map((audio) => audio.src), ['/audio/theme_intro.m4a'])
    player.destroy()
    player = null
    await new Promise((resolve) => setImmediate(resolve))
    assert.equal(audios.some((audio) => !audio.paused), false, '销毁后不能留下无人跟踪的循环音轨')
  } finally {
    player?.destroy()
    if (priorAudio) Object.defineProperty(globalThis, 'Audio', priorAudio)
    else delete globalThis.Audio
  }
})
