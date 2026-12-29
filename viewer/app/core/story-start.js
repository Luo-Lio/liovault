/**
 * 选中单集在整章剧本指令表里的起点。
 *
 * 编译后的剧本是整章的指令表，而不是每集一个文件：活动剧情用 label 分集，
 * 主线与角色剧情则在每集开头放一张 Title 精灵卡。独立播放页只拿章节资源，
 * 因此总是从第 1 集开始；这里把“用户选的是第几集”换算成 state.cursor 的起点。
 *
 * @module viewer/app/core/story-start
 */

/** @param {string} value - 含全角数字的文本。 @returns {string} 统一成半角数字的文本。 */
function normalizeDigits(value) {
  return String(value).replace(/[０-９]/gu, (char) => String.fromCharCode(char.charCodeAt(0) - 0xfee0))
}

/** 结尾收尾段中不包含新一集内容的指令。 */
const ENDING_CLEANUP_OPS = new Set([
  'stopbgm', 'fadeout', 'fadein', 'characteroff', 'bgoff', 'wait', 'zoomcamera',
])

/**
 * 找起点。先按 label，再按标题卡（同时比对话号与标题）；标题卡缺失的追加集先按
 * endscenario 分段，只有边界不足时才用 Title 卡补位。都找不到时返回 0。
 * @param {{instructions?: object[]}|null} program - 整章剧本程序。
 * @param {{label?: string, title?: string, scenarioNo?: string}|null} episode - 选中的单集。
 * @param {number} [episodeIndex=0] - 单集在章节里的序号，用于没有 label/标题卡的追加集。
 * @returns {number} 指令下标；0 表示从章首开始。
 */
