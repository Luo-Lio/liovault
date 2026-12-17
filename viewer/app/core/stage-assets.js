/**
 * 舞台素材解析:把剧本里的短名换成库里可加载的地址。
 *
 * 剧场页和独立播放页共用这一层。它只负责"名字 → 地址",不碰 DOM,
 * 缺件时返回 null,由播放层记账,不画错的替身。
 *
 * @module viewer/app/core/stage-assets
 */

import { entryUrl } from './library-view.js'
import { mountSpine, spineReady } from './spine-canvas.js'
import { readAtlasKind } from './spine-meta.js'
import { parseStoryEffect } from './story-effect.js'

/**
 * 建一个按文件名查音频地址的解析器。
 *
 * 剧本里的 ``bgm BGM_A001`` / ``se SE_3001`` 用的是短名,库里存的是带目录的路径,
 * 这里按主干名建一次索引,查不到就返回 null(播放层会记账,不会静默)。
 * @param {{entries: object[]}} index - 代际索引。@param {string} assetBase - 代际根路径。
 * @returns {(name: string) => string|null} 名字到可播放地址的映射。
 */
export function audioResolver(index, assetBase) {
  const found = new Map()
  for (const entry of index.entries ?? []) {
    for (const file of entry.files ?? []) {
      if (!/\.(ogg|mp3|wav|m4a)$/iu.test(file.path)) continue
      const base = file.path.slice(file.path.lastIndexOf('/') + 1).replace(/\.[^.]+$/u, '')
      if (!found.has(base)) found.set(base, { entry, role: file.role })
    }
  }
  return (name) => {
    const hit = found.get(name)
    if (!hit) return null
    try {
      return entryUrl(assetBase, hit.entry, hit.role)
    } catch {
      return null
    }
  }
}

/**
 * 把一组骨架三件套解析成可加载的地址。
 *
 * 索引里的条目只记「文件在哪」,URL 由 entryUrl 按段编码拼;缺件返回 null,
 * 让页面如实说"没取回本地",而不是挂一个必然 404 的地址。
 * @param {{skel?: object, atlas?: object|null, textures?: object[]}|null} part - 三件套。
 * @param {string} assetBase - 代际根路径。
 * @returns {{skel: string, atlas: string, images: string[]}|null} 地址;缺件返回 null。
 */
export function partUrls(part, assetBase) {
  if (!part || !part.skel || !part.atlas || (part.textures ?? []).length === 0) return null
  const urlOf = (entry, role) => {
    try {
      return entryUrl(assetBase, entry, role)
    } catch {
      return null
    }
  }
  const skel = urlOf(part.skel, 'skel')
  const atlas = urlOf(part.atlas, 'atlas')
  const images = part.textures.map((entry) => urlOf(entry, 'texture')).filter(Boolean)
  if (!skel || !atlas || images.length === 0) return null
  return { skel, atlas, images }
}

/**
 * 角色显示名。
 *
 * 资源里没有名字表,但每句台词的 Arg1 就是显示名(``フィオナ-制服`` 这种),
 * 去掉服装后缀统计出来就是角色名。名字来自台词本身,不是从编号猜的。
 * @param {object} role - 角色条目。@param {Map<string, object>} titles - 章节标题表(含 speakers)。
 * @returns {string} 角色名;一章都没有台词时返回空串。
 */
export function roleDisplayName(role, titles) {
  const total = new Map()
  for (const chapter of role.chapters) {
    const speakers = titles.get(chapter.id)?.speakers ?? {}
    for (const [name, count] of Object.entries(speakers)) {
      if (typeof count !== 'number') continue
      total.set(name, (total.get(name) ?? 0) + count)
    }
  }
  const best = [...total.entries()].sort((left, right) => right[1] - left[1] || left[0].localeCompare(right[0], 'ja'))
  return best[0]?.[0] ?? ''
}

/**
 * 去掉剧本角色名的服装后缀。角色显示名按「角色名-服装」组织。
 * @param {string} name - 剧本显示名。
 * @returns {string} 可用于角色立绘与机位匹配的基础名。
 */
export function characterBaseName(name) {
  return String(name ?? '').split('-')[0].trim()
}

/**
 * 取剧本显示名里的服装后缀。
 * @param {string} name - 剧本显示名,如 ``閃-戦闘服L``。@returns {string} 服装后缀;没有后缀时返回空串。
 */
