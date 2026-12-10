/**
 * 剧场目录层:把一代索引归成「主线剧情 / 活动剧情 / 角色」三部分。
 *
 * 分类依据只有一条——**资源在客户端里的目录**。游戏菜单顺序会随版本变,
 * 而 `Assets/Adventure/*Scenario/`、`Assets/AssetBundles/Characters/` 这些目录名不会。
 * 曾经按菜单推断过一次(把 1002002 当主线),结果它躺在 ImportChara 里,
 * 所以这里不做"看起来像"的猜测。
 *
 * 角色这一部分按**角色实体**组织:剧情、立绘、语音、插画、动画都是某个角色的东西,
 * 不做五张互不相干的平铺清单。角色的资源归属实测如下:
 *
 * | 栏目 | 目录 | 粒度 |
 * | --- | --- | --- |
 * | 立绘 | `Characters/HighQuality/{general,adult}/ch_<号>/ch_<号>_<衣装>.skel.bytes` | 角色 + 衣装 |
 * | 语音 | `Sound/Voice/ImportChara/<号>/*.ogg` | 角色 |
 * | 插画 | `Stills/st_<号>/`(剧情 CG) | 角色 |
 * | 动画 | `Cutin/Characters/HighQuality/.../bc_<号>`(切入)、`GachaCharaAnim/.../tf_<号>_<衣装>`(抽卡) | 切入按角色、抽卡按角色+衣装 |
 *
 * `Stills/` 曾经被当成立绘,那是错的:它渲染出来是剧情中的整张 CG(躺姿那种),
 * 而图鉴里站着的全身立绘是 `Characters/` 下的 Spine 骨架,贴图只有散件。
 *
 * @module viewer/app/core/story-catalog
 */

import { programChapter } from './story.js'

/** 各资源目录到「区域 + 子类」的映射。顺序即展示顺序。 */
const CHAPTER_SOURCES = [
  { area: 'main', kind: '主线', prefix: 'Assets/Adventure/MainScenario/' },
  { area: 'event', kind: '剧情活动', prefix: 'Assets/Adventure/StoryEventScenario/' },
  { area: 'event', kind: '讨伐活动', prefix: 'Assets/Adventure/SubjugationEventScenario/' },
  { area: 'event', kind: '强敌活动', prefix: 'Assets/Adventure/BossrushEventScenario/' },
  { area: 'event', kind: '主页活动', prefix: 'Assets/Adventure/HomeEventScenario/' },
  { area: 'event', kind: '特别活动', prefix: 'Assets/Adventure/SpEventScenario/' },
  { area: 'event', kind: '道具活动', prefix: 'Assets/Adventure/ItemEventScenario/' },
  { area: 'chara', kind: '角色剧情', prefix: 'Assets/Adventure/ImportChara/' },
]

/** 角色页里的五个栏目。顺序即展示顺序。 */
const CHARA_SECTIONS = [
  { id: 'story', label: '角色剧情' },
  { id: 'portrait', label: '立绘' },
  { id: 'voice', label: '语音' },
  { id: 'picture', label: '插画' },
  { id: 'movie', label: '动画' },
]

/** 立绘/演出都可能有 general(通常)与 adult(成人)两套,优先前者。 */
const QUALITY_RANK = { general: 0, adult: 1 }

/**
 * 角色编号是 7 位资源号。
 *
 * 同名不同服装算**不同角色**——这是游戏图鉴的分法,她们的立绘与演出各自独立。
 * 所以立绘以 `<号>_<衣装>` 为一个实体,不做"同号合并"。
 */
const ROLE_LENGTH = 7

/** 立绘骨架的路径形状。分组:1 画质,2 成人层,3 角色号,4 主干,5 衣装。 */
const PORTRAIT_RE = /^Assets\/AssetBundles\/Characters\/(HighQuality|LowQuality)\/(general|adult)\/ch_(\d{7})\/(ch_\d{7})_([a-z0-9]+)\.skel\.bytes$/u
/** 切入演出的路径形状。分组:1 画质,2 成人层,3 角色号。 */
const CUTIN_RE = /^Assets\/AssetBundles\/Cutin\/Characters\/(HighQuality|LowQuality)\/(general|adult)\/(\d{7})\/bc_\d{7}\.skel\.bytes$/u
/** 抽卡演出的路径形状。分组:3 角色号,5 衣装。 */
const GACHA_RE = /^Assets\/AssetBundles\/GachaCharaAnim\/(HighQuality|LowQuality)\/(general|adult)\/tf_(\d{7})\/(tf_\d{7})_([a-z0-9]+)\.skel\.bytes$/u
/** 角色语音的路径形状。 */
const VOICE_RE = /^Assets\/AssetBundles\/Sound\/Voice\/ImportChara\/(\d{7})\/([^/]+\.ogg)$/u
/** 剧情 CG(スチル)的路径形状。 */
const STILL_RE = /^Assets\/AssetBundles\/Stills\/(st_\d{7})\/st_\d{7}\.skel\.bytes$/u

