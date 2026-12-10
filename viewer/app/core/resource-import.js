/**
 * 游戏页共用的「导入资源包」弹窗：扫描本地 ZIP 或解压目录，按角色与分组挑选。
 *
 * 资源包是完整的 LioVault 游戏库树（`index/gNNNN.json`、`derived/catalog.json`、
 * `assets/**`）。弹窗只负责选择：先调 `/api/import/scan` 拿到包内角色与剧情分组，
 * 再把选择交给 `/api/tasks` 的 `action=import` 任务。真正的复制、合并索引与
 * 删除导入包都在后端完成，页面不猜包内文件。
 *
 * 路径可以手动输入，也可以调 `/api/import/pick` 让本机弹出文件或目录选择框。
 * 角色分类随游戏不同：DOTABYSS 是立绘、语音、剧情与仅 R18（仅 R18 是剧情
 * 的子项），TSKX 是立绘、语音、剧情，Aoharu 是剧情、卡片与剧照。与角色同级
 * 的剧情分组同样按游戏给：DOTABYSS 有主线与支线，TSKX 有主线与活动，Aoharu
 * 没有分组。界面素材只对 DOTABYSS 提供。删除导入包只对 ZIP 提供，默认不勾选。
 *
 * @module viewer/app/core/resource-import
 */

import { batchPickList, batchSummary, orderCategories } from './batch-download.js'

/** 导入分类；顺序即界面顺序，`parent` 表示子项归属。 */
export const IMPORT_CATEGORIES = Object.freeze([
  { id: 'sprites', label: '立绘', description: '角色立绘与 Live2D 模型' },
  { id: 'voice', label: '语音', description: '角色语音与剧情语音' },
  { id: 'story', label: '剧情', description: '角色剧情及其引用素材（含日常与 R18）' },
  {
    id: 'r18',
    label: '仅 R18',
    description: '只取角色剧情中的 R18 部分',
    parent: 'story',
  },
])

/** 与角色同级的剧情分组；顺序即任务里 `story_groups` 的顺序。 */
export const IMPORT_STORY_GROUPS = Object.freeze([
  { id: 'main', label: '主线剧情' },
  { id: 'side', label: '支线剧情' },
])

/** 界面素材：剧情窗口文档与索引里的 ui 条目，独自成行。 */
export const IMPORT_UI_GROUP = Object.freeze({
  id: 'ui',
  label: '界面素材',
  description: '剧情窗口与界面',
})

/**
 * TSKX 分类：剧情是章节整包，R18 话与普通话在同一章里，不能单独拆出。
 * 因此这里没有「仅 R18」。
 */
export const TSKX_CATEGORIES = Object.freeze([
  { id: 'sprites', label: '立绘', description: '角色立绘与 Live2D 模型' },
  { id: 'voice', label: '语音', description: '角色语音与剧情语音' },
  { id: 'story', label: '剧情', description: '角色剧情及其引用素材' },
])

/** TSKX 与角色同级的剧情分组：主线与活动各自成包，按章计数。 */
export const TSKX_STORY_GROUPS = Object.freeze([
  { id: 'main', label: '主线剧情' },
  { id: 'event', label: '活动剧情' },
])

/** Aoharu 分类：只有剧情、卡片与剧照，没有界面素材。 */
export const AOHARU_CATEGORIES = Object.freeze([
  { id: 'story', label: '剧情', description: '场景片段与固定语音' },
  { id: 'card', label: '卡片', description: '卡片索引里的卡面' },
  { id: 'photo', label: '剧照', description: '剧照原图与缩略图' },
])

/**
 * 各游戏的导入 profile：分类定义、剧情分组定义与是否支持界面素材。
 * 未列出的游戏按 DOTABYSS 的口径处理，保持旧调用方行为。
 */
export const IMPORT_PROFILES = Object.freeze({
  dotabyss: Object.freeze({
    game: 'dotabyss',
    categories: IMPORT_CATEGORIES,
    storyGroups: IMPORT_STORY_GROUPS,
    ui: true,
  }),
  tskx: Object.freeze({
    game: 'tskx',
    categories: TSKX_CATEGORIES,
    storyGroups: TSKX_STORY_GROUPS,
    ui: false,
  }),
  aoharu: Object.freeze({
    game: 'aoharu',
    categories: AOHARU_CATEGORIES,
    storyGroups: Object.freeze([]),
    ui: false,
  }),
})

/**
 * 取游戏的导入 profile。
 * @param {unknown} game - 游戏 id。
 * @returns {{game: string, categories: readonly object[],
 *   storyGroups: readonly object[], ui: boolean}} 导入 profile。
 */
export function profileFor(game) {
  const id = text(game)
  return IMPORT_PROFILES[id] || IMPORT_PROFILES.dotabyss
}

/**
 * 取去空白后的文本。
 * @param {unknown} value - 原始字段。
 * @returns {string} 文本；非字符串返回空串。
 */
