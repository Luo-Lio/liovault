/**
 * 剧本程序与场景资源的读取层。
 *
 * 这一层只做三件事:找到库里的剧本程序、校验它的形状、按背景名解析出资源地址。
 * 不做布局、不碰 DOM——播放窗口的坐标一律来自原生 UI 规格,这里不重复定义。
 *
 * @module viewer/app/core/story
 */

import { fetchJson } from './config.js'
import { entryUrl } from './library-view.js'

const SUPPORTED_SCHEMA = 1
const STORY_TAG = 'story-program'

/** @param {unknown} value - 待校验值。@param {string} label - 字段名。@returns {object} 非数组对象。 */
function record(value, label) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error(`${label} 必须是对象`)
  return value
}

/** @param {unknown} value - 待校验值。@param {string} label - 字段名。@returns {string} 任意字符串(允许空,脚本里空列是常态)。 */
function loose(value, label) {
  if (typeof value !== 'string') throw new Error(`${label} 必须是字符串`)
  return value
}

/**
 * 校验一个单元格。
 *
 * 为什么允许数字:``.book`` 的列是弱类型的,时长(``0.5``)、动画速度、枚举在
 * UnityPy 里按真实类型读出来就是 float,编译结果如实保留,不在这里假装全是字符串。
 * 消费方要文本就 ``String()``,要数值就用 {@link argNumber}。
 * @param {unknown} value - 待校验值。@param {string} label - 字段名。
 * @returns {string|number} 文本单元格或有限数值单元格。
 */
function cell(value, label) {
  if (typeof value === 'string') return value
  if (typeof value === 'number' && Number.isFinite(value)) return value
  throw new Error(`${label} 必须是字符串或有限数字`)
}

/**
 * 取一个单元格的文本形式。
 * @param {(string|number)[]} args - 指令参数表。@param {number} index - 列下标(0 是 Arg1)。
 * @returns {string} 文本;缺列或空值一律给空字符串。
 */
export function argText(args, index) {
  const value = args[index]
  return value === undefined || value === null ? '' : String(value)
}

/**
 * 取一个单元格的数值形式。
 * @param {(string|number)[]} args - 指令参数表。@param {number} index - 列下标。@param {number} fallback - 不是有限数值时的返回值。
 * @returns {number} 数值或 fallback。
 */
export function argNumber(args, index, fallback) {
  const value = args[index]
  if (typeof value === 'number' && Number.isFinite(value)) return value
  if (typeof value === 'string' && value.trim() !== '') {
    const parsed = Number(value)
    if (Number.isFinite(parsed)) return parsed
  }
  return fallback
}

/**
 * 收集剧本实际引用到的语音名。
 *
 * 只取语音(BGM/SE 各在自己的分片里):``text`` 的 Arg3 是语音,
 * ``bgvoice`` 的 Arg1 是背景语音。播放页拿它决定要取哪几片语音分片;
 * 返回空数组时不该发语音请求。
 * @param {{instructions?: object[]}} program - 已校验的剧本程序。
 * @returns {string[]} 去重后的音轨名,保持首次出现顺序。
 */
export function storyVoiceNames(program) {
  const names = new Set()
  for (const instruction of program?.instructions ?? []) {
    const op = instruction?.op
    const name = op === 'text'
      ? argText(instruction.args ?? [], 2)
      : (op === 'bgvoice' ? argText(instruction.args ?? [], 0) : '')
    if (name) names.add(name)
  }
  return [...names]
}

/**
 * 把 Utage 的富文本标记还原成一段可直接上屏的纯文本。
 *
 * 原版正文里混着两类标记:``<emoji=heart04>`` 这种行内图标,和字面量 ``\n`` 换行转义
 * (JSON 里是反斜杠加 n 两个字符,不是真换行)。图标目前没有图集,只能先占位成空,
 * 但换行必须还原,否则整段会挤成一行——这正是"文本对不上"的直接原因之一。
 * @param {unknown} raw - 原始单元格。
 * @returns {string} 去掉标记、换行已还原的文本。
 */
export function storyText(raw) {
  const text = typeof raw === 'string' ? raw : raw === undefined || raw === null ? '' : String(raw)
  return text
    .replace(/<[^<>]{1,64}>/gu, '')
    .replace(/\\n/gu, '\n')
    .replace(/\r/gu, '')
    .replace(/[ \t]+\n/gu, '\n')
    .trim()
}

/**
 * 拆剧本 ``Sprite Title`` 行的标题卡文案。
 *
 * 原版把章节标题卡的文案塞在 Sprite 指令的 Text 列里,三段用逗号分隔:
 * ``第１話,フィオナ会長の弱点？,P`` —— 第一段是集数标签,第二段是标题,
 * 第三段是配色变体(``P`` 粉色套,其余按蓝色套)。
 * @param {unknown} raw - Text 列的原始值。
 * @returns {{label: string, title: string, variant: string}|null} 文案;整行为空时返回 null。
 */
export function parseTitleBand(raw) {
  const text = typeof raw === 'string' ? raw : raw === undefined || raw === null ? '' : String(raw)
  const trimmed = text.trim()
  if (!trimmed) return null
  const parts = trimmed.split(',').map((item) => item.trim())
  const label = parts[0] ?? ''
  const title = parts[1] ?? ''
  const variant = (parts[2] ?? '').toUpperCase() === 'P' ? 'P' : 'B'
  // 集数标签是这张卡的主行;缺了它就不是标题卡(现有标题卡都带标签),不硬画副标题。
  if (!label) return null
  return { label, title, variant }
}