export function playerStartIndex(program, episode, episodeIndex = 0, options = {}) {
  const list = program && Array.isArray(program.instructions) ? program.instructions : []
  const label = String(episode?.label ?? '').trim().toLowerCase()
  // 同一章里有另一集共用同一个 label 时（官方元数据错位，例如主线第♥话写成第０话的
  // label），不能按 label 定位，否则会永远落到第一章那一集；改走标题卡或分段兜底。
  const episodes = Array.isArray(options?.episodes) ? options.episodes : []
  const labelDuplicated = Boolean(label) && episodes.filter(
    (item) => String(item?.label ?? '').trim().toLowerCase() === label,
  ).length > 1
  if (label && !labelDuplicated) {
    const matches = []
    for (let index = 0; index < list.length; index += 1) {
      const instruction = list[index]
      if (instruction?.op === 'label' && String((instruction.args ?? [])[0] ?? '').trim().toLowerCase() === label) matches.push(index)
    }
    if (matches.length === 1) return matches[0]
    if (matches.length > 1) {
      const ordinalIndex = Number.isInteger(episodeIndex) && episodeIndex >= 0 ? episodeIndex : 0
      const matched = matches.find((index) => {
        let endings = 0
        for (let prior = 0; prior < index; prior += 1) {
          if (list[prior]?.op === 'endscenario') endings += 1
        }
        return endings === ordinalIndex
      })
      if (matched !== undefined) return matched
    }
  }

  const title = String(episode?.title ?? '').trim()
  const scenarioNo = normalizeDigits(String(episode?.scenarioNo ?? '').trim())
  if (title) {
    for (let index = 0; index < list.length; index += 1) {
      const instruction = list[index]
      const args = instruction?.args ?? []
      if (instruction?.op !== 'sprite' || String(args[2] ?? '').toLowerCase() !== 'title') continue
      const card = String(args[12] ?? '')
      const firstComma = card.indexOf(',')
      const lastComma = card.lastIndexOf(',')
      if (firstComma <= 0) continue
      const cardScenario = normalizeDigits(card.slice(0, firstComma).trim())
      const cardTitle = lastComma > firstComma
        ? card.slice(firstComma + 1, lastComma).trim()
        : card.slice(firstComma + 1).trim()
      // 同一章里会出现“第1话 / 第♥话”共用标题的情况，只比标题会永远命中第一张卡。
      if (scenarioNo && cardScenario && scenarioNo !== cardScenario) continue
      if (cardTitle !== title) continue
      // 标题卡前的 bg 才是这一集的场景入口；只从标题卡开始会把背景留成上一集。
      // 往回找不能跨过上一集的结束边界或 label，否则没有 bg 的集会落进上一集。
      for (let back = index - 1; back >= 0; back -= 1) {
        const op = list[back]?.op
        if (op === 'bg') return back
        if (op === 'endscenario') break
      }
      return index
    }
  }

  // 一个结尾流程可能先 endscenario,再跑清理指令,最后再发一次 endscenario。
  // 两次之间没有 label 或 Title 卡时,它们属于同一个分集边界,只保留最后一次。
  const delimiters = new Set()
  const endings = []
  let previousEnding = -1
  let hasContentAfterEnding = false
  for (let index = 0; index < list.length; index += 1) {
    const instruction = list[index]
    const isTitle = instruction?.op === 'sprite'
      && String((instruction.args ?? [])[2] ?? '').toLowerCase() === 'title'
    if (instruction?.op === 'label' || isTitle) {
      delimiters.add(index)
    }
    if (instruction?.op === 'endscenario') {
      if (previousEnding < 0 || hasContentAfterEnding) endings.push(index)
      else endings[endings.length - 1] = index
      previousEnding = index
      hasContentAfterEnding = false
    } else if (previousEnding >= 0 && !ENDING_CLEANUP_OPS.has(instruction?.op)) {
      // 一旦收尾段里出现 label、bg、text、sprite 等内容,后续 endscenario 就属于
      // 新的一集或分支。只有纯清理指令之间重复发出的 endscenario 才合并。
      hasContentAfterEnding = true
    }
  }

  const endStarts = [0, ...endings.map((index) => index + 1).filter((index) => index < list.length)]
  const ordinal = Number.isInteger(episodeIndex) && episodeIndex >= 0 ? episodeIndex : 0
  if (endStarts[ordinal] !== undefined) return endStarts[ordinal]

  // Title 卡是次级边界。它和 endscenario 相邻时代表同一集的开场,优先保留
  // endscenario 后的起点,避免 label、bg、Title 卡把一集拆成多个候选。
  const starts = new Set(endStarts)
  for (const index of delimiters) {
    if (!list[index] || list[index].op !== 'sprite') continue
    let start = index
    for (let back = index - 1; back >= 0; back -= 1) {
      const op = list[back]?.op
      if (op === 'bg') {
        start = back
        break
      }
      if (op === 'endscenario') break
    }
    if (![...starts].some((existing) => Math.abs(existing - start) <= 2)) starts.add(start)
  }
  const ordered = [...starts].sort((left, right) => left - right)
  return ordered[ordinal] ?? 0
}

/**
 * 当前这一集在整章指令表里的范围。
 *
 * 起点是 {@link playerStartIndex} 给出的下标，终点是本集第一个 endscenario 的下标
 * （不含），没有 endscenario 时到指令表末尾。播放器的进度条与跳转都按这个范围
 * 换算，不能拿整章长度或整章绝对下标直接展示。
 * @param {{instructions?: object[]}|null} program - 整章剧本程序。
 * @param {number} [startAt=0] - 集起点下标。
 * @returns {{start: number, end: number}} 半开区间 [start, end)。
 */
export function playerEpisodeRange(program, startAt = 0) {
  const list = program && Array.isArray(program.instructions) ? program.instructions : []
  const raw = Number.isInteger(startAt) ? startAt : 0
  const start = Math.max(0, Math.min(raw, list.length))
  for (let index = start; index < list.length; index += 1) {
    if (list[index]?.op === 'endscenario') return { start, end: index }
  }
  return { start, end: list.length }
}
