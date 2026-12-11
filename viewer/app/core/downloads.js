/**
 * 游戏页的素材下载:范围 → 任务 payload 的映射与任务 API 客户端。
 *
 * 下载层粒度(来自下载清单取证):
 * - 剧情:一个章节一个 bundle(``<id>.chapter.asset``),R18 第♥話在包内拆不出来;
 * - 语音:按角色前缀 ``Assets/AssetBundles/Sound/Voice/<id>/``(系统语音)与
 *   ``.../Voice/ImportChara/<id>/``(剧情语音);
 * - 立绘:按组 ``ch_<id>``(差分立绘)/ ``sd_<id>`(SD)/ ``st_<id>`(仍图),
 *   R18 形态在 adult 层,用 ``layer: "all"`` 两层都收。
 * - 动画:TSKX 角色专属 ``bc_``/``ex_`` 切入与 ``tf_`` 变身骨架,不取影片或通用特效。
 */

import { playerStartIndex } from './story-start.js'

/** 所有任务的公共缺省:0 = 不限条数;HighQuality 与库内已采口径一致。 */
const PAYLOAD_BASE = { limit: 0, quality: "HighQuality" }

/**
 * 判断任务报错是不是「另一个任务先占了同一个索引版本号」。
 *
 * 采集任务的版本号在下载前就算好;两个任务同时跑会算出同一个编号,后发布
 * 的那个撞上「版本化索引已存在且内容不同」。数据没坏,重发一次就会拿到下一个编号。
 * @param {unknown} message - 任务的 error 文本。
 * @returns {boolean} 是索引撞号时返回 true;空值与非字符串一律 false。
 */
export function isGenerationConflictError(message) {
  if (typeof message !== "string" || !message) return false
  return message.includes("FileExistsError") &&
    (message.includes("版本化索引已存在") || message.includes("代际目录已存在"))
}

/**
 * 解析跨版本选项;未提供时返回 undefined(不下发字段,服务端缺省 false)。
 * @param {object|undefined|null} options - 任务选项。
 * @returns {boolean|undefined} 显式布尔值或 undefined。
 * @throws {Error} allowVersionChange 不是布尔值时。
 */
function resolveAllowVersionChange(options) {
  if (options === undefined || options === null) return undefined
  const value = options.allowVersionChange
  if (value === undefined) return undefined
  if (typeof value !== "boolean") throw new Error("allowVersionChange 必须是布尔值")
  return value
}

/**
 * 组装任务 payload;空范围抛错,避免起一个"什么都不会下"的任务。
 *
 * 跨版本开关只从 options 取,scope 里同名字段一律丢弃:页面与调用方不能
 * 靠夹带 scope 字段绕过布尔校验。未提供选项时不下发 ``allow_version_change``,
 * 与 ``collector.wizard`` 的缺省 false 一致。
 * @param {object} scope - kinds/groups/prefixes/layer 等范围字段。
 * @param {{allowVersionChange?: boolean}} [options] - 任务选项。
 * @returns {object} 可直接 POST /api/tasks 的 payload。
 * @throws {Error} 缺游戏 id、范围为空或 allowVersionChange 非布尔。
 */
export function buildDownloadPayload(scope, options) {
  const allowVersionChange = resolveAllowVersionChange(options)
  const payload = { ...PAYLOAD_BASE, ...scope }
  delete payload.allow_version_change
  if (allowVersionChange !== undefined) payload.allow_version_change = allowVersionChange
  const hasRange = (Array.isArray(payload.groups) && payload.groups.length > 0) ||
    (Array.isArray(payload.prefixes) && payload.prefixes.length > 0) ||
    (Array.isArray(payload.sections) && payload.sections.length > 0)
  if (!payload.game || typeof payload.game !== "string") throw new Error("缺少游戏 id")
  if (!hasRange) throw new Error("下载范围为空")
  return payload
}

/**
 * 一个角色的立绘下载范围(ch/sd/st 三组;adult 层一并)。
 * @param {string} gameId - 游戏 id。
 * @param {string|number} unitId - 单位 id(如 1001001)。
 * @param {{allowVersionChange?: boolean}} [options] - 任务选项。
 * @returns {object} 任务 payload。
 */
