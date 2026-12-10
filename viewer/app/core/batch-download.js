/**
 * 游戏页共用的「批量下载资源」弹窗：按角色挑选分类，再一次性提交任务。
 *
 * 两个游戏页（Aoharu / DOTABYSS）的目录结构不同，相同的只是这一层交互：
 * 搜角色、按分类全选或清空、每个角色每类一个复选框、底部汇总人数与任务数。
 * 页面把目录翻译成 `characters` / `categories` / `available` 与
 * `buildPayloads(picks)`，弹窗只负责选择与提交，不猜任何资源键。
 *
 * 选择状态按角色 id 保存：搜索过滤、全选、清空都不会重建行；关闭再打开
 * 仍保留原来的勾选。颜色、圆角与字体由页面通过 `--batchdl-*` 变量注入，
 * 模块本身不假设主题。所有动态文本走 `textContent`。
 *
 * @module viewer/app/core/batch-download
 */

let instanceSeq = 0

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
 * 规范化分类列表：去掉没有 id 的项，按 id 去重并保留首次出现的顺序。
 *
 * `parent` 是可选的分组归属，只接受指向其它已声明分类的 id；指向自己或
 * 未声明的 id 时按顶层处理，避免渲染出悬空子项。
 * @param {unknown} categories - 页面传入的分类声明。
 * @returns {Array<{id: string, label: string, description: string, parent: string}>}
 *   可直接渲染的分类。
 */
function categoryList(categories) {
  const result = []
  const seen = new Set()
  for (const category of Array.isArray(categories) ? categories : []) {
    if (!category || typeof category.id !== 'string' || !category.id.trim()) continue
    const id = category.id.trim()
    if (seen.has(id)) continue
    seen.add(id)
    result.push({
      id,
      label: text(category.label) || id,
      description: text(category.description),
      parent: typeof category.parent === 'string' ? category.parent.trim() : '',
    })
  }
  const ids = new Set(result.map((category) => category.id))
  for (const category of result) {
    if (category.parent && (category.parent === category.id || !ids.has(category.parent))) {
      category.parent = ''
    }
  }
  return result
}

/**
 * 按父项优先排列分类：子项紧跟它的父项，其余保持声明顺序。
 *
 * 父项声明在子项之后时，渲染顺序仍是父项在前，这样子项不会跑到父项上方。
 * @param {unknown} categories - `[{id, label?, description?, parent?}]`。
 * @returns {Array<{id: string, label: string, description: string, parent: string}>}
 *   排序后的分类。
 */
export function orderCategories(categories) {
  const list = categoryList(categories)
  const children = new Map()
  const roots = []
  for (const category of list) {
    if (!category.parent) {
      roots.push(category)
      continue
    }
    if (!children.has(category.parent)) children.set(category.parent, [])
    children.get(category.parent).push(category)
  }
  const ordered = []
  const walk = (category) => {
    ordered.push(category)
    for (const child of children.get(category.id) || []) walk(child)
  }
  for (const category of roots) walk(category)
  // 互为父项的坏声明不会被任何根节点带到，按声明顺序补在末尾。
  for (const category of list) {
    if (!ordered.includes(category)) ordered.push(category)
  }
  return ordered
}

/**
 * 由选择状态生成提交用的 picks。
 *
 * 每个角色一条 `{id, categories}`；分类顺序跟随 `categories` 声明顺序，
 * 重复角色与重复分类都只保留一次。没有勾选任何分类的角色不出现。
 * @param {unknown} characters - `[{id, name, meta?}]`。
 * @param {unknown} categories - `[{id, label, description?}]`。
 * @param {Map<string, Set<string>>|object|null} selection - 角色 id 到分类 id 集合。
 * @returns {Array<{id: string, categories: string[]}>} picks。
 */
export function batchPickList(characters, categories, selection) {
  const catIds = categoryList(categories).map((category) => category.id)
  const picks = []
  const seen = new Set()
  for (const character of Array.isArray(characters) ? characters : []) {
    if (!character || character.id === undefined || character.id === null) continue
    const id = String(character.id)
    if (!id || seen.has(id)) continue
    seen.add(id)
    const chosen = selection instanceof Map ? selection.get(id) : selection?.[id]
    if (!chosen || typeof chosen[Symbol.iterator] !== 'function') continue
    const owned = new Set(chosen)
    const picked = catIds.filter((catId) => owned.has(catId))
    if (picked.length) picks.push({ id, categories: picked })
  }
  return picks
}

/**
 * 汇总已选内容：每个分类各有多少角色，共要提交几个任务。
 *
 * 任务口径默认是「每个分类一个任务」；剧情与仅 R18 合并提交的页面
 * 通过 `createBatchDownload` 的 `taskCount` 覆盖。重复的 pick、重复的分类
 * 和重复角色 id 都按一条计。
 * @param {unknown} picks - `batchPickList` 的结果或同形数组。
 * @param {unknown} categories - `[{id, label}]`。
 * @returns {{characters: number, tasks: number,
 *   categories: Array<{id: string, label: string, characters: number}>}} 汇总。
 */