function text(value) {
  return typeof value === 'string' ? value.trim() : ''
}

/**
 * 把异常转成可显示的文本。
 * @param {unknown} error - 捕获到的异常。
 * @param {string} [fallback] - 没有 message 时的兜底文案。
 * @returns {string} 错误文本。
 */
function errorText(error, fallback) {
  if (error && typeof error.message === 'string' && error.message.trim()) {
    return error.message.trim()
  }
  return fallback || '操作失败，请稍后重试。'
}

/**
 * 取勾选的剧情分组 id，按 profile 声明顺序去重。
 * @param {unknown} groups - `{main?, event?, side?, ui?}` 勾选对象。
 * @param {readonly object[]} storyGroups - 该游戏的剧情分组定义。
 * @returns {string[]} 分组 id；只认显式 `true`。
 */
function selectedStoryGroups(groups, storyGroups) {
  if (!groups || typeof groups !== 'object') return []
  return storyGroups
    .filter((group) => groups[group.id] === true)
    .map((group) => group.id)
}

/**
 * 把选择整理成导入任务的选择对象。
 * @param {Array<{id: string, categories: string[]}>} picks - `batchPickList` 结果。
 * @param {{main?: boolean, event?: boolean, side?: boolean, ui?: boolean}} [groups] - 分组勾选。
 * @param {string} [game='dotabyss'] - 游戏 id，决定分类与分组口径。
 * @returns {{characters: Array<{id: string, categories: string[]}>,
 *   story_groups: string[], ui: boolean}} 选择对象。
 */
export function importSelection(picks, groups, game = 'dotabyss') {
  const profile = profileFor(game)
  const byId = new Map()
  for (const pick of Array.isArray(picks) ? picks : []) {
    if (!pick || pick.id === undefined || pick.id === null) continue
    const id = String(pick.id)
    if (!id) continue
    let categories = byId.get(id)
    if (!categories) {
      categories = []
      byId.set(id, categories)
    }
    for (const category of Array.isArray(pick.categories) ? pick.categories : []) {
      if (!profile.categories.some((item) => item.id === category)) continue
      if (!categories.includes(category)) categories.push(category)
    }
  }
  const characters = []
  for (const [id, categories] of byId) {
    if (categories.length) characters.push({ id, categories })
  }
  return {
    characters,
    story_groups: selectedStoryGroups(groups, profile.storyGroups),
    ui: profile.ui && Boolean(groups && typeof groups === 'object' && groups.ui === true),
  }
}

/**
 * 汇总已选内容：角色数、勾选的分组标签与每类角色人数。
 * @param {Array<{id: string, categories: string[]}>} picks - 选择结果。
 * @param {{main?: boolean, event?: boolean, side?: boolean, ui?: boolean}} [groups] - 分组勾选。
 * @param {string} [game='dotabyss'] - 游戏 id，决定分类与分组口径。
 * @returns {{characters: number, storyGroups: Array<{id: string, label: string}>,
 *   groupLabels: string[], ui: boolean,
 *   categories: Array<{id: string, label: string, characters: number}>}} 汇总。
 */
export function importSummary(picks, groups, game = 'dotabyss') {
  const profile = profileFor(game)
  const summary = batchSummary(
    Array.isArray(picks) ? picks : [],
    profile.categories.map((category) => ({ id: category.id, label: category.label })),
  )
  const chosen = selectedStoryGroups(groups, profile.storyGroups)
  const storyGroups = profile.storyGroups
    .filter((group) => chosen.includes(group.id))
    .map((group) => ({ id: group.id, label: group.label }))
  const groupLabels = storyGroups.map((group) => group.label)
  const ui = profile.ui && Boolean(groups && typeof groups === 'object' && groups.ui === true)
  if (ui) groupLabels.push(IMPORT_UI_GROUP.label)
  return {
    characters: summary.characters,
    storyGroups,
    groupLabels,
    ui,
    categories: summary.categories,
  }
}

/**
 * 创建元素并写入文本。
 * @param {string} tag - 标签名。
 * @param {string} [className] - 类名。
 * @param {string} [content] - 文本内容。
 * @returns {HTMLElement} 新元素。
 */
function node(tag, className, content) {
  const element = document.createElement(tag)
  if (className) element.className = className
  if (content !== undefined) element.textContent = String(content)
  return element
}

/**
 * 发一次 JSON 请求；非 2xx 时抛出服务端可读文本。
 * @param {string} url - 同源地址。
 * @param {object} body - 请求体。
 * @returns {Promise<object>} 解析后的响应对象。
 */
async function requestJSON(url, body) {
  const response = await fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  const payload = await response.text()
  let document = null
  if (payload) {
    try {
      document = JSON.parse(payload)
    } catch {
      document = null
    }
  }
  if (!response.ok) {
    const message = document && (document.error || document.message)
    throw new Error(
      text(message) || text(payload) || ('请求失败（' + response.status + '）'),
    )
  }
  return document && typeof document === 'object' ? document : {}
}