export function spritePayload(gameId, unitId, options) {
  const id = String(unitId)
  return buildDownloadPayload({
    game: gameId, kinds: ["chara"],
    groups: ["ch_" + id, "sd_" + id, "st_" + id], layer: "all",
  }, options)
}

/**
 * 一个角色的语音下载范围(系统语音 + 剧情语音两段前缀)。
 * @param {string} gameId - 游戏 id。
 * @param {string|number} unitId - 单位 id。
 * @param {{allowVersionChange?: boolean}} [options] - 任务选项。
 * @returns {object} 任务 payload。
 */
export function voicePayload(gameId, unitId, options) {
  const id = String(unitId)
  return buildDownloadPayload({
    game: gameId, kinds: ["voice"],
    prefixes: ["Assets/AssetBundles/Sound/Voice/" + id + "/",
      "Assets/AssetBundles/Sound/Voice/ImportChara/" + id + "/"],
  }, options)
}

/** 验证 TSKX 的七位单位 id,避免动画前缀越出角色目录。 */
function requireUnitId(unitId) {
  const id = String(unitId)
  if (!/^\d{7}$/.test(id)) throw new Error("单位 id 不合法")
  return id
}

/** TSKX 已确认角色专属动画的 HighQuality 一般/成人层前缀。 */
function tskxAnimationPrefixes(unitId) {
  const id = requireUnitId(unitId)
  const prefixes = []
  for (const layer of ["general", "adult"]) {
    const cutin = `Assets/AssetBundles/Cutin/Characters/HighQuality/${layer}/${id}/`
    prefixes.push(cutin + "bc_" + id, cutin + "ex_" + id)
  }
  for (const layer of ["general", "adult"]) {
    prefixes.push(`Assets/AssetBundles/GachaCharaAnim/HighQuality/${layer}/tf_${id}/`)
  }
  return prefixes
}

/**
 * 一个 TSKX 单位的角色专属动画范围:攻击/EX 与抽卡/变身骨架。
 * 只选 HighQuality 的 bc_/ex_/tf_ 路径;``layer: "all"`` 取 general 与 adult。
 * @param {string} gameId - 游戏 id。
 * @param {string|number} unitId - 七位单位 id。
 * @param {{allowVersionChange?: boolean}} [options] - 任务选项。
 * @returns {object} 任务 payload。
 * @throws {Error} unitId 不是七位数字时。
 */
export function animationPayload(gameId, unitId, options) {
  return buildDownloadPayload({
    game: gameId, kinds: ["cutin", "anim"],
    prefixes: tskxAnimationPrefixes(unitId), layer: "all",
  }, options)
}

/**
 * 一个角色的剧情下载范围(整章一个 bundle 含 R18 第♥話,附带该章场景素材)。
 * @param {string} gameId - 游戏 id。
 * @param {string|number} unitId - 单位 id(角色剧情章的 chapterAsset 就是它)。
 * @param {{bg?: string[], bgm?: string[], se?: string[], ui?: string[], cutin?: string[], still?: string[], chara?: string[], voice?: string[], bgvoice?: string[]}} [assets] - 章节素材组(story.json)。
 * @param {{allowVersionChange?: boolean}} [options] - 任务选项。
 * @returns {object} 任务 payload。
 */
export function charaStoryPayload(gameId, unitId, assets, options) {
  return chapterStoryPayload(gameId, String(unitId), assets, options)
}

/**
 * 章节剧情的完整下载范围:章节包 + 该章引用的全部场景素材。
 *
 * ``assets`` 来自 story.json 的 ``assets`` 字段(由编译程序提取):bg 背景
 * (含 EM_* 情绪特效、BE_* 背景特效与 minigra_* 小图)、bgm 曲目、se 音效与
 * 环境音、ui 演出特效(AE_*)、still 图鉴静帧、chara 剧情立绘(ch_*)与全幅静帧
 * (st_*),以及这一章引用的剧情语音与背景语音。语音随剧情任务一起下载,
 * 否则按需下载的章节只有画面没有配音。没有 assets 时退化为只下章节包。
 * @param {string} gameId - 游戏 id。
 * @param {string} chapterAsset - 章节资源名(如 MainScenario0001 / 1001001)。
 * @param {{bg?: string[], bgm?: string[], se?: string[], ui?: string[], cutin?: string[], still?: string[], chara?: string[], voice?: string[], bgvoice?: string[]}} [assets] - 章节素材组。
 * @param {{allowVersionChange?: boolean}} [options] - 任务选项。
 * @returns {object} 任务 payload。
 */