/**
 * 取一条剧本程序条目对应的章节号。
 *
 * 为什么优先看文件主干而不是 ``ext.chapter``:观看层读索引时会走白名单规范化,
 * 只有 schema 里声明过的 ``ext`` 字段能活下来,``chapter`` 属于扩展数据会被丢掉。
 * 而 ``story/<章节>.json`` 这条路径是编译时写死的,主干就是章节号,不会丢。
 * @param {object} entry - 索引条目。
 * @returns {string} 章节号;不是剧本程序条目时返回空串。
 */
export function programChapter(entry) {
  if (typeof entry?.ext?.chapter === 'string' && entry.ext.chapter) return entry.ext.chapter
  const key = typeof entry?.key === 'string' ? entry.key : ''
  const name = key.slice(key.lastIndexOf('/') + 1)
  return name.endsWith('.json') ? name.slice(0, -'.json'.length) : ''
}

/**
 * 找出库里指定章节的剧本程序条目。
 * @param {{entries: object[]}} index - 代际索引。@param {string} [chapter] - 章节号;省略时取第一个剧本条目。
 * @returns {object|null} 索引条目;没有剧本程序时返回 null。
 */
export function findStoryEntry(index, chapter) {
  record(index, 'index')
  if (!Array.isArray(index.entries)) throw new Error('index.entries 必须是数组')
  const candidates = index.entries.filter((entry) => entry?.tags?.includes(STORY_TAG))
  if (chapter === undefined) return candidates[0] ?? null
  return candidates.find((entry) => programChapter(entry) === chapter) ?? null
}

/**
 * 校验剧本程序。指令只保留 op/args/line 三个字段,args 定长 16。
 * @param {unknown} doc - 库内 ``story/<章节>.json`` 的内容。
 * @returns {{key: string, instructions: {op: string, args: (string|number)[], line: number}[]}} 规范化副本。
 */
export function interpretStory(doc) {
  const input = record(doc, '剧本程序')
  if (input.schema !== SUPPORTED_SCHEMA) throw new Error(`剧本程序 schema 不兼容: ${input.schema}`)
  const key = loose(input.key, 'key')
  if (!Array.isArray(input.instructions)) throw new Error('instructions 必须是数组')
  const instructions = input.instructions.map((raw, order) => {
    const item = record(raw, `instructions[${order}]`)
    if (!Array.isArray(item.args)) throw new Error(`instructions[${order}].args 必须是数组`)
    if (typeof item.line !== 'number' || !Number.isInteger(item.line)) throw new Error(`instructions[${order}].line 必须是整数`)
    return {
      op: loose(item.op, `instructions[${order}].op`),
      args: item.args.map((arg, index) => cell(arg, `instructions[${order}].args[${index}]`)),
      line: item.line,
    }
  })
  return { key, instructions }
}

/**
 * 按背景名解析资源地址。背景在库里是独立资源条目,只认角色为 ``texture`` 的那一个文件。
 * @param {{entries: object[]}} index - 代际索引。@param {string} assetBase - 代际根路径。@param {string} name - 背景名,如 ``bg_adv_020_1``。
 * @returns {string|null} 可直接给 CSS 的地址;库内没有这张背景时返回 null。
 */
export function backgroundUrl(index, assetBase, name) {
  record(index, 'index')
  const suffix = `/${name}.png`
  const matches = index.entries.filter((entry) => typeof entry?.key === 'string' && entry.key.endsWith(suffix))
  if (matches.length === 0) return null
  const usable = matches.find((entry) => (entry.files ?? []).some((file) => file.role === 'texture'))
  if (!usable) return null
  return entryUrl(assetBase, usable, 'texture')
}

/**
 * 读取剧本目录清单(章节号 → 人读标题)。
 *
 * 清单是编译时写出来的派生文件 ``story/catalog.json``:里面只有标题和指令数,
 * 不含任何资源路径。页面靠它显示"第１話 お姉ちゃんな彼女"这种名字,而不是
 * ``1002002`` 这种给程序看的编号——编号退到小字里。
 * @param {{entries: object[]}} index - 代际索引。@param {string} assetBase - 代际根路径。@param {{fetchImpl?: typeof fetch}} [options] - 可注入 fetch。
 * @returns {Promise<Map<string, {title: string, commands: number, speakers: object}>>} 章节号到标题的映射;没有清单时返回空 Map。
 */
export async function loadStoryCatalog(index, assetBase, { fetchImpl } = {}) {
  record(index, 'index')
  const entry = (index.entries ?? []).find((candidate) => candidate?.key === 'story/catalog.json')
  if (!entry) return new Map()
  const doc = await fetchJson(entryUrl(assetBase, entry, 'text'), { fetchImpl })
  const rows = Array.isArray(doc?.entries) ? doc.entries : []
  const titles = new Map()
  for (const row of rows) {
    if (!row || typeof row.chapter !== 'string') continue
    titles.set(row.chapter, {
      title: typeof row.title === 'string' ? row.title : '',
      commands: typeof row.commands === 'number' ? row.commands : 0,
      speakers: row.speakers && typeof row.speakers === 'object' ? row.speakers : {},
    })
  }
  return titles
}

/**
 * 从代际加载剧本程序;没有时返回 null,不把"这一代没有剧本"当成错误。
 * @param {{entries: object[]}} index - 代际索引。@param {string} assetBase - 代际根路径。@param {{chapter?: string, fetchImpl?: typeof fetch}} [options] - 章节号与可注入 fetch。
 * @returns {Promise<object|null>} 剧本程序;无条目时为 null;缺文件、格式不符一律抛错。
 */
export async function loadStory(index, assetBase, { chapter, fetchImpl } = {}) {
  const entry = findStoryEntry(index, chapter)
  if (entry === null) return null
  return interpretStory(await fetchJson(entryUrl(assetBase, entry, 'text'), { fetchImpl }))
}