/** @param {string} key - 索引里的资源键。@param {string} prefix - 目录前缀。@returns {boolean} 是否在该目录下。 */
function under(key, prefix) {
  return typeof key === 'string' && key.startsWith(prefix)
}

/**
 * 从路径里抽出所有长数字(角色号、章节号)。
 * @param {string} key - 资源键。@returns {string[]} 数字串列表。
 */
function numbers(key) {
  return typeof key === 'string' ? key.match(/\d{3,}/gu) ?? [] : []
}

/**
 * 从章节文件名取章节号。
 * @param {string} key - 章节资源键。@returns {string} 章节号;认不出时返回空串。
 */
export function chapterOf(key) {
  if (typeof key !== 'string') return ''
  const name = key.slice(key.lastIndexOf('/') + 1)
  const suffix = '.chapter.asset'
  return name.endsWith(suffix) ? name.slice(0, -suffix.length) : ''
}

/**
 * 把同一目录下的三件套(骨架 / atlas / 贴图)凑成一组。
 *
 * 骨架条目的键是 `xxx.skel.bytes`,同目录的 `xxx.atlas.txt`、`xxx.png` 就是它的零件;
 * 用"同目录 + 同主干"配对,不按文件名猜。
 * @param {object[]} entries - 全部索引条目。@param {object[]} skeletons - 骨架条目。
 * @returns {{key: string, skel: object, atlas: object|null, textures: object[]}[]} 三件套;缺件也返回,便于页面提示。
 */
function assembleSkeletons(entries, skeletons) {
  const byDir = new Map()
  for (const entry of entries) {
    const slash = entry.key.lastIndexOf('/')
    if (slash < 0) continue
    const dir = entry.key.slice(0, slash)
    if (!byDir.has(dir)) byDir.set(dir, [])
    byDir.get(dir).push(entry)
  }
  return skeletons.map((skel) => {
    const dir = skel.key.slice(0, skel.key.lastIndexOf('/'))
    const stem = skel.key.slice(dir.length + 1).replace(/\.skel\.bytes$/u, '')
    const siblings = byDir.get(dir) ?? []
    const pick = (suffix) => siblings.find((entry) => entry.key === `${dir}/${stem}${suffix}`) ?? null
    return {
      key: skel.key,
      skel,
      atlas: pick('.atlas.txt'),
      // 贴图:同目录同主干、扩展名是位图的那些(骨架可能有分页,不止一张)。
      textures: siblings.filter((entry) => entry.key.startsWith(`${dir}/${stem}.`) && /\.(png|webp)$/iu.test(entry.key)),
    }
  })
}

/**
 * 归档一代索引。
 * @param {{entries: object[]}} index - 代际索引。
 * @returns {{areas: object[], chara: object, covers: object[], chapterCount: number, counts: object}} 三部分目录与统计。
 */