export function chapterStoryPayload(gameId, chapterAsset, assets, options) {
  if (!chapterAsset || /^[\w]+$/.test(String(chapterAsset)) === false) {
    throw new Error("章节资源名不合法")
  }
  const groups = [String(chapterAsset)]
  const extra = []
  for (const list of [assets && assets.bg, assets && assets.bgm, assets && assets.se,
    assets && assets.ui, assets && assets.cutin, assets && assets.still,
    assets && assets.chara, assets && assets.voice, assets && assets.bgvoice]) {
    for (const name of list || []) {
      if (/^\w+$/.test(String(name))) extra.push(String(name))
    }
  }
  const kinds = ["story", "bg", "bgm", "se", "ui", "cutin", "chara", "voice", "picturebook"]
  if (extra.length) {
    return buildDownloadPayload({
      game: gameId, kinds, groups: groups.concat(extra),
    }, options)
  }
  return buildDownloadPayload({ game: gameId, kinds: ["story"], groups }, options)
}

/** @param {unknown} value - 待校验值。 @returns {string[]} 去重且只保留安全组名的数组。 */
function safeGroupNames(value) {
  const names = new Set()
  for (const item of Array.isArray(value) ? value : []) {
    const name = String(item ?? '')
    if (/^\w+$/u.test(name)) names.add(name)
  }
  return [...names].sort()
}

/** 收集一段剧本指令实际引用的背景、音效、演出与语音组。 */
function collectEpisodeSceneGroups(instructions, start, end, groups) {
  for (let index = start; index < end; index += 1) {
    const instruction = instructions[index]
    const op = String(instruction?.op ?? '')
    const args = Array.isArray(instruction?.args) ? instruction.args : []
    const name = String(args[0] ?? '')
    if (op === 'text') {
      // text 的第三列是这一句的配音名；没有配音时为空串。
      const spoken = String(args[2] ?? '')
      if (spoken) groups.voice.add(spoken)
      continue
    }
    if (!name) continue
    if (op === 'bgvoice') {
      // bg_ 开头的是场景环境音，其余是背景语音（b0484_…）。
      if (name.startsWith('bg_')) groups.bg.add(name)
      else groups.bgvoice.add(name)
    } else if ((op === 'bg' || op === 'bgse') && name.startsWith('bg_')) {
      groups.bg.add(name)
    } else if (op === 'bgm') {
      groups.bgm.add(name)
    } else if (op === 'se' || op === 'bgse' || op === 'ambience') {
      if (name.startsWith('SE_')) groups.se.add(name)
    } else if (op === 'bgevent') {
      if (name.startsWith('st_')) groups.chara.add(name)
    } else if (op === 'sprite') {
      // 同一骨架摆多份时剧本写实例名 AE_0181_1 / AE_0181_2，库里只有骨架组
      // AE_0181；按基名归一后再发给采集器，否则组名 0 命中，任务成功但素材没下。
      if (name.startsWith('AE_')) groups.ui.add(name.replace(/^(AE_\d+)_\d+$/u, '$1'))
      else if (name.toLowerCase().startsWith('still_')) groups.still.add(name.toLowerCase())
      else if (/^(ch_\d+)_[a-z0-9]+$/u.test(name)) groups.chara.add(name.replace(/^(ch_\d+)_[a-z0-9]+$/u, '$1'))
      else if (/^(bg_|BE_|EM_|minigra_)/u.test(name)) groups.bg.add(name)
    }
  }
}

