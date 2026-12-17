/**
 * Spine 立绘渲染器。
 *
 * 为什么必须用它:角色的全身立绘不是一张整图,而是 Spine 骨架
 * (``st_<角色号>.skel.bytes`` + ``.atlas.txt`` + 打散的贴图)。直接显示贴图
 * 只能看到散件,只有跑骨架才能得到图鉴里那种完整人像。
 *
 * 运行时是官方 ``@esotericsoftware/spine-webgl``,以 IIFE 形式挂在
 * ``globalThis.spine`` 上,不额外打包。TSKX 的 4.0.37 骨架用 4.0.31 运行时
 * (``vendor/spine/``),DOTABYSS 的 4.1.23 骨架用 4.1.23 运行时
 * (``vendor/spine41/``);两版互不兼容,同一页面只加载对应的一份。
 *
 * @module viewer/app/core/spine-canvas
 */

import { spinePixelRatio } from './playback-settings.js'

let smoothMode = false
const mountedFits = new Set()

/** @param {boolean} enabled - 是否启用流畅模式。@returns {void} 更新已挂载骨架的像素比例。 */
export function setSpineSmoothMode(enabled) {
  smoothMode = Boolean(enabled)
  for (const fit of mountedFits) fit()
}

/** @returns {boolean} 运行时是否已加载。 */
export function spineReady() {
  return Boolean(globalThis.spine?.SceneRenderer && globalThis.spine?.SkeletonBinary)
}

/**
 * 判断贴图能否生成 mipmap。
 *
 * WebGL1 只允许 2 的幂贴图使用 mipmap 与 REPEAT 环绕;非 2 的幂贴图强行
 * ``generateMipmap`` 会让纹理不完整,采样结果全黑。DOTABYSS 的 Spine 页是
 * 476×140 这类尺寸,必须退回线性过滤。
 * @param {number} width - 贴图宽度(像素)。
 * @param {number} height - 贴图高度(像素)。
 * @returns {boolean} 两个维度都是正整数的 2 的幂时为真。
 */
export function canMipmap(width, height) {
  const isPowerOfTwo = (value) => Number.isInteger(value) && value > 0 && (value & (value - 1)) === 0
  return isPowerOfTwo(width) && isPowerOfTwo(height)
}

/** @param {string} url - 图片地址。@returns {Promise<HTMLImageElement>} 已解码的图片。 */
function loadImage(url) {
  return new Promise((resolve, reject) => {
    const image = new Image()
    image.addEventListener('load', () => resolve(image), { once: true })
    image.addEventListener('error', () => reject(new Error(`贴图读取失败: ${url}`)), { once: true })
    image.src = url
  })
}

/** @param {string} url - 文本地址。@returns {Promise<string>} 文本内容。 */
async function loadText(url) {
  const response = await fetch(url)
  if (!response.ok) throw new Error(`读取失败 ${response.status}: ${url}`)
  return response.text()
}

/** @param {string} url - 二进制地址。@returns {Promise<Uint8Array>} 内容。 */
async function loadBinary(url) {
  const response = await fetch(url)
  if (!response.ok) throw new Error(`读取失败 ${response.status}: ${url}`)
  return new Uint8Array(await response.arrayBuffer())
}

/**
 * 挑一个"能看见人"的默认动画。
 *
 * 同一个骨架里的动画不都是本体:角色立绘的动画列表常是 ``eff_0`` / ``eff_1`` / ``wait``,
 * 前两个只有特效、身体是隐藏的,盲取第一条会渲染出一块空白。所以按语义挑:
 * 待机类优先,其次第一条不是特效的,最后才退回第一条。
 * @param {string[]} names - 骨架自带的动画名。
 * @returns {string} 选中的动画名;没有动画时返回空串。
 */
export function pickAnimation(names, prefer = []) {
  if (!Array.isArray(names) || names.length === 0) return ''
  const wanted = prefer.find((name) => names.includes(name))
  if (wanted) return wanted
  const idle = names.find((name) => /^(wait|idle|stand|default)/iu.test(name))
  if (idle) return idle
  const body = names.find((name) => !/^(eff|effect)/iu.test(name))
  return body ?? names[0]
}