/** 只信任 session 明确返回的本机标记；网络失败和无效响应均按远程只读处理。 */
export async function readSessionLocal(fetchImpl = globalThis.fetch) {
  if (typeof fetchImpl !== 'function') return false
  try {
    const response = await fetchImpl('/api/session', {
      cache: 'no-store',
      credentials: 'same-origin',
      headers: { Accept: 'application/json' },
    })
    if (!response || !response.ok) return false
    const session = await response.json()
    return session?.local === true
  } catch {
    return false
  }
}

let pageLocalPromise = null

/**
 * 创建导入资源包弹窗。
 *
 * @param {object} options - 弹窗配置。
 * @param {string} options.game - 游戏 id。
 * @param {(path: string) => Promise<object>} [options.onScan] - 扫描回调；
 *   缺省调用 `/api/import/scan`。
 * @param {(kind: 'zip'|'directory') => Promise<string|{path?: string, ok?: boolean,
 *   error?: string}|null>} [options.onPick] - 本机文件或目录选择回调；缺省调用
 *   `/api/import/pick`。返回路径字符串或 `{path}`；路径为空表示用户取消。
 * @param {(request: {path: string, selection: object, deletePackage: boolean})
 *   => Promise<{id?: string}|string>} [options.onStart] - 提交回调；缺省调用
 *   `/api/tasks` 的导入动作。
 * @param {(taskId: string) => void} [options.onStarted] - 任务提交后的回调；
 *   页面用它打开任务面板。
 * @returns {{open: () => void, close: (restoreFocus?: boolean) => void,
 *   destroy: () => void}|null} 控制器；Node 环境返回 null。
 */