/** 单集开场沿用上一集背景时，把最近仍有效的背景计入该集范围。 */
function collectEpisodeStartBackground(instructions, start, backgrounds) {
  for (let index = start; index < instructions.length; index += 1) {
    const instruction = instructions[index]
    const op = String(instruction?.op ?? '')
    if (op === 'bgoff') return
    if (op === 'bg') {
      const name = String((instruction.args ?? [])[0] ?? '')
      if (name.startsWith('bg_')) return
      continue
    }
    if (op === 'text' || op === 'sprite' || op === 'bgvoice') break
  }
  for (let index = start - 1; index >= 0; index -= 1) {
    const instruction = instructions[index]
    const op = String(instruction?.op ?? '')
    if (op === 'bgoff') return
    if (op !== 'bg') continue
    const name = String((instruction.args ?? [])[0] ?? '')
    if (name.startsWith('bg_')) backgrounds.add(name)
    return
  }
}

/**
 * 计算一个章节内所选单集引用的场景素材组。章节 bundle 仍然整章下载；这里只
 * 裁剪随任务附带的 bg/bgm/se/ui/still/chara，cutin 与章节封面静帧作为共用组保留。
 * @param {{instructions?: object[]}|null} program - 已读取的整章剧本程序。
 * @param {object[]} episodes - 同一章节资源下的全部单集，按页面显示顺序排列。
 * @param {number|number[]} indexes - 要下载的单集下标。
 * @param {{cutin?: string[], still?: string[]}} [shared] - 章节共用素材组。
 * @returns {{bg: string[], bgm: string[], se: string[], ui: string[], still: string[], chara: string[], voice: string[], bgvoice: string[], cutin: string[]}} 去重排序后的素材组。
 * @throws {Error} 剧本、单集列表或选中下标无效时。
 */
export function episodeAssetGroups(program, episodes, indexes, shared) {
  const instructions = program && Array.isArray(program.instructions) ? program.instructions : null
  if (!instructions) throw new Error('剧本程序不可用')
  if (!Array.isArray(episodes) || episodes.length === 0) throw new Error('集列表为空')
  const selected = (Array.isArray(indexes) ? indexes : [indexes]).filter(
    (index) => Number.isInteger(index) && index >= 0 && index < episodes.length,
  )
  if (!selected.length) throw new Error('没有选中任何单集')

  const starts = episodes.map((episode, index) => playerStartIndex(program, episode, index))
  const groups = {
    bg: new Set(), bgm: new Set(), se: new Set(), ui: new Set(),
    still: new Set(), chara: new Set(), voice: new Set(), bgvoice: new Set(),
  }
  for (const index of selected) {
    const start = starts[index]
    if (!Number.isInteger(start) || start < 0 || start >= instructions.length) {
      throw new Error(`第 ${index + 1} 集没有可定位的剧本起点`)
    }
    let end = instructions.length
    for (let next = index + 1; next < episodes.length; next += 1) {
      if (starts[next] > start) {
        end = starts[next]
        break
      }
    }
    collectEpisodeStartBackground(instructions, start, groups.bg)
    collectEpisodeSceneGroups(instructions, start, end, groups)
  }

  return {
    bg: [...groups.bg].sort(),
    bgm: [...groups.bgm].sort(),
    se: [...groups.se].sort(),
    ui: [...groups.ui].sort(),
    still: safeGroupNames([...(groups.still), ...((shared && shared.still) || [])]),
    chara: [...groups.chara].sort(),
    voice: [...groups.voice].sort(),
    bgvoice: [...groups.bgvoice].sort(),
    cutin: safeGroupNames(shared && shared.cutin),
  }
}

/**
 * 合并多个章节的完整剧情范围,每章仍按一个章节 bundle 下载。
 * 章节 asset 与 bg/bgm/se/ui/cutin/still/chara/voice/bgvoice 素材组均去重;
 * 语音随剧情任务一起下载。章节包内的 R18 内容仍不拆。
 * @param {string} gameId - 游戏 id。
 * @param {Array<{asset?: string|number, id?: string|number, assets?: {bg?: string[], bgm?: string[], se?: string[], ui?: string[], cutin?: string[], still?: string[], chara?: string[], voice?: string[], bgvoice?: string[]}}>} chapters - 章节对象列表,asset 优先于 id。
 * @param {{allowVersionChange?: boolean}} [options] - 任务选项。
 * @returns {object} 单一任务 payload。
 * @throws {Error} chapters 为空、章节项非法或章节资源名不合法时。
 */