/**
 * 把一棵骨架渲染成动画(默认循环播放)。
 *
 * 只渲染一帧也算"完整立绘",但骨架通常带呼吸/待机动画,循环播放才是原版观感。
 * 转场与演出这类一次性动画传 ``loop: false``,播完停在最后一帧并回调 onComplete。
 * ``paused`` 用于原版 ``bgevent`` 的 AnimCompType=stop:画面定格在第一帧,
 * 之后由 ``setPaused(false)`` 接着播。
 * @param {{doc: Document, container: HTMLElement, atlasUrl: string, skelUrl: string, imageUrls: string[],
 *   animation?: string, height?: number, scale?: number, loop?: boolean, onComplete?: Function,
 *   fit?: 'contain'|'cover'|'none'|'stage', stageWidth?: number, stageHeight?: number,
 *   skipFrameBlend?: boolean}} options -
 *   文档、容器与资源地址;fit 决定骨架按"装进去"、"铺满容器"、"1 世界单位 = 1 像素"
 *   还是"整块舞台坐标装进容器"取缩放。转场与全幅演出用 cover,情绪/特效素材用 none,
 *   图鉴动画这类自带 1280×720 背景的整段演出用 stage。
 * @returns {{destroy: Function, animations: string[], skins: string[], ready: boolean,
 *   booted: Promise<void>, play: Function, setPaused: Function, setSpeed: Function, setFace: Function,
 *   zoomBy: Function, zoomTo: Function, panBy: Function, resetView: Function,
 *   view: {scale: number, panX: number, panY: number}}} 清理函数、可用动画名与视图控制。
 */