export function costumeSuffix(name) {
  const text = String(name ?? '').trim()
  const dash = text.indexOf('-')
  return dash < 0 ? '' : text.slice(dash + 1).trim()
}

/**
 * 服装后缀对应哪一套立绘变体。
 *
 * 每单位只入库两套立绘(``m0`` / ``m1``),剧本里的服装后缀却有 111 种,所以只有
 * 实测对得上的两类能确定:`制服*` → ``m0``、`戦闘服*` → ``m1``(1046001 的 m0
 * 是女仆制服、m1 是深色战斗装,见采集结论)。``L`` 是同一套衣服的大立绘标记,
 * 不改变服装本身。其余后缀一律返回 ``null``,表示"认不出",不做猜测。
 * @param {string} name - 剧本显示名。
 * @returns {'m0'|'m1'|null} 立绘变体;没有后缀或后缀认不出时返回 null。
 */
export function costumeVariant(name) {
  const suffix = costumeSuffix(name).replace(/[Ll]$/u, '').trim()
  if (suffix.startsWith('制服')) return 'm0'
  if (suffix.startsWith('戦闘服')) return 'm1'
  return null
}

/**
 * 建一个「剧本里的名字 → 库里素材」的解析器,给播放层用。
 *
 * 剧本里的名字有两类,查法不同:
 * - **精灵名**(`EM_002`、`STILL_031`、`bg_adv_019_1_front`)就是资源文件名的主干,
 *   按主干在索引里找贴图或骨架三件套。
 * - **角色名**(`ソフィア-制服`)是"显示名-服装",库里没有同名文件;服装后缀对应
 *   哪一套立绘变体要靠游戏内部数据,这里只按显示名找到角色,取它已入库的立绘。
 *   对不上就返回 null,播放层记账,绝不画一个错的替身。
 * @param {{entries: object[]}} index - 代际索引。@param {string} assetBase - 代际根路径。
 * @param {object} catalog - {@link buildCatalog} 的结果。@param {Map<string, object>} titles - 章节标题表。
 * @param {typeof fetch} [fetchImpl] - 可注入的取源。
 * @param {Map<string, string>|object} [aliases] - 角色号到显示名的补充映射；用于
 *   没有角色剧情、但在主线里出场的角色（如クロト）。
 * @param {Map<string, {unit: string, variant: string}>|null} [charaTable] - 官方 ADV
 *   名表（``derived/tskx/chara-table.json``）。命中时按表里的单位号与变体取骨架，
 *   不再靠服装后缀猜；没命中或没提供时退回后缀启发式。
 * @returns {object} 解析器。
 */
