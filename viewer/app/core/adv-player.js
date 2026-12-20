/**
 * ADV 播放层:在原生 UI 舞台上按剧本指令推进。
 *
 * 这一层只做「Utage 语义 → 已采到的原生节点」的翻译,不自己发明界面。能确定的
 * 就做(背景 / 立绘 / 精灵 / 正文 / 名字 / 语音 / BGM / 音效 / 淡入淡出 / 补间 /
 * 震屏 / 转场等待 / 背景演出 / 跳转与旗标),不能确定的就明确记账,宁可让状态行
 * 说"没做",也不画一个假的上去。
 *
 * @module viewer/app/core/adv-player
 */

import { argNumber, argText, parseTitleBand, storyText } from './story.js'
import {
  bgeventPlan, fadeSeconds, isNoWait, parseFadeColor, parseParams, sePlan,
  tweenPlan, tweenFrame, shakeAmplitude, screenPoint, zoomCameraPlan,
} from './adv-effects.js'
import { paintNode, setNodeState } from './native-stage.js'
import { characterBaseName } from './stage-assets.js'
import { StoryParticles } from './story-particles.js'
import { registerPausable } from './media-session.js'
import { playerEpisodeRange } from './story-start.js'

/** 按钮路径到行为的映射。路径都取自 native-ui 规格,不猜名字。 */
const BUTTON_ACTIONS = new Map([
  ['MessageWindowManager/ButtonArea/AutoButton', 'auto'],
  // 原版 SpeedButton 的图标是「早送り」,不是文字速度。它和菜单里的
  // SkipButton 都归到同一个跳过状态,文字速度只留在观看设置里调。
  ['MessageWindowManager/ButtonArea/SpeedButton', 'skip'],
  ['MessageWindowManager/ButtonArea/MenuButton', 'menu'],
  ['MessageWindowManager/ButtonArea/MenuButtonsParent/ConfigButton', 'config'],
  ['MessageWindowManager/ButtonArea/MenuButtonsParent/HideButton', 'hide'],
  ['MessageWindowManager/ButtonArea/MenuButtonsParent/SkipButton', 'skip'],
  ['MessageWindowManager/ButtonArea/MenuButtonsParent/BackLogButton', 'backlog'],
])

/** 原生按钮只带图标,这里补上读屏与悬停文案;不改变按钮位置和样式。 */
const BUTTON_LABELS = new Map([
  ['auto', '自动播放'],
  ['skip', '跳过'],
  ['menu', '菜单'],
  ['config', '观看设置'],
  ['hide', '隐藏界面'],
  ['backlog', '回想'],
])

/** 窗口类型列到窗口节点路径的映射。空值就是默认的底部消息窗。 */
const WINDOW_PATHS = new Map([
  ['', 'MessageWindowManager/MessageWindow'],
  ['full', 'MessageWindowManager/MessageWindowFull'],
  ['center', 'MessageWindowManager/MessageWindowCenter'],
])

/**
 * 背景演出(BgEvent)在槽位表里的专用键;它不占 CharaN 机位,characteroff 不清它。
 * 原版把演出画在 BackGround 层的同一个 BG 对象上(AdvProbe 采集实证),所以它一定
 * 在立绘之下;不收起角色层就会出现"立绘压在演出上"。
 */
const BG_EVENT_LAYER = '__bgevent__'

/** @param {Document} doc - 所属文档。@param {string} tag - 标签名。@param {string} [text=''] - 纯文本。@param {string} [className=''] - 类名。@returns {HTMLElement} 元素。 */
function element(doc, tag, text = '', className = '') {
  const node = doc.createElement(tag)
  node.textContent = text
  if (className) node.className = className
  return node
}

/**
 * 取消息窗里的一棵子树。
 * @param {Map<string, HTMLElement>} registry - 舞台节点索引。@param {string} windowPath - 窗口节点路径。@param {string} inner - 窗口内的相对路径。
 * @returns {HTMLElement|null} 元素;该窗口没有这个子节点时返回 null。
 */
function inner(registry, windowPath, innerPath) {
  // MessageTexts / NameText 与 MessageWindowCanvas 是 RootChildren 下的兄弟节点,
  // 不在贴图层里面;早先多写了一层 MessageWindowCanvas,导致正文槽位永远取不到。
  return registry.get(`${windowPath}/RootChildren/${innerPath}`) ?? null
}

/**
 * 在原生文本节点里放一个只归播放层管的 ``span``。
 *
 * 为什么不直接写 ``node.textContent``:原生文本节点下面挂着 IconNext / IconRoot
 * 这些翻页图标,整块覆盖会把它们一起抹掉。
 * @param {Document} doc - 所属文档。@param {HTMLElement|null} target - 原生文本节点。
 * @returns {HTMLElement|null} 承载正文的 span。
 */
function lineSlot(doc, target) {
  if (!target) return null
  let slot = target.querySelector(':scope > .story-text')
  if (!slot) {
    slot = element(doc, 'span', '', 'story-text')
    target.prepend(slot)
  }
  return slot
}

/**
 * 挂一个播放层。
 * @param {{doc: Document, stage: HTMLElement, registry: Map<string, HTMLElement>, spec: object, program: object,
 *   backgroundOf: (name: string) => string|null, audioOf?: (name: string) => string|null,
 *   onStatus?: (text: string) => void, onLine?: (line: {speaker: string, text: string}) => void,
 *   speakerLabel?: (speaker: string) => string,
 *   onCursor?: (index: number) => void,
 *   startAt?: number, autoStart?: boolean, onEnd?: (info: {auto: boolean, skip: boolean}) => void,
 *   titleBand?: {spec: object, base: string}|null}} options -
 *   播放依赖；startAt 是整章指令表里的起始下标，用于从选中单集开始；autoStart 表示打开即自动播放；
 *   onEnd 只在自动或跳过模式到达 endscenario 时调用，供上层续播下一集；
 *   speakerLabel 只改名字的上屏与回想文本，立绘匹配仍用原文，缺省不转换；
 *   titleBand 是标题卡的派生规格({@link module:viewer/app/core/story.parseTitleBand} 的消费方)。
 * @returns {{advance: Function, seek: Function, pauseMedia: Function, resumeMedia: Function,
 *   isMediaPlaying: Function, destroy: Function, state: object}} 推进、定位、媒体暂停、清理函数与只读状态。
 */