export function mountSpine({ doc, container, atlasUrl, skelUrl, imageUrls, animation, skin, prefer = [], height = 320, scale = 1, loop = true, paused = false, onComplete = null, fit: fitMode = 'contain', stageWidth = 1280, stageHeight = 720, skipFrameBlend = false, focus = '', bustZoom = 1, bustOffset = 0, bustShift = 0 }) {
  if (!spineReady()) throw new Error('Spine 运行时未加载:先确认对应版本的 vendor 运行时已经引入')
  const spine = globalThis.spine
  const canvas = doc.createElement('canvas')
  canvas.width = 1
  canvas.height = 1
  canvas.className = 'spine-canvas'
  container.append(canvas)
  // 画布声明为预乘 alpha:下面按预乘色渲染(贴图预乘上传 + PMA 混合),浏览器合成时
  // 必须按同一约定解释缓冲,否则半透明边缘会暗一圈。
  const gl = canvas.getContext('webgl', { alpha: true, premultipliedAlpha: true, antialias: true })
  if (!gl) {
    canvas.remove()
    throw new Error('这个浏览器没有可用的 WebGL,立绘渲染不了')
  }

  // GLTexture / SceneRenderer 都要 ManagedWebGLRenderingContext:它负责纹理单元绑定,
  // 直接给原始 WebGLRenderingContext 会让纹理绑不上,整块多边形采样成白色。
  const context = new spine.ManagedWebGLRenderingContext(gl)
  let disposed = false
  let frame = 0
  let frozen = paused
  let renderer = null
  let animationState = null
  let skeletonNames = []
  let bones = null
  let resizeObserver = null
  let fit = null
  // 用户视图叠在 fit 算出的基准相机上:viewScale 是"相对整图"的倍数,
  // 平移以 CSS 像素记账,容器尺寸变化后 fit 重新算基准,再套回同一份视图。
  let baseCamera = null
  let viewScale = 1
  let viewPanX = 0
  let viewPanY = 0
  let lastRatio = 1
  const VIEW_MIN = 0.75
  const VIEW_MAX = 6
  const state = { ready: false, animations: [], skins: [] }
  let timeScale = 1
  // FaceIcon 这类槽位只要上半身:取景模式在装配时定下,不跟用户的缩放/平移叠加。
  const focusMode = String(focus || '')

  /**
   * 把 fit 的基准相机与用户缩放/平移合成为当前相机。
   *
   * 相机 `zoom` 是"世界单位 / 设备像素",平移按 CSS 像素记账,所以
   * 世界位移 = CSS 位移 × 设备像素比 × camera.zoom。内容最多移出
   * 半个视口多一点,避免把立绘拖出画布后找不回来。
   * @returns {void}
   */
  function applyView() {
    if (!renderer || !baseCamera) return
    const camera = renderer.camera
    const cssWidth = canvas.width / lastRatio
    const cssHeight = canvas.height / lastRatio
    const slackX = cssWidth * (Math.max(0, viewScale - 1) / 2 + 0.15)
    const slackY = cssHeight * (Math.max(0, viewScale - 1) / 2 + 0.15)
    viewPanX = Math.min(slackX, Math.max(-slackX, viewPanX))
    viewPanY = Math.min(slackY, Math.max(-slackY, viewPanY))
    camera.zoom = baseCamera.zoom / Math.max(1e-6, viewScale)
    const worldPerCss = camera.zoom * lastRatio
    camera.position.x = baseCamera.x - viewPanX * worldPerCss
    camera.position.y = baseCamera.y + viewPanY * worldPerCss
    camera.update()
  }

  /**
   * 真正装配骨架并启动循环。
   * @returns {Promise<void>}
   */
  async function boot() {
    const [atlasText, skelData, images] = await Promise.all([
      loadText(atlasUrl),
      loadBinary(skelUrl),
      Promise.all(imageUrls.map(loadImage)),
    ])
    if (disposed) return
    // atlas 里写的是贴图文件名,这里按文件名对上已经加载好的图,不猜路径。
    //
    // 4.0 的 TextureAtlas 构造函数**不接受**纹理加载回调(不像 3.x),页面纹理要自己挂:
    // 构造完再给每个 page 赋 texture,否则渲染到 updateUVs 时 page.texture 是 null。
    const byName = new Map(images.map((image) => [image.src.split('/').pop().split('?')[0], image]))
    const atlas = new spine.TextureAtlas(atlasText)
    // 贴图按预乘 alpha 上传。atlas 的 PNG 是直通 alpha(RGB 在透明区仍留着白),而运行时的
    // multiply / screen 混合公式假设源色已预乘:直通色会让 `dst*(src+1-srcA)` 在透明区变成
    // `dst*2`,人物的腮红、脸红叠层会被乘成一块纯白(1041001 第♥話整张脸)。上传时交给 GPU
    // 预乘一次,normal 混合的结果与直通等价,multiply/screen 才是对的。
    //
    // 贴图一律生成 mipmap,缩小采样用三线性。atlas 的 alpha 是**抖动过**的渐变(腮红、阴影
    // 用 77/112/124/150 的棋盘模拟半透明),官方 Unity 靠 mipmap 把它平均成平滑过渡;
    // 只做双线性时,舞台把骨架缩到 0.7 倍左右,抖动的拍频会显形成竖条与菱形网格
    // (1041001 第♥話的脸颊、颈肩)。atlas 页都是 2 的幂尺寸,可以直接 generateMipmap。
    gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, true)
    for (const page of atlas.pages) {
      const name = (page.name ?? '').split('/').pop()
      const image = byName.get(name) ?? images[0]
      if (!image) throw new Error(`atlas 引用的贴图没给到: ${page.name}`)
      // NPOT 贴图不能生成 mipmap,也不能用 REPEAT 环绕:WebGL1 会让纹理不完整,
      // 采样全黑(表现为角色只剩黑色剪影)。按实际尺寸选过滤与环绕。
      const mipmapped = canMipmap(image.naturalWidth || image.width, image.naturalHeight || image.height)
      page.texture = new spine.GLTexture(context, image, mipmapped)
      // 放大仍用双线性(保持原版锐度),缩小走 mipmap 链;NPOT 只能双线性。
      page.texture.setFilters(
        mipmapped ? spine.TextureFilter.MipMapLinearLinear : spine.TextureFilter.Linear,
        spine.TextureFilter.Linear,
      )
      if (page.uWrap !== undefined) {
        page.texture.setWraps(
          mipmapped ? page.uWrap : spine.TextureWrap.ClampToEdge,
          mipmapped ? page.vWrap : spine.TextureWrap.ClampToEdge,
        )
      }
    }
    gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, false)
    const skeletonData = new spine.SkeletonBinary(new spine.AtlasAttachmentLoader(atlas)).readSkeletonData(skelData)
    const skeleton = new spine.Skeleton(skeletonData)
    bones = skeleton
    // 五官是**皮肤**:角色立绘的骨架皮肤是 default + face1..face9,default 里没有眼睛和嘴。
    // 不选一张脸就只能得到一张空脸,所以默认挂 face1。
    const skinNames = skeletonData.skins.map((entry) => entry.name)
    state.skins = skinNames
    const faceSkin = skin && skinNames.includes(skin)
      ? skin
      : (skinNames.includes('face1') ? 'face1' : skinNames.find((name) => /^face/iu.test(name)))
    if (faceSkin) skeleton.setSkinByName(faceSkin)
    animationState = new spine.AnimationState(new spine.AnimationStateData(skeletonData))
    animationState.timeScale = timeScale
    if (typeof onComplete === 'function' && typeof animationState.addListener === 'function') {
      animationState.addListener({
        complete() { onComplete() },
      })
    }
    const names = skeletonData.animations.map((entry) => entry.name)
    state.animations = names
    skeletonNames = names
    const chosen = animation && names.includes(animation) ? animation : pickAnimation(names, prefer)
    if (chosen) animationState.setAnimation(0, chosen, loop)

    renderer = new spine.SceneRenderer(canvas, context)
    // 与上面的预乘上传配套:贴图已是预乘色,混合也必须按预乘算(ONE, ONE_MINUS_SRC_ALPHA),
    // 否则半透明边缘会被再乘一次 alpha,出白边。两条必须同时为真。
    renderer.skeletonRenderer.premultipliedAlpha = true
    const batcher = renderer.batcher

    /**
     * 让整棵骨架装进画布,或按原始像素摆放。
     *
     * 注意这个运行时里 ``camera.zoom`` 是**世界单位/像素**(投影是
     * ``ortho(±zoom * viewport / 2)``),所以求法是"bounds 除以视口"再取大者——
     * 取反就会变成往里怼,只看得见胸口一块。
     *
     * ``fit: 'none'`` 按 1 世界单位 = 1 CSS 像素摆放:情绪符号(EM_*)与特效(AE_*)
     * 在 setup pose 下没有附件,bounds 是无穷大,套用 contain 会算出 NaN 相机、整层
     * 什么都不画。这类素材本来就是按画布像素尺寸制作的,直接 1:1 才是原版大小。
     *
     * ``fit: 'stage'`` 按整块舞台坐标装进容器:图鉴动画(tf_*)把背景、遮罩和
     * 角色位置都做在 1280×720 里,而且部分 mesh 引用了缺失骨骼,``getBounds``
     * 会返回 NaN。这里不量 bounds,直接把舞台缩放铺进画布。
     * @returns {void}
     */
    fit = () => {
      // 画布尺寸跟容器走:舞台多高由 CSS 决定,height 只是容器还没布局时的兜底。
      const width = container.clientWidth || 240
      const boxHeight = container.clientHeight || height
      const ratio = spinePixelRatio(globalThis.devicePixelRatio, smoothMode)
      canvas.width = Math.max(1, Math.round(width * ratio))
      canvas.height = Math.max(1, Math.round(boxHeight * ratio))
      canvas.style.width = `${width}px`
      canvas.style.height = `${boxHeight}px`
      gl.viewport(0, 0, canvas.width, canvas.height)
      const viewWidth = canvas.width
      const viewHeight = canvas.height
      renderer.camera.setViewport(viewWidth, viewHeight)
      // 量当前姿态的 bounds;首次装配时动画还没 apply,先推一帧再量。空骨架
      // (setup pose 无附件)会返回 ±Infinity,此时按无效处理,不能让相机变 NaN。
      const offset = new spine.Vector2()
      const size = new spine.Vector2()
      const measure = () => {
        skeleton.updateWorldTransform()
        skeleton.getBounds(offset, size, [])
        return Number.isFinite(size.x) && Number.isFinite(size.y) && size.x > 0 && size.y > 0
      }
      let valid = measure()
      if (!valid && animationState) {
        animationState.update(0)
        animationState.apply(skeleton)
        valid = measure()
      }
      if (focusMode === 'bust') {
        // FaceIcon 只画上半身。立绘骨架的 getBounds 常因缺失骨骼返回 NaN,
        // 所以有边界时按边界取顶部,没有边界时改用 head/breast 骨骼定位。
        const findBone = (pattern) => (skeleton.bones || []).find(
          (item) => pattern.test(String(item?.data?.name ?? '')),
        ) ?? null
        const head = findBone(/^head$/iu) ?? findBone(/head/iu)
        const chest = findBone(/^breast/iu) ?? findBone(/^upbody/iu)
        let bustHeight = 0
        let centerX = 0
        let centerY = 0
        if (valid) {
          bustHeight = Math.max(size.y * 0.34, 1)
          centerX = offset.x + size.x / 2
          const top = offset.y + size.y
          const headY = Number(head?.worldY)
          centerY = (Number.isFinite(headY) ? headY : top) - bustHeight * 0.25
        } else if (head && Number.isFinite(Number(head.worldY))) {
          const headY = Number(head.worldY)
          const chestY = chest && Number.isFinite(Number(chest.worldY)) ? Number(chest.worldY) : headY - 100
          // 头到颈的距离跟头本身的大小走,不同角色之间比头到胸稳定得多
          // (本机抽样:头颈 23–29,头胸 99–151)。系数让 1117002 的取景保持不变。
          const neck = findBone(/^neck$/iu)
          const neckY = Number(neck?.worldY)
          bustHeight = neck && Number.isFinite(neckY)
            ? Math.max(Math.abs(headY - neckY) * 11, 1)
            : Math.max(Math.abs(headY - chestY) * 3.2, 1)
          centerX = (Number(head.worldX) + (chest ? Number(chest.worldX) : Number(head.worldX))) / 2
          // 头放在视口上方约四成处:再往上会把头发和帽子截掉。
          centerY = headY - bustHeight * 0.12
        }
        if (bustHeight > 0) {
          const zoom = Number(bustZoom)
          renderer.camera.zoom = (bustHeight / Math.max(viewHeight, 1))
            / (Number.isFinite(zoom) && zoom > 0 ? Math.min(4, Math.max(0.25, zoom)) : 1)
          renderer.camera.position.x = centerX
            + (Number.isFinite(Number(bustShift)) ? Number(bustShift) : 0) * bustHeight
          renderer.camera.position.y = centerY + (Number.isFinite(Number(bustOffset)) ? Number(bustOffset) : 0) * bustHeight
        } else {
          // 骨架与边界都读不出来时按 1:1 处理,不产出 NaN 相机。
          renderer.camera.zoom = 1 / (ratio * (scale || 1))
          renderer.camera.position.x = 0
          renderer.camera.position.y = 0
        }
      } else if (fitMode === 'stage') {
        // 舞台坐标是 1280×720,容器通常也是 16:9;按 contain 算,宽高比不同时留边。
        // 不读 bounds:图鉴动画里有引用缺失骨骼的 mesh,getBounds 在它们身上会返回 NaN。
        const stageW = Number.isFinite(stageWidth) && stageWidth > 0 ? stageWidth : 1280
        const stageH = Number.isFinite(stageHeight) && stageHeight > 0 ? stageHeight : 720
        const span = Math.max(stageW / Math.max(viewWidth, 1), stageH / Math.max(viewHeight, 1))
        renderer.camera.zoom = span / (scale || 1)
        renderer.camera.position.x = 0
        renderer.camera.position.y = 0
      } else if (fitMode === 'none' || !valid) {
        // 舞台内部就是 1280×720 的坐标空间:全屏 CG(st_*)、情绪符号、特效的位置都按
        // 这个尺寸摆放,1 世界单位就是 1 舞台像素。外层把它缩到窗口是 CSS transform 的事,
        // 这里再按 1920 缩一遍会让 CG 只剩 84%,四周露出黑边。世界原点就是画面中心。
        renderer.camera.zoom = 1 / (ratio * (scale || 1))
        renderer.camera.position.x = 0
        renderer.camera.position.y = 0
      } else {
        // contain:整棵骨架装进视口(立绘);cover:短边铺满、长边溢出(转场)。
        const span = fitMode === 'cover'
          ? Math.min(size.x / Math.max(viewWidth, 1), size.y / Math.max(viewHeight, 1))
          : Math.max(size.x / Math.max(viewWidth, 1), size.y / Math.max(viewHeight, 1), 1e-6)
        renderer.camera.zoom = (span * (fitMode === 'cover' ? 1.0 : 1.04)) / (scale || 1)
        renderer.camera.position.x = offset.x + size.x / 2
        renderer.camera.position.y = offset.y + size.y / 2
      }
      lastRatio = ratio
      baseCamera = {
        zoom: renderer.camera.zoom,
        x: renderer.camera.position.x,
        y: renderer.camera.position.y,
      }
      applyView()
      // 把这次拟合的参数留在画布上,页面里直接就能读出"到底放了多少倍"。
      canvas.dataset.spine = JSON.stringify({
        zoom: Number(renderer.camera.zoom.toFixed(4)),
        bounds: [Math.round(size.x), Math.round(size.y)],
        offset: [Math.round(offset.x), Math.round(offset.y)],
        view: [viewWidth, viewHeight],
        viewScale: Number(viewScale.toFixed(3)),
        pan: [Math.round(viewPanX), Math.round(viewPanY)],
        anim: animationState?.getCurrent(0)?.animation?.name ?? '',
        speed: timeScale,
        anims: names,
        skins: skeletonData.skins.map((skin) => skin.name),
        slots: skeleton.slots.length,
        attached: skeleton.slots.filter((slot) => slot.getAttachment() !== null).length,
        dataScale: [Number((skeletonData.scaleX ?? 1).toFixed(3)), Number((skeletonData.scaleY ?? 1).toFixed(3))],
      })
    }
    fit()
    mountedFits.add(fit)
    if (typeof ResizeObserver === 'function') {
      resizeObserver = new ResizeObserver(fit)
      resizeObserver.observe(container)
    }

    let last = performance.now()
    const draw = (now) => {
      if (disposed) return
      // 动画按真实经过时间推进,只在异常长的一帧上截断(标签页切回来、系统休眠)。
      // 以前每帧截到 0.05s,等于假定至少 20fps:内置浏览器面板、省电模式、远程桌面
      // 会把 rAF 压到 1~2fps,动画就只剩 5%~10% 速度,看上去和一张静态立绘一样。
      const elapsed = (now - last) / 1000
      last = now
      const delta = Number.isFinite(elapsed) && elapsed > 0 ? Math.min(elapsed, 0.5) : 0
      // 定格时只跳过时间推进,仍然重画,免得容器尺寸变化后画面不跟着刷新。
      if (!frozen) animationState.update(delta)
      animationState.apply(skeleton)
      skeleton.updateWorldTransform()
      // Unity 里 st_* 静帧用 Screen/Multiply 材质层做整幅调色与闪光，网页端按
      // Spine 的混合模式直接叠会整块泛白（st_1158001 的 EF2 会盖掉半张 CG）。
      // 全库静帧里 112 张带混合层，其中大量是人物 shadow；这里只跳过 Screen
      // 与 EF 命名的 Multiply 调色层，保留普通阴影。
      if (skipFrameBlend) {
        skeleton.drawOrder = skeleton.drawOrder.filter((slot) => {
          const mode = slot.data.blendMode
          if (mode === 3) return false
          return !(mode === 2 && /^EF\d*$/iu.test(String(slot.data.name || '')))
        })
      }
      renderer.begin()
      renderer.skeletonRenderer.draw(batcher, skeleton)
      renderer.end()
      frame = requestAnimationFrame(draw)
    }
    state.ready = true
    frame = requestAnimationFrame(draw)
  }

  const booted = boot()
  return {
    // 动画名要等 boot 解析完骨架才有;返回数组副本会永远停在挂载时的空表。
    get animations() { return state.animations },
    get ready() { return state.ready },
    get skins() { return state.skins },
    booted,
    /**
     * 切换当前播放的动画。图鉴里的"动画"是一格一格的,换名字就换动作。
     * @param {string} name - 骨架自带的动画名;不认识的名字直接忽略,不抛异常打断页面。
     * @param {boolean} [loop=true] - 是否循环;背景演出的 cut_N 是一次性动画,传 false。
     * @returns {boolean} 是否切换成功。
     */
    play(name, loop = true) {
      if (!animationState || !skeletonNames.includes(name)) return false
      animationState.setAnimation(0, name, loop)
      return true
    },
    /**
     * 定格或续播。原版 bgevent 的 AnimCompType=stop/start 就是这一对动作。
     * @param {boolean} on - true 定格在第一帧,false 接着播。 @returns {void}
     */
    setPaused(on) {
      frozen = Boolean(on)
    },
    /**
     * 调整动画播放倍率。默认 1，保持官方时长；慢放不裁段、不改循环边界。
     * @param {number} scale - 倍率，0.1～4；非法值忽略。
     * @returns {boolean} 是否接受。
     */
    setSpeed(scale) {
      if (!Number.isFinite(scale) || scale <= 0) return false
      timeScale = Math.min(4, Math.max(0.1, scale))
      if (animationState) animationState.timeScale = timeScale
      return true
    },
    /**
     * 换一张脸。五官是皮肤,换皮肤后必须重设槽位姿态,否则附件还挂在旧皮肤上。
     * @param {string} name - 皮肤名(face1..face9)。
     * @returns {boolean} 是否切换成功。
     */
    setFace(name) {
      if (!bones || !state.skins.includes(name)) return false
      bones.setSkinByName(name)
      bones.setSlotsToSetupPose()
      // 换皮肤会把姿势打回 setup;重新套一次当前动画,半身像的表情变了但身体不跳。
      try {
        animationState?.apply(bones)
        bones.updateWorldTransform()
      } catch {
        // 运行时版本差异读不到动画状态时保留 setup 姿势。
      }
      return true
    },
    /** @returns {{scale: number, panX: number, panY: number}} 当前用户视图;1 表示整图适配。 */
    get view() {
      return { scale: viewScale, panX: viewPanX, panY: viewPanY }
    },
    /**
     * 按倍数缩放,锚点是相对容器中心的 CSS 像素。锚点下的内容保持不动,
     * 双指与滚轮都走这一条。
     * @param {number} factor - 相对当前视图的倍数,大于 1 放大。
     * @param {number} [anchorX=0] - 锚点 X(CSS 像素,容器中心为 0)。
     * @param {number} [anchorY=0] - 锚点 Y(CSS 像素,容器中心为 0)。
     * @returns {boolean} 是否产生了变化。
     */
    zoomBy(factor, anchorX = 0, anchorY = 0) {
      if (!Number.isFinite(factor) || factor <= 0) return false
      const next = Math.min(VIEW_MAX, Math.max(VIEW_MIN, viewScale * factor))
      if (Math.abs(next - viewScale) < 1e-4) return false
      const change = next / viewScale
      viewPanX = anchorX - (anchorX - viewPanX) / change
      viewPanY = anchorY - (anchorY - viewPanY) / change
      viewScale = next
      applyView()
      return true
    },
    /**
     * 缩放到指定倍数(1 = 整图适配)。按钮和复位共用。
     * @param {number} value - 目标倍数。
     * @param {number} [anchorX=0] - 锚点 X(CSS 像素)。
     * @param {number} [anchorY=0] - 锚点 Y(CSS 像素)。
     * @returns {boolean} 是否产生了变化。
     */
    zoomTo(value, anchorX = 0, anchorY = 0) {
      if (!Number.isFinite(value)) return false
      return this.zoomBy(value / viewScale, anchorX, anchorY)
    },
    /**
     * 平移画面。参数是手指/鼠标移动的 CSS 像素,正 X 向右、正 Y 向下。
     * @param {number} dx - 水平位移。
     * @param {number} dy - 垂直位移。
     * @returns {void}
     */
    panBy(dx, dy) {
      if (!Number.isFinite(dx) || !Number.isFinite(dy)) return
      viewPanX += dx
      viewPanY += dy
      applyView()
    },
    /** @returns {void} 回到整图适配、无平移。 */
    resetView() {
      viewScale = 1
      viewPanX = 0
      viewPanY = 0
      applyView()
    },
    destroy() {
      disposed = true
      cancelAnimationFrame(frame)
      mountedFits.delete(fit)
      resizeObserver?.disconnect?.()
      renderer?.dispose?.()
      // 只移除 canvas 不会立刻释放 WebGL 上下文;长章节反复换装会攒到浏览器上限
      // (Chrome 约 16 个),旧画面被强制丢弃。显式 loseContext 让上下文马上回收。
      gl.getExtension?.('WEBGL_lose_context')?.loseContext()
      canvas.remove()
    },
  }
}