export function buildCatalog(index) {
  if (!index || !Array.isArray(index.entries)) throw new Error('index.entries 必须是数组')
  const entries = index.entries.filter((entry) => entry && typeof entry.key === 'string')
  const programs = new Set(
    entries.filter((entry) => (entry.tags ?? []).includes('story-program')).map((entry) => programChapter(entry)),
  )

  const main = []
  const event = []
  const charaStory = []
  for (const entry of entries) {
    if (entry.kind !== 'story') continue
    const source = CHAPTER_SOURCES.find((candidate) => under(entry.key, candidate.prefix))
    if (!source) continue
    const chapter = chapterOf(entry.key)
    if (!chapter) continue
    const item = {
      id: chapter,
      title: chapter,
      kind: source.kind,
      type: 'chapter',
      entry,
      playable: programs.has(chapter),
    }
    if (source.area === 'main') main.push(item)
    else if (source.area === 'event') event.push(item)
    else charaStory.push(item)
  }

  const voiceOf = new Map()
  const covers = []
  const stills = new Map()
  const portraitPool = []
  const cutinPool = []
  const gachaPool = []
  const skeletonEntries = []
  for (const entry of entries) {
    const key = entry.key
    if (key.endsWith('.skel.bytes')) {
      if (PORTRAIT_RE.test(key) || CUTIN_RE.test(key) || GACHA_RE.test(key) || STILL_RE.test(key)) skeletonEntries.push(entry)
    }
    const voice = VOICE_RE.exec(key)
    if (voice) {
      if (!voiceOf.has(voice[1])) voiceOf.set(voice[1], [])
      voiceOf.get(voice[1]).push({
        id: key,
        title: voice[2],
        kind: '语音',
        type: 'voice',
        owner: voice[1],
        entry,
        playable: true,
      })
      continue
    }
    const hasTexture = (entry.files ?? []).some((file) => file.role === 'texture')
    if (under(key, 'Assets/AssetBundles/Sprites/EventQuest/LOGO/') && hasTexture) {
      covers.push({ id: key.slice(key.lastIndexOf('/') + 1).replace(/\.[^.]+$/u, ''), entry })
    }
  }

  const parts = assembleSkeletons(entries, skeletonEntries)
  for (const part of parts) {
    const portrait = PORTRAIT_RE.exec(part.key)
    if (portrait) {
      portraitPool.push({ id: portrait[3], variant: portrait[5], quality: portrait[2], part })
      continue
    }
    const cutin = CUTIN_RE.exec(part.key)
    if (cutin) {
      cutinPool.push({ id: cutin[3], quality: cutin[2], part })
      continue
    }
    const gacha = GACHA_RE.exec(part.key)
    if (gacha) {
      gachaPool.push({ id: gacha[3], variant: gacha[5], quality: gacha[2], part })
      continue
    }
    const still = STILL_RE.exec(part.key)
    if (still) stills.set(still[1], part)
  }

  const sortById = (left, right) => left.id.localeCompare(right.id, 'en')
  main.sort(sortById)
  event.sort(sortById)
  charaStory.sort(sortById)
  covers.sort(sortById)

  const chara = buildRoles({ chapters: charaStory, portraits: portraitPool, cutins: cutinPool, gachas: gachaPool, stills, voices: voiceOf })
  const voiceCount = [...voiceOf.values()].reduce((sum, list) => sum + list.length, 0)
  return {
    chapterCount: main.length + event.length + charaStory.length,
    areas: [
      { id: 'main', label: '主线剧情', groups: [{ id: 'main', label: '主线', items: main }] },
      { id: 'event', label: '活动剧情', groups: groupBy(event) },
      chara,
    ],
    chara,
    covers,
    counts: {
      main: main.length,
      event: event.length,
      roles: chara.roles.length,
      chapters: main.length + event.length + charaStory.length,
      voice: voiceCount,
      portrait: portraitPool.length,
      picture: stills.size,
      movie: cutinPool.length + gachaPool.length,
      covers: covers.length,
    },
  }
}

/**
 * 把角色素材归到角色身上。
 *
 * 角色集合不只是"有剧情的角色":只有语音或只有立绘的角色也照样列出来,
 * 否则用户会以为那些素材不存在。立绘按 `<号>_<衣装>` 拆成独立角色,
 * 它们的剧情与语音来自同一个 <号>,所以那两份列表按引用共享,不重复构造。
 * @param {{chapters: object[], portraits: object[], cutins: object[], gachas: object[], stills: Map<string, object>, voices: Map<string, object[]>}} pools - 各类素材池。
 * @returns {{id: string, label: string, roles: object[], sections: object[], unmatched: object}} 角色区域。
 */
