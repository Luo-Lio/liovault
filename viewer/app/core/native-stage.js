/**
 * 原生 UI 舞台渲染器:把 ``native-ui/<game>.json`` 的节点树画成绝对定位的 DOM。
 *
 * 所有矩形都来自客户端里读出来的 RectTransform,这一层不做任何布局推断。
 * 之所以单独成模块:目录页要复用它画缩略舞台,播放层要复用它取按钮节点,
 * 两处都不该各自实现一遍坐标换算。
 *
 * @module viewer/app/core/native-stage
 */

import { nodeStyle, spriteUrl } from './nativeui.js'

/** @param {Document} doc - 所属文档。@param {string} tag - 标签名。@param {string} [text=''] - 纯文本。@param {string} [className=''] - 类名。@returns {HTMLElement} 不解释 HTML 的节点。 */
function element(doc, tag, text = '', className = '') {
  const node = doc.createElement(tag)
  node.textContent = text
  if (className) node.className = className
  return node
}

/**
 * 生成铺满节点的贴图层。带九宫格边距的精灵用 ``border-image`` 拉伸四边、保留四角;
 * 节点比四角之和还小时退回整幅拉伸,因为切片会互相覆盖。贴图层是独立的绝对定位元素,
 * 不给节点自己加边框——否则子节点的包含块会被边框挤小,整棵子树都会错位。
 * @param {Document} doc - 所属文档。@param {object} node - 已规范化的节点。@param {object} sprite - 精灵声明(含 url / border)。
 * @returns {HTMLElement} 绝对定位的贴图层。
 */
export function spriteLayer(doc, node, sprite) {
  const layer = element(doc, 'span', '', 'native-image')
  layer.style.position = 'absolute'
  layer.style.inset = '0'
  layer.style.pointerEvents = 'none'
  if (!sprite) return layer
  const [top, right, bottom, left] = sprite.border ?? [0, 0, 0, 0]
  const sliced = top + right + bottom + left > 0
  // 切片退化:源图在某一轴上没有中间区域(如 16×16 纯色图、四边各 8)时,
  // border-image 的 fill 画不出中心,整块会变透明。这种情况退回整幅拉伸。
  const sourceWidth = sprite.width ?? 0
  const sourceHeight = sprite.height ?? 0
  const centerless = (sourceWidth > 0 && left + right >= sourceWidth)
    || (sourceHeight > 0 && top + bottom >= sourceHeight)
  if (sliced && !centerless && node.w >= left + right && node.h >= top + bottom) {
    layer.style.borderStyle = 'solid'
    layer.style.borderColor = 'transparent'
    layer.style.borderWidth = `${top}px ${right}px ${bottom}px ${left}px`
    layer.style.borderImageSource = `url("${sprite.url}")`
    layer.style.borderImageSlice = `${top} ${right} ${bottom} ${left} fill`
    layer.style.borderImageWidth = `${top}px ${right}px ${bottom}px ${left}px`
  } else {
    layer.style.backgroundImage = `url("${sprite.url}")`
    layer.style.backgroundSize = '100% 100%'
    layer.style.backgroundRepeat = 'no-repeat'
  }
  return layer
}

/**
 * 递归把规格节点画成绝对定位的 DOM。
 *
 * ``registry`` 存两份键:节点名(取全树首个同名节点)和节点路径(``A/B/C``)。
 * 为什么要两份:原版有三套消息窗(MessageWindow / Full / Center),子树里 ``MessageText``
 * 同名重复,只按名字取会把正文永远写进第一个窗口。
 * @param {Document} doc - 所属文档。@param {object} node - 已规范化的节点。@param {Map<string, object>} sprites - 精灵名到声明(含 url)的映射。
 * @param {Set<string>} forceActive - 强制可见的节点名。@param {Map<string, HTMLElement>} registry - 名字/路径到元素的映射。
 * @param {string} [path=''] - 当前节点路径。
 * @returns {HTMLElement} 节点元素,含整棵子树。
 */
export function paintNode(doc, node, sprites, forceActive, registry, path = '') {
  const here = path ? `${path}/${node.name}` : node.name
  const box = element(doc, 'div', '', 'native-node')
  box.dataset.name = node.name
  box.dataset.path = here
  box.style.cssText = nodeStyle(node)
  if (!registry.has(node.name)) registry.set(node.name, box)
  if (!registry.has(here)) registry.set(here, box)
  if (node.active === false && !forceActive.has(node.name)) box.hidden = true
  if (node.states) {
    // 开关态按钮预生成两层图:默认层与开启层,点击只切显隐,不重建九宫格样式。
    const off = spriteLayer(doc, node, sprites.get(node.states.off))
    off.dataset.state = 'off'
    const on = spriteLayer(doc, node, sprites.get(node.states.on))
    on.dataset.state = 'on'
    on.hidden = true
    box.append(off, on)
  } else if (node.sprite) {
    box.append(spriteLayer(doc, node, sprites.get(node.sprite)))
  }
  for (const child of node.children ?? []) box.append(paintNode(doc, child, sprites, forceActive, registry, here))
  return box
}