export function createResourceImport({ game, onScan, onPick, onStart, onStarted } = {}) {
  if (typeof document === 'undefined') return null
  const gameId = text(game)
  if (!gameId) return null
  const profile = profileFor(gameId)
  const categories = profile.categories
  const storyGroups = profile.storyGroups
  const showUi = profile.ui
  const hasGroups = storyGroups.length > 0

  const seq = Date.now().toString(36)
  const titleId = 'ri-title-' + seq
  const hintId = 'ri-hint-' + seq
  let openFlag = false
  let local = null
  let busy = false
  let destroyed = false
  let lastFocus = null
  let scanDoc = null
  const selection = new Map()
  const rows = []

  const root = node('div', 'batchdl ri')
  root.hidden = true

  const scrim = node('div', 'batchdl-scrim')
  scrim.setAttribute('aria-hidden', 'true')

  const panel = node('section', 'batchdl-panel ri-panel')
  panel.setAttribute('role', 'dialog')
  panel.setAttribute('aria-modal', 'true')
  panel.setAttribute('aria-labelledby', titleId)
  panel.tabIndex = -1

  const head = node('header', 'batchdl-head')
  const headText = node('div', 'batchdl-head-text')
  const heading = node('h2', 'batchdl-title', '导入资源包')
  heading.id = titleId
  headText.appendChild(heading)
  const note = node(
    'p',
    'batchdl-note',
    '选择维护者分发的 ZIP 或解压目录，只复制勾选的资源；原始游戏包和解压过程都不需要。',
  )
  headText.appendChild(note)
  const closeButton = node('button', 'batchdl-close', '关闭')
  closeButton.type = 'button'
  closeButton.setAttribute('aria-label', '关闭导入资源包')
  head.append(headText, closeButton)

  // 路径与扫描
  const source = node('div', 'ri-source')
  const pathLabel = node('label', 'ri-field')
  const pathLabelText = node('span', 'ri-field-label', '资源包路径')
  const pathInput = document.createElement('input')
  pathInput.type = 'text'
  pathInput.className = 'ri-input'
  pathInput.name = 'package-path'
  pathInput.placeholder = 'D:\\下载\\' + gameId + '-full.zip'
  pathInput.autocomplete = 'off'
  pathInput.spellcheck = false
  pathInput.setAttribute('aria-label', '资源包路径')
  pathInput.setAttribute('aria-describedby', hintId)
  pathLabel.append(pathLabelText, pathInput)

  const pickRow = node('div', 'ri-pick-row')
  const pickZipButton = node('button', 'ri-pick', '选择 ZIP…')
  pickZipButton.type = 'button'
  pickZipButton.setAttribute('aria-label', '选择 ZIP 资源包文件')
  const pickDirButton = node('button', 'ri-pick', '选择文件夹…')
  pickDirButton.type = 'button'
  pickDirButton.setAttribute('aria-label', '选择已解压的资源包文件夹')
  const scanButton = node('button', 'ri-scan', '扫描资源包')
  scanButton.type = 'button'
  pickRow.append(pickZipButton, pickDirButton, scanButton)
  source.append(pathLabel, pickRow)
  const hint = node(
    'p',
    'ri-hint',
    '支持 ZIP 或已解压目录；路径必须在本机。导入只读这个包，不改动它。',
  )
  hint.id = hintId

  const status = node('p', 'ri-status')
  status.setAttribute('role', 'status')
  status.setAttribute('aria-live', 'polite')

  const main = node('div', 'ri-main')

  // 扫描结果
  const result = node('div', 'ri-result')
  result.hidden = true
  const packageBox = node('div', 'ri-package')
  const packageLine = node('p', 'ri-package-line')
  const packageStats = node('p', 'ri-package-stats')
  packageBox.append(packageLine, packageStats)

  // 剧情分组与界面素材：与角色同级，各自一行，不随搜索隐藏。
  // Aoharu 既没有分组也没有界面素材，整块隐藏。
  const groupBox = node('div', 'ri-groups')
  const groupBoxLabel = hasGroups && showUi
    ? '剧情分组与界面素材'
    : (showUi ? '界面素材' : '剧情分组')
  groupBox.hidden = !hasGroups && !showUi
  groupBox.setAttribute('role', 'group')
  groupBox.setAttribute('aria-label', groupBoxLabel)
  groupBox.appendChild(node('p', 'ri-groups-caption', groupBoxLabel))
  const groupList = node('div', 'ri-groups-list')
  const groupInputs = new Map()
  const groupParts = new Map()
  for (const group of storyGroups) {
    const row = node('label', 'batchdl-check ri-group')
    row.dataset.group = group.id
    const input = document.createElement('input')
    input.type = 'checkbox'
    input.name = 'ri-group-' + group.id
    input.dataset.group = group.id
    const body = node('span', 'ri-group-text')
    const label = node('strong', 'ri-group-label', group.label)
    const note = node('span', 'ri-group-note', '')
    body.append(label, note)
    row.append(input, body)
    input.addEventListener('change', refreshSummary)
    groupList.appendChild(row)
    groupInputs.set(group.id, input)
    groupParts.set(group.id, { row, label, note })
  }
  const uiRow = node('label', 'batchdl-check ri-group')
  uiRow.dataset.group = IMPORT_UI_GROUP.id
  uiRow.hidden = !showUi
  const uiInput = document.createElement('input')
  uiInput.type = 'checkbox'
  uiInput.name = 'ri-group-ui'
  uiInput.dataset.group = IMPORT_UI_GROUP.id
  const uiText = node('span', 'ri-group-text')
  const uiLabel = node('strong', 'ri-group-label', IMPORT_UI_GROUP.label)
  const uiNote = node('span', 'ri-group-note', IMPORT_UI_GROUP.description)
  uiText.append(uiLabel, uiNote)
  uiRow.append(uiInput, uiText)
  uiInput.addEventListener('change', refreshSummary)
  if (showUi) groupList.appendChild(uiRow)
  groupBox.appendChild(groupList)

  const tools = node('div', 'batchdl-tools')
  const search = node('label', 'batchdl-search')
  const searchLabel = node('span', 'batchdl-search-label', '搜索角色')
  const searchInput = document.createElement('input')
  searchInput.type = 'search'
  searchInput.className = 'batchdl-search-input'
  searchInput.name = 'ri-search'
  searchInput.placeholder = '输入角色名…'
  searchInput.autocomplete = 'off'
  searchInput.setAttribute('aria-label', '搜索角色')
  search.append(searchLabel, searchInput)
  tools.appendChild(search)

  const catBar = node('div', 'batchdl-catbar')
  catBar.setAttribute('role', 'group')
  catBar.setAttribute('aria-label', '按分类全选或清空')
  for (const category of orderCategories(categories)) {
    const group = node('div', 'batchdl-cat')
    group.dataset.category = category.id
    if (category.parent) {
      group.classList.add('is-child')
      group.dataset.parent = category.parent
      const mark = node('span', 'batchdl-cat-mark', '↳')
      mark.setAttribute('aria-hidden', 'true')
      group.appendChild(mark)
    }
    const name = node('span', 'batchdl-cat-name', category.label)
    if (category.description) name.title = category.description
    const all = node('button', 'batchdl-mini', '全选')
    all.type = 'button'
    all.dataset.batchAction = 'all'
    all.dataset.category = category.id
    all.setAttribute('aria-label', '全选' + category.label)
    const none = node('button', 'batchdl-mini', '清空')
    none.type = 'button'
    none.dataset.batchAction = 'none'
    none.dataset.category = category.id
    none.setAttribute('aria-label', '清空' + category.label)
    group.append(name, all, none)
    catBar.appendChild(group)
  }
  tools.appendChild(catBar)

  const body = node('div', 'batchdl-body')
  const countLine = node('p', 'batchdl-count')
  countLine.setAttribute('role', 'status')
  countLine.setAttribute('aria-live', 'polite')
  const list = node('ul', 'batchdl-list')
  list.setAttribute('aria-label', '资源包角色与分类')
  const empty = node('p', 'batchdl-empty', '没有匹配的角色。')
  empty.hidden = true
  body.append(countLine, list, empty)

  result.append(packageBox, groupBox, tools, body)
  main.append(status, hint, result)

  // 底部
  const foot = node('footer', 'batchdl-foot')
  const errorLine = node('p', 'batchdl-error')
  errorLine.setAttribute('role', 'alert')
  errorLine.hidden = true
  const summaryWrap = node('div', 'batchdl-summary')
  const tally = node('p', 'batchdl-tally')
  tally.setAttribute('aria-live', 'polite')
  const detail = node('p', 'batchdl-tasks')
  summaryWrap.append(tally, detail)

  const actions = node('div', 'ri-actions')
  const deleteRow = node('label', 'ri-delete batchdl-check')
  deleteRow.hidden = true
  const deleteInput = document.createElement('input')
  deleteInput.type = 'checkbox'
  deleteInput.name = 'delete-package'
  const deleteText = node('span', 'ri-delete-text')
  deleteText.append(
    node('strong', '', '导入成功后删除导入包'),
    node('span', 'ri-delete-note', '只删除这个 ZIP；解压目录不提供删除。'),
  )
  deleteRow.append(deleteInput, deleteText)

  const startButton = node('button', 'batchdl-start', '开始导入')
  startButton.type = 'button'
  startButton.disabled = true
  actions.append(deleteRow, startButton)

  foot.append(errorLine, summaryWrap, actions)

  panel.append(head, source, main, foot)
  root.append(scrim, panel)

  /**
   * 写一条错误；传空串隐藏。
   * @param {string} message - 错误文本。
   * @returns {void}
   */
  function setError(message) {
    errorLine.textContent = message || ''
    errorLine.hidden = !message
  }

  /**
   * 切换忙碌状态；选择、扫描与提交期间锁定输入。
   * @param {boolean} value - 是否忙碌。
   * @returns {void}
   */
  function setBusy(value) {
    busy = value
    panel.setAttribute('aria-busy', value ? 'true' : 'false')
    pathInput.disabled = value
    pickZipButton.disabled = value
    pickDirButton.disabled = value
    scanButton.disabled = value
    closeButton.disabled = value
    startButton.disabled = value || !scanDoc || !hasSelection()
  }

  /**
   * 当前分组勾选，只认 profile 声明且可见的行。
   * @returns {Record<string, boolean>} 分组勾选。
   */
  function groupState() {
    const groups = {}
    for (const group of storyGroups) {
      const input = groupInputs.get(group.id)
      groups[group.id] = Boolean(input && input.checked && !input.disabled)
    }
    groups.ui = Boolean(
      showUi && uiInput.checked && !uiInput.disabled && !uiRow.hidden,
    )
    return groups
  }

  /**
   * 当前选择是否非空。
   * @returns {boolean} 有角色分类或任一分组时为 true。
   */
  function hasSelection() {
    const groups = groupState()
    if (storyGroups.some((group) => groups[group.id])) return true
    if (groups.ui) return true
    return batchPickList(rows, categories, selection).length > 0
  }

  /** @returns {void} 更新底部汇总与开始按钮。 */
  function refreshSummary() {
    const picks = batchPickList(rows, categories, selection)
    const summary = importSummary(picks, groupState(), gameId)
    if (!summary.characters && !summary.groupLabels.length) {
      tally.textContent = '还没有选择任何资源。'
      detail.textContent = ''
    } else {
      const parts = []
      if (summary.characters) parts.push('已选 ' + summary.characters + ' 个角色')
      parts.push(...summary.groupLabels)
      parts.push('共 1 个任务')
      tally.textContent = parts.join(' · ')
      detail.textContent = summary.categories
        .filter((row) => row.characters > 0)
        .map((row) => row.label + ' ' + row.characters + ' 人')
        .join(' · ')
    }
    startButton.disabled = busy || !scanDoc || !hasSelection()
  }

  /**
   * 搜索过滤：只隐藏行，不重建，勾选与焦点都保留。
   * @returns {void}
   */
  function applyFilter() {
    const query = searchInput.value.trim().toLowerCase()
    let shown = 0
    for (const row of rows) {
      const hit = !query || row.name.toLowerCase().includes(query)
      row.element.hidden = !hit
      if (hit) shown += 1
    }
    empty.hidden = shown > 0 || rows.length === 0
    countLine.textContent = query
      ? '显示 ' + shown + ' / ' + rows.length + ' 个角色'
      : rows.length + ' 个角色'
  }

  /**
   * 一个分类的全选或清空；不可用的复选框跳过。
   * @param {string} catId - 分类 id。
   * @param {boolean} checked - 全选为 true，清空为 false。
   * @returns {void}
   */
  function setCategory(catId, checked) {
    for (const row of rows) {
      const input = row.inputs.get(catId)
      if (!input || input.disabled) continue
      input.checked = checked
      const owned = selection.get(row.id) || new Set()
      if (checked) owned.add(catId)
      else owned.delete(catId)
      selection.set(row.id, owned)
    }
    refreshSummary()
  }

  /**
   * 重建角色行；扫描结果变化时调用。
   * @param {object[]} characters - 扫描返回的角色。
   * @returns {void}
   */
  function buildRows(characters) {
    list.textContent = ''
    rows.length = 0
    selection.clear()
    for (const character of Array.isArray(characters) ? characters : []) {
      if (!character || character.id === undefined || character.id === null) continue
      const id = String(character.id)
      if (!id) continue
      const available = new Set(
        Array.isArray(character.categories) ? character.categories : [],
      )
      const item = node('li', 'batchdl-row')
      item.dataset.character = id

      const info = node('div', 'batchdl-info')
      const name = node('span', 'batchdl-name')
      name.append(node('strong', '', text(character.name) || id))
      info.appendChild(name)
      if (character.stories) {
        info.appendChild(node('span', 'batchdl-meta', '剧情 ' + character.stories))
      }

      const checks = node('div', 'batchdl-checks')
      const inputs = new Map()
      for (const category of orderCategories(categories)) {
        const usable = available.has(category.id)
        const label = node('label', 'batchdl-check')
        if (category.parent) {
          label.classList.add('is-child')
          label.dataset.parent = category.parent
          const mark = node('span', 'batchdl-child-mark', '↳')
          mark.setAttribute('aria-hidden', 'true')
          label.appendChild(mark)
        }
        const input = document.createElement('input')
        input.type = 'checkbox'
        input.name = 'ri-' + id + '-' + category.id
        input.dataset.category = category.id
        input.dataset.character = id
        input.setAttribute(
          'aria-label',
          (text(character.name) || id) + ' ' + category.label +
            (usable ? '' : '（包内没有）'),
        )
        input.disabled = !usable
        if (!usable) {
          input.title = '包内没有' + category.label + '资源'
          label.title = input.title
          label.dataset.unavailable = 'true'
        }
        label.append(input, node('span', 'batchdl-check-chip', category.label))
        input.addEventListener('change', () => {
          const owned = selection.get(id) || new Set()
          if (input.checked) owned.add(category.id)
          else owned.delete(category.id)
          selection.set(id, owned)
          refreshSummary()
        })
        checks.appendChild(label)
        inputs.set(category.id, input)
      }

      item.append(info, checks)
      list.appendChild(item)
      rows.push({ id, name: text(character.name) || id, element: item, inputs })
    }
    applyFilter()
  }

  /**
   * 应用一次扫描结果；失败时清空旧结果。
   * @param {object} document - `/api/import/scan` 的响应。
   * @returns {void}
   */
  function applyScan(document) {
    scanDoc = document
    const kind = document.kind === 'zip' ? 'ZIP 导入包' : '解压目录'
    packageLine.textContent = kind + ' · ' + text(document.generation)
    const stats = []
    if (document.catalog && Number.isFinite(document.catalog.characters)) {
      stats.push('角色 ' + document.catalog.characters)
    }
    if (document.catalog && Number.isFinite(document.catalog.stories)) {
      stats.push('剧情 ' + document.catalog.stories)
    }
    if (document.catalog && Number.isFinite(document.catalog.cards)) {
      stats.push('卡片 ' + document.catalog.cards)
    }
    if (document.catalog && Number.isFinite(document.catalog.photos)) {
      stats.push('剧照 ' + document.catalog.photos)
    }
    if (Number.isFinite(document.entryCount)) {
      stats.push('条目 ' + document.entryCount.toLocaleString('en-US'))
    }
    if (document.sameVersion === false) stats.push('包版本与本地不同')
    packageStats.textContent = stats.join(' · ')

    applyGroups(document)

    deleteRow.hidden = document.kind !== 'zip'
    deleteInput.checked = false
    if (document.kind === 'zip') {
      deleteText.querySelector('.ri-delete-note').textContent = '只删除这个 ZIP；解压目录不提供删除。'
    }

    buildRows(document.characters)
    result.hidden = false
    status.textContent = document.sameVersion === false
      ? '扫描完成；包版本与本地不同，导入后本代来源标记为包版本。'
      : '扫描完成。'
    setError('')
    refreshSummary()
    window.setTimeout(() => {
      if (openFlag && !busy) searchInput.focus({ preventScroll: true })
    }, 20)
  }

  /**
   * 应用扫描结果里的剧情分组与界面素材：写标签与计数，空分组禁用。
   * 计数单位取扫描返回的 `unit`，缺省按「段」。
   * @param {object} document - `/api/import/scan` 的响应。
   * @returns {void}
   */
  function applyGroups(document) {
    const declared = new Map()
    for (const group of Array.isArray(document.storyGroups) ? document.storyGroups : []) {
      if (!group || typeof group.id !== 'string' || !group.id) continue
      declared.set(group.id, group)
    }
    for (const group of storyGroups) {
      const input = groupInputs.get(group.id)
      const parts = groupParts.get(group.id)
      const item = declared.get(group.id)
      const label = text(item && item.label) || group.label
      const count = item && Number.isFinite(item.count) && item.count > 0
        ? Math.floor(item.count)
        : 0
      const unit = text(item && item.unit) || '段'
      parts.label.textContent = label
      parts.note.textContent = count
        ? count + ' ' + unit
        : '包内没有' + label + '，不可选'
      parts.row.dataset.unavailable = count ? 'false' : 'true'
      input.disabled = count === 0
      input.checked = false
    }
    const hasUI = showUi && document.ui === true
    uiRow.hidden = !hasUI
    uiInput.disabled = !hasUI
    uiInput.checked = false
  }

  /** @returns {void} 清空扫描结果并锁住开始按钮。 */
  function resetScan() {
    scanDoc = null
    result.hidden = true
    rows.length = 0
    list.textContent = ''
    selection.clear()
    for (const group of storyGroups) {
      const input = groupInputs.get(group.id)
      const parts = groupParts.get(group.id)
      input.checked = false
      input.disabled = true
      parts.row.dataset.unavailable = 'false'
      parts.row.removeAttribute('title')
      parts.note.textContent = ''
    }
    uiInput.checked = false
    uiInput.disabled = true
    uiRow.hidden = true
    deleteRow.hidden = true
    deleteInput.checked = false
    status.textContent = ''
    tally.textContent = '先扫描资源包，再选择要导入的内容。'
    detail.textContent = ''
    startButton.disabled = true
  }

  /**
   * 扫描一个路径并把结果写进弹窗；忙碌状态由调用方负责。
   * @param {string} path - 已去空白的包路径。
   * @returns {Promise<void>}
   */
  async function readScan(path) {
    status.textContent = '正在读取资源包…'
    const document = onScan
      ? await onScan(path)
      : await requestJSON('/api/import/scan', { game: gameId, path })
    if (destroyed) return
    if (!document || document.ok === false) {
      throw new Error(text(document && document.error) || '资源包扫描失败。')
    }
    applyScan(document)
  }

  /**
   * 扫描路径；缺省请求 `/api/import/scan`。
   * @param {string} path - 用户填写的包路径。
   * @returns {Promise<void>}
   */
  async function scan(path) {
    if (local !== true || !openFlag || busy || destroyed) return
    const value = text(path)
    if (!value) {
      setError('请先填写资源包的完整路径。')
      pathInput.focus()
      return
    }
    setBusy(true)
    setError('')
    try {
      await readScan(value)
    } catch (error) {
      if (destroyed) return
      resetScan()
      status.textContent = ''
      setError(errorText(error, '资源包扫描失败。'))
    } finally {
      if (!destroyed) setBusy(false)
    }
  }

  /**
   * 让本机弹出文件或目录选择框；选中后填入路径并立即扫描。
   * 用户取消时不动输入框，也不报错。
   * @param {'zip'|'directory'} kind - 选择类型。
   * @returns {Promise<void>}
   */
  async function pick(kind) {
    if (local !== true || !openFlag || busy || destroyed) return
    setBusy(true)
    setError('')
    const previous = status.textContent
    status.textContent = '正在等待选择…'
    try {
      const picked = typeof onPick === 'function'
        ? await onPick(kind)
        : await requestJSON('/api/import/pick', { kind })
      if (destroyed) return
      if (picked && typeof picked === 'object' && picked.ok === false) {
        throw new Error(text(picked.error) || '打开文件选择框失败，请手动填写资源包路径。')
      }
      const path = typeof picked === 'string' ? text(picked) : text(picked && picked.path)
      if (!path) {
        status.textContent = previous
        return
      }
      pathInput.value = path
      await readScan(path)
    } catch (error) {
      if (destroyed) return
      resetScan()
      status.textContent = ''
      setError(errorText(error, '打开文件选择框失败，请手动填写资源包路径。'))
    } finally {
      if (!destroyed) setBusy(false)
    }
  }

  /**
   * 提交导入任务；缺省请求 `/api/tasks`。
   * @returns {Promise<void>}
   */
  async function start() {
    if (local !== true || !openFlag || busy || destroyed || !scanDoc) return
    const picks = batchPickList(rows, categories, selection)
    const groups = groupState()
    const hasGroup = storyGroups.some((group) => groups[group.id])
    if (!picks.length && !hasGroup && !groups.ui) {
      setError('至少选择一个角色的分类，或勾选剧情分组。')
      return
    }
    const request = {
      path: text(scanDoc.path) || text(pathInput.value),
      selection: importSelection(picks, groups, gameId),
      deletePackage: scanDoc.kind === 'zip' && deleteInput.checked,
    }
    setBusy(true)
    setError('')
    startButton.textContent = '正在提交…'
    try {
      const result = onStart
        ? await onStart(request)
        : await requestJSON('/api/tasks', {
          action: 'import',
          game: gameId,
          package_path: request.path,
          import_selection: request.selection,
          delete_package: request.deletePackage,
        })
      const taskId = typeof result === 'string' ? result : text(result && result.id)
      if (destroyed) return
      busy = false
      setBusy(false)
      startButton.textContent = '开始导入'
      close(true)
      if (typeof onStarted === 'function') {
        try {
          onStarted(taskId)
        } catch {
          // 任务已经提交；打不开任务面板不影响导入本身。
        }
      }
    } catch (error) {
      if (destroyed) return
      setBusy(false)
      startButton.textContent = '开始导入'
      setError(errorText(error, '提交导入任务失败。'))
    }
  }

  /** @returns {void} 关闭弹窗并可选归还焦点；扫描或提交期间不关闭。 */
  function close(restoreFocus = true) {
    if (!openFlag) return
    if (busy && restoreFocus) return
    openFlag = false
    root.hidden = true
    document.body.classList.remove('batchdl-open')
    document.removeEventListener('keydown', onKeydown, true)
    if (restoreFocus) {
      if (lastFocus && lastFocus.isConnected && lastFocus !== document.body) {
        lastFocus.focus({ preventScroll: true })
      } else if (document.activeElement && root.contains(document.activeElement)) {
        document.activeElement.blur()
      }
    }
    lastFocus = null
  }

  /**
   * 弹窗键盘：Esc 关闭，Tab 留在弹窗内。
   * @param {KeyboardEvent} event - 键盘事件。
   * @returns {void}
   */
  function onKeydown(event) {
    if (!openFlag) return
    if (event.key === 'Escape') {
      event.preventDefault()
      close(true)
      return
    }
    if (event.key !== 'Tab') return
    const focusable = Array.from(panel.querySelectorAll(
      'button:not([disabled]), [href], input:not([disabled]), select, textarea, [tabindex]:not([tabindex="-1"])',
    )).filter((element) => (
      typeof element.checkVisibility === 'function'
        ? element.checkVisibility()
        : element.offsetParent !== null
    ))
    if (!focusable.length) return
    const first = focusable[0]
    const last = focusable[focusable.length - 1]
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault()
      last.focus()
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault()
      first.focus()
    }
  }

  catBar.addEventListener('click', (event) => {
    const button = event.target.closest('[data-batch-action]')
    if (!button) return
    const catId = button.dataset.category || ''
    if (!catId) return
    setCategory(catId, button.dataset.batchAction === 'all')
  })
  searchInput.addEventListener('input', applyFilter)
  scanButton.addEventListener('click', () => void scan(pathInput.value))
  pickZipButton.addEventListener('click', () => void pick('zip'))
  pickDirButton.addEventListener('click', () => void pick('directory'))
  pathInput.addEventListener('keydown', (event) => {
    if (event.key !== 'Enter') return
    event.preventDefault()
    void scan(pathInput.value)
  })
  pathInput.addEventListener('input', () => {
    if (scanDoc) resetScan()
    setError('')
  })
  startButton.addEventListener('click', () => void start())
  scrim.addEventListener('click', () => close(true))
  closeButton.addEventListener('click', () => close(true))

  document.body.appendChild(root)
  resetScan()

  function show(path, trigger) {
    if (local !== true || openFlag || destroyed) return
    openFlag = true
    lastFocus = trigger
    if (text(path) && !pathInput.value) pathInput.value = text(path)
    root.hidden = false
    document.body.classList.add('batchdl-open')
    document.addEventListener('keydown', onKeydown, true)
    setError('')
    refreshSummary()
    window.setTimeout(() => {
      if (!openFlag || busy) return
      pathInput.focus({ preventScroll: true })
    }, 20)
  }

  return {
    /**
     * 打开弹窗；可带一个预填路径。
     * @param {string} [path] - 预填的资源包路径。
     * @returns {void}
     */
    open(path) {
      if (openFlag || destroyed) return
      const trigger = document.activeElement
      // 首页和游戏页已有会话结果时直接复用，独立调用时才查询。
      const remote = document.documentElement.dataset.remote
      if (remote === '0' || remote === '1') {
        local = remote === '0'
        show(path, trigger)
        return
      }
      pageLocalPromise ??= readSessionLocal()
      void pageLocalPromise.then((isLocal) => {
        local = isLocal
        show(path, trigger)
      })
    },
    close,
    destroy: () => {
      destroyed = true
      close(false)
      root.remove()
    },
  }
}