function buildRoles(pools) {
  const chapterOfId = new Map()
  for (const item of pools.chapters) {
    if (!chapterOfId.has(item.id)) chapterOfId.set(item.id, [])
    chapterOfId.get(item.id).push(item)
  }
  const cutinOfId = new Map()
  for (const item of pools.cutins) {
    if (!cutinOfId.has(item.id)) cutinOfId.set(item.id, [])
    cutinOfId.get(item.id).push(item)
  }
  const gachaOfId = new Map()
  for (const item of pools.gachas) {
    if (!gachaOfId.has(item.id)) gachaOfId.set(item.id, [])
    gachaOfId.get(item.id).push(item)
  }
  const portraitOfId = new Map()
  for (const item of pools.portraits) {
    if (!portraitOfId.has(item.id)) portraitOfId.set(item.id, [])
    portraitOfId.get(item.id).push(item)
  }

  const roles = []
  const usedIds = new Set([...portraitOfId.keys(), ...chapterOfId.keys(), ...pools.voices.keys()])
  for (const id of [...usedIds].sort((left, right) => left.localeCompare(right, 'en'))) {
    const portraits = (portraitOfId.get(id) ?? []).slice().sort((left, right) =>
      (QUALITY_RANK[left.quality] ?? 9) - (QUALITY_RANK[right.quality] ?? 9) || left.variant.localeCompare(right.variant, 'en'))
    // 同一 <号> 的不同衣装是不同角色;没有立绘的角色只有一个"无衣装"实体。
    const variants = portraits.length > 0 ? portraits : [{ id, variant: '', quality: '', part: null }]
    const seen = new Set()
    for (const portrait of variants) {
      const key = portrait.variant ? `${id}_${portrait.variant}` : id
      if (seen.has(key)) continue
      seen.add(key)
      const gachas = (gachaOfId.get(id) ?? []).filter((item) => !portrait.variant || item.variant === portrait.variant)
      roles.push({
        id,
        key,
        variant: portrait.variant,
        title: key,
        type: 'role',
        // 立绘骨架三件套;没采到时为 null,页面如实写"未入库"。
        portrait: portrait.part,
        portraits,
        chapters: chapterOfId.get(id) ?? [],
        voice: pools.voices.get(id) ?? [],
        stills: pools.stills.has(`st_${id}`)
          ? [{
            id: `st_${id}`,
            title: `剧情插画 ${id}`,
            kind: '剧情插画',
            type: 'picture',
            playable: true,
            part: pools.stills.get(`st_${id}`),
          }]
          : [],
        movie: [
          ...(cutinOfId.get(id) ?? []).map((item) => ({ id: item.part.key, title: '切入演出', kind: '切入演出', type: 'movie', playable: true, part: item.part })),
          ...gachas.map((item) => ({ id: item.part.key, title: '抽卡演出', kind: '抽卡演出', type: 'movie', playable: true, part: item.part })),
        ],
        playable: (chapterOfId.get(id) ?? []).some((item) => item.playable),
      })
    }
  }

  const matched = new Set(roles.map((role) => role.id))
  return {
    id: 'chara',
    label: '角色',
    roles,
    sections: CHARA_SECTIONS.map((section) => ({ ...section })),
    // 没有角色号可归的素材留在"未归角色",不硬塞给谁。
    unmatched: {
      picture: [...pools.stills.keys()].filter((key) => !matched.has(key.slice(3))).length,
      voice: [...pools.voices.keys()].filter((id) => !matched.has(id)).length,
      movie: pools.cutins.filter((item) => !matched.has(item.id)).length,
    },
  }
}

/**
 * 按子类分组,同时保留原始顺序。
 * @param {object[]} items - 章节条目。@returns {{id: string, label: string, items: object[]}[]} 分组列表。
 */
function groupBy(items) {
  const order = CHAPTER_SOURCES.map((source) => source.kind)
  const buckets = new Map()
  for (const item of items) {
    if (!buckets.has(item.kind)) buckets.set(item.kind, [])
    buckets.get(item.kind).push(item)
  }
  return [...buckets.entries()]
    .sort((left, right) => order.indexOf(left[0]) - order.indexOf(right[0]))
    .map(([label, groupItems]) => ({ id: label, label, items: groupItems }))
}

/**
 * 找一个章节条目,用于深链直达。
 * @param {object} catalog - {@link buildCatalog} 的结果。@param {string} chapter - 章节号。
 * @returns {{item: object, area: object}|null} 条目与所属区域;找不到返回 null。
 */
export function findChapter(catalog, chapter) {
  const pools = [
    ...catalog.areas.filter((area) => area.groups).flatMap((area) => area.groups.flatMap((group) => group.items.map((item) => ({ item, area })))),
    ...catalog.chara.roles.flatMap((role) => role.chapters.map((item) => ({ item, area: catalog.chara }))),
  ]
  return pools.find((candidate) => candidate.item.id === chapter) ?? null
}

/**
 * 找一个角色,用于深链直达。
 *
 * 深链里既可能是 `<号>_<衣装>`(某一套立绘),也可能只是 `<号>`(没带衣装的老链接),
 * 后者回落到该号的第一套衣装,不会因为少了后缀就打不开。
 * @param {object} catalog - {@link buildCatalog} 的结果。@param {string} roleId - 角色键。
 * @returns {object|null} 角色条目;找不到返回 null。
 */
export function findRole(catalog, roleId) {
  const roles = catalog.chara.roles
  return roles.find((role) => role.key === roleId)
    ?? roles.find((role) => role.id === roleId)
    ?? null
}

export { CHARA_SECTIONS, CHAPTER_SOURCES }