/**
 * 切换按钮的开关态图层。
 * @param {HTMLElement|null} box - 按钮节点。@param {boolean} on - 是否显示开启层。
 * @returns {void}
 */
export function setNodeState(box, on) {
  if (!box) return
  for (const layer of box.querySelectorAll(':scope > .native-image[data-state]')) {
    layer.hidden = (layer.dataset.state === 'on') !== Boolean(on)
  }
}

/**
 * 渲染舞台:画布尺寸与节点树全部来自规格,渲染器不写死任何坐标。
 * @param {{doc: Document, spec: object, entry: object, assetBase: string}} options - 文档、规格、条目与代际根。
 * @returns {{frame: HTMLElement, stage: HTMLElement, registry: Map<string, HTMLElement>}} 可挂载的外框、舞台本体与节点索引。
 */
export function theaterStage({ doc, spec, entry, assetBase }) {
  const sprites = new Map()
  for (const [name, sprite] of Object.entries(spec.sprites ?? {})) {
    sprites.set(name, { ...sprite, url: spriteUrl(assetBase, entry, sprite.file) })
  }
  const registry = new Map()
  const stage = element(doc, 'div', '', 'theater-stage')
  stage.style.width = `${spec.canvas.width}px`
  stage.style.height = `${spec.canvas.height}px`
  stage.append(paintNode(doc, spec.root, sprites, new Set(spec.forceActive ?? []), registry))
  // 播放层按「从 UI 根往下」的路径取节点(MessageWindowManager/ButtonArea/...),
  // 而 paintNode 记的是含根名的全路径(UI/MessageWindowManager/...)。
  // 这里补一份去掉根名的别名,免得每个调用点都记着根名。
  const rootPrefix = `${spec.root.name}/`
  for (const [key, node] of [...registry]) {
    if (!key.startsWith(rootPrefix)) continue
    const alias = key.slice(rootPrefix.length)
    if (!registry.has(alias)) registry.set(alias, node)
  }
  const frame = element(doc, 'div', '', 'theater-frame')
  frame.append(stage)
  // 舞台按画布尺寸排版,再整体缩放到容器;缩放不改各节点的相对位置。
  let lastWidth = -1
  let lastHeight = -1
  // 调用方声明过「高度由 CSS 决定」后,后续 ResizeObserver 回调也要沿用,
  // 否则一次回调就把内联高度写回去,盖掉 CSS 的 aspect-ratio。
  let heightFromCss = false
  /**
   * 按 frame 当前可用宽度把舞台缩放到刚好放下。
   *
   * fromCss 由调用方显式传入:全屏下 frame 的高度由 CSS 的 aspect-ratio 决定,
   * 这里再写一次内联高度会把它盖掉,frame 塌成 0,下一帧就量不到宽度。
   * 不靠读 frame.style 猜——CSS 规则里的 aspect-ratio 在 style 属性上读不到。
   * @param {boolean} [force=false] - 是否跳过尺寸判重强制重算。
   * @param {boolean} [fromCss] - 高度是否已由 CSS 决定,此时不写内联高度;省略则沿用上次声明。
   * @returns {void}
   */
  const fit = (force, fromCss) => {
    if (fromCss !== undefined) heightFromCss = fromCss
    const width = frame.clientWidth
    const height = frame.clientHeight
    if (!width) return
    if (!force && width === lastWidth && height === lastHeight) return
    lastWidth = width
    lastHeight = height
    stage.style.transform = `scale(${width / spec.canvas.width})`
    if (heightFromCss) {
      frame.style.height = ''
      return
    }
    frame.style.height = `${width * spec.canvas.height / spec.canvas.width}px`
  }
  // 观察的就是 frame,回调里又写 frame 的高度:同步写会触发
  // "ResizeObserver loop completed with undelivered notifications"。
  // 推到下一帧写,并把尺寸没变的重复回调吃掉。
  const schedule = () => (requestAnimationFrame?.(fit) ?? fit())
  if (typeof ResizeObserver === 'function') new ResizeObserver(schedule).observe(frame)
  else if (typeof window !== 'undefined') window.addEventListener('resize', schedule)
  requestAnimationFrame?.(fit) ?? fit()
  // fit 要暴露出去:调用方进出全屏时布局盒会跳变而 ResizeObserver 不一定跟上,
  // 由调用方在这些时刻主动重算,否则 scale 停在上一个状态的值,画面被拉长。
  return { frame, stage, registry, fit }
}