export function chaptersStoryPayload(gameId, chapters, options) {
  if (!Array.isArray(chapters) || chapters.length === 0) throw new Error("章节列表不能为空")

  const items = []
  const chapterIds = []
  const chapterIdSet = new Set()
  for (const chapter of chapters) {
    if (!chapter || typeof chapter !== "object" || Array.isArray(chapter)) {
      throw new Error("章节项不合法")
    }
    const rawAsset = chapter.asset ?? chapter.id
    if ((typeof rawAsset !== "string" && typeof rawAsset !== "number") ||
        (typeof rawAsset === "number" && !Number.isSafeInteger(rawAsset)) ||
        !/^\w+$/.test(String(rawAsset))) {
      throw new Error("章节资源名不合法")
    }
    const asset = String(rawAsset)
    if (chapter.assets !== undefined && chapter.assets !== null &&
        (typeof chapter.assets !== "object" || Array.isArray(chapter.assets))) {
      throw new Error("章节素材不合法")
    }
    items.push({ assets: chapter.assets || {} })
    if (!chapterIdSet.has(asset)) {
      chapterIdSet.add(asset)
      chapterIds.push(asset)
    }
  }

  const groups = chapterIds.slice()
  const groupSet = new Set(groups)
  const sceneGroups = []
  for (const key of ["bg", "bgm", "se", "ui", "cutin", "still", "chara", "voice", "bgvoice"]) {
    for (const item of items) {
      const list = item.assets[key]
      if (list === undefined || list === null) continue
      if (!Array.isArray(list)) throw new Error("章节素材组必须为数组")
      for (const name of list) {
        const group = String(name)
        if (!/^\w+$/.test(group) || groupSet.has(group)) continue
        groupSet.add(group)
        sceneGroups.push(group)
      }
    }
  }
  groups.push(...sceneGroups)
  const kinds = sceneGroups.length
    ? ["story", "bg", "bgm", "se", "ui", "cutin", "chara", "voice", "picturebook"]
    : ["story"]
  return buildDownloadPayload({ game: gameId, kinds, groups }, options)
}

/**
 * 把一个角色的勾选归一化成互不矛盾的组合。
 *
 * 角色剧情可能直接引用立绘组，所以剧情默认连带立绘；页面可在立绘已齐时显式
 * 跳过该依赖。剧情与仅 R18 互斥；没有 R18 话的角色忽略 r18 勾选。
 * @param {{voice?: boolean, sprites?: boolean, story?: boolean, r18?: boolean, animation?: boolean}} [pick] - 原始勾选。
 * @param {boolean} [hasR18] - 该角色是否有 R18 话。
 * @returns {{voice: boolean, sprites: boolean, story: boolean, r18: boolean, animation: boolean}} 归一化后的勾选。
 */
export function normalizeBatchPick(pick, hasR18) {
  const source = pick || {}
  const story = Boolean(source.story)
  const r18 = !story && Boolean(source.r18) && hasR18 === true
  const wantsStory = story || r18
  return {
    voice: Boolean(source.voice),
    sprites: source.sprites === false ? false : Boolean(source.sprites) || wantsStory,
    story,
    r18,
    animation: Boolean(source.animation),
  }
}

/**
 * 把多个单位行的勾选聚合成尽量少的任务:立绘/语音/剧情/动画各至多一个任务。
 * 剧情任务合并各角色的章节场景素材组(bg/se/ui/cutin/still/chara);语音单独成
 * 任务,不随剧情下载。
 *
 * 剧情与「仅 R18」下载同一个角色章包(``<角色 id>``),无法按集拆;默认把该角色
 * 的 ``ch_/sd_/st_`` 立绘组并入立绘任务。调用方可用 ``sprites: false`` 跳过已齐资源。
 * @param {string} gameId - 游戏 id。
 * @param {Array<{id: string|number, sprites?: boolean, voice?: boolean, story?: boolean, r18?: boolean, animation?: boolean, assets?: object, r18Assets?: object}>} picks - 每个单位行的勾选与章节素材。
 * @param {{allowVersionChange?: boolean}} [options] - 任务选项,透传给每个任务。
 * @returns {Array<object>} 任务 payload 列表(可能为空)。
 * @throws {Error} allowVersionChange 不是布尔值或勾选动画的单位 id 不合法时。
 */