export function batchSummary(picks, categories) {
  const rows = categoryList(categories).map((category) => ({
    id: category.id,
    label: category.label,
    characters: 0,
  }))
  const rowById = new Map(rows.map((row) => [row.id, row]))
  const perCharacter = new Map()

  for (const pick of Array.isArray(picks) ? picks : []) {
    if (!pick || pick.id === undefined || pick.id === null) continue
    const id = String(pick.id)
    if (!id) continue
    if (!perCharacter.has(id)) perCharacter.set(id, new Set())
    const owned = perCharacter.get(id)
    for (const catId of Array.isArray(pick.categories) ? pick.categories : []) {
      if (rowById.has(catId)) owned.add(catId)
    }
  }

  let characters = 0
  for (const owned of perCharacter.values()) {
    if (!owned.size) continue
    characters += 1
    for (const catId of owned) rowById.get(catId).characters += 1
  }
  const tasks = rows.filter((row) => row.characters > 0).length
  return { characters, tasks, categories: rows }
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
 * 创建批量下载弹窗。
 *
 * 弹窗挂到 `document.body`，不占用页面原有的容器。`open` 会保存当前焦点，
 * 关闭时归还；Esc、遮罩点击与关闭按钮都能关闭。提交期间锁定关闭按钮与开始下载，
 * 失败把服务端原文留在弹窗底部，成功由 `onStart` 完成后自动关闭。
 *
 * @param {object} options - 弹窗配置。
 * @param {string} options.title - 弹窗标题。
 * @param {string} [options.note] - 标题下的说明。
 * @param {Array<{id: string, name: string, meta?: string}>} options.characters - 角色行。
 * @param {Array<{id: string, label: string, description?: string, parent?: string}>} options.categories -
 *   分类；带 `parent` 的项在界面上紧跟父项并缩进显示，作为父项的子项。
 * @param {(character: object, categoryId: string) => boolean} [options.available] -
 *   某角色某分类是否可下载；缺省全部可用。
 * @param {(picks: Array<{id: string, categories: string[]}>) => Array<object>} options.buildPayloads -
 *   把选择翻译成任务 payload 数组；抛错时在弹窗内显示。
 * @param {(picks: Array<{id: string, categories: string[]}>) => number} [options.taskCount] -
 *   实际任务数；缺省按「每个分类一个任务」统计。剧情与仅 R18 合并提交的页面
 *   用它在底部显示真实任务数。
 * @param {(payloads: Array<object>) => Promise<void>} options.onStart - 顺序提交任务。
 * @returns {{open: () => void, close: (restoreFocus?: boolean) => void, destroy: () => void}|null}
 *   控制器；缺少 document 或没有可用分类时返回 null。
 */
export function createBatchDownload({
  title,
  note,
  characters,
  categories,
  available,
  buildPayloads,
  taskCount,
  onStart,
} = {}) {
  if (typeof document === 'undefined') return null
  const cats = orderCategories(categories)
  if (!cats.length) return null

  const rowsData = []
  const seenCharacters = new Set()
  for (const character of Array.isArray(characters) ? characters : []) {
    if (!character || character.id === undefined || character.id === null) continue
    const id = String(character.id)
    if (!id || seenCharacters.has(id)) continue
    seenCharacters.add(id)
    rowsData.push({
      id,
      name: text(character.name) || id,
      meta: text(character.meta),
      source: character,
    })
  }

  const seq = ++instanceSeq
  const titleId = 'batchdl-title-' + seq
  const noteId = 'batchdl-note-' + seq
  const selection = new Map()
  const rows = []
  let openFlag = false
  let busy = false
  let lastFocus = null
  let destroyed = false

  const root = node('div', 'batchdl')
  root.hidden = true

  const scrim = node('div', 'batchdl-scrim')
  scrim.setAttribute('aria-hidden', 'true')

  const panel = node('section', 'batchdl-panel')
  panel.setAttribute('role', 'dialog')
  panel.setAttribute('aria-modal', 'true')
  panel.setAttribute('aria-labelledby', titleId)
  panel.tabIndex = -1
  if (text(note)) panel.setAttribute('aria-describedby', noteId)

  const head = node('header', 'batchdl-head')
  const headText = node('div', 'batchdl-head-text')
  const heading = node('h2', 'batchdl-title', text(title) || '批量下载资源')
  heading.id = titleId
  headText.appendChild(heading)
  const noteNode = node('p', 'batchdl-note', text(note))
  noteNode.id = noteId
  noteNode.hidden = !text(note)
  headText.appendChild(noteNode)
  const closeButton = node('button', 'batchdl-close', '关闭')
  closeButton.type = 'button'
  closeButton.setAttribute('aria-label', '关闭批量下载')
  head.append(headText, closeButton)

  const tools = node('div', 'batchdl-tools')
  const search = node('label', 'batchdl-search')
  const searchLabel = node('span', 'batchdl-search-label', '搜索角色')
  const searchInput = document.createElement('input')
  searchInput.type = 'search'
  searchInput.className = 'batchdl-search-input'
  searchInput.name = 'batchdl-search'
  searchInput.placeholder = '输入角色名或备注…'
  searchInput.autocomplete = 'off'
  searchInput.setAttribute('aria-label', '搜索角色')
  search.append(searchLabel, searchInput)
  tools.appendChild(search)

  const catBar = node('div', 'batchdl-catbar')
  catBar.setAttribute('role', 'group')
  catBar.setAttribute('aria-label', '按分类全选或清空')
  const catButtons = new Map()
  for (const category of cats) {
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
    all.setAttribute('aria-label', '全选' + category.label)
    all.dataset.batchAction = 'all'
    all.dataset.category = category.id
    const none = node('button', 'batchdl-mini', '清空')
    none.type = 'button'
    none.setAttribute('aria-label', '清空' + category.label)
    none.dataset.batchAction = 'none'
    none.dataset.category = category.id
    group.append(name, all, none)
    catBar.appendChild(group)
    catButtons.set(category.id, { all, none })
  }
  tools.appendChild(catBar)

  const body = node('div', 'batchdl-body')
  const countLine = node('p', 'batchdl-count')
  countLine.setAttribute('role', 'status')
  countLine.setAttribute('aria-live', 'polite')
  const list = node('ul', 'batchdl-list')
  list.setAttribute('aria-label', '角色与资源分类')
  const empty = node('p', 'batchdl-empty', '没有匹配的角色。')
  empty.hidden = true
  body.append(countLine, list, empty)

  const foot = node('footer', 'batchdl-foot')
  const errorLine = node('p', 'batchdl-error')
  errorLine.setAttribute('role', 'alert')
  errorLine.hidden = true
  const summaryWrap = node('div', 'batchdl-summary')
  const tally = node('p', 'batchdl-tally')
  tally.setAttribute('aria-live', 'polite')
  const tasks = node('p', 'batchdl-tasks')
  const startButton = node('button', 'batchdl-start', '开始下载')
  startButton.type = 'button'
  startButton.disabled = true
  const actions = node('div', 'batchdl-actions')
  actions.appendChild(startButton)
  summaryWrap.append(tally, tasks)
  foot.append(errorLine, summaryWrap, actions)

  panel.append(head, tools, body, foot)
  root.append(scrim, panel)

  /**
   * 判断某角色某分类是否可用；回调抛错时不阻断弹窗。
   * @param {object} row - 角色行数据。
   * @param {string} catId - 分类 id。
   * @returns {boolean} 可勾选时为 true。
   */
  function isAvailable(row, catId) {
    if (typeof available !== 'function') return true
    try {
      return available(row.source, catId) !== false
    } catch {
      return true
    }
  }

  /**
   * 读取角色的选择集合；没有时创建。
   * @param {string} id - 角色 id。
   * @returns {Set<string>} 已选分类。
   */
  function selectedSet(id) {
    if (!selection.has(id)) selection.set(id, new Set())
    return selection.get(id)
  }

  /**
   * 写入一个复选框状态并同步选择集合。
   * @param {string} id - 角色 id。
   * @param {string} catId - 分类 id。
   * @param {boolean} checked - 是否勾选。
   * @returns {void}
   */
  function setChecked(id, catId, checked) {
    const owned = selectedSet(id)
    if (checked) owned.add(catId)
    else owned.delete(catId)
  }

  /** @returns {void} 更新底部人数、任务数与开始按钮。 */
  function refreshSummary() {
    const picks = batchPickList(rowsData, cats, selection)
    const items = batchSummary(picks, cats)
    if (!items.characters) {
      tally.textContent = '还没有选择任何资源。'
      tasks.textContent = ''
    } else {
      tally.textContent = '已选 ' + items.characters + ' 个角色。'
      const parts = items.categories.map(
        (row) => row.label + ' ' + row.characters + ' 人',
      )
      let total = items.tasks
      if (typeof taskCount === 'function') {
        try {
          const counted = taskCount(picks)
          if (Number.isInteger(counted) && counted >= 0) total = counted
        } catch {
          // 自定义统计失败时退回按分类计数；提交时仍会显示真实错误。
        }
      }
      tasks.textContent = parts.join(' · ') + ' · 共 ' + total + ' 个任务'
    }
    startButton.disabled = busy || items.characters === 0
  }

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
   * 搜索过滤：只隐藏行，不重建，勾选与焦点都保留。
   * @returns {void}
   */
  function applyFilter() {
    const query = searchInput.value.trim().toLowerCase()
    let shown = 0
    for (const row of rows) {
      const haystack = (row.name + ' ' + row.meta).toLowerCase()
      const hit = !query || haystack.includes(query)
      row.element.hidden = !hit
      if (hit) shown += 1
    }
    empty.hidden = shown > 0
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
      setChecked(row.id, catId, checked)
    }
    refreshSummary()
  }

  // 角色行一次建好，之后只改勾选与显隐。
  for (const data of rowsData) {
    const item = node('li', 'batchdl-row')
    item.dataset.character = data.id

    const info = node('div', 'batchdl-info')
    const name = node('span', 'batchdl-name')
    name.append(node('strong', '', data.name))
    info.appendChild(name)
    if (data.meta) info.appendChild(node('span', 'batchdl-meta', data.meta))

    const checks = node('div', 'batchdl-checks')
    const inputs = new Map()
    for (const category of cats) {
      const usable = isAvailable(data, category.id)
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
      input.name = 'batchdl-' + data.id + '-' + category.id
      input.dataset.category = category.id
      input.dataset.character = data.id
      input.setAttribute(
        'aria-label',
        data.name + ' ' + category.label + (usable ? '' : '（本代没有）'),
      )
      input.disabled = !usable
      if (!usable) {
        input.title = '本代没有' + category.label + '资源'
        label.title = input.title
        label.dataset.unavailable = 'true'
      }
      const chip = node('span', 'batchdl-check-chip', category.label)
      label.append(input, chip)
      input.addEventListener('change', () => {
        setChecked(data.id, category.id, input.checked)
        refreshSummary()
      })
      checks.appendChild(label)
      inputs.set(category.id, input)
    }

    item.append(info, checks)
    list.appendChild(item)
    rows.push({ ...data, element: item, inputs })
  }

  catBar.addEventListener('click', (event) => {
    const button = event.target.closest('[data-batch-action]')
    if (!button) return
    const catId = button.dataset.category || ''
    if (!catId) return
    setCategory(catId, button.dataset.batchAction === 'all')
  })

  searchInput.addEventListener('input', applyFilter)

  /**
   * 提交当前选择：payload 生成失败或任务提交失败都留在弹窗内。
   * @returns {Promise<void>}
   */
  async function start() {
    if (busy || destroyed) return
    const picks = batchPickList(rowsData, cats, selection)
    if (!picks.length) return
    let payloads
    try {
      payloads = typeof buildPayloads === 'function' ? buildPayloads(picks) : []
      if (!Array.isArray(payloads) || !payloads.length) {
        throw new Error('没有可提交的下载范围。')
      }
    } catch (error) {
      setError(errorText(error, '无法生成下载范围。'))
      return
    }
    if (typeof onStart !== 'function') {
      setError('这个页面没有接上任务提交入口。')
      return
    }

    busy = true
    closeButton.disabled = true
    setError('')
    panel.setAttribute('aria-busy', 'true')
    startButton.textContent = '正在提交…'
    refreshSummary()
    try {
      await onStart(payloads)
      busy = false
      closeButton.disabled = false
      panel.removeAttribute('aria-busy')
      startButton.textContent = '开始下载'
      refreshSummary()
      close(true)
    } catch (error) {
      busy = false
      closeButton.disabled = false
      panel.removeAttribute('aria-busy')
      startButton.textContent = '开始下载'
      refreshSummary()
      setError(errorText(error, '开始下载失败，请稍后再试。'))
    }
  }

  startButton.addEventListener('click', () => {
    void start()
  })

  /** @returns {void} 关闭弹窗并可选把焦点还给打开前的元素；提交期间不关闭。 */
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
        // 自动打开时没有触发按钮可归还，至少别把焦点留在已隐藏的弹窗里。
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

  /** @returns {void} 打开弹窗；保存焦点并聚焦搜索框。 */
  function open() {
    if (openFlag || destroyed) return
    openFlag = true
    lastFocus = document.activeElement
    root.hidden = false
    document.body.classList.add('batchdl-open')
    document.addEventListener('keydown', onKeydown, true)
    setError('')
    applyFilter()
    refreshSummary()
    window.setTimeout(() => {
      if (!openFlag || busy) return
      const coarse = typeof window.matchMedia === 'function'
        && window.matchMedia('(pointer: coarse)').matches
      const first = coarse ? panel : searchInput
      first.focus({ preventScroll: true })
    }, 20)
  }

  scrim.addEventListener('click', () => close(true))
  closeButton.addEventListener('click', () => close(true))

  document.body.appendChild(root)
  applyFilter()
  refreshSummary()

  return {
    open,
    close,
    destroy: () => {
      destroyed = true
      close(false)
      root.remove()
    },
  }
}