export function assetResolver(index, assetBase, catalog, titles, fetchImpl, aliases, charaTable) {
  const aliasMap = aliases instanceof Map
    ? aliases
    : new Map(Object.entries(aliases && typeof aliases === 'object' ? aliases : {}))
  // 官方 ADV 名表:剧本显示名 → {unit, variant}。没有派生表时为空 Map，
  // 所有解析退回后缀启发式，不把「没生成表」当成错误。
  const officialTable = charaTable instanceof Map
    ? charaTable
    : new Map(Object.entries(charaTable && typeof charaTable === 'object' ? charaTable : {}))
  // 主干 → 素材。贴图与骨架分开记：一个名字可能同时有 png 和 skel。
  // 主干取"第一个点之前"的一段:骨架的扩展名是两层(.skel.bytes / .atlas.txt),
  // 只剥最后一层会把同一套三件套拆进三个桶,Spine 永远凑不齐。
  const byStem = new Map()
  for (const entry of index.entries ?? []) {
    const slash = entry.key.lastIndexOf('/')
    if (slash < 0) continue
    const stem = entry.key.slice(slash + 1).split('.')[0]
    const dir = entry.key.slice(0, slash)
    let bucket = byStem.get(stem)
    if (!bucket) {
      bucket = { dir, entries: [] }
      byStem.set(stem, bucket)
    }
    bucket.entries.push(entry)
  }
  // 导出名与剧本名会差一段后缀,实测两种写法,都给短名登记一条别名:
  //   - 骨架导出名带空格后缀(``AE_0141_ all``),剧本写 ``AE_0141``;
  //   - 骨架导出名自带变体序号(``AE_0090_50``),目录与剧本都叫 ``AE_0090``。
  // 第二条只在"目录名就是去掉序号后的基名"时登记,别的目录里同名骨架不会被冒领。
  // 真名已存在时不登记,绝不遮盖任何素材。
  const directoryName = (bucket) => bucket.dir.slice(bucket.dir.lastIndexOf('/') + 1)
  const byAlias = new Map()
  for (const [stem, bucket] of byStem) {
    const space = stem.indexOf(' ')
    if (space > 0) {
      const alias = stem.slice(0, space).replace(/_+$/u, '')
      if (alias && !byStem.has(alias) && !byAlias.has(alias)) byAlias.set(alias, bucket)
    }
    const numeric = /^(.+)_\d+$/u.exec(stem)
    if (numeric) {
      const alias = numeric[1]
      if (alias === directoryName(bucket) && !byStem.has(alias) && !byAlias.has(alias)) {
        byAlias.set(alias, bucket)
      }
    }
  }
  // 剧本名与资源名的大小写不一定一致:剧本写 ``STILL_031``,库里是 ``still_031.png``。
  // 真名与别名都落空时按小写再找一次;同一名字出现多份不同素材时判歧义,不猜。
  const byFoldedStem = new Map()
  for (const [stem, bucket] of byStem) {
    const folded = stem.toLowerCase()
    if (!byFoldedStem.has(folded)) byFoldedStem.set(folded, bucket)
    else if (byFoldedStem.get(folded) !== bucket) byFoldedStem.set(folded, null)
  }

  /**
   * 剧本里的名字 → 主干桶。
   *
   * 除了真名与已登记的别名,再兜一层"实例编号":多份同名骨架并排摆时,剧本会写成
   * ``AE_0181_1`` / ``AE_0181_2``,而库里与指令的动画列都只有 ``AE_0181``。真名或
   * 别名命中时一律优先,只有都落空才去掉尾部 ``_<数字>`` 再找,且只认"目录名就是
   * 基名"的那份素材,别的素材不会被误配。
   * @param {string} name - 剧本里的精灵名。
   * @returns {{dir: string, entries: object[]}|null} 主干桶;查不到返回 null。
   */
  const bucketOf = (name) => {
    const direct = byStem.get(name) ?? byAlias.get(name)
    if (direct) return direct
    const folded = byFoldedStem.get(name.toLowerCase())
    if (folded) return folded
    const numeric = /^(.+)_\d+$/u.exec(name)
    if (!numeric) return null
    const bucket = byStem.get(numeric[1]) ?? byAlias.get(numeric[1])
    if (!bucket) return null
    return directoryName(bucket) === numeric[1] ? bucket : null
  }

  // 角色显示名 → 候选角色条目(同号多套装衣共用一个显示名)。
  const candidates = new Map()
  for (const role of catalog.chara.roles) {
    const name = roleDisplayName(role, titles) || aliasMap.get(String(role.id)) || ''
    if (!name) continue
    if (!candidates.has(name)) candidates.set(name, [])
    candidates.get(name).push(role)
  }
  /** 显示名 → 当前选中的角色。未 prime 过时先给第一个候选。 */
  const byName = new Map()
  for (const [name, list] of candidates) byName.set(name, list[0])
  // 官方名表按「单位号 + 变体」精确取角色，不经过显示名。没有立绘的角色不进表，
  // 让缺件如实返回 null。
  const roleByKey = new Map()
  for (const role of catalog.chara.roles) {
    if (!role.portrait) continue
    const key = `${role.id}|${role.variant}`
    if (!roleByKey.has(key)) roleByKey.set(key, role)
  }
  // 角色 key → atlas 判类结果,只判一次。
  const kindCache = new Map()
  // 当前剧情/角色所属单位。设定后,同名角色的立绘只在这个单位里找,
  // 找不到就缺件,不跨单位拿另一套服装顶替。
  let unitHint = ''

  /** @param {string} name - 剧本显示名。@returns {{unit: string, variant: string}|null} 官方表命中。 */
  const officialOf = (name) => {
    const hit = officialTable.get(String(name ?? '').trim())
    if (!hit || typeof hit !== 'object') return null
    const unit = String(hit.unit ?? '')
    const variant = String(hit.variant ?? '')
    return unit && variant ? { unit, variant } : null
  }

  /**
   * 找一套 Spine 三件套的可加载地址。
   * @param {object} bucket - 主干桶。
   * @returns {{skel: string, atlas: string, images: string[]}|null} 地址。
   */
  const urlsOf = (bucket) => {
    const skel = bucket.entries.find((entry) => (entry.files ?? []).some((file) => file.role === 'skel'))
    const atlas = bucket.entries.find((entry) => (entry.files ?? []).some((file) => file.role === 'atlas'))
    const images = bucket.entries.filter((entry) => (entry.files ?? []).some((file) => file.role === 'texture'))
    return partUrls({ skel, atlas, textures: images }, assetBase)
  }

  /**
   * 角色条目里的立绘已经是配好的三件套,不走主干桶那条路。
   *
   * 优先查官方 ADV 名表:表里写明剧本名对应哪个单位、哪套变体,``ロロット-水着``
   * 这种认不出的后缀也能落到 ``1107003_m1``。表命中但库里没有那套骨架时如实
   * 缺件,不拿同名角色的默认服装顶替。
   *
   * 没有表或表里没有这个名字时,退回后缀启发式:``制服`` → ``m0``、
   * ``戦闘服`` → ``m1``;没有后缀按名字选中的那一套;后缀认不出且角色只有一个
   * 单位时判定库里没有这套衣服,不画替身。
   * @param {string} name - 剧本里的名字,如 ``ソフィア-制服``。
   * @returns {{urls: object, role: object}|null} 立绘地址与所属角色;对不上返回 null。
  */
  const unitCount = (list) => new Set(list.map((role) => String(role.id))).size

  const characterOf = (name) => {
    const official = officialOf(name)
    if (official) {
      const role = roleByKey.get(`${official.unit}|${official.variant}`) ?? null
      if (!role) return null
      const urls = partUrls(role.portrait, assetBase)
      return urls ? { urls, role } : null
    }
    const base = characterBaseName(name)
    const list = candidates.get(base)
    if (!list || list.length === 0) return null
    // 已知当前单位时优先只在这个单位里找。同名角色常有多个服装单位,
    // 不设限就会拿先选中的那套冒充当前角色(反馈里的"立绘不对")。
    const hinted = unitHint
      ? list.filter((item) => String(item.id) === String(unitHint))
      : []
    const hintedName = Boolean(unitHint) && String(aliasMap.get(unitHint) ?? '') === base
    if (hinted.length || hintedName) {
      const wanted = costumeVariant(name)
      const portraits = hinted.filter((item) => item.portrait)
      const selected = byName.get(base)
      // 同一单位下还有战斗单位、角色卡、武器等骨架;立绘只认 prime 判过类的那套,
      // 其次 m0/m1(每单位入库的两套立绘),不能按列表顺序随便取。
      const role = (wanted ? portraits.find((item) => item.variant === wanted) : null)
        ?? portraits.find((item) => item === selected)
        ?? portraits.find((item) => item.variant === 'm0')
        ?? portraits.find((item) => item.variant === 'm1')
        ?? portraits[0]
        ?? null
      if (!role) return null
      const urls = partUrls(role.portrait, assetBase)
      return urls ? { urls, role } : null
    }
    const suffix = costumeSuffix(name)
    const variant = costumeVariant(name)
    let role = null
    if (variant) {
      role = list.find((item) => item.variant === variant && item.portrait) ?? null
      // 这套服装在库里没有对应变体(例如 ``閃-通常服``):如实缺件,不拿别的衣服充数。
      if (!role) return null
    } else if (suffix && unitCount(list) === 1) {
      // 认不出的服装 + 单单位角色:库里确实没有这套衣服,画 m0/m1 都会张冠李戴。
      return null
    } else {
      // 没有服装后缀(敌人名、``閃``):沿用按名字选中的那一套。
      // 多单位角色认不出服装时也只能退回这一套。
      role = byName.get(base) ?? list.find((item) => item.portrait) ?? null
    }
    if (!role || !role.portrait) return null
    const urls = partUrls(role.portrait, assetBase)
    return urls ? { urls, role } : null
  }

  /**
   * FaceIcon 用的半身像素材:优先用舞台上正在使用的那套变体,其次 m1/m0。
   * 与 {@link characterOf} 不同,这里已知变体时不再走服装后缀启发式。
   * @param {string} name - 剧本显示名(可带服装后缀)。
   * @param {string} [variant] - 指定变体,如 ``m1``。
   * @returns {{urls: object, role: object}|null} 立绘地址与所属角色;对不上返回 null。
   */
  const portraitOf = (name, variant = '') => {
    const text = String(name ?? '').trim()
    if (!text) return null
    const base = characterBaseName(text)
    const unit = officialOf(text)?.unit || unitHint
    const list = candidates.get(base) ?? []
    const pool = unit ? list.filter((item) => String(item.id) === String(unit)) : list
    const wanted = String(variant || '')
    const role = (wanted ? pool.find((item) => item.variant === wanted && item.portrait) : null)
      ?? pool.find((item) => item.variant === 'm1' && item.portrait)
      ?? pool.find((item) => item.variant === 'm0' && item.portrait)
      ?? pool.find((item) => item.portrait)
      ?? null
    if (!role) return null
    const urls = partUrls(role.portrait, assetBase)
    return urls ? { urls, role } : null
  }

  /**
   * 名字条用的显示名:能确认是「角色-服装」时去掉服装后缀,其它带连字符的
   * 名字(如 XELOS-1)原样保留,不按第一个连字符盲切。
   * @param {string} name - 剧本显示名。
   * @returns {string} 显示名。
   */
  const displayNameOf = (name) => {
    const text = String(name ?? '').trim()
    if (!text) return ''
    const base = characterBaseName(text)
    if (base && base !== text && (candidates.has(base) || officialTable.has(text))) return base
    return text
  }

  // 图鉴图标:文件名是 ``chara_<单位号>_2_1.png``,同一单位有多个尺寸。
  // 惰性建表,只有真要画说话人小像时才扫一遍索引。
  let iconEntries = null
  const iconRank = (entry) => {
    if (entry.key.includes('/Thumb_003/')) return 0
    if (entry.key.includes('/Thumb_004/a/')) return 1
    if (entry.key.includes('/Thumb_001/')) return 2
    return 3
  }
  const iconIndex = () => {
    if (iconEntries) return iconEntries
    iconEntries = new Map()
    for (const entry of index.entries ?? []) {
      if (entry.kind !== 'icon') continue
      const match = /^chara_(\d+)_2_1\.png$/u.exec(entry.key.slice(entry.key.lastIndexOf('/') + 1))
      if (!match) continue
      const current = iconEntries.get(match[1])
      if (!current || iconRank(entry) < iconRank(current)) iconEntries.set(match[1], entry)
    }
    return iconEntries
  }
  const iconCache = new Map()

  /**
   * 说话人小像:消息窗左侧 FaceIcon 用的图。
   *
   * 原版那里是一张半身像,库里没有同规格素材;先用该角色的图鉴缩略图顶替,
   * 只用于"人不在画面上"的说话人提示。缺件返回 null,播放层不画空框。
   * @param {string} name - 说话人显示名(可带服装后缀)。
   * @returns {string|null} 图片地址;查不到单位或图标时返回 null。
   */
  const iconOf = (name) => {
    const base = characterBaseName(name)
    const official = officialOf(name)
    // 同一名字在不同单位提示下可能查到不同头像,缓存键带上提示,避免串用。
    const cacheKey = official ? `unit:${official.unit}` : `${base}|${unitHint}`
    if (!cacheKey) return null
    if (iconCache.has(cacheKey)) return iconCache.get(cacheKey)
    let unitId = official?.unit ?? ''
    const list = candidates.get(base)
    if (!unitId && list && list.length > 0) {
      const hinted = unitHint
        ? list.find((item) => String(item.id) === String(unitHint))
        : null
      unitId = String((hinted ?? list[0]).id)
    }
    if (!unitId && unitHint && String(aliasMap.get(unitHint) ?? '') === base) {
      unitId = String(unitHint)
    }
    if (!unitId) {
      for (const [id, label] of aliasMap) {
        if (String(label) === base) { unitId = String(id); break }
      }
    }
    let url = null
    const entry = unitId ? iconIndex().get(unitId) : null
    if (entry) {
      try {
        url = entryUrl(assetBase, entry, 'texture')
      } catch {
        url = null
      }
    }
    iconCache.set(cacheKey, url)
    return url
  }

  /**
   * 按精灵名找素材。
   * @param {string} name - 剧本里的精灵名。
   * @returns {{kind: 'spine', urls: object}|{kind: 'image', url: string}|null} 素材;库里没有返回 null。
   */
  const spriteOf = (name) => {
    const bucket = bucketOf(name)
    if (!bucket) return null
    const spine = urlsOf(bucket)
    if (spine) return { kind: 'spine', urls: spine }
    const image = bucket.entries.find((entry) => (entry.files ?? []).some((file) => file.role === 'texture'))
    if (!image) return null
    try {
      return { kind: 'image', url: entryUrl(assetBase, image, 'texture') }
    } catch {
      return null
    }
  }

  /**
   * 按精灵名找剧情演出特效。
   *
   * 特效导出把粒子文档与贴图并入预制体条目(``role`` 为 ``effect`` 与
   * ``image``),所以同一个名字可能既有骨架也有特效;播放层先试骨架,再落到这里。
   * 文档与贴图都是同代际的静态文件,载入由 {@link module:viewer/app/core/story-particles}
   * 在 Canvas 上重放。
   *
   * @param {string} name - 剧本里的精灵名(如 ``AE_0010``)。
   * @returns {{kind: 'effect', images: Map<string, string>, load: () => Promise<object>}|null}
   *   贴图按落盘文件名索引;库里没有特效条目时返回 null。
   */
  const effectOf = (name) => {
    const bucket = bucketOf(name)
    if (!bucket) return null
    const entry = bucket.entries.find(
      (item) => (item.files ?? []).some((file) => file.role === 'effect'),
    )
    if (!entry) return null
    let documentUrl = null
    try {
      documentUrl = entryUrl(assetBase, entry, 'effect')
    } catch {
      return null
    }
    const images = new Map()
    for (const file of entry.files ?? []) {
      if (file.role !== 'image') continue
      const base = file.path.slice(file.path.lastIndexOf('/') + 1)
      try {
        images.set(base, entryUrl(assetBase, { key: entry.key, files: [file] }, 'image'))
      } catch {
        // 单张贴图拼不出地址就跳过:缺图的层在渲染时不画,不让整份特效失效。
      }
    }
    const fetcher = fetchImpl ?? globalThis.fetch?.bind(globalThis)
    return {
      kind: 'effect',
      images,
      /**
       * 取回并校验特效文档。
       * @returns {Promise<object>} 已校验的文档。
       */
      async load() {
        if (typeof fetcher !== 'function') throw new Error('当前环境没有 fetch,无法载入演出特效')
        const response = await fetcher(documentUrl)
        if (!response.ok) throw new Error(`演出特效载入失败: ${response.status}`)
        return parseStoryEffect(await response.json())
      },
    }
  }

  return {
    spriteOf,
    effectOf,
    characterOf,
    portraitOf,
    displayNameOf,
    iconOf,
    spineReady,
    /**
     * 设定当前剧情/角色所属单位；同名角色的立绘随后只在该单位里找。
     * @param {string|number} value - 单位号；空值清除。
     * @returns {void}
     */
    setUnitHint(value) {
      unitHint = String(value ?? '').trim()
    },
    /**
     * 提前把这一章要用到的角色定到"真正的立绘"那一套。
     *
     * 一个角色号下面混着战斗单位、角色卡、武器和立绘好几套骨架,文件名上的字母
     * 说明不了内容。这里按 atlas 区域名判一次类(见 core/spine-meta.js),挑带五官
     * 的那套;一章通常只出场几位角色,判类请求也就几位,不算多。
     * 官方名表已经写明用哪套骨架的名字直接跳过,不必再发判类请求。
     * @param {string[]} names - 剧本里出现过的角色名。
     * @returns {Promise<void>}
     */
    async prime(names) {
      for (const raw of [...new Set(names)]) {
        if (officialOf(raw)) continue
        const base = characterBaseName(raw)
        const list = candidates.get(base)
        if (!list) continue
        for (const role of list) {
          if (!role.portrait) continue
          let kind = kindCache.get(role.key)
          if (kind === undefined) {
            const urls = partUrls(role.portrait, assetBase)
            kind = urls ? (await readAtlasKind(urls.atlas, fetchImpl)).kind : 'unknown'
            kindCache.set(role.key, kind)
          }
          if (kind === 'portrait') {
            byName.set(base, role)
            break
          }
        }
      }
    },
    /**
     * 在容器里挂一套骨架。
     * @param {HTMLElement} container - 容器。@param {object} urls - 三件套地址。
     * @param {{skin?: string, animation?: string, prefer?: string[], height?: number}} [options] - 表情与动画。
     * @returns {object} 播放层句柄。
     */
    mount(container, urls, options = {}) {
      return mountSpine({ doc: container.ownerDocument, container, atlasUrl: urls.atlas, skelUrl: urls.skel, imageUrls: urls.images, ...options })
    },
  }
}