export function attachPlayer({
  doc, stage, registry, spec, program, backgroundOf, audioOf, assets, onStatus, onLine,
  speakerLabel = null, onCursor, startAt = 0, autoStart = false, onEnd = null, titleBand = null,
}) {
  const canvas = spec.canvas
  // 舞台根节点里先有原生 UI,再挂播放层。必须把立绘插到原生 UI 之前,
  // 否则后来 append 的 chara/sprite 层会盖住 MessageTexts 与选项。
  const nativeRoot = stage.firstElementChild
  // 背景双衬:换背景带时长时,旧图落在 under 层,新图在 bg 上淡入盖住它。
  const bgUnder = element(doc, 'div', '', 'story-bg')
  bgUnder.style.position = 'absolute'
  bgUnder.style.left = '0px'
  bgUnder.style.top = '0px'
  bgUnder.style.width = `${canvas.width}px`
  bgUnder.style.height = `${canvas.height}px`
  bgUnder.style.backgroundRepeat = 'no-repeat'
  bgUnder.style.backgroundPosition = 'center'
  bgUnder.style.pointerEvents = 'none'
  bgUnder.style.backgroundSize = `${canvas.width}px auto`
  bgUnder.style.visibility = 'hidden'
  const bg = element(doc, 'div', '', 'story-bg')
  bg.style.position = 'absolute'
  bg.style.left = '0px'
  bg.style.top = '0px'
  bg.style.width = `${canvas.width}px`
  bg.style.height = `${canvas.height}px`
  bg.style.backgroundRepeat = 'no-repeat'
  bg.style.backgroundPosition = 'center'
  bg.style.pointerEvents = 'none'
  // 按宽度铺满:4:3 原图缩到画布宽后比画布高,纵向溢出被画布裁掉。
  bg.style.backgroundSize = `${canvas.width}px auto`
  bg.style.visibility = 'hidden'
  // 两层都要压在原生 UI 之下;此时舞台只有原生 UI 一棵子树,拿它当锚点,
  // 先插 under 再插 bg,保证换背景淡入时旧图在新图底下。
  if (nativeRoot) {
    stage.insertBefore(bgUnder, nativeRoot)
    stage.insertBefore(bg, nativeRoot)
  } else {
    stage.append(bgUnder)
    stage.append(bg)
  }

  // 舞台上的几层,从底到顶:背景演出(st_* 全幅骨架)、角色(CharaN)、
  // 精灵(Sprite 的部件名)。都绝对定位、不可点,点击推进由舞台自己接。
  const layerBox = (className) => {
    const node = element(doc, 'div', '', className)
    node.style.position = 'absolute'
    node.style.inset = '0px'
    node.style.pointerEvents = 'none'
    if (nativeRoot) stage.insertBefore(node, nativeRoot)
    else stage.append(node)
    return node
  }
  const bgeventLayer = layerBox('story-bgevent-layer')
  const charaLayer = layerBox('story-chara-layer')
  const spriteLayer = layerBox('story-sprite-layer')
  // 原版的 SpriteCamera 只管图形层;原生 UI 不在相机里,滤镜与推镜都不该带它。
  const graphicsLayers = [bg, bgUnder, bgeventLayer, charaLayer, spriteLayer]

  // 屏幕级三层,压在原生 UI 之上:
  // - title:每集开头的章节标题卡(官方 TitleBand),整屏压黑 + 标题带。
  // - fade:FadeOut/FadeIn 的整屏色罩;原版淡出连消息窗一起盖住。
  // - wipe:剧本的 Wipe 层转场特效,在最顶;动画本身自带"盖住/揭开"画面。
  const titleLayer = element(doc, 'div', '', 'story-title-layer')
  titleLayer.style.position = 'absolute'
  titleLayer.style.inset = '0px'
  titleLayer.style.pointerEvents = 'none'
  titleLayer.hidden = true
  const fadeOverlay = element(doc, 'div', '', 'story-fade')
  fadeOverlay.style.position = 'absolute'
  fadeOverlay.style.inset = '0px'
  fadeOverlay.style.backgroundColor = '#000000'
  fadeOverlay.style.opacity = '0'
  fadeOverlay.style.visibility = 'hidden'
  fadeOverlay.style.pointerEvents = 'none'
  const wipeLayer = layerBox('story-wipe-layer')
  stage.append(titleLayer)
  stage.append(fadeOverlay)
  stage.append(wipeLayer)

  const instructions = program.instructions
  const state = {
    cursor: Number.isInteger(startAt) ? Math.max(0, Math.min(startAt, instructions.length)) : 0,
    done: false,
    auto: false,
    skip: false,
    speed: 1,
    hidden: false,
    uiHidden: false,
    menuOpen: false,
    backlogOpen: false,
    configOpen: false,
    window: '',
    eventMode: false,
    typed: 0,
    voicePlaying: false,
    spoken: 0,
  }
  // 本集的"句"进度:从起点到本集第一个 endscenario 之间的文本行数。
  // 原始行号每张分镜表都从 1 重排,跨表会跳回小数字,看起来像卡住;句数在集内单调。
  const episodeRange = playerEpisodeRange(program, state.cursor)
  const segmentStart = episodeRange.start
  const segmentEnd = episodeRange.end
  let totalTexts = 0
  for (let index = segmentStart; index < segmentEnd; index += 1) {
    const row = instructions[index]
    // 剧本里的空 text 行是"角色上台/换表情"的载体,不是台词,不该进句数统计。
    if (row.op === 'text' && storyText(argText(row.args, 1)).trim()) totalTexts += 1
  }
  const missing = new Set()
  const unsupported = new Map()
  const backlog = []
  const miss = (description) => {
    if (!isSilent()) missing.add(description)
  }
  // 跳转目标在装配时全量扫一遍:Jump 既能向后跳也能向前跳,边执行边登记
  // 会漏掉"还没执行到的 label"。旗标(Param)只服务 Jump 的条件表达式。
  const labels = new Map()
  const flags = new Map()
  for (let index = 0; index < instructions.length; index += 1) {
    if (instructions[index].op === 'label') labels.set(argText(instructions[index].args, 0).trim(), index + 1)
  }
  let typing = null
  let ticking = null
  let audioBgm = null
  let audioBgmIntro = null
  let audioVoice = null
  let selectedBgm = ''
  let bgmRevision = 0
  let typingDone = true
  let replayDepth = 0

  /** @returns {boolean} 当前是否在静默恢复舞台。 */
  function isSilent() { return replayDepth > 0 }

  /** @param {() => void} callback - 定时回调。@param {number} delay - 延迟毫秒数。@returns {number|null} 定时器标识。 */
  function scheduleTimeout(callback, delay) {
    return isSilent() ? null : setTimeout(callback, delay)
  }

  /** @param {() => void} callback - 间隔回调。@param {number} delay - 间隔毫秒数。@returns {number|null} 定时器标识。 */
  function scheduleInterval(callback, delay) {
    return isSilent() ? null : setInterval(callback, delay)
  }

  /** @param {(now: number) => void} callback - 帧回调。@returns {number|null} 帧标识。 */
  function scheduleFrame(callback) {
    return isSilent() ? null : requestAnimationFrame(callback)
  }

  /** 观看设置。原版设置面板不在客户端原生 UI 里,这里先存播放层自己用得到的几项。 */
  const DEFAULT_SETTINGS = Object.freeze({
    textSpeed: 1,
    autoSpeed: 1,
    bgm: 0.45,
    se: 0.6,
    voice: 0.9,
    // 原版消息窗自带 message_bg 底图(深蓝几何纹),它是窗口的一部分,不是可选遮罩。
    // 官方默认透明度是 50%:底图半透明地压在 CG 上,既保留窗口层次又能看见画面。
    windowAlpha: 0.5,
    // 左下头像的取景微调:缩放倍数、纵向与横向偏移,单位是半身高度。
    faceZoom: 1.2,
    faceOffset: 0.4,
    faceShift: 0.3,
  })
  const settings = { ...DEFAULT_SETTINGS }
  const SETTINGS_KEY = 'dsv.tskx.settings.v4'
  const LEGACY_SETTINGS_KEY = 'dsv.tskx.settings.v3'
  try {
    // v4:窗口底图默认值改为官方的 50%。旧键里的值(0 或 1)都是错误默认值留下的,
    // 第一次读 v4 时统一复位;之后用户自己调的值照常保存。
    const stored = JSON.parse(localStorage.getItem(SETTINGS_KEY) ?? 'null')
    const legacy = stored ?? JSON.parse(localStorage.getItem(LEGACY_SETTINGS_KEY) ?? 'null')
    if (legacy && typeof legacy === 'object') Object.assign(settings, legacy)
    if (!stored) settings.windowAlpha = DEFAULT_SETTINGS.windowAlpha
  } catch {
    // 旧版本或手改坏的本地值直接忽略,用默认值。
  }
  const LIMITS = {
    textSpeed: [0.5, 3], autoSpeed: [0.5, 3], bgm: [0, 1], se: [0, 1],
    voice: [0, 1], windowAlpha: [0, 1], faceZoom: [0.5, 2], faceOffset: [-0.5, 0.5], faceShift: [-0.5, 0.5],
  }
  for (const [key, [min, max]] of Object.entries(LIMITS)) {
    const value = Number(settings[key])
    settings[key] = Number.isFinite(value) ? Math.min(max, Math.max(min, value)) : DEFAULT_SETTINGS[key]
  }

  /** @returns {void} 把设置写回本地。 */
  function saveSettings() {
    try {
      localStorage.setItem(SETTINGS_KEY, JSON.stringify(settings))
    } catch {
      // 隐私模式下 localStorage 会抛错,设置只在本次会话生效。
    }
  }

  state.speed = settings.textSpeed

  const note = (op) => {
    if (!isSilent()) unsupported.set(op, (unsupported.get(op) ?? 0) + 1)
  }

  // ---- 舞台上的角色与精灵 ----
  /** 图层名(Chara1 / EffectF / BgParts2 …)到已挂载对象的映射，换层时复用同一个 DOM 位置。 */
  const slots = new Map()
  const mounted = []
  const pendingSlotRemovals = new Map()

  /** @param {object} slot - 舞台槽位。@returns {void} 释放槽位内部资源并移除节点。 */
  function disposeSlot(slot) {
    slot.viewer?.destroy?.()
    if (slot.viewer) {
      const index = mounted.indexOf(slot.viewer)
      if (index >= 0) mounted.splice(index, 1)
    }
    slot.colorFilter?.svg?.remove()
    slot.node.remove()
  }

  /**
   * 清掉某个图层的旧内容。
   * @param {string} layer - 图层名。 @returns {void}
   */
  function clearSlot(layer) {
    const slot = slots.get(layer)
    if (!slot) return
    cancelAnimationFrame(slot.raf ?? 0)
    disposeSlot(slot)
    slots.delete(layer)
  }

  /** @returns {void} 清空所有角色与精灵。 */
  function clearSlots() {
    for (const layer of [...slots.keys()]) clearSlot(layer)
    setEventMode(false)
  }

  /**
   * 淡出后撤下槽位(CharacterOff / SpriteOff 的 Arg6)。
   *
   * 槽位立刻从表里移除,这样后续 Tween、CharacterOff 不会命中一个正在消失的
   * 对象;节点留在舞台上把透明度走完再删。秒数为 0 时退回硬切。
   * @param {string} layer - 槽位键。 @param {number} seconds - 淡出秒数。 @returns {void}
   */
  function fadeSlotOut(layer, seconds) {
    const slot = slots.get(layer)
    if (!slot) return
    if (isSilent() || !(seconds > 0)) {
      clearSlot(layer)
      return
    }
    cancelAnimationFrame(slot.raf ?? 0)
    slots.delete(layer)
    const node = slot.node
    node.style.transition = `opacity ${seconds}s linear`
    node.style.opacity = '0'
    let removal = null
    removal = scheduleTimeout(() => {
      pendingSlotRemovals.delete(removal)
      disposeSlot(slot)
    }, seconds * 1000 + 60)
    if (removal !== null) pendingSlotRemovals.set(removal, slot)
  }

  // 换场清扫用的两个指令下标:上一次 bg,以及最近一次"转场开始"(关消息窗/淡出)。
  let lastBgAt = -1
  let sceneMarker = -1

  /**
   * 换场时清掉上一场留在舞台上的精灵与特效。
   *
   * `bg`/`bgoff` 只换背景图;原版换场会把压在背景上的效果层一起收走,网页端若只换
   * 背景,上一场的闪光、前景片就会一直盖在新场景上(剧本里换 bg 时仍有不少精灵
   * 槽位未显式 spriteoff)。BgParts 是背景前景片,剧本常常在 `bg` 之前先摆好给新
   * 场景用,所以只清"上一次 bg 之前"或"最近一次转场标记之前"放入的那一份。
   * CharaN 上的表情属于角色,不在这里清。
   * @param {boolean} [all=false] - true 时连新场景的 BgParts 一起清(bgoff 用)。
   * @returns {void}
   */
  function clearSceneSprites(all = false) {
    for (const [key, slot] of [...slots.entries()]) {
      if (!key.startsWith('sprite:')) continue
      const layerName = key.slice('sprite:'.length)
      if (/^Chara\d+$/iu.test(layerName)) continue
      if (!all && /^BgParts\d+$/iu.test(layerName) && slot.at !== undefined) {
        // 新场景的前景片:在上一次 bg 之后、且不在转场标记之前。
        if (slot.at > lastBgAt && slot.at >= sceneMarker) continue
      }
      clearSlot(key)
    }
  }

  /**
   * 按演出模式调整消息窗底图的不透明度。
   *
   * 底图透明度只跟观看设置走。原版在 CG 期间仍然保留消息窗(AdvProbe 采集
   * Ch11170028 的官方截图可见半透明窗口压在 CG 上),不能因为进入演出模式就
   * 把整块底图隐掉。
   * @returns {void}
   */
  function applyWindowAlpha() {
    for (const path of WINDOW_PATHS.values()) {
      const image = registry.get(`${path}/RootChildren/MessageWindowCanvas/Image`)
      if (!image) continue
      image.style.transition = isSilent() ? '' : 'opacity 200ms linear'
      image.style.opacity = String(settings.windowAlpha)
    }
  }

  /** 当前消息窗的 FaceIcon 与里面的小像;只有默认消息窗有 FaceIcon。 */
  let faceNode = null
  let faceImg = null
  /** FaceIcon 里的站姿立绘视图与它当前的角色键;同一角色不重复挂载。 */
  let faceBust = null
  let faceViewer = null
  let faceViewerKey = ''
  /** 当前表情皮肤；换句时热切，重挂后补一次。 */
  let lastFaceSkin = ''
  /** 头像淡化的右边界参照(消息窗正文节点)。 */
  let faceMaskTarget = null
  let lastSpeaker = ''

  /**
   * 收起 FaceIcon 里的站姿立绘视图。
   * @returns {void}
   */
  function clearFaceBust() {
    faceViewer?.destroy?.()
    faceViewer = null
    faceViewerKey = ''
    if (faceBust) faceBust.replaceChildren()
  }

  /** @returns {void} 取景设置变化后按当前说话人重挂头像。 */
  function remountFaceBust() {
    if (!lastSpeaker) return
    clearFaceBust()
    setFaceIcon(lastSpeaker, lastFaceSkin)
  }

  /**
   * 头像只在与会话框重叠的部分淡化:从正文左边缘开始往右渐隐。
   * @returns {void}
   */
  function updateFaceMask() {
    if (!faceBust) return
    const faceRect = faceNode?.getBoundingClientRect?.()
    const targetRect = faceMaskTarget?.getBoundingClientRect?.()
    const clear = () => {
      faceBust.style.maskImage = ''
      faceBust.style.webkitMaskImage = ''
    }
    if (!faceRect || !targetRect || !(faceRect.width > 0)) {
      clear()
      return
    }
    const stop = Math.max(0, Math.min(1, (targetRect.left - faceRect.left) / faceRect.width))
    if (stop >= 0.999) {
      clear()
      return
    }
    const fade = `linear-gradient(to right, #000 0%, #000 ${(stop * 100).toFixed(1)}%, transparent 100%)`
    faceBust.style.maskImage = fade
    faceBust.style.webkitMaskImage = fade
  }

  /**
   * 画说话人小像。
   *
   * 原版在消息窗左侧的 FaceIcon 槽位放当前说话人的**站姿立绘**半身像(AdvProbe
   * 采集 Ch11170028 实证:目标资源是 ch_<单位>_m1_SkeletonData.asset),不是图鉴
   * 缩略图。这里优先把同一套骨架挂进槽位并取景到上半身;骨架不可用或运行库缺失
   * 时才退回图鉴缩略图。背景演出(CG)期间原版把窗口装饰一起收起,小像也隐藏。
   * @param {string} speaker - 当前台词的名字列。@returns {void}
   */
  function setFaceIcon(speaker, skin) {
    lastSpeaker = speaker ?? ''
    if (skin !== undefined) lastFaceSkin = String(skin || '')
    if (!faceNode) return
    // 主角说话不画头像;CG/演出期间原版一般也收起左下立绘。
    const faceBase = characterBaseName(lastSpeaker).trim()
    // クロト(克洛托)是主角;主角说话时原版不画左下头像。
    const protagonist = /^(?:主人公|クロト|克洛托|<user>|<player>|プレイヤー|あなた)$/iu.test(faceBase)
      || /<user>|<player>/iu.test(lastSpeaker)
    if (state.eventMode || protagonist) {
      faceNode.hidden = true
      return
    }
    if (lastFaceSkin) faceViewer?.setFace?.(lastFaceSkin)
    // 舞台上同一角色正在用哪套变体，头像就用哪套；其次是官方名表，最后 m1/m0。
    let variant = ''
    const baseName = characterBaseName(lastSpeaker).toLowerCase()
    for (const slot of slots.values()) {
      if (characterBaseName(slot.name).toLowerCase() !== baseName) continue
      const slotKey = String(slot.assetKey || '')
      const tail = slotKey.includes('_') ? slotKey.slice(slotKey.lastIndexOf('_') + 1) : ''
      if (/^[a-z0-9]+$/iu.test(tail)) { variant = tail; break }
    }
    const hit = lastSpeaker
      ? (assets?.portraitOf?.(lastSpeaker, variant) ?? assets?.characterOf?.(lastSpeaker) ?? null)
      : null
    const key = hit ? String(hit.role?.key ?? hit.urls.skel) : ''
    if (key && assets?.mount && faceBust) {
      if (key !== faceViewerKey) {
        clearFaceBust()
        try {
          faceViewer = assets.mount(faceBust, hit.urls, {
            height: faceNode.clientHeight || 240,
            // 官方 FaceIcon 是静态半身像:只画上半身,表情靠换皮肤。
            focus: 'bust',
            bustZoom: settings.faceZoom,
            bustOffset: settings.faceOffset,
            bustShift: settings.faceShift,
            paused: true,
            prefer: ['wait'],
            loop: true,
          })
          faceViewerKey = key
          faceViewer.booted?.then(() => {
            if (lastFaceSkin) faceViewer?.setFace?.(lastFaceSkin)
          }).catch(() => {})
        } catch {
          faceViewer = null
          faceViewerKey = ''
        }
      }
      if (faceViewer) {
        if (faceImg) faceImg.hidden = true
        faceNode.hidden = false
        updateFaceMask()
        return
      }
    }
    clearFaceBust()
    const url = lastSpeaker ? (assets?.iconOf?.(lastSpeaker) ?? null) : null
    if (faceImg) {
      faceImg.hidden = !url
      if (url && faceImg.getAttribute('src') !== url) faceImg.src = url
    }
    faceNode.hidden = !url
  }

  /**
   * 进入/退出背景演出模式:收起角色层、淡出消息窗底图、收起说话人小像。
   *
   * 原版实测(AdvProbe 采集 1041005 第♥話):演出画在 BackGround 层,而立绘在 Chara1,
   * 层级上立绘更高;同屏时原版把角色组收起来,所以这里用隐藏而不是销毁——演出结束
   * 后剧本往往不再重新上台,销毁会让回来后的人物凭空消失。
   * @param {boolean} on - true 收起角色层与窗口底图,false 放回。 @returns {void}
   */
  function setEventMode(on) {
    if (state.eventMode === on) return
    state.eventMode = on
    charaLayer.style.visibility = on ? 'hidden' : ''
    applyWindowAlpha()
    setFaceIcon(lastSpeaker)
  }

  /**
   * 结束背景演出:演出图与角色层一起复原。
   * 原版的演出占的就是背景槽,bg/bgoff 换场必然把它顶掉。
   * @returns {void}
   */
  function endBgEvent() {
    clearSlot(BG_EVENT_LAYER)
    setEventMode(false)
  }

  // ---- 章节标题卡 ----
  /** 当前标题卡节点与待执行的移除定时器。 */
  let titleNode = null
  let titleTimer = null

  /**
   * 收起标题卡。
   * @param {number} [fadeMs=0] - 淡出毫秒数;0 表示立即移除。 @returns {void}
   */
  function clearTitleBand(fadeMs = 0) {
    if (isSilent()) fadeMs = 0
    clearTimeout(titleTimer)
    titleTimer = null
    const node = titleNode
    titleNode = null
    if (!node) return
    if (!fadeMs) {
      node.remove()
      titleLayer.hidden = true
      return
    }
    node.style.transition = `opacity ${fadeMs}ms linear`
    node.style.opacity = '0'
    titleTimer = scheduleTimeout(() => {
      node.remove()
      if (!titleNode) titleLayer.hidden = true
    }, fadeMs)
  }

  /**
   * 画剧本 ``Sprite Title`` 行的章节标题卡(官方 TitleBand 预制件)。
   *
   * 文案在原版里塞在 Sprite 指令的 Text 列,三段用逗号分隔;预制件自带整屏黑底、
   * 左右框与两行文字,变体 ``P`` 是粉色套。缺派生规格时什么都不画,不伪造标题卡。
   * @param {string} raw - Text 列原文。 @returns {boolean} 是否画上去了。
   */
  function showTitleBand(raw) {
    const spec = titleBand?.spec
    if (!spec) return false
    const parsed = parseTitleBand(raw)
    if (!parsed) return false
    clearTitleBand()
    const sprites = new Map()
    for (const [name, sprite] of Object.entries(spec.sprites ?? {})) {
      sprites.set(name, { ...sprite, url: `${titleBand.base}${sprite.file}` })
    }
    // 没有副标题的集数在预制件里本来就关着这两行,这里显式打开再按文案决定。
    const force = new Set(['title_font_B', 'title_font_P', 'title_font_2', 'title_font_2_P'])
    const node = paintNode(doc, spec.root, sprites, force, new Map())
    titleLayer.append(node)
    titleLayer.hidden = false
    titleNode = node
    node.style.opacity = isSilent() ? '1' : '0'
    node.style.transition = isSilent() ? '' : 'opacity 240ms linear'
    const reveal = () => { if (titleNode === node) node.style.opacity = '1' }
    if (isSilent()) reveal()
    else if (typeof requestAnimationFrame === 'function') scheduleFrame(reveal)
    else scheduleTimeout(reveal, 0)

    const variant = parsed.variant === 'P' ? 'P' : 'B'
    const other = variant === 'P' ? 'B' : 'P'
    // B/P 两套框和两套文字在预制件里叠在同一位置,不收起另一套就会重影。
    const hide = (name) => {
      for (const item of node.querySelectorAll(`[data-name="${name}"]`)) item.hidden = true
    }
    hide(other)
    hide(spec.texts.label[other])
    hide(spec.texts.title[other])
    const fill = (name, text, size, color) => {
      const items = [...node.querySelectorAll(`[data-name="${name}"]`)]
      const box = items[items.length - 1]
      if (!box) return
      box.hidden = false
      box.textContent = text
      box.style.display = 'flex'
      box.style.alignItems = 'center'
      box.style.justifyContent = 'center'
      box.style.fontSize = `${size}px`
      box.style.lineHeight = '1'
      box.style.color = color
      box.style.fontWeight = '700'
      box.style.fontFamily = '"Microsoft YaHei UI","Microsoft YaHei","PingFang SC","Hiragino Sans GB","Noto Sans SC","Yu Gothic UI","Meiryo",sans-serif'
      box.style.letterSpacing = '0.04em'
      box.style.whiteSpace = 'nowrap'
    }
    const colors = spec.texts.colors ?? {}
    const color = colors[variant] ?? '#385483'
    fill(spec.texts.label[variant], parsed.label, spec.texts.labelSize, color)
    if (parsed.title) fill(spec.texts.title[variant], parsed.title, spec.texts.titleSize, color)
    else hide(spec.texts.title[variant])
    return true
  }

  let colorFilterSequence = 0

  /** @param {object} slot - 当前槽位。 @returns {void} 按槽位 RGB 更新 SVG 乘色滤镜。 */
  function updateSlotTint(slot) {
    const tint = slot.tint ?? [1, 1, 1]
    if (tint.every((value) => value === 1)) {
      slot.node.style.filter = ''
      slot.colorFilter?.svg.remove()
      slot.colorFilter = null
      return
    }
    if (!slot.colorFilter) {
      const svg = doc.createElementNS('http://www.w3.org/2000/svg', 'svg')
      svg.setAttribute('aria-hidden', 'true')
      svg.setAttribute('width', '0')
      svg.setAttribute('height', '0')
      svg.style.position = 'absolute'
      svg.style.width = '0px'
      svg.style.height = '0px'
      svg.style.pointerEvents = 'none'
      const defs = doc.createElementNS('http://www.w3.org/2000/svg', 'defs')
      const filter = doc.createElementNS('http://www.w3.org/2000/svg', 'filter')
      const matrix = doc.createElementNS('http://www.w3.org/2000/svg', 'feColorMatrix')
      const id = `story-tint-${++colorFilterSequence}`
      filter.setAttribute('id', id)
      filter.setAttribute('color-interpolation-filters', 'sRGB')
      matrix.setAttribute('type', 'matrix')
      filter.append(matrix)
      defs.append(filter)
      svg.append(defs)
      stage.append(svg)
      slot.colorFilter = { id, matrix, svg }
    }
    const [red, green, blue] = tint
    slot.colorFilter.matrix.setAttribute('values', [
      `${red} 0 0 0 0`,
      `0 ${green} 0 0 0`,
      `0 0 ${blue} 0 0`,
      '0 0 0 1 0',
    ].join(' '))
    slot.node.style.filter = `url(#${slot.colorFilter.id})`
  }

  /**
   * 槽位的位置以画布中心为原点、Y 轴向上。所有补间、缩放、旋转与抖动都在这里
   * 合成,避免某种演出覆盖另一种演出已经写入的 transform。
   * @param {{base?: {x: number, y: number}, cur?: {x: number, y: number}, node: HTMLElement}} slot - 槽位。
   * @param {number} [dx=0] - 临时水平偏移。@param {number} [dy=0] - 临时竖直偏移。
   * @returns {void}
   */
  function applySlotTransform(slot, dx = 0, dy = 0) {
    const point = slot.cur ?? slot.base ?? { x: 0, y: 0 }
    const screen = screenPoint(point, dx, dy)
    const scaleX = slot.scaleX ?? 1
    const scaleY = slot.scaleY ?? 1
    const rotation = slot.rotation ?? 0
    const plain = !screen.x && !screen.y && scaleX === 1 && scaleY === 1 && !rotation
    slot.node.style.transform = plain
      ? ''
      : `translate(${screen.x}px, ${screen.y}px) rotate(${rotation}deg) scale(${scaleX}, ${scaleY})`
    slot.node.style.opacity = String(slot.alpha ?? 1)
    updateSlotTint(slot)
  }

  /**
   * 在某个图层上放一张图或一套骨架。
   * @param {string} layer - 槽位键（角色用 CharaN，精灵用 ``sprite:<图层名>``）。
   * @param {{kind: string, url?: string, urls?: object}} found - 素材。
   * @param {{skin?: string, animation?: string, prefer?: string[], loop?: boolean,
   *   onComplete?: Function, fit?: string, name?: string, x?: number, y?: number,
   *   assetKey?: string}} [options] -
   *   表情/动画/一次性播放与适配模式；name 供 Tween/SpriteOff 按资源名找回槽位，
   *   x/y 是舞台像素坐标（以画布中心为原点，Y 轴向上）；assetKey 记录这套骨架的
   *   角色键（``<单位号>_<变体>``），换装行据此判断要不要重挂。
   * @param {HTMLElement} parent - 挂在角色层还是精灵层。
   * @returns {boolean} 是否画上去了。
   */
  function put(layer, found, options = {}, parent = spriteLayer) {
    if (!layer || !found) return false
    clearSlot(layer)
    const node = element(doc, 'div', '', 'story-slot')
    node.style.position = 'absolute'
    node.style.inset = '0px'
    node.style.pointerEvents = 'none'
    const slot = {
      node, viewer: null, name: options.name ?? '', animation: options.animation ?? '',
      // 这套骨架的角色键（<单位号>_<变体>）;换装时与本次解析结果比较。
      assetKey: options.assetKey ?? '',
      raf: null, wipePending: false,
      // 当前指令下标:换场清扫时用来区分"新场景先摆好的 BgParts"和旧场景遗留。
      at: state.cursor - 1,
      paused: options.paused ?? false,
      base: { x: options.x ?? 0, y: options.y ?? 0 },
      scaleX: 1, scaleY: 1, rotation: 0, alpha: 1, tint: [1, 1, 1], colorFilter: null,
    }
    slot.cur = { ...slot.base }
    slots.set(layer, slot)
    // 转场等待的完成回调:无论骨架还是静态图,播完(或失败)都要清掉挂起标记。
    const complete = () => {
      slot.wipePending = false
      options.onComplete?.()
    }
    if (found.kind === 'effect') {
      // 演出特效是异步载入的粒子文档:先挂占位宿主,载入成功再起实例;载入失败
      // 只记一笔缺素材,不影响后续指令。实例存进 slot.viewer,换层时由 clearSlot 销毁。
      const host = element(doc, 'div', '', 'story-effect-host')
      host.style.position = 'absolute'
      host.style.inset = '0px'
      host.style.pointerEvents = 'none'
      node.append(host)
      parent.append(node)
      applySlotTransform(slot)
      const startedAt = performance.now()
      found.load().then((data) => {
        // 载入期间槽位可能已被撤下或换成别的素材;只给"还是这一份"的槽位起实例。
        if (slots.get(layer) !== slot) return
        const particles = new StoryParticles(host, data, {
          asset: (file) => found.images.get(file) ?? '',
          clock: () => (performance.now() - startedAt) / 1000,
          start: 0,
          document: doc,
        })
        slot.viewer = particles
        mounted.push(particles)
      }).catch(() => {
        miss(`演出特效 ${options.name ?? layer}`)
      })
      // 特效没有 Unity 的"播完"回调;转场等待不该为它一直挂着。
      if (options.onComplete) {
        if (isSilent()) complete()
        else scheduleTimeout(complete, 0)
      }
      return true
    }
    if (found.kind === 'image') {
      const image = doc.createElement('img')
      image.className = 'story-slot-image'
      image.alt = ''
      image.setAttribute('aria-hidden', 'true')
      // 背景前景片(bg_* / BgPartsN)是方形原图,原版按整屏铺满裁切;用 contain 会缩成
      // 居中一块,画面上出现一个"小窗"。小图标(如 minigra_001)保持原始像素尺寸。
      const backdrop = /^bg_/iu.test(options.name ?? '') || /^BgParts/iu.test(layer)
      image.style.objectFit = backdrop ? 'cover' : 'none'
      image.src = found.url
      node.append(image)
      parent.append(node)
      applySlotTransform(slot)
      // 静态图没有动画时长可等;转场如果只拿到贴图,立即视为播完,不让 waitcustom 干等。
      if (options.onComplete) {
        if (isSilent()) complete()
        else scheduleTimeout(complete, 0)
      }
      return true
    }
    if (!assets?.spineReady?.()) {
      note('spine-runtime')
      node.remove()
      slots.delete(layer)
      return false
    }
    try {
      const viewer = assets.mount(node, found.urls, {
        skin: options.skin,
        animation: options.animation,
        prefer: options.prefer ?? ['wait'],
        height: canvas.height,
        scale: 1,
        loop: options.loop ?? true,
        paused: isSilent() || slot.paused,
        onComplete: options.onComplete && !isSilent() ? complete : undefined,
        fit: options.fit,
        skipFrameBlend: options.skipFrameBlend === true,
      })
      if (options.onComplete) slot.wipePending = !isSilent()
      slot.viewer = viewer
      mounted.push(viewer)
      viewer.booted?.catch(() => {
        // 骨架装载失败时动画永远不会播完,把挂起的等待放行,别卡死推进。
        complete()
      })
      parent.append(node)
      applySlotTransform(slot)
      if (options.onComplete && isSilent()) complete()
      return true
    } catch {
      node.remove()
      slots.delete(layer)
      return false
    }
  }

  /**
   * 处理一条 `text` 指令里的角色行。
   *
   * 剧本里"角色登场"和"台词"是同一种行:Command 为空就编译成 text,
   * Arg3=CharaN 是站位、Skin=faceN 是表情、SpineAnim=wait 是待机动画。
   * 同一角色后续换表情时 Arg3 会留空,这时要在已有站位上换 skin,不能当成没登场。
   * @param {(string|number)[]} args - text 指令参数表。 @returns {void}
   */
  function placeCharacter(args) {
    const layer = argText(args, 4).trim()
    const name = argText(args, 0)
    if (!name) return
    const nameKey = characterBaseName(name).toLowerCase()
    const skin = argText(args, 8).trim()
    const animation = argText(args, 9).trim()
    const existing = /^Chara\d+$/iu.test(layer)
      ? slots.get(layer)
      : [...slots.values()].find((slot) => characterBaseName(slot.name).toLowerCase() === nameKey)
    // 官方名表会把同一角色的不同服装指到不同单位/变体上,所以先解析这次用哪套骨架;
    // 与槽位当前骨架不同就换装重挂,相同才复用。
    const hit = assets?.characterOf?.(name) ?? null
    const hasX = argText(args, 5).trim() !== ''
    const hasY = argText(args, 6).trim() !== ''
    // 换装重挂时沿用原站位:换装行常常不重复写坐标。
    let spawn = { x: argNumber(args, 5, 0), y: argNumber(args, 6, 0) }
    if (existing && nameKey && characterBaseName(existing.name).toLowerCase() === nameKey && existing.viewer) {
      if (hit && existing.assetKey && existing.assetKey !== hit.role.key && /^Chara\d+$/iu.test(layer)) {
        const position = existing.cur ?? existing.base ?? { x: 0, y: 0 }
        spawn = {
          x: hasX ? argNumber(args, 5, position.x) : position.x,
          y: hasY ? argNumber(args, 6, position.y) : position.y,
        }
        clearSlot(layer)
      } else {
        existing.name = name
        if (skin) existing.viewer.setFace?.(skin)
        if (animation) existing.viewer.play?.(animation)
        // 站位可以只给坐标不给图层(剧本里有不少台词这样写),
        // 那是让已经在场的角色挪位置,不能因为图层空着就丢掉坐标。
        if (hasX || hasY) {
          const position = existing.cur ?? existing.base ?? { x: 0, y: 0 }
          const next = {
            x: hasX ? argNumber(args, 5, position.x) : position.x,
            y: hasY ? argNumber(args, 6, position.y) : position.y,
          }
          cancelAnimationFrame(existing.raf ?? 0)
          existing.raf = null
          existing.base = next
          existing.cur = next
          applySlotTransform(existing)
        }
        return
      }
    }
    // 没有站位信息时不能凭空造一个角色;这类台词只是换当前角色的表情。
    if (!/^Chara\d+$/iu.test(layer)) return
    if (!hit) {
      miss(`角色立绘 ${name}`)
      return
    }
    if (put(layer, { kind: 'spine', urls: hit.urls }, { skin, animation, assetKey: hit.role.key, x: spawn.x, y: spawn.y }, charaLayer)) {
      const current = slots.get(layer)
      if (current) {
        current.name = name
        // 舞台坐标以画布中心为原点;Arg4/Arg5 是相对中心的像素偏移。
        // 之前按 slots.size 推站位,单人也往左偏,是立绘位置错的根因。
        current.base = { ...spawn }
        current.cur = { ...spawn }
        applySlotTransform(current)
      }
    }
  }

  // ---- 窗口切换 ----
  const windows = [...WINDOW_PATHS.values()].map((path) => registry.get(path)).filter(Boolean)
  let windowNode = null
  let bodySlot = null
  let nameSlot = null
  let nameBg = null

  /**
   * 切到指定类型的消息窗,并把正文/名字槽位重新绑定。
   * @param {string} kind - ``''``/``full``/``center``。
   * @returns {void}
   */
  function useWindow(kind) {
    const key = WINDOW_PATHS.has(kind) ? kind : ''
    if (key === state.window && windowNode) return
    // 换窗口时旧 FaceIcon 整棵子树都作废,先卸掉里面的 Spine 视图。
    clearFaceBust()
    state.window = key
    for (const node of windows) node.hidden = node !== registry.get(WINDOW_PATHS.get(key))
    windowNode = registry.get(WINDOW_PATHS.get(key)) ?? null
    const path = WINDOW_PATHS.get(key)
    bodySlot = lineSlot(doc, inner(registry, path, 'MessageTexts/MessageText'))
    nameSlot = lineSlot(doc, inner(registry, path, 'NameText'))
    nameBg = inner(registry, path, 'NameBg')
    faceNode = inner(registry, path, 'FaceIcon')
    faceImg = null
    if (faceNode) {
      let img = faceNode.querySelector(':scope > .story-face')
      if (!img) {
        img = element(doc, 'img', '', 'story-face')
        img.alt = ''
        img.decoding = 'async'
        img.style.position = 'absolute'
        img.style.left = '0px'
        img.style.bottom = '0px'
        img.style.width = '100%'
        img.style.height = '100%'
        img.style.objectFit = 'contain'
        img.style.objectPosition = 'left bottom'
        img.style.pointerEvents = 'none'
        faceNode.append(img)
      }
      faceImg = img
      let bust = faceNode.querySelector(':scope > .story-face-bust')
      if (!bust) {
        bust = element(doc, 'div', '', 'story-face-bust')
        bust.style.position = 'absolute'
        bust.style.inset = '0px'
        bust.style.overflow = 'hidden'
        bust.style.pointerEvents = 'none'
        faceNode.append(bust)
      }
      faceBust = bust
      faceNode.hidden = true
      // 层序:消息窗底图在最下,头像压在上面(只在重叠处淡化),正文与名字再往上。
      faceNode.style.zIndex = '1'
      const canvasNode = inner(registry, path, 'MessageWindowCanvas')
      if (canvasNode) canvasNode.style.zIndex = '0'
      const textsNode = inner(registry, path, 'MessageTexts')
      if (textsNode) textsNode.style.zIndex = '2'
      if (nameSlot) nameSlot.parentElement.style.zIndex = '2'
      faceMaskTarget = bodySlot ? bodySlot.parentElement : null
    }
    if (windowNode) windowNode.hidden = state.hidden
    if (nameBg) nameBg.hidden = true
    if (nameSlot) nameSlot.parentElement.hidden = true
  }

  // ---- 打字机 ----
  /** @returns {void} 停掉当前逐字动画,保留已显示的字符。 */
  function stopTyping() {
    if (typing !== null) {
      cancelAnimationFrame(typing)
      typing = null
    }
  }

  /**
   * 逐字显示一段文本;点击或 AUTO 会先补全全文。
   * @param {string} text - 已还原换行的正文。@param {() => void} [done] - 显示完的回调。
   * @returns {void}
   */
  function typeText(text, done) {
    stopTyping()
    const full = text
    state.typed = 0
    typingDone = false
    if (isSilent()) {
      state.typed = full.length
      if (bodySlot) bodySlot.textContent = full
      typingDone = true
      done?.()
      return
    }
    if (!bodySlot || full === '') {
      state.typed = full.length
      if (bodySlot) bodySlot.textContent = full
      typingDone = true
      done?.()
      return
    }
    bodySlot.textContent = ''
    const perChar = Math.max(8, 34 / state.speed)
    let last = performance.now()
    const step = (now) => {
      const budget = Math.floor((now - last) / perChar)
      if (budget > 0) {
        last += budget * perChar
        state.typed = Math.min(full.length, state.typed + budget)
        bodySlot.textContent = full.slice(0, state.typed)
      }
      if (state.typed < full.length) typing = scheduleFrame(step)
      else {
        typing = null
        typingDone = true
        done?.()
      }
    }
    typing = scheduleFrame(step)
  }

  /** @param {string} text - 正文。 @returns {void} 立刻补全当前句。 */
  function finishLine(text) {
    stopTyping()
    state.typed = text.length
    typingDone = true
    if (bodySlot) bodySlot.textContent = text
  }

  // ---- 背景 / 音频 ----
  let bgFadeTimer = null

  /**
   * 换背景;带时长时旧图先落到 under 层,新图在 bg 上淡入盖住它。
   * @param {string} name - 背景名;空串表示清空。@param {number} [seconds=0] - 淡入秒数。 @returns {void}
   */
  function setBackground(name, seconds = 0) {
    if (!name) {
      bg.style.visibility = 'hidden'
      bgUnder.style.visibility = 'hidden'
      return
    }
    const url = backgroundOf(name)
    if (url === null) {
      miss(name)
      return
    }
    const hadImage = Boolean(bg.style.backgroundImage) && bg.style.visibility === 'visible'
    const crossfade = !isSilent() && seconds > 0 && hadImage
    if (crossfade) {
      bgUnder.style.backgroundImage = bg.style.backgroundImage
      bgUnder.style.backgroundSize = bg.style.backgroundSize
      bgUnder.style.visibility = 'visible'
      bg.style.transition = `opacity ${seconds}s linear`
      bg.style.opacity = '0'
      // 强制一帧,让"从 0 开始"的过渡真正生效,而不是被同帧赋值吞掉。
      void bg.offsetHeight
    } else {
      bg.style.transition = ''
      bg.style.opacity = ''
      bgUnder.style.visibility = 'hidden'
    }
    clearTimeout(bgFadeTimer)
    bg.style.backgroundImage = `url("${url}")`
    bg.style.visibility = 'visible'
    if (crossfade) {
      bg.style.opacity = '1'
      bgFadeTimer = scheduleTimeout(() => {
        bg.style.transition = ''
        bgUnder.style.visibility = 'hidden'
      }, seconds * 1000 + 60)
    }
  }

  // ---- 屏幕淡入淡出 ----
  let fadeTimer = null
  let fadeColor = '#000000'

  /**
   * 整屏色罩过渡。原版的 FadeOut/FadeIn 连消息窗一起盖住,所以色罩压在原生 UI 之上。
   * @param {boolean} cover - true 盖上(false 揭开)。@param {string|null} color - 新颜色;null 沿用。
   * @param {number} seconds - 过渡秒数。 @returns {void}
   */
  function setFade(cover, color, seconds) {
    if (color) fadeColor = color
    // 静默重放只更新逻辑颜色,不碰画面:否则重放里的淡出会停在黑屏,
    // 而定位的目的正是看目标位置的画面。
    if (isSilent()) return
    fadeOverlay.style.backgroundColor = fadeColor
    fadeOverlay.style.transition = seconds > 0 ? `opacity ${seconds}s linear` : ''
    fadeOverlay.style.visibility = 'visible'
    void fadeOverlay.offsetHeight
    fadeOverlay.style.opacity = cover ? '1' : '0'
    clearTimeout(fadeTimer)
    fadeTimer = scheduleTimeout(() => {
      if (fadeOverlay.style.opacity === '0') fadeOverlay.style.visibility = 'hidden'
    }, Math.max(0, seconds) * 1000 + 60)
  }

  // ---- 补间与震屏 ----
  // 图形层的"相机"状态:ZoomCamera 推镜与 Shake 抖动都写同一组层的 transform,
  // 必须由一个函数统一合成,否则后写的会把先写的清掉。
  const camera = { scale: 1, x: 0, y: 0 }
  let cameraTimer = null

  /**
   * 把相机(推镜/平移)与抖动偏移合成到全部画面层。原生 UI 不参与,原版亦然。
   * @param {number} [dx=0] - 抖动 X。@param {number} [dy=0] - 抖动 Y。 @returns {void}
   */
  function applyGraphicsTransform(dx = 0, dy = 0, nodes = graphicsLayers) {
    const plain = camera.scale === 1 && !camera.x && !camera.y && !dx && !dy
    const transform = plain ? '' : `translate(${camera.x + dx}px, ${camera.y + dy}px) scale(${camera.scale})`
    for (const node of nodes) node.style.transform = transform
  }

  /**
   * 画面级滤镜(ImageEffect)。原版挂在 SpriteCamera 上,只影响图形层,
   * 消息窗与按钮不参与,所以滤镜不压整个舞台。
   * @param {string} css - filter 值,空串表示清除。 @param {number} [seconds=0] - 过渡秒数。
   * @returns {void}
   */
  function applyGraphicsFilter(css, seconds = 0) {
    for (const node of graphicsLayers) {
      node.style.transition = !isSilent() && seconds > 0 ? `filter ${seconds}s linear` : ''
      node.style.filter = css
    }
  }

  /**
   * 按剧本目标找槽位:机位名(Chara1)直取,显示名(ソフィア-制服)按 name 找。
   * @param {string} target - Tween/Shake 的 Arg1。 @returns {object|null} 槽位。
   */
  function resolveSlot(target) {
    if (!target) return null
    const lowered = target.toLowerCase()
    const baseName = characterBaseName(target).toLowerCase()
    return slots.get(target)
      ?? [...slots.entries()].find(([layer]) => layer.toLowerCase() === lowered)?.[1]
      ?? [...slots.values()].find((slot) => slot.name.toLowerCase() === lowered)
      ?? [...slots.values()].find((slot) => baseName && characterBaseName(slot.name).toLowerCase() === baseName)
      ?? null
  }

  /**
   * 执行剧本 Tween 命令。未支持的命令只记账,不阻塞时长或丢弃 NoWait。
   * @param {{args: (string|number)[]}} instruction - tween 指令。 @returns {void}
   */
  function runTween(instruction) {
    const args = instruction.args
    const target = argText(args, 0).trim()
    const command = argText(args, 1).trim().toLowerCase()
    if (!target) return
    if (command === 'shakeposition') {
      runShake(instruction, true)
      return
    }
    const slot = resolveSlot(target)
    const current = {
      x: slot?.cur?.x ?? slot?.base?.x ?? 0,
      y: slot?.cur?.y ?? slot?.base?.y ?? 0,
      scaleX: slot?.scaleX ?? 1,
      scaleY: slot?.scaleY ?? 1,
      rotation: slot?.rotation ?? 0,
      alpha: slot?.alpha ?? 1,
      tint: slot?.tint ?? [1, 1, 1],
    }
    const plan = tweenPlan(args, current)
    if (plan.channels.length === 0) return
    if (!slot) {
      miss(`tween 槽位 ${target}`)
      if (!plan.noWait) hold(plan.durationMs)
      return
    }
    if (isSilent()) {
      if (plan.channels.includes('x') || plan.channels.includes('y')) {
        slot.cur = { x: plan.to.x, y: plan.to.y }
      }
      if (plan.channels.includes('scaleX')) slot.scaleX = plan.to.scaleX
      if (plan.channels.includes('scaleY')) slot.scaleY = plan.to.scaleY
      if (plan.channels.includes('rotation')) slot.rotation = plan.to.rotation
      if (plan.channels.includes('alpha')) slot.alpha = plan.to.alpha
      if (plan.channels.includes('tint')) slot.tint = [...plan.to.tint]
      applySlotTransform(slot)
      return
    }
    const duration = plan.durationMs
    cancelAnimationFrame(slot.raf ?? 0)
    const startedAt = performance.now()
    const step = (now) => {
      const progress = duration <= 0 ? 1 : Math.min(1, (now - startedAt) / duration)
      const frame = tweenFrame(plan, progress)
      if (plan.channels.includes('x') || plan.channels.includes('y')) {
        slot.cur = { x: frame.x, y: frame.y }
      }
      if (plan.channels.includes('scaleX')) slot.scaleX = frame.scaleX
      if (plan.channels.includes('scaleY')) slot.scaleY = frame.scaleY
      if (plan.channels.includes('rotation')) slot.rotation = frame.rotation
      if (plan.channels.includes('alpha')) slot.alpha = frame.alpha
      if (plan.channels.includes('tint')) slot.tint = [...frame.tint]
      applySlotTransform(slot)
      if (progress < 1) slot.raf = scheduleFrame(step)
      else slot.raf = null
    }
    slot.raf = scheduleFrame(step)
    if (!plan.noWait) hold(duration)
  }

  /**
   * 跑一条 Shake。Graphics/Camera 抖全部画面层(原生 UI 不动,原版亦然),
   * BG 只抖背景,其余目标按机位名或显示名找槽位。loop=-1 表示一直抖到被替换。
   * @param {{args: (string|number)[]}} instruction - shake 指令。 @returns {void}
   */
  function runShake(instruction, tween = false) {
    if (isSilent()) return
    const args = instruction.args
    const target = argText(args, 0).trim()
    const params = parseParams(argText(args, 2))
    const seconds = Math.max(0, tween ? argNumber(args, 5, params.time ?? 0.5) : params.time ?? 0.5)
    const amplitudeX = params.x ?? 10
    const amplitudeY = params.y ?? 10
    const infinite = Math.round(parseParams(argText(args, 4)).loop ?? 1) === -1
    const noWait = isNoWait(args)
    const key = `shake:${target.toLowerCase()}`
    cancelAnimationFrame(shakeRafs.get(key) ?? 0)
    let graphicsTarget = ''
    let slot = null
    if (/^(graphics|camera)$/iu.test(target)) {
      graphicsTarget = 'all'
    } else if (/^bg$/iu.test(target)) {
      graphicsTarget = 'background'
    } else {
      slot = resolveSlot(target)
      if (!slot) {
        miss(`shake 槽位 ${target}`)
        if (!noWait && !infinite) hold(seconds * 1000)
        return
      }
    }
    const startedAt = performance.now()
    const jitter = () => (Math.random() * 2 - 1)
    const step = (now) => {
      const progress = seconds <= 0 ? 1 : Math.min(1, (now - startedAt) / (seconds * 1000))
      const dx = jitter() * shakeAmplitude(amplitudeX, progress, infinite)
      const dy = jitter() * shakeAmplitude(amplitudeY, progress, infinite)
      if (graphicsTarget === 'all') applyGraphicsTransform(dx, -dy)
      else if (graphicsTarget === 'background') applyGraphicsTransform(dx, -dy, [bg, bgUnder, bgeventLayer])
      else if (slot) applySlotTransform(slot, dx, dy)
      if (infinite || progress < 1) shakeRafs.set(key, scheduleFrame(step))
      else {
        shakeRafs.delete(key)
        if (graphicsTarget) applyGraphicsTransform(0, 0, graphicsTarget === 'background'
          ? [bg, bgUnder, bgeventLayer]
          : [bg, bgUnder, bgeventLayer, charaLayer, spriteLayer])
        else if (slot) applySlotTransform(slot)
      }
    }
    shakeRafs.set(key, scheduleFrame(step))
    if (!noWait && !infinite) hold(seconds * 1000)
  }

  const shakeRafs = new Map()

  /** @param {string} name - 音频名。 @returns {string|null} 可播放地址。 */
  function audioUrl(name) {
    return audioOf && name ? audioOf(name) : null
  }

  // 正在做音量斜坡的音频:audio -> 取消函数。同一时刻一条音轨只允许一个斜坡,
  // 新斜坡开始前先把旧的掐掉,否则两段插值会互相抢 audio.volume。
  const ramps = new Map()

  /**
   * 线性音量斜坡。
   *
   * 用 setInterval 而不是 requestAnimationFrame:后台标签页里 rAF 会停,淡出就
   * 永远落不到 0,BGM 会一直响。40ms 一步对听感足够平滑。
   * @param {HTMLAudioElement|null} audio - 目标音轨。 @param {number} target - 目标音量 0~1。
   * @param {number} seconds - 时长;0 表示立刻落值。 @param {() => void} [onDone] - 到点回调(淡出用来暂停)。
   * @returns {void}
   */
  function rampVolume(audio, target, seconds, onDone) {
    if (!audio) return
    ramps.get(audio)?.()
    const to = Math.min(1, Math.max(0, target))
    const from = Number.isFinite(audio.volume) ? audio.volume : 0
    const duration = Math.max(0, seconds) * 1000
    if (duration <= 0) {
      audio.volume = to
      onDone?.()
      return
    }
    const startedAt = Date.now()
    let ticker = 0
    const cancel = () => {
      clearInterval(ticker)
      ramps.delete(audio)
    }
    ticker = scheduleInterval(() => {
      const progress = Math.min(1, (Date.now() - startedAt) / duration)
      audio.volume = from + (to - from) * progress
      if (progress < 1) return
      cancel()
      onDone?.()
    }, 40)
    ramps.set(audio, cancel)
  }

  /** @returns {number} 当前设置下 BGM 的基础音量。 */
  function bgmVolume() {
    return Math.min(1, Math.max(0, settings.bgm * mix.bgm))
  }

  /**
   * 停掉当前 BGM(含 intro 段)。
   * @param {number} [seconds=0] - 淡出时长;0 或负数立刻停。 @returns {void}
   */
  function stopBgm(seconds = 0) {
    if (!isSilent()) bgmRevision += 1
    selectedBgm = ''
    const fading = [audioBgmIntro, audioBgm].filter(Boolean)
    audioBgmIntro = null
    audioBgm = null
    for (const audio of fading) rampVolume(audio, 0, seconds, () => audio.pause())
  }

  /**
   * 起播一条 BGM 音轨。
   * @param {HTMLAudioElement} audio - 音轨。 @param {number} fadeIn - 淡入秒数,0 表示直接到设置音量。
   * @param {boolean} loop - 是否循环。 @param {() => void} [onFail] - 起播被拒时的补救,缺省记缺件。
   * @returns {void}
   */
  function startBgmAudio(audio, fadeIn, loop, onFail, missingName = '') {
    audio.loop = loop
    audio.volume = fadeIn > 0 ? 0 : bgmVolume()
    audio.play().then(() => {
      // 起播是异步的:淡入要确认这条音轨还是当前 BGM,否则被 StopBgm 或新曲
      // 顶掉之后,迟到的 then 会把已经淡下去的音量又拉回来。
      if (fadeIn <= 0) return
      if (audio !== audioBgm && audio !== audioBgmIntro) return
      rampVolume(audio, bgmVolume(), fadeIn)
    }).catch(() => {
      // 被 Seek 或换曲停掉的旧音轨起播被拒时,不能再接后续音轨或记缺件。
      if (audio !== audioBgm && audio !== audioBgmIntro) return
      if (onFail) onFail()
      else miss(`BGM ${missingName}`)
    })
  }

  /**
   * 播 BGM。
   *
   * 剧本里只写 `BGM_A002`,库里存的是 `BGM_A002_intro.ogg` 与 `BGM_A002_loop.ogg`
   * 两段。原版先播 intro 再无缝接 loop;这里照做,不要因为短名查不到就记缺件。
   * @param {string} name - BGM 名。 @param {number} [fadeIn=0] - 淡入秒数(Arg6)。 @param {number} [fadeOutPrev=0] - 上一首淡出秒数(Arg5)。
   * @returns {void}
   */
  function playBgm(name, fadeIn = 0, fadeOutPrev = 0) {
    if (!name) return
    if (isSilent()) {
      selectedBgm = name
      return
    }
    stopBgm(fadeOutPrev)
    selectedBgm = name
    const exact = audioUrl(name)
    if (exact) {
      audioBgm = new Audio(exact)
      startBgmAudio(audioBgm, fadeIn, true, null, name)
      return
    }
    const intro = audioUrl(`${name}_intro`)
    const loop = audioUrl(`${name}_loop`)
    if (loop) {
      const loopAudio = new Audio(loop)
      audioBgm = loopAudio
      if (intro) {
        audioBgmIntro = new Audio(intro)
        const introAudio = audioBgmIntro
        audioBgmIntro.addEventListener('ended', () => {
          // 这条 intro 已被停掉或顶掉时,不要再把它对应的 loop 接上来。
          if (audioBgmIntro !== introAudio || audioBgm !== loopAudio) return
          audioBgmIntro = null
          startBgmAudio(loopAudio, 0, true, null, name)
        }, { once: true })
        // intro 段本身不循环;播完由上面的事件接 loop。起播被拒时直接交给 loop,
        // 但只有这条 BGM 仍是当前曲目时才接,避免 seek 清掉后又留下无人跟踪的循环音。
        startBgmAudio(introAudio, fadeIn, false, () => {
          if (audioBgm !== loopAudio) return
          if (audioBgmIntro === introAudio) audioBgmIntro = null
          startBgmAudio(loopAudio, 0, true, null, name)
        }, name)
      } else {
        startBgmAudio(loopAudio, fadeIn, true, null, name)
      }
      return
    }
    if (intro) {
      audioBgm = new Audio(intro)
      startBgmAudio(audioBgm, fadeIn, false, null, name)
      return
    }
    miss(`BGM ${name}`)
  }

  // 一次性音效要能被 StopSe 停掉,所以登记在册;结束或被停都移出名单。
  const seAudios = new Set()
  // 剧本中途改音量(ChangeSoundVolume)是叠加在观看设置上的通道系数。
  const mix = { bgm: 1, se: 1, voice: 1 }
  let audioBgVoice = null
  let audioBgSe = null
  let audioBgSeName = ''
  let audioAmbience = null

  /** 台词语音在播时把背景语音压低的系数;0.35 仍能听见环境声,又不盖住台词。 */
  const BG_VOICE_DUCK = 0.35

  /** @returns {number} 背景语音的目标音量;有台词语音时压低。 */
  function bgVoiceVolume() {
    const base = Math.min(1, Math.max(0, settings.voice * mix.voice))
    return audioVoice ? base * BG_VOICE_DUCK : base
  }

  /** @returns {void} 把设置与通道系数落到所有已存在的音频上。 */
  function applyVolumes() {
    const volume = (channel) => Math.min(1, Math.max(0, settings[channel] * mix[channel]))
    // 正在做斜坡的音轨由斜坡接管音量,这里跳过,免得一次设置变更把淡出拉回满音量。
    if (audioBgm && !ramps.has(audioBgm)) audioBgm.volume = volume('bgm')
    if (audioBgmIntro && !ramps.has(audioBgmIntro)) audioBgmIntro.volume = volume('bgm')
    if (audioVoice) audioVoice.volume = volume('voice')
    if (audioBgVoice) audioBgVoice.volume = bgVoiceVolume()
    if (audioBgSe) audioBgSe.volume = volume('se')
    if (audioAmbience) audioAmbience.volume = volume('se')
    for (const item of seAudios) item.audio.volume = volume('se') * item.gain
  }

  /**
   * 播一条音效。StopSe 按名字停,所以登记在册;播完或被停都移出名单。
   * @param {string} name - 音效名。 @param {{loop?: boolean, volume?: number}} [plan] - 循环与单条音量系数。
   * @returns {void}
   */
  function playSe(name, plan = {}) {
    if (isSilent() || !name) return
    const url = audioUrl(name)
    if (url === null) {
      miss(`音效 ${name}`)
      return
    }
    const audio = new Audio(url)
    audio.loop = plan.loop === true
    const gain = Number.isFinite(plan.volume) ? Math.min(1, Math.max(0, plan.volume)) : 1
    audio.volume = Math.min(1, Math.max(0, settings.se * mix.se * gain))
    const item = { audio, name, gain }
    seAudios.add(item)
    // 循环音效不会自然结束,只能由 StopSe 移出;这也和原版一致。
    audio.addEventListener('ended', () => seAudios.delete(item), { once: true })
    audio.play().catch(() => {
      seAudios.delete(item)
      miss(`音效 ${name}`)
    })
  }

  /**
   * 停在响的音效;StopSe 的 Arg6 是淡出秒数。
   * @param {string} [name] - 只停这个名字;缺省停全部在响的音效。 @param {number} [seconds=0] - 淡出秒数。
   * @returns {void}
   */
  function stopSe(name, seconds = 0) {
    for (const item of [...seAudios]) {
      if (name && item.name !== name) continue
      seAudios.delete(item)
      rampVolume(item.audio, 0, seconds, () => item.audio.pause())
    }
  }

  /** @returns {void} 停掉背景语音。 */
  function stopBgVoice() {
    audioBgVoice?.pause()
    audioBgVoice = null
  }

  /** @returns {void} 停掉循环背景音效。 */
  function stopBgSe() {
    audioBgSe?.pause()
    audioBgSe = null
    audioBgSeName = ''
  }

  /** @returns {void} 停掉环境音。 */
  function stopAmbience() {
    audioAmbience?.pause()
    audioAmbience = null
  }

  /**
   * 播一条"背景语音":跨台词继续响,不随翻页打断,由 StopBgVoice 显式停。
   * @param {string} name - 语音文件名。 @returns {void}
   */
  function playBgVoice(name) {
    if (isSilent()) return
    stopBgVoice()
    if (!name) return
    const url = audioUrl(name)
    if (url === null) {
      miss(`背景语音 ${name}`)
      return
    }
    audioBgVoice = new Audio(url)
    audioBgVoice.volume = bgVoiceVolume()
    audioBgVoice.play().catch(() => miss(`背景语音 ${name}`))
  }

  /**
   * 播背景音效;``Arg2=TRUE`` 表示循环。同一时刻只保留一条,新条替换旧条。
   * @param {string} name - 音效名。@param {string} [loopFlag] - ``TRUE`` 时循环。 @returns {void}
   */
  function playBgSe(name, loopFlag) {
    if (isSilent()) return
    stopBgSe()
    if (!name) return
    const url = audioUrl(name)
    if (url === null) {
      miss(`背景音效 ${name}`)
      return
    }
    audioBgSe = new Audio(url)
    audioBgSeName = name
    audioBgSe.loop = String(loopFlag ?? '').trim().toUpperCase() === 'TRUE'
    audioBgSe.volume = Math.min(1, Math.max(0, settings.se * mix.se))
    audioBgSe.play().catch(() => miss(`背景音效 ${name}`))
  }

  /** @param {string} name - 音效名。 @returns {void} 播环境音(与背景音效同通道,独立停)。 */
  function playAmbience(name) {
    if (isSilent()) return
    stopAmbience()
    if (!name) return
    const url = audioUrl(name)
    if (url === null) {
      miss(`环境音 ${name}`)
      return
    }
    audioAmbience = new Audio(url)
    audioAmbience.loop = true
    audioAmbience.volume = Math.min(1, Math.max(0, settings.se * mix.se))
    audioAmbience.play().catch(() => miss(`环境音 ${name}`))
  }

  /**
   * 播一句台词的配音。
   *
   * 剧本的 Voice 列给的是文件名(``a0052_007_000002``),库里按主干索引,
   * 找不到就记账——原版是"没有配音就不出声",不是报错。
   * @param {string} name - 配音文件名。 @returns {HTMLAudioElement|null} 已开始播放的音频;没有配音时返回 null。
   */
  function playVoice(name) {
    if (isSilent()) return null
    stopVoice()
    if (!name) return null
    const url = audioUrl(name)
    if (url === null) {
      miss(`语音 ${name}`)
      return null
    }
    const audio = new Audio(url)
    audio.volume = Math.min(1, Math.max(0, settings.voice * mix.voice))
    audioVoice = audio
    state.voicePlaying = true
    // 台词开口时把背景语音压下去,结束后再恢复;不直接停掉循环环境声。
    if (audioBgVoice) audioBgVoice.volume = bgVoiceVolume()
    audio.addEventListener('ended', () => {
      // 已被换页或 Seek 顶掉的旧语音结束时,不能再去动当前语音的状态或续播。
      if (audioVoice !== audio) return
      audioVoice = null
      state.voicePlaying = false
      if (audioBgVoice) audioBgVoice.volume = bgVoiceVolume()
      // 自动播放以语音结束为界:语音没播完就翻页会盖住下一句。
      if (state.auto && typingDone) scheduleAuto(240)
    }, { once: true })
    audio.play().catch(() => {
      // 被 Seek 停掉的语音会以 AbortError 拒绝;它不是当前语音时完全忽略,
      // 否则会把新一句的语音状态清掉并提前排上自动推进。
      if (audioVoice !== audio) return
      audioVoice = null
      state.voicePlaying = false
      if (audioBgVoice) audioBgVoice.volume = bgVoiceVolume()
      miss(`语音 ${name}`)
      // 浏览器拒绝播放或文件损坏时 ended 不会触发;自动模式要自己接回下一页。
      if (state.auto && typingDone) scheduleAuto(240)
    })
    return audio
  }

  /** @returns {void} 停掉当前配音(翻页/跳转/关闭时用)。 */
  function stopVoice() {
    if (audioVoice) {
      audioVoice.pause()
      audioVoice = null
    }
    state.voicePlaying = false
    if (audioBgVoice) audioBgVoice.volume = bgVoiceVolume()
  }

  // ---- 页面可见性 ----
  // 窗口最小化、切到别的程序时，语音/BGM/音效与自动推进都停下；回到前台只恢复
  // 被这里暂停的音轨，用户自己按下的暂停保持原样。
  let mediaPaused = false
  let mediaDeferred = false
  const mediaPausedAudios = new Set()

  /** @returns {HTMLAudioElement[]} 当前占着音频通道的元素。 */
  function mediaAudios() {
    const list = [audioBgm, audioBgmIntro, audioVoice, audioBgVoice, audioBgSe, audioAmbience]
    for (const item of seAudios) list.push(item.audio)
    return list.filter(Boolean)
  }

  /**
   * @returns {boolean} 是否正在出声或自动推进；自动播放没有语音时也要随窗口隐藏暂停。
   */
  function isMediaPlaying() {
    if (state.auto) return true
    return mediaAudios().some((audio) => !audio.paused && !audio.ended)
  }

  /** @returns {void} 暂停全部音轨，并让后续自动推进等到回前台。 */
  function pauseMedia() {
    if (mediaPaused) return
    mediaPaused = true
    for (const audio of mediaAudios()) {
      if (audio.paused || audio.ended) continue
      mediaPausedAudios.add(audio)
      audio.pause()
    }
  }

  /** @returns {void} 回前台后续播被本模块暂停的音轨。 */
  function resumeMedia() {
    if (!mediaPaused) return
    mediaPaused = false
    for (const audio of mediaPausedAudios) {
      audio.play().catch(() => {})
    }
    mediaPausedAudios.clear()
    // 隐藏期间到点的自动推进/演出停留只记一次，回前台补一次，避免整段剧情被跳过。
    if (mediaDeferred) {
      mediaDeferred = false
      advance({ auto: true })
    } else if (state.auto && typingDone && !state.voicePlaying && !timer) {
      scheduleAuto(autoDelay(backlog.at(-1)?.text ?? ''))
    }
  }

  // ---- 台词 ----
  /**
   * 写一句台词的说话人、回想与正文槽位;逐字显示由 text 指令在起播语音之后启动。
   * @param {(string|number)[]} args - text 指令参数表。@returns {string} 本句正文。
   */
  function setLine(args) {
    const rawSpeaker = storyText(argText(args, 0))
    // 名字条显示角色名,不带「-服装」后缀;没有后缀的名字(如 XELOS-1)原样保留。
    const speaker = assets?.displayNameOf?.(rawSpeaker) ?? rawSpeaker
    // 只影响名字的显示文本;立绘、语音与回调仍按原文匹配。
    const shownSpeaker = speakerLabel ? storyText(speakerLabel(speaker)) : speaker
    const line = storyText(argText(args, 1))
    const windowKind = argText(args, 15).trim().toLowerCase()
    useWindow(windowKind)
    if (state.hidden) {
      state.hidden = false
      if (windowNode) windowNode.hidden = false
    }
    if (nameSlot) {
      nameSlot.parentElement.hidden = !shownSpeaker
      nameSlot.textContent = shownSpeaker
    }
    if (nameBg) nameBg.hidden = !shownSpeaker
    setFaceIcon(rawSpeaker, argText(args, 8).trim())
    if (!isSilent()) {
      backlog.push({ speaker: shownSpeaker, text: line, voice: argText(args, 2), cursor: state.cursor })
      onLine?.({ speaker, text: line })
    }
    return line
  }

  // ---- 选项 ----
  const selectionNode = registry.get('Selection')
  const selectionContent = registry.get('Selection/Content')
  const selectionTemplate = registry.get('Selection/Content/SelectionItem')

  /**
   * 用原生 Selection 列表渲染一组选项。
   * @param {string[]} items - 选项文本。@param {(index: number) => void} pick - 选中后的回调,参数为选项下标。
   * @returns {void}
   */
  function showChoices(items, pick) {
    stopModes()
    if (!selectionNode || !selectionContent || !selectionTemplate) {
      miss('选项模板')
      if (selectionNode) selectionNode.hidden = true
      pick(0)
      return
    }
    const scale = (stage.getBoundingClientRect().width / canvas.width) || 1
    const rowBox = selectionTemplate.getBoundingClientRect()
    const rowWidth = Math.max(280, (rowBox.width / scale) || 600)
    const rowHeight = Math.max(56, (rowBox.height / scale) || 90)
    // 原版 Selection 的 860×200 区域在画布正中(中心 640,360)。选项数量超过两条时
    // 那个固定高度装不下,所以这里保留同样的中心点,把整块区域铺到全画布,
    // 选项按列居中排;背景压暗,避免 SelectBg 的白色贴图把整屏刷白。
    selectionNode.style.left = '0px'
    selectionNode.style.bottom = '0px'
    selectionNode.style.width = `${canvas.width}px`
    selectionNode.style.height = `${canvas.height}px`
    selectionNode.style.transform = 'none'
    selectionNode.style.background = 'rgba(4, 6, 10, 0.58)'
    selectionNode.style.pointerEvents = 'none'
    const selectBg = registry.get('Selection/SelectBg')
    if (selectBg) selectBg.hidden = true
    selectionContent.style.cssText = [
      'position:absolute',
      'left:50%',
      'bottom:50%',
      'transform:translate(-50%, 50%)',
      'display:flex',
      'flex-direction:column',
      'align-items:center',
      'gap:12px',
      'width:auto',
      'height:auto',
      'pointer-events:none',
    ].join(';')
    for (const node of [...selectionContent.children]) {
      if (node !== selectionTemplate) node.remove()
    }
    selectionTemplate.hidden = items.length === 0
    items.forEach((label, index) => {
      const row = index === 0 ? selectionTemplate : selectionTemplate.cloneNode(true)
      row.hidden = false
      row.style.cssText = [
        'position:relative',
        `width:${rowWidth}px`,
        `height:${rowHeight}px`,
        'left:auto',
        'bottom:auto',
        'top:auto',
        'transform:none',
        'pointer-events:auto',
        'cursor:pointer',
      ].join(';')
      row.dataset.index = String(index)
      const textNode = row.querySelector(':scope > .native-node') ?? row
      const slot = textNode === row ? null : textNode
      if (slot) {
        slot.textContent = label
        slot.style.cssText = [
          'position:absolute',
          'inset:0',
          'display:grid',
          'place-items:center',
          'padding:0 24px',
          'font-size:24px',
          'line-height:1.3',
          'color:#1f2430',
          'text-shadow:none',
          'text-align:center',
          'pointer-events:none',
        ].join(';')
      } else {
        row.append(element(doc, 'span', label, 'story-choice-label'))
      }
      // SelectionItem 会被反复复用:用 onclick 覆盖而不是 addEventListener,
      // 否则每次打开选项都会把旧的 pick 闭包叠在同一个节点上,点一次触发多次推进。
      row.onclick = (event) => {
        event.stopPropagation()
        selectionNode.hidden = true
        pick(index)
      }
      if (index > 0) selectionContent.append(row)
    })
    selectionNode.hidden = false
  }

  // ---- 回想 ----
  const backLogNode = registry.get('BackLog')
  const backLogContent = registry.get('BackLog/Window/ListBg/ListView/Viewport/Content')
  const backLogTagClose = registry.get('BackLog/Window/WindowTitleBg/CloseButton')
  const backLogFilter = registry.get('BackLog/Filter')
  const backLogTitle = registry.get('BackLog/Window/WindowTitleBg/Title')
  if (backLogNode) backLogNode.classList.add('story-backlog')

  /** @returns {void} 收起菜单。 */
  function closeMenu() {
    const wasOpen = state.menuOpen
    state.menuOpen = false
    if (menuParent) menuParent.hidden = true
    setOn(menuButton, false)
    if (wasOpen) menuButton?.focus?.()
  }

  /** @returns {void} 打开回想,并暂停自动/跳过。 */
  function openBackLog() {
    if (!backLogNode) return
    state.backlogOpen = true
    backLogNode.hidden = false
    closeMenu()
    closeConfig()
    stopModes()
    paintBackLog()
    backLogTagClose?.focus?.()
  }

  /** @returns {void} 关闭回想。 */
  function closeBackLog() {
    const wasOpen = state.backlogOpen
    state.backlogOpen = false
    if (backLogNode) backLogNode.hidden = true
    if (wasOpen) menuButton?.focus?.()
  }

  /** @returns {void} 刷新回想面板内容。 */
  function paintBackLog() {
    if (!backLogContent) return
    backLogContent.replaceChildren()
    // ScrollView 的模板把 Content 放在 y=700 的底部锚点;不改成顶部锚定,
    // 行会画到视口上方,看起来就是"面板是空的"。
    backLogContent.style.top = '0px'
    backLogContent.style.bottom = 'auto'
    backLogContent.style.height = 'auto'
    const viewport = backLogContent.parentElement
    if (viewport) {
      viewport.style.overflowY = 'auto'
      viewport.style.overflowX = 'hidden'
    }
    for (const line of backlog.slice(-200)) {
      const row = element(doc, 'div', '', 'story-log-row')
      const head = element(doc, 'div', '', 'story-log-head')
      if (line.speaker) head.append(element(doc, 'strong', line.speaker, 'story-log-name'))
      if (line.voice) {
        const play = element(doc, 'button', '▶', 'story-log-play')
        play.type = 'button'
        play.title = '重播这句语音'
        play.setAttribute('aria-label', '重播这句语音')
        play.addEventListener('click', (event) => {
          event.stopPropagation()
          playVoice(line.voice)
        })
        head.append(play)
      }
      row.append(head)
      row.append(element(doc, 'span', line.text, 'story-log-text'))
      backLogContent.append(row)
    }
    backLogContent.parentElement.scrollTop = backLogContent.parentElement.scrollHeight
  }

  // ---- 按钮 ----
  const uiRoot = registry.get('MessageWindowManager')
  const buttonArea = registry.get('MessageWindowManager/ButtonArea')
  const menuParent = registry.get('MessageWindowManager/ButtonArea/MenuButtonsParent')
  const autoButton = registry.get('MessageWindowManager/ButtonArea/AutoButton')
  const speedButton = registry.get('MessageWindowManager/ButtonArea/SpeedButton')
  const menuButton = registry.get('MessageWindowManager/ButtonArea/MenuButton')
  const hideButton = registry.get('MessageWindowManager/ButtonArea/MenuButtonsParent/HideButton')
  const skipButton = registry.get('MessageWindowManager/ButtonArea/MenuButtonsParent/SkipButton')
  let menuBg = null

  /**
   * 把原生按钮接上行为,并给出可点的热区。
   * @returns {void}
   */
  function wireButtons() {
    if (menuParent) {
      menuBg = registry.get('MessageWindowManager/ButtonArea/MenuButtonsParent/MenuBg')
      menuParent.hidden = true
    }
    for (const [path, action] of BUTTON_ACTIONS) {
      const node = registry.get(path)
      if (!node) continue
      node.hidden = false
      node.style.pointerEvents = 'auto'
      node.style.cursor = 'pointer'
      node.dataset.action = action
      const label = BUTTON_LABELS.get(action)
      if (label) {
        // 原生按钮是 div 且只有图标;补上可聚焦语义后,键盘用户也能找到 AUTO / 跳过。
        node.setAttribute('role', 'button')
        node.setAttribute('aria-label', label)
        node.title = label
        node.tabIndex = 0
      }
      /** @param {Event} event - 点击或按钮键盘事件。 @returns {void} 执行按钮行为。 */
      const activate = (event) => {
        event.stopPropagation()
        // 这些按钮有的会把自己藏起来(隐藏 UI),有的会在指针下方打开全屏
        // 弹层(回想)。如果当场执行,紧接着的 mouseup/click 会落到新出现的
        // 节点上:回想刚打开就被 Filter 当成关闭点击吃掉,隐藏按钮也会被
        // 舞台的“恢复 UI”分支立刻撤销。推迟到当前 click 派发结束之后。
        scheduleTimeout(() => run(action), 0)
      }
      node.addEventListener('click', activate)
      node.addEventListener('keydown', (event) => {
        if (event.key !== 'Enter' && event.key !== ' ') return
        event.preventDefault()
        activate(event)
      })
    }
    if (backLogTagClose) {
      backLogTagClose.style.pointerEvents = 'auto'
      backLogTagClose.style.cursor = 'pointer'
      backLogTagClose.tabIndex = 0
      backLogTagClose.setAttribute('role', 'button')
      backLogTagClose.addEventListener('click', (event) => {
        event.stopPropagation()
        closeBackLog()
      })
      backLogTagClose.addEventListener('keydown', (event) => {
        if (event.key !== 'Enter' && event.key !== ' ') return
        event.preventDefault()
        event.stopPropagation()
        closeBackLog()
      })
    }
    if (backLogFilter) {
      backLogFilter.style.pointerEvents = 'auto'
      backLogFilter.addEventListener('click', (event) => {
        event.stopPropagation()
        closeBackLog()
      })
    }
    if (backLogNode) {
      // 面板内部点击不穿透到舞台,否则点滚动条也会推进剧情。
      backLogNode.addEventListener('click', (event) => event.stopPropagation())
    }
    applySettings()
  }

  /** @returns {void} 停止自动与跳过两种连续播放模式。 */
  function stopModes() {
    state.auto = false
    state.skip = false
    clearTimeout(timer)
    clearInterval(ticking)
    ticking = null
    setOn(autoButton, false)
    setOn(speedButton, false)
    setOn(skipButton, false)
  }

  /** @param {string} action - 按钮行为名。 @returns {void} */
  function run(action) {
    if ((action === 'auto' || action === 'skip') && state.done) {
      report('本章结束')
      return
    }
    if ((action === 'auto' || action === 'skip') && selectionNode && !selectionNode.hidden) {
      report('等待选择')
      return
    }
    if (action === 'auto') {
      state.auto = !state.auto
      state.skip = false
      setOn(autoButton, state.auto)
      setOn(speedButton, false)
      setOn(skipButton, false)
      if (state.auto) {
        const last = backlog.at(-1)?.text ?? ''
        if (!typingDone) finishLine(last)
        // 语音还在播时不排下一句;playVoice 的 ended 回调会接上自动播放。
        if (!state.voicePlaying) scheduleAuto(autoDelay(last))
      }
      report()
    } else if (action === 'skip') {
      state.skip = !state.skip
      state.auto = false
      setOn(autoButton, false)
      setOn(speedButton, state.skip)
      setOn(skipButton, state.skip)
      if (state.skip) {
        stopVoice()
        // 快进期间不新起音效,已经在响的也一并收掉;否则穿过一整段 H 场景后,
        // 循环呻吟会留在下一句台词底下。
        stopBgVoice()
        stopBgSe()
        stopAmbience()
        stopSe()
        // 先补全当前句,再让 tick 立刻从下一句开始跳。否则每次都要多等一拍,
        // 整章看起来像"卡住"而不是在快进。
        if (typing !== null) finishLine(backlog.at(-1)?.text ?? '')
        tick()
      }
      report()
    } else if (action === 'hide') {
      state.uiHidden = !state.uiHidden
      // 隐藏 UI 后菜单也应一起收起,否则点回画面时菜单还挂着,
      // 下一次点菜单按钮会先把它关掉,看起来像按钮失灵。
      closeMenu()
      applyUiHidden()
      setOn(hideButton, state.uiHidden)
    } else if (action === 'menu') {
      state.menuOpen = !state.menuOpen
      if (menuParent) menuParent.hidden = !state.menuOpen
      if (menuBg) menuBg.hidden = false
      setOn(menuButton, state.menuOpen)
    } else if (action === 'backlog') {
      if (state.backlogOpen) closeBackLog()
      else openBackLog()
    } else if (action === 'config') {
      if (state.configOpen) closeConfig()
      else openConfig()
    }
  }

  /** @param {HTMLElement|null} node - 按钮节点。 @param {boolean} on - 是否开启。 @returns {void} */
  function setOn(node, on) {
    if (!node) return
    node.classList.toggle('is-on', on)
    if (node.hasAttribute?.('role')) node.setAttribute('aria-pressed', String(on))
    setNodeState(node, on)
  }

  /** @returns {void} 隐藏或恢复整套原生 UI(消息窗 + 按钮)。 */
  function applyUiHidden() {
    if (uiRoot) uiRoot.hidden = state.uiHidden
    else {
      if (windowNode) windowNode.hidden = state.uiHidden
      if (buttonArea) buttonArea.hidden = state.uiHidden
    }
  }

  /** @returns {void} 把设置应用到当前播放状态与音频。 */
  function applySettings() {
    state.speed = settings.textSpeed
    // SpeedButton 是早送り开关,它的亮灭跟跳过状态走,不跟文字速度走。
    setOn(speedButton, state.skip)
    applyVolumes()
    applyWindowAlpha()
  }

  /**
   * 生成观看设置面板。
   *
   * 原版设置面板不在客户端原生 UI 的节点树里(``ConfigRoot`` 没有子节点),
   * 这里只做播放层真正会用到的六项,样式沿用舞台的暗色弹窗,不冒充原版界面。
   * @returns {HTMLElement} 覆盖层。
   */
  function buildSettings() {
    const overlay = element(doc, 'div', '', 'story-settings')
    overlay.hidden = true
    overlay.addEventListener('click', (event) => {
      event.stopPropagation()
      if (event.target === overlay) closeConfig()
    })
    const panel = element(doc, 'section', '', 'story-settings-panel')
    panel.addEventListener('click', (event) => event.stopPropagation())
    const head = element(doc, 'header', '', 'story-settings-head')
    head.append(element(doc, 'strong', '观看设置', 'story-settings-title'))
    const close = element(doc, 'button', '×', 'story-settings-close')
    close.type = 'button'
    close.title = '关闭'
    close.setAttribute('aria-label', '关闭设置')
    close.addEventListener('click', closeConfig)
    head.append(close)
    panel.append(head)

    const grid = element(doc, 'div', '', 'story-settings-grid')
    settingsControls = []
    const row = (label, key, min, max, step, format, onChange) => {
      const wrap = element(doc, 'label', '', 'story-settings-row')
      wrap.append(element(doc, 'span', label, 'story-settings-label'))
      const input = doc.createElement('input')
      input.type = 'range'
      input.min = String(min)
      input.max = String(max)
      input.step = String(step)
      input.value = String(settings[key])
      input.className = 'story-settings-range'
      const output = element(doc, 'output', format(settings[key]), 'story-settings-value')
      input.addEventListener('input', () => {
        settings[key] = Number(input.value)
        output.textContent = format(settings[key])
        applySettings()
        onChange?.(settings[key])
        saveSettings()
      })
      wrap.append(input, output)
      grid.append(wrap)
      settingsControls.push({ input, output, key, format })
    }
    row('文字速度', 'textSpeed', 0.5, 3, 0.5, (value) => `${value}×`)
    row('自动速度', 'autoSpeed', 0.5, 3, 0.5, (value) => `${value}×`)
    row('BGM 音量', 'bgm', 0, 1, 0.05, (value) => `${Math.round(value * 100)}%`)
    row('音效音量', 'se', 0, 1, 0.05, (value) => `${Math.round(value * 100)}%`)
    row('语音音量', 'voice', 0, 1, 0.05, (value) => `${Math.round(value * 100)}%`)
    row('消息窗底图', 'windowAlpha', 0, 1, 0.05, (value) => `${Math.round(value * 100)}%`)
    row('头像缩放', 'faceZoom', 0.5, 2, 0.05, (value) => `${Math.round(value * 100)}%`, remountFaceBust)
    row('头像纵向', 'faceOffset', -0.5, 0.5, 0.05, (value) => `${Math.round(value * 100)}%`, remountFaceBust)
    row('头像横向', 'faceShift', -0.5, 0.5, 0.05, (value) => `${Math.round(value * 100)}%`, remountFaceBust)
    panel.append(grid)

    const actions = element(doc, 'div', '', 'story-settings-actions')
    const reset = element(doc, 'button', '恢复默认', 'story-settings-reset')
    reset.type = 'button'
    reset.addEventListener('click', () => {
      Object.assign(settings, DEFAULT_SETTINGS)
      for (const control of settingsControls) {
        control.input.value = String(settings[control.key])
        control.output.textContent = control.format(settings[control.key])
      }
      applySettings()
      remountFaceBust()
      saveSettings()
    })
    actions.append(reset)
    panel.append(actions)
    overlay.append(panel)
    stage.append(overlay)
    return overlay
  }

  let settingsOverlay = null
  let settingsControls = []

  /** @returns {void} 把当前设置回填到已生成的面板控件。 */
  function syncSettingsPanel() {
    for (const control of settingsControls) {
      control.input.value = String(settings[control.key])
      control.output.textContent = control.format(settings[control.key])
    }
  }

  /** @returns {void} 打开观看设置。 */
  function openConfig() {
    if (!settingsOverlay) settingsOverlay = buildSettings()
    state.configOpen = true
    closeMenu()
    closeBackLog()
    stopModes()
    syncSettingsPanel()
    settingsOverlay.hidden = false
    settingsOverlay.querySelector('.story-settings-close')?.focus?.()
  }

  /** @returns {void} 关闭观看设置。 */
  function closeConfig() {
    const wasOpen = state.configOpen
    state.configOpen = false
    if (settingsOverlay) settingsOverlay.hidden = true
    if (wasOpen) menuButton?.focus?.()
  }

  // ---- 推进 ----
  /**
   * 推进到下一个需要玩家操作的停点。
   * @param {{auto?: boolean, until?: number}} [options] - auto 表示由自动播放触发；until 供静默重放限定指令边界。
   * @returns {void}
   */
  function advance(options = {}) {
    if (state.done) return
    // 隐藏/失焦期间到点的自动推进先记下，回前台补一次；不能在这里直接跳过整句。
    if (mediaPaused) {
      mediaDeferred = true
      return
    }
    // 选项没选之前不能靠自动/跳过或点舞台越过它。
    if (selectionNode && !selectionNode.hidden) return
    // 任何一次推进都作废挂起的续播定时器(演出停留/自动播放),否则点击
    // 提前续播之后,到点的定时器会再推进一次,同一集就跳句了。
    clearTimeout(timer)
    timer = null
    wipeResolve = null
    if (typing !== null) {
      // 手动点击先补全当前句,这是 ADV 的通行行为;跳过模式不在这里停下,
      // 补全后继续往下走,否则每句都要多占一个 20ms 的 tick。
      finishLine(backlog.at(-1)?.text ?? '')
      if (!state.skip) return
    }
    // 翻到下一句先掐掉上一句的配音。新句有语音会紧接着播新的；没有语音时也不能
    // 让上一句继续拖着，否则看起来像"必须等语音播完才能翻页"。
    stopVoice()
    const stopAt = isSilent() && Number.isInteger(options.until)
      ? Math.max(0, Math.min(instructions.length, options.until))
      : instructions.length
    let steps = 0
    while (state.cursor < stopAt) {
      // 跳转可以向前也可以向后,坏脚本能构成环;按指令数的四倍留余量,超了就停,
      // 免得静默重放或正常播放把页面卡死。
      if (++steps > instructions.length * 4 + 1) break
      const instruction = instructions[state.cursor]
      state.cursor += 1
      if (!isSilent()) onCursor?.(state.cursor - 1)
      const { op, args } = instruction
      if (op === 'bg') {
        // 换背景就是换场:上一场的效果层不能跟着进新场景。
        clearSceneSprites()
        lastBgAt = state.cursor - 1
        setBackground(argText(args, 0), argNumber(args, 1, 0))
        // 原版的演出占着背景槽,换背景必然把它顶掉,角色层随之复原。
        endBgEvent()
      } else if (op === 'bgoff') {
        clearSceneSprites(true)
        lastBgAt = state.cursor - 1
        setBackground('')
        endBgEvent()
      } else if (op === 'hidemessagewindow') {
        sceneMarker = state.cursor - 1
        state.hidden = true
        if (windowNode) windowNode.hidden = true
      } else if (op === 'showmessagewindow') {
        state.hidden = false
        if (windowNode) windowNode.hidden = false
      } else if (op === 'bgm') {
        // Arg5=上一首的淡出秒数(空栏 0.2),Arg6=淡入秒数(空栏 0)。
        playBgm(argText(args, 0), argNumber(args, 5, 0), argNumber(args, 4, 0.2))
      } else if (op === 'stopbgm') stopBgm(argNumber(args, 5, 0.2))
      else if (op === 'se') { if (!state.skip) playSe(argText(args, 0), sePlan(args)) }
      else if (op === 'stopse') stopSe(argText(args, 0).trim(), argNumber(args, 5, 0.2))
      else if (op === 'bgvoice') { if (!state.skip) playBgVoice(argText(args, 0)) }
      else if (op === 'stopbgvoice') stopBgVoice()
      else if (op === 'bgse') { if (!state.skip) playBgSe(argText(args, 0), argText(args, 1)) }
      else if (op === 'stopbgse') {
        const name = argText(args, 0).trim()
        if (!name || name === audioBgSeName) stopBgSe()
      } else if (op === 'ambience') { if (!state.skip) playAmbience(argText(args, 0)) }
      else if (op === 'stopambience') stopAmbience()
      else if (op === 'changesoundvolume') {
        const channel = argText(args, 0).trim().toLowerCase()
        if (channel in mix) {
          mix[channel] = Math.min(1, Math.max(0, argNumber(args, 1, 1)))
          applyVolumes()
        }
      } else if (op === 'fadeout') {
        // Arg1 是色罩颜色(空=沿用上一次的),Arg6 是秒数;WaitType 非 NoWait 时占住主线。
        sceneMarker = state.cursor - 1
        const seconds = argNumber(args, 5, 0.3)
        setFade(true, parseFadeColor(argText(args, 0)), seconds)
        if (!isNoWait(args)) hold(seconds * 1000)
      } else if (op === 'fadein') {
        const seconds = argNumber(args, 5, 0.3)
        setFade(false, parseFadeColor(argText(args, 0)), seconds)
        if (!isNoWait(args)) hold(seconds * 1000)
      } else if (op === 'tween') runTween(instruction)
      else if (op === 'shake') runShake(instruction)
      else if (op === 'imageeffect') {
        // 现有剧本里只有 SpriteCamera+Sepia 一种(过渡 5 秒与 3 秒)。
        const effect = argText(args, 1).trim().toLowerCase()
        if (effect === 'sepia') {
          applyGraphicsFilter('sepia(1)', argNumber(args, 5, 0))
        } else note('imageeffect')
      } else if (op === 'imageeffectoff') {
        applyGraphicsFilter('')
      } else if (op === 'zoomcamera') {
        // Arg2 是实际倍率,Arg3/4 是画布坐标焦点,Arg6 是过渡秒数。
        const zoom = zoomCameraPlan(args)
        camera.scale = zoom.scale
        camera.x = zoom.x
        camera.y = zoom.y
        clearTimeout(cameraTimer)
        for (const node of [bg, bgUnder, bgeventLayer, charaLayer, spriteLayer]) {
          node.style.transition = !isSilent() && zoom.durationMs > 0 ? `transform ${zoom.durationMs / 1000}s linear` : ''
        }
        applyGraphicsTransform()
        if (zoom.durationMs > 0 && !isSilent()) {
          cameraTimer = scheduleTimeout(() => {
            for (const node of [bg, bgUnder, bgeventLayer, charaLayer, spriteLayer]) node.style.transition = ''
          }, zoom.durationMs + 60)
        }
        if (!zoom.noWait) hold(zoom.durationMs)
      } else if (op === 'param') {
        // Param 在剧本里只出现过一次(flag1=true/false),给 Jump 的条件跳转当旗标。
        const match = argText(args, 0).trim().match(/^([\w-]+)\s*=\s*(.+)$/u)
        if (match) flags.set(match[1], match[2].trim().toLowerCase() === 'true')
        else miss(`旗标 ${argText(args, 0).trim()}`)
      } else if (op === 'jump') {
        // 静默重放也要按真实路径走:条件跳转被忽略时,被跳过的分支里的背景、
        // 角色与音频会被错误地应用,定位后的状态和当时不一致。
        const condition = argText(args, 1).trim()
        if (condition && flags.get(condition) !== true) continue
        const label = argText(args, 0).trim()
        const target = labels.get(label)
        if (target === undefined) {
          miss(`跳转目标 ${label}`)
          continue
        }
        state.cursor = target
      } else if (op === 'bgevent') {
        // 背景演出 = st_* 全幅 Spine;Arg1 是素材名,SpineAnim 是 cut_N(_loop),
        // AnimCompType 的 stop/start 只定格与续播,不撤图(见 bgeventPlan)。
        const name = argText(args, 0).trim()
        const mountedEvent = slots.get(BG_EVENT_LAYER)
        const plan = bgeventPlan(args, mountedEvent
          ? { name: mountedEvent.name, animation: mountedEvent.animation }
          : {})
        if (plan.action === 'skip') continue
        if (plan.action === 'hold') {
          if (typeof plan.paused === 'boolean') {
            if (mountedEvent) mountedEvent.paused = plan.paused
            mountedEvent?.viewer?.setPaused?.(plan.paused)
          }
          setEventMode(true)
          continue
        }
        if (plan.action === 'anim') {
          // 同一份素材换 cut:原版在已挂的骨架上换动画,重建会闪一帧、也白解析一次骨架。
          if (mountedEvent?.viewer?.play?.(plan.animation, plan.loop)) {
            mountedEvent.animation = plan.animation
            if (typeof plan.paused === 'boolean') {
              mountedEvent.paused = plan.paused
              mountedEvent.viewer.setPaused?.(plan.paused)
            }
            setEventMode(true)
            continue
          }
          // 骨架里没有这个动画名(素材版本不同)时退回重建。
        }
        const found = assets?.spriteOf?.(name)
        if (!found) {
          miss(`演出 ${name}`)
          // 演出 CG 缺件时也要收起角色层:否则上一张立绘会留在画面上,
          // 被当成这张 CG,看起来就像"放错了立绘"。
          setEventMode(true)
        } else {
          // 素材没入库时不收起角色层,免得留下一块空舞台。
          // 全幅演出会盖住整个舞台,上一场遗留的效果/前景片先收掉,别浮在 CG 上。
          clearSceneSprites(true)
          // 全幅演出按素材原始像素摆放:官方实拍里同一 cut 的取景比"铺满容器"更近,
          // 说明原版就是 1:1 画上去的,超出画面的部分自然被裁掉。
          put(BG_EVENT_LAYER, found, {
            name,
            animation: plan.animation,
            loop: plan.loop,
            paused: plan.paused,
            fit: 'none',
            // 全幅静帧的 Screen 与 EF Multiply 调色层在网页端会整块泛白，跳过它们。
            skipFrameBlend: true,
          }, bgeventLayer)
          setEventMode(true)
        }
      } else if (op === 'bgeventoff') endBgEvent()
      else if (op === 'label') {
        // label 已在装配时全量扫描过(跳转要能向前跳),这里只当作空操作。
      } else if (op === 'sprite') {
        // Arg1=资源名, Arg3=部件名(CharaN / EffectF / BgParts2 / Title …), Arg4/5=舞台像素坐标。
        const name = argText(args, 0)
        const layerName = argText(args, 2).trim()
        // Title 是章节标题卡:文案在 Text 列,原版由 TitleBand 预制件渲染。
        if (layerName.toLowerCase() === 'title') {
          showTitleBand(argText(args, 12))
          continue
        }
        const found = assets?.spriteOf?.(name) ?? assets?.effectOf?.(name)
        if (!found) miss(`精灵 ${name}`)
        else {
          const animation = argText(args, 7).trim()
          // AnimCompType = 动画播完后的去向(原版列语义):
          //   Loop(或空)循环 / Keep 播一次定格末帧 / Delete 播一次后把精灵撤下。
          // Delete 的静态贴图没有"播完"时刻,留在槽位里交给后续 spriteoff 或换场清理。
          const comp = argText(args, 9).trim().toLowerCase()
          const isWipe = layerName.toLowerCase() === 'wipe'
          // 精灵沿用角色的图层名(CharaN 上是表情符号),但必须独占槽位:
          // 与立绘共用 CharaN 会把该机位上的角色顶掉,角色从此消失。
          const layer = isWipe ? 'Wipe' : `sprite:${layerName || name}`
          const parent = isWipe ? wipeLayer : spriteLayer
          const at = {
            name,
            x: argNumber(args, 3, 0),
            y: argNumber(args, 4, 0),
          }
          // 情绪符号与特效(EM_* / AE_*)按 1:1 像素摆放;角色部件(ch_*)仍按立绘规格缩放。
          const naturalSize = /^(EM_|AE_)/iu.test(name) ? 'none' : undefined
          if (comp === 'delete' && found.kind === 'image') {
            put(layer, found, { ...at, fit: naturalSize, loop: false }, parent)
          } else if (comp === 'delete' && found.kind === 'effect') {
            // 粒子特效在浏览器侧没有"播完"回调,按 Delete 撤下会只剩一帧。
            // 先按文档自身的循环/爆发播着,撤下交给后续 spriteoff 或换场清扫。
            put(layer, found, { ...at, fit: naturalSize, loop: false }, parent)
          } else if (comp === 'delete') {
            const drawn = put(layer, found, {
              ...at,
              animation,
              fit: naturalSize,
              loop: false,
              onComplete: () => {
                // Spine 的 complete 回调发生在渲染循环内,当场销毁渲染器会撞上未画完的帧;
                // 推迟到下一拍再撤,且只撤"还是这一份"的槽位,别误删替换上来的新内容。
                const mounted = slots.get(layer)
                scheduleTimeout(() => {
                  if (slots.get(layer) === mounted) clearSlot(layer)
                }, 60)
                if (isWipe) finishWipe()
              },
            }, parent)
            if (!drawn && isWipe) finishWipe()
          } else if (isWipe) {
            // Wipe 层是屏幕级转场,压在所有 UI 之上;_a(盖)按 Keep 定格,_b(持)按 Loop。
            const drawn = put(layer, found, {
              ...at,
              animation,
              loop: comp === 'keep' ? false : true,
              onComplete: finishWipe,
            }, wipeLayer)
            if (!drawn) finishWipe()
          } else {
            put(layer, found, { ...at, animation, fit: naturalSize, loop: comp === 'keep' ? false : true })
          }
        }
      } else if (op === 'spriteoff') {
        // Arg1=资源名, Arg3=图层名, Arg6=淡出秒数(空栏 0.2)。全空表示清掉所有精灵。
        // 快进里不做淡出,否则一路下来全是半透明残影。
        const spriteName = argText(args, 0).trim()
        const spriteLayerName = argText(args, 2).trim()
        const spriteFade = state.skip ? 0 : fadeSeconds(args, 5, 0.2)
        // 转场层(Wipe)必须硬切:它的透明度由动画驱动,淡出会让转场拖尾。
        if (spriteLayerName.toLowerCase() === 'wipe') clearSlot('Wipe')
        else if (spriteLayerName && slots.has(`sprite:${spriteLayerName}`)) {
          fadeSlotOut(`sprite:${spriteLayerName}`, spriteFade)
        } else if (!spriteName && !spriteLayerName) {
          for (const key of [...slots.keys()]) {
            if (key.startsWith('sprite:')) fadeSlotOut(key, spriteFade)
          }
        } else {
          for (const [key, slot] of [...slots.entries()]) {
            if (!key.startsWith('sprite:')) continue
            if (key === `sprite:${spriteName}` || slot.name === spriteName) fadeSlotOut(key, spriteFade)
          }
        }
      } else if (op === 'characteroff') {
        // Arg1 有名字时只收这个人;不带参数就是全部下台。Arg6 是淡出秒数,空栏 0.2。
        const characterFade = state.skip ? 0 : fadeSeconds(args, 5, 0.2)
        const offName = argText(args, 0).trim()
        const offKey = characterBaseName(offName).toLowerCase()
        for (const [layer, slot] of [...slots.entries()]) {
          if (!/^Chara\d+$/iu.test(layer)) continue
          if (!offKey || characterBaseName(slot.name).toLowerCase() === offKey) fadeSlotOut(layer, characterFade)
        }
      } else if (op === 'text') {
        const index = state.cursor - 1
        // 空正文的 text 行只是角色上台/换表情,不计入句数,也不抢标题卡的停留。
        // 句数只统计当前集范围,静默重放越过前面几集时不能把它们算进来。
        if (index >= segmentStart && index < segmentEnd && storyText(argText(args, 1)).trim()) state.spoken += 1
        clearTitleBand(240)
        placeCharacter(args)
        const line = setLine(args)
        if (isSilent()) {
          typeText(line)
          continue
        }
        if (state.skip) {
          stopVoice()
          finishLine(line)
        } else {
          // 先起播语音再启动逐字:空正文的 typeText 会同步完成,若先启动逐字,
          // 自动推进会在语音还没开始时排上定时器,刚开口的语音会被提前切掉。
          playVoice(argText(args, 2))
          typeText(line, () => {
            if (state.auto && !state.voicePlaying) scheduleAuto(autoDelay(line))
          })
        }
        report()
        return
      } else if (op === 'selection') {
        if (isSilent()) continue
        // 连续的 selection 行是同一个菜单(现有剧本里每张菜单 1~2 项,选项文本是主角的
        // 回应,绝大多数块所有选项都指向同一个 label)。
        const rows = [instruction]
        while (state.cursor < instructions.length && instructions[state.cursor].op === 'selection') {
          rows.push(instructions[state.cursor])
          state.cursor += 1
        }
        const items = rows.map((row) => storyText(argText(row.args, 12)))
        // 快进里的单选项是回应节拍,不是选择:自动选第一项,快进不中断。
        // 多项菜单才停住等手动选(原版快进遇到真选择也会停)。
        if (state.skip && items.length === 1) {
          const target = labels.get(argText(rows[0].args, 0).trim())
          if (target !== undefined) state.cursor = target
          report(`已选:${items[0] ?? ''}`)
          continue
        }
        // 选项本身必须停住,但选完之后要回到原来的自动/跳过状态。
        // showChoices 会调用 stopModes,所以必须在它之前记下模式。
        const wasAuto = state.auto
        const wasSkip = state.skip
        showChoices(items, (index) => {
          state.auto = wasAuto
          state.skip = wasSkip
          setOn(autoButton, wasAuto)
          setOn(speedButton, wasSkip)
          setOn(skipButton, wasSkip)
          // 跳到所选项自己的 label(通常就是下一行,等价于继续;个别条件块才分叉)。
          const target = labels.get(argText(rows[index].args, 0).trim())
          if (target !== undefined) state.cursor = target
          report(`已选:${items[index] ?? ''}`)
          if (wasSkip) tick()
          else advance()
        })
        report('等待选择')
        return
      } else if (op === 'endscenario') {
        if (isSilent()) continue
        break
      }
      else if (op === 'wait') {
        if (isSilent()) continue
        // Wait 是定时停顿(标题卡的 4.5 秒、淡出后的 .5 秒都靠它),不是"等点击"。
        // 自动与手动都要停够;点击由 advance 清掉挂起的定时器,等于提前结束这次停顿。
        if (state.skip) continue
        const seconds = argNumber(args, 0, 0.5)
        if (seconds > 0) {
          hold(seconds * 1000)
          return
        }
      } else if (op === 'waitinput') {
        if (isSilent()) continue
        // 等输入:手动模式停在这一行等点击;自动/跳过不为其停下。
        if (state.skip) continue
        if (state.auto) {
          scheduleAuto(600)
          return
        }
        return
      } else if (op === 'waitcustom') {
        if (isSilent()) continue
        // 等自定义事件:本作里它跟在 Wipe 转场后面,等转场动画播完。
        const wipeSlot = slots.get('Wipe')
        if (wipeSlot && wipeSlot.wipePending) {
          wipeResolve = () => {
            wipeResolve = null
            if (!state.done) scheduleTimeout(() => advance({ auto: true }), 0)
          }
          // 兜底:动画名对不上等异常时转场永远报不了完成,6 秒后照常继续。
          hold(6000)
          return
        }
        // 槽位还在但没在播:转场已播完,继续;没有 Wipe 槽位时按空操作继续。
      } else if (op === 'pageend' || op === 'clear') {
        // 分页与清屏在手动模式下由玩家点击接管。
      } else note(op)
    }
    if (isSilent()) return
    // endscenario 只结束当前这一集。自动/跳过模式下把结束信号交给上层,
    // 由页面决定是否续播下一集;手动模式仍停在结尾,不擅自跳集。
    const wasAuto = state.auto
    const wasSkip = state.skip
    state.done = true
    onCursor?.(-1)
    // 循环音效不会自己结束,章节收尾统一停掉,免得留在下一集的舞台上。
    stopSe()
    stopBgVoice()
    stopBgSe()
    stopAmbience()
    state.auto = false
    state.skip = false
    setOn(autoButton, false)
    setOn(speedButton, false)
    setOn(skipButton, false)
    report('本章结束')
    if ((wasAuto || wasSkip) && typeof onEnd === 'function') {
      scheduleTimeout(() => onEnd({ auto: wasAuto, skip: wasSkip }), 0)
    }
  }

  let timer = null

  /**
   * 自动播放的停顿时长:文本越长停得越久,再按自动速度缩放。
   * @param {string} text - 当前正文。 @returns {number} 毫秒。
   */
  function autoDelay(text) {
    const base = 700 + text.length * 60
    return Math.max(320, base / Math.max(0.5, settings.autoSpeed))
  }

  /** @param {number} delay - 毫秒。 @returns {void} */
  function scheduleAuto(delay) {
    clearTimeout(timer)
    timer = scheduleTimeout(() => {
      if (!state.auto) return
      advance({ auto: true })
    }, Math.max(120, delay))
  }

  /**
   * 主线停留:淡入淡出、阻塞补间、震屏、转场等待这类演出让指令流停到点再续。
   * 手动点击走 advance 入口会先清掉这个定时器,等价于"点一下跳过演出"。
   * @param {number} delay - 毫秒。 @returns {void}
   */
  function hold(delay) {
    clearTimeout(timer)
    timer = scheduleTimeout(() => {
      timer = null
      advance({ auto: true })
    }, Math.max(0, delay))
  }

  // Wipe 转场的等待:waitcustom 把续播回调挂在这里,动画 complete 时放行。
  let wipeResolve = null

  /** @returns {void} 转场动画播完(或装载失败)时放行 waitcustom 的等待。 */
  function finishWipe() {
    if (!wipeResolve) return
    const resume = wipeResolve
    wipeResolve = null
    resume()
  }

  /**
   * 打开即自动播放:不补全当前句,让第一句照常逐字出现后再翻页。
   * 当前句的逐字回调或语音 ended 回调会负责第一次 scheduleAuto。
   * @returns {void}
   */
  function startAuto() {
    if (state.done) return
    state.auto = true
    state.skip = false
    setOn(autoButton, true)
    setOn(speedButton, false)
    setOn(skipButton, false)
    if (typingDone && !state.voicePlaying && !timer) {
      // 已经挂着演出停留(标题卡的 4.5 秒、淡出、阻塞补间)时不能再排一次自动推进,
      // 否则打开即自动会把刚点上的停留立刻顶掉,标题卡一闪而过。
      scheduleAuto(autoDelay(backlog.at(-1)?.text ?? ''))
    }
    report()
  }

  /** @returns {void} 跳过模式:连续推进到下一个停点,不再逐字。 */
  function tick() {
    clearInterval(ticking)
    ticking = scheduleInterval(() => {
      if (!state.skip || state.done) {
        clearInterval(ticking)
        ticking = null
        return
      }
      // 选项、END 和等待都会在 advance 内部停住;showChoices 还会主动清掉跳过。
      if (selectionNode && !selectionNode.hidden) {
        stopModes()
        return
      }
      advance({ auto: true })
    }, 20)
  }

  /** @param {string} [extra] - 追加一句状态。 @returns {void} 汇总进度、缺口与未实现项。 */
  function report(extra) {
    if (isSilent()) return
    const parts = [`第 ${Math.min(state.spoken, totalTexts)} / ${totalTexts} 句`]
    if (extra) parts.push(extra)
    if (state.auto && !state.done) parts.push('自动播放中')
    if (state.skip && !state.done) parts.push('跳过中')
    if (missing.size) parts.push(`缺素材:${[...missing].join('、')}`)
    if (unsupported.size) {
      const detail = [...unsupported.entries()].map(([op, count]) => `${op}×${count}`).join(' ')
      parts.push(`未渲染:${detail}`)
    }
    onStatus?.(parts.join(' · '))
  }

  /** @returns {void} 清理上一位置的异步任务、音频和舞台状态,保留已装配的节点与事件监听。 */
  function resetForSeek() {
    clearTimeout(timer)
    clearInterval(ticking)
    clearTimeout(bgFadeTimer)
    clearTimeout(fadeTimer)
    clearTimeout(cameraTimer)
    timer = null
    ticking = null
    bgFadeTimer = null
    fadeTimer = null
    cameraTimer = null
    wipeResolve = null
    stopTyping()
    stopVoice()
    stopBgm(0)
    stopBgVoice()
    stopBgSe()
    stopAmbience()
    stopSe()
    for (const [audio, cancel] of [...ramps]) {
      cancel()
      audio.pause()
    }
    for (const frame of shakeRafs.values()) cancelAnimationFrame(frame)
    shakeRafs.clear()
    for (const [removal, slot] of pendingSlotRemovals) {
      clearTimeout(removal)
      disposeSlot(slot)
    }
    pendingSlotRemovals.clear()

    clearTitleBand()
    clearSlots()
    for (const viewer of mounted.splice(0)) viewer.destroy?.()
    bg.style.backgroundImage = ''
    bg.style.visibility = 'hidden'
    bg.style.opacity = ''
    bg.style.transition = ''
    bgUnder.style.backgroundImage = ''
    bgUnder.style.visibility = 'hidden'
    bgUnder.style.opacity = ''
    bgUnder.style.transition = ''
    fadeOverlay.style.opacity = '0'
    fadeOverlay.style.visibility = 'hidden'
    fadeOverlay.style.transition = ''
    fadeColor = '#000000'
    camera.scale = 1
    camera.x = 0
    camera.y = 0
    applyGraphicsTransform()
    applyGraphicsFilter('')

    state.done = false
    state.hidden = false
    state.uiHidden = false
    state.menuOpen = false
    state.backlogOpen = false
    state.configOpen = false
    state.window = '__reset__'
    state.eventMode = false
    state.typed = 0
    state.voicePlaying = false
    state.spoken = 0
    state.cursor = 0
    state.auto = false
    state.skip = false
    typingDone = true
    selectedBgm = ''
    audioBgSeName = ''
    mix.bgm = 1
    mix.se = 1
    mix.voice = 1
    flags.clear()
    missing.clear()
    unsupported.clear()
    backlog.length = 0
    lastBgAt = -1
    sceneMarker = -1
    lastSpeaker = ''

    useWindow('')
    if (bodySlot) bodySlot.textContent = ''
    if (nameSlot) nameSlot.textContent = ''
    if (nameBg) nameBg.hidden = true
    if (faceNode) faceNode.hidden = true
    if (uiRoot) uiRoot.hidden = false
    if (menuParent) menuParent.hidden = true
    if (backLogNode) backLogNode.hidden = true
    if (backLogContent) backLogContent.replaceChildren()
    if (selectionNode) selectionNode.hidden = true
    if (selectionTemplate) selectionTemplate.hidden = true
    if (selectionContent && selectionTemplate) {
      for (const node of [...selectionContent.children]) {
        if (node !== selectionTemplate) node.remove()
      }
    }
    if (settingsOverlay) settingsOverlay.hidden = true
    setOn(autoButton, false)
    setOn(speedButton, false)
    setOn(skipButton, false)
    setOn(menuButton, false)
    setOn(hideButton, false)
    applyWindowAlpha()
  }

  /** @param {number} index - 指令下标。@returns {void} 从头静默重建到指定指令前,再正常执行该指令。 */
  function seek(index) {
    const requested = Number(index)
    const target = Number.isFinite(requested)
      ? Math.max(0, Math.min(instructions.length, Math.trunc(requested)))
      : 0
    const autoBefore = state.auto
    const skipBefore = state.skip
    resetForSeek()

    replayDepth += 1
    try {
      advance({ until: target })
    } finally {
      replayDepth -= 1
    }

    state.cursor = target
    state.done = false
    for (const slot of slots.values()) slot.viewer?.setPaused?.(slot.paused)
    state.auto = autoBefore
    state.skip = skipBefore
    setOn(autoButton, autoBefore)
    setOn(speedButton, skipBefore)
    setOn(skipButton, skipBefore)
    onCursor?.(-1)
    const replayBgm = selectedBgm
    const bgmRevisionBeforeAdvance = bgmRevision
    advance()
    // 静默阶段只记住最后选择的曲目;当前指令运行完后重启一份,避免每次回放都叠音轨。
    if (bgmRevisionBeforeAdvance === bgmRevision && replayBgm && !audioBgm && !audioBgmIntro) {
      playBgm(replayBgm)
    }
    // 目标行弹出选项时,showChoices 已经停掉连续模式;目标行就是 endscenario
    // 时也已经结束本集。两种情况下都不能再用 seek 前的状态把自动/跳过重新打开。
    // 但定位到指令表末尾(越过最后一条,例如 seek(length))沿用原行为保留状态。
    const waitingChoice = Boolean(selectionNode && !selectionNode.hidden)
    const pastEnd = target >= instructions.length
    if (!waitingChoice && (!state.done || pastEnd)) {
      state.auto = autoBefore
      state.skip = skipBefore
      setOn(autoButton, autoBefore)
      setOn(speedButton, skipBefore)
      setOn(skipButton, skipBefore)
    }
    report(state.done ? '本章结束' : waitingChoice ? '等待选择' : undefined)
  }

  // ---- 装配 ----
  wireButtons()
  useWindow('')
  if (backLogTitle) {
    backLogTitle.textContent = '回想'
    backLogTitle.classList.add('story-log-title')
  }
  if (backLogTagClose) {
    backLogTagClose.textContent = '×'
    backLogTagClose.classList.add('story-log-close')
    backLogTagClose.setAttribute('aria-label', '关闭回想')
  }
  setOn(autoButton, false)
  setOn(speedButton, false)
  setOn(skipButton, false)
  setOn(menuButton, false)
  setOn(hideButton, false)
  if (backLogNode) backLogNode.hidden = true
  if (registry.get('Selection')) registry.get('Selection').hidden = true
  /** @returns {void} 点舞台任意处推进,这是 ADV 的通行操作。 */
  const onStageClick = () => {
    if (state.uiHidden) {
      state.uiHidden = false
      applyUiHidden()
      setOn(hideButton, false)
      return
    }
    if (state.configOpen) {
      closeConfig()
      return
    }
    if (state.backlogOpen) {
      closeBackLog()
      return
    }
    if (state.menuOpen) {
      closeMenu()
      return
    }
    advance()
  }
  stage.addEventListener('click', onStageClick)
  /** @param {KeyboardEvent} event - 键盘事件。 @returns {void} Escape 关闭最上层弹层。 */
  const onKeyDown = (event) => {
    if (event.key !== 'Escape') return
    if (state.configOpen) closeConfig()
    else if (state.backlogOpen) closeBackLog()
    else if (state.menuOpen) closeMenu()
    else return
    event.preventDefault()
  }
  doc.addEventListener('keydown', onKeyDown)
  // 先把自动状态置上再执行第一句:如果第一句恰好是选项或 wait,
  // advance 内部也能把它当作自动模式处理。真正的定时器由 startAuto 补上。
  if (autoStart) {
    state.auto = true
    setOn(autoButton, true)
  }
  advance()
  report()
  if (autoStart) startAuto()

  const unregisterMedia = registerPausable({
    isPlaying: isMediaPlaying,
    pause: pauseMedia,
    resume: resumeMedia,
  })

  return {
    advance: () => advance(),
    seek,
    state,
    pauseMedia,
    resumeMedia,
    isMediaPlaying,
    destroy() {
      unregisterMedia()
      stopTyping()
      stopVoice()
      clearFaceBust()
      clearTimeout(timer)
      clearTimeout(bgFadeTimer)
      clearTimeout(fadeTimer)
      clearTimeout(cameraTimer)
      clearInterval(ticking)
      for (const raf of shakeRafs.values()) cancelAnimationFrame(raf)
      shakeRafs.clear()
      // 正在淡出的音轨已经从 audioBgm 上摘下来了,只取消斜坡会让它一直响到
      // 自然结束,所以这里连音轨一起停。
      for (const [audio, cancel] of [...ramps]) {
        cancel()
        audio.pause()
      }
      for (const [removal, slot] of pendingSlotRemovals) {
        clearTimeout(removal)
        disposeSlot(slot)
      }
      pendingSlotRemovals.clear()
      stopBgm()
      stopBgVoice()
      stopBgSe()
      stopAmbience()
      stopSe()
      stage.style.transition = ''
      settingsOverlay?.remove()
      clearTitleBand()
      titleLayer.remove()
      clearSlots()
      for (const viewer of mounted.splice(0)) viewer.destroy?.()
      bgUnder.remove()
      bg.remove()
      bgeventLayer.remove()
      charaLayer.remove()
      spriteLayer.remove()
      fadeOverlay.remove()
      wipeLayer.remove()
      stage.removeEventListener('click', onStageClick)
      doc.removeEventListener('keydown', onKeyDown)
    },
  }
}
