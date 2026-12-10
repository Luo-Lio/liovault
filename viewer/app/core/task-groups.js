/**
 * 主页任务抽屉的分组纯函数：把 /api/tasks 的扁平任务列表按游戏归组，
 * 并只保留每组最近几条终态任务，避免抽屉被历史任务铺满。
 *
 * 任务形状沿用 `TaskRecord.to_wire()`：`{id, game, state, progress, error,
 * started_at, ended_at}`。时间戳是 UTC ISO8601 字符串，这里用 `Date.parse`
 * 解析，无法解析的排到最后。
 */

/** 缺 game 字段时的归组名。 */
export const UNKNOWN_GAME = '未知游戏'

const DEFAULT_TERMINAL_LIMIT = 5
const ACTIVE_STATES = new Set(['pending', 'running'])

/**
 * 判断任务是否仍在进行（等待中或下载中）。
 * @param {unknown} task - 任务对象。
 * @returns {boolean} 进行中返回 true；空值与未知状态返回 false。
 */
export function isActiveTask(task) {
  return Boolean(task) && typeof task === 'object' && ACTIVE_STATES.has(task.state)
}

/**
 * 把任务范围摘要成一行中文，供抽屉里的任务卡片使用。
 *
 * 数组字段最多展示前几项，其余写成 `+N`；前缀只报个数，因为完整前缀很长。
 * @param {unknown} scope - 任务的 scope 对象。
 * @returns {string} 形如 `范围 章节 1001001 · 角色 1001002` 的文本；无可用字段时为空串。
 * 时间 O(字段数×列表长度)，空间 O(输出长度)。
 */
export function scopeSummary(scope) {
  if (!scope || typeof scope !== 'object') return ''

  /**
   * 把标量或数组统一成去空的字符串列表。
   * @param {unknown} value - scope 字段值。
   * @returns {string[]} 非空文本列表。
   */
  function values(value) {
    if (value == null) return []
    const list = Array.isArray(value) ? value : [value]
    return list.filter((item) => item !== '' && item != null).map(String)
  }

  const parts = []

  /**
   * 追加一个范围字段；前缀字段只报个数。
   * @param {string} label - 中文字段名。
   * @param {unknown} value - 字段值。
   * @param {number} cap - 最多展示几项。
   * @returns {void}
   */
  function push(label, value, cap) {
    const list = values(value)
    if (!list.length) return
    if (label === '前缀') {
      parts.push('前缀 ' + list.length + ' 个')
      return
    }
    const shown = list.slice(0, cap)
    parts.push(label + ' ' + shown.join('、') + (list.length > shown.length ? '+' + (list.length - shown.length) : ''))
  }

  push('章节', scope.chapter || scope.chapters, 2)
  push('角色', scope.chara || scope.charas, 2)
  push('分组', scope.group || scope.groups, 2)
  push('分区', scope.section || scope.sections, 2)
  push('类型', scope.kind || scope.kinds, 3)
  push('前缀', scope.prefix || scope.prefixes, 2)
  return parts.length ? '范围 ' + parts.join(' · ') : ''
}

/**
 * 读取任务的排序时间：终态优先用 ended_at，进行中用 started_at。
 * @param {object} task - 任务对象。
 * @returns {number} 毫秒时间戳；无法解析时为 -Infinity。
 */
function taskTime(task) {
  const value = task.ended_at || task.started_at || ''
  const parsed = Date.parse(value)
  return Number.isNaN(parsed) ? -Infinity : parsed
}

/**
 * 规范化终态保留条数。
 * @param {unknown} value - 调用方传入的 terminalLimit。
 * @returns {number} 非负整数；缺省或非法值回落到 5。
 */
function normalizeTerminalLimit(value) {
  if (value === undefined || value === null) return DEFAULT_TERMINAL_LIMIT
  const number = Number(value)
  if (!Number.isFinite(number)) return DEFAULT_TERMINAL_LIMIT
  return Math.max(0, Math.floor(number))
}

/**
 * 只保留最近 limit 条终态任务，再恢复调用方给的显示顺序。
 * @param {object[]} tasks - 同一游戏的终态任务，已按输入顺序排列。
 * @param {number} limit - 保留条数。
 * @returns {object[]} 保留后的任务，仍按输入顺序；不修改入参。
 * 时间 O(m log m)，空间 O(m)，m 为该组终态任务数。
 */
function recentTerminal(tasks, limit) {
  if (limit <= 0) return []
  if (tasks.length <= limit) return tasks.slice()

  // 先按时间倒序挑出最近的几条，再按原始下标升序还原显示顺序。
  const ranked = tasks
    .map((task, index) => ({ task, index }))
    .sort((left, right) => {
      const diff = taskTime(right.task) - taskTime(left.task)
      return diff !== 0 ? diff : left.index - right.index
    })
    .slice(0, limit)
    .sort((left, right) => left.index - right.index)

  return ranked.map((row) => row.task)
}

/**
 * 解析分组显示名；映射函数缺失或返回空串时回落到游戏 id。
 * @param {string} game - 分组键（游戏 id 或「未知游戏」）。
 * @param {((game: string) => string)|null} nameOf - 调用方的游戏 id 到名称映射。
 * @returns {string} 用于组标题的文本。
 */
function displayName(game, nameOf) {
  const mapped = nameOf ? nameOf(game) : ''
  const text = mapped == null ? '' : String(mapped).trim()
  return text || game || UNKNOWN_GAME
}

/**
 * 按游戏把任务分组：有进行中任务的分组在前，组内保持输入顺序；
 * 终态任务每组只留最近 terminalLimit 条。
 * @param {object[]} tasks - /api/tasks 返回的任务列表。
 * @param {{nameOf?: (game: string) => string, terminalLimit?: number}} [options] - 名称映射与终态上限。
 * @returns {{game: string, name: string, active: object[], terminal: object[]}[]} 分组结果；空输入返回空数组。
 * 时间 O(n + Σ m log m)，空间 O(n)；n 为任务数，m 为单组终态数。
 */
export function groupTasks(tasks, options = {}) {
  const list = Array.isArray(tasks) ? tasks : []
  const nameOf = typeof options.nameOf === 'function' ? options.nameOf : null
  const terminalLimit = normalizeTerminalLimit(options.terminalLimit)
  const groups = new Map()

  for (const task of list) {
    if (!task || typeof task !== 'object') continue
    const game = task.game == null ? '' : String(task.game).trim()
    const key = game || UNKNOWN_GAME
    let group = groups.get(key)
    if (!group) {
      group = { game: key, name: displayName(key, nameOf), active: [], terminal: [] }
      groups.set(key, group)
    }
    if (isActiveTask(task)) group.active.push(task)
    else group.terminal.push(task)
  }

  const ordered = []
  for (const group of groups.values()) {
    group.terminal = recentTerminal(group.terminal, terminalLimit)
    ordered.push(group)
  }

  // 稳定分区：有进行中任务的分组整体前移，其余保持首次出现顺序。
  const activeGroups = ordered.filter((group) => group.active.length > 0)
  const rest = ordered.filter((group) => group.active.length === 0)
  return activeGroups.concat(rest)
}