export function batchPayloads(gameId, picks, options) {
  const allowVersionChange = resolveAllowVersionChange(options)
  const taskOptions = allowVersionChange === undefined
    ? undefined : { allowVersionChange }
  const sprites = []
  const spriteGroups = new Set()
  const voices = []
  const stories = []
  const storyIds = new Set()
  const storyAssets = {
    bg: new Set(), bgm: new Set(), se: new Set(), ui: new Set(), cutin: new Set(),
    still: new Set(), chara: new Set(), voice: new Set(), bgvoice: new Set(),
  }
  const animationIds = new Set()
  const animationPrefixes = []
  const animationPrefixSet = new Set()

  const addSpriteGroups = (id) => {
    for (const name of ["ch_" + id, "sd_" + id, "st_" + id]) {
      if (spriteGroups.has(name)) continue
      spriteGroups.add(name)
      sprites.push(name)
    }
  }

  for (const pick of picks || []) {
    const id = String(pick.id)
    const wantsStory = Boolean(pick.story) || Boolean(pick.r18)
    if (pick.sprites !== false && (pick.sprites || wantsStory)) addSpriteGroups(id)
    if (pick.voice) {
      voices.push("Assets/AssetBundles/Sound/Voice/" + id + "/",
        "Assets/AssetBundles/Sound/Voice/ImportChara/" + id + "/")
    }
    if (pick.animation && !animationIds.has(id)) {
      animationIds.add(id)
      for (const prefix of tskxAnimationPrefixes(id)) {
        if (animationPrefixSet.has(prefix)) continue
        animationPrefixSet.add(prefix)
        animationPrefixes.push(prefix)
      }
    }
    if (wantsStory) {
      if (storyIds.has(id)) continue
      storyIds.add(id)
      stories.push(id)
      // 整章与仅 R18 共用同一章包；素材按调用方给的 assets 带入，
      // 剧情语音与背景语音也随剧情任务下载。
      const assets = pick.assets || {}
      for (const key of Object.keys(storyAssets)) {
        for (const name of assets[key] || []) {
          if (/^\w+$/.test(String(name))) storyAssets[key].add(String(name))
        }
      }
    }
  }
  const payloads = []
  if (sprites.length) {
    payloads.push(buildDownloadPayload({
      game: gameId, kinds: ["chara"], groups: sprites, layer: "all",
    }, taskOptions))
  }
  if (voices.length) {
    payloads.push(buildDownloadPayload({
      game: gameId, kinds: ["voice"], prefixes: voices,
    }, taskOptions))
  }
  if (stories.length) {
    const groups = stories.slice()
    for (const key of Object.keys(storyAssets)) {
      groups.push(...storyAssets[key])
    }
    const hasSceneAssets = storyAssets.bg.size || storyAssets.bgm.size || storyAssets.se.size ||
      storyAssets.ui.size || storyAssets.cutin.size || storyAssets.still.size ||
      storyAssets.chara.size || storyAssets.voice.size || storyAssets.bgvoice.size
    const kinds = hasSceneAssets
      ? ["story", "bg", "bgm", "se", "ui", "cutin", "chara", "voice", "picturebook"]
      : ["story"]
    payloads.push(buildDownloadPayload({ game: gameId, kinds, groups }, taskOptions))
  }
  if (animationPrefixes.length) {
    payloads.push(buildDownloadPayload({
      game: gameId, kinds: ["cutin", "anim"], prefixes: animationPrefixes, layer: "all",
    }, taskOptions))
  }
  return payloads
}

/**
 * 官方清单检查/更新任务:绕过缓存直拉官方清单,重建下载清单
 * (版本一致时不重写)。任务记录的 generation 字段是版本对比结论。
 * @param {string} gameId - 游戏 id。
 * @returns {object} 任务 payload(action: refresh_index)。
 */
export function refreshIndexPayload(gameId) {
  return { game: gameId, action: 'refresh_index' }
}

/**
 * 读取任务列表。
 * @param {{fetchImpl?: typeof fetch}} [options] - 可注入网络依赖。
 * @returns {Promise<Array<object>>} 任务快照数组。
 */
export async function listTasks({ fetchImpl = globalThis.fetch } = {}) {
  const response = await fetchImpl("/api/tasks", { cache: "no-store", credentials: "same-origin" })
  if (!response.ok) throw new Error("HTTP " + response.status)
  const doc = await response.json()
  if (!doc || !Array.isArray(doc.tasks)) throw new Error("任务列表响应不合法")
  return doc.tasks
}

/** 错误响应正文的最大提示长度,避免把整页 HTML 塞进错误消息。 */
const MAX_ERROR_DETAIL_LENGTH = 200

/**
 * 读取失败响应的正文:优先取 JSON 的 detail,否则用裁剪后的纯文本。
 * 正文读取失败时返回空串,不抛二次异常。
 * @param {Response} response - fetch 响应。
 * @returns {Promise<string>} 可直接拼进错误消息的正文。
 */
async function readErrorDetail(response) {
  let text
  try { text = await response.text() } catch { return "" }
  if (typeof text !== "string") return ""
  const trimmed = text.trim()
  if (!trimmed) return ""
  try {
    const doc = JSON.parse(trimmed)
    if (doc && typeof doc.detail === "string" && doc.detail.trim()) {
      return doc.detail.trim().slice(0, MAX_ERROR_DETAIL_LENGTH)
    }
  } catch { /* 正文不是 JSON,按纯文本处理 */ }
  return trimmed.slice(0, MAX_ERROR_DETAIL_LENGTH)
}

/**
 * 起一个下载任务。
 * @param {object} payload - buildDownloadPayload 的产出。
 * @param {{fetchImpl?: typeof fetch}} [options] - 可注入网络依赖。
 * @returns {Promise<string>} 任务 id。
 */
export async function startTask(payload, { fetchImpl = globalThis.fetch } = {}) {
  const response = await fetchImpl("/api/tasks", {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "application/json" },
    body: JSON.stringify(payload),
    credentials: "same-origin",
  })
  if (response.status !== 202) {
    const detail = await readErrorDetail(response)
    throw new Error("起任务失败(HTTP " + response.status + (detail ? " " + detail : "") + ")")
  }
  const doc = await response.json()
  if (!doc || typeof doc.id !== "string" || !doc.id) throw new Error("起任务响应缺少 id")
  return doc.id
}

/**
 * 取消一个任务。
 * @param {string} taskId - 任务 id。
 * @param {{fetchImpl?: typeof fetch}} [options] - 可注入网络依赖。
 * @returns {Promise<boolean>} 服务端是否受理取消。
 */
export async function cancelTask(taskId, { fetchImpl = globalThis.fetch } = {}) {
  const response = await fetchImpl("/api/tasks/" + encodeURIComponent(taskId) + "/cancel", {
    method: "POST", credentials: "same-origin",
  })
  if (!response.ok) throw new Error("取消失败(HTTP " + response.status + ")")
  const doc = await response.json()
  return Boolean(doc && doc.cancelled)
}

/**
 * 章节场景素材的入库覆盖:assets 各组名单对着库索引的组集合数一下。
 * @param {{bg?: string[], se?: string[], ui?: string[], cutin?: string[], still?: string[], voice?: string[], bgvoice?: string[]}} assets - story.json 的章节素材组。
 * @param {Set<string>} groupsPresent - 当前代际索引里全部条目的组名集合。
 * @returns {{total: number, have: number}} 引用组数与已入库组数;没有素材数据时 total=0。
 */
export function chapterAssetCoverage(assets, groupsPresent) {
  let total = 0
  let have = 0
  for (const list of [assets && assets.bg, assets && assets.se, assets && assets.ui,
    assets && assets.cutin, assets && assets.still, assets && assets.voice,
    assets && assets.bgvoice]) {
    for (const name of list || []) {
      total += 1
      if (groupsPresent && typeof groupsPresent.has === 'function' && groupsPresent.has(name)) have += 1
    }
  }
  return { total, have }
}
