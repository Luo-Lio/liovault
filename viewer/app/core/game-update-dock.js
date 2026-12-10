/**
 * 游戏页的「资源更新坞」：本游戏更新状态、更新范围入口与下载任务。
 *
 * 三个游戏页共用这一份模块。坞只负责读取 `/api/update/games`、
 * `/api/tasks` 与本游戏的更新动作；颜色、圆角、字体由页面样式通过
 * `--gud-*` 变量注入，模块本身不假设页面主题。
 *
 * 页面可以传 `onTasks` 复用已有任务抽屉；没有回调时模块使用自己的任务面板。
 * 所有动态文本走 `textContent`，坏响应
 * 一律回落到可画的状态，不向页面抛未捕获异常。
 *
 * @module viewer/app/core/game-update-dock
 */

import { formatBytes, gameSizeText, gameStatusText, parseGameUpdates } from "./update-center.js"
import { isActiveTask, scopeSummary } from "./task-groups.js"

const GROUP_ORDER = { running: 0, pending: 1, failed: 2, done: 3, cancelled: 4 }
const TASK_STATE_TEXT = {
  pending: "等待中",
  running: "进行中",
  done: "已完成",
  failed: "失败",
  cancelled: "已取消",
}
const BADGE_POLL_MS = 5000
const BADGE_POLL_LIMIT = 3
const PANEL_POLL_MS = 2000
const MANIFEST_WATCH_MS = 2000
const MANIFEST_WATCH_LIMIT = 150
/** 提供「导入资源包」入口的游戏；更新范围仍然按接口给的 modes 走。 */
const IMPORT_GAMES = Object.freeze(new Set(["dotabyss", "tskx", "aoharu"]))

/**
 * 判断值是不是普通对象（排除 null 与数组）。
 * @param {unknown} value - 待判断值。
 * @returns {boolean} 是普通对象时返回 true。
 */
function isObject(value) {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value)
}

/**
 * 读取去空白后的文本。
 * @param {unknown} value - 原始字段。
 * @returns {string} 去首尾空白后的文本，缺省为空串。
 */
function text(value) {
  return typeof value === "string" ? value.trim() : ""
}

/**
 * 读取非负整数；非法值返回 null。
 * @param {unknown} value - 原始字段。
 * @returns {number|null} 向下取整的非负整数，或 null。
 */
function nonNegativeInt(value) {
  return typeof value === "number" && Number.isFinite(value) && value >= 0
    ? Math.floor(value)
    : null
}

/**
 * 从更新文档里取出本游戏的条目。
 *
 * 解析与清单三字段都由 `parseGameUpdates` 统一处理。
 * @param {unknown} doc - `/api/update/games` 响应。
 * @param {string} gameId - 游戏 id。
 * @returns {object|null} 规范化条目，或 null。
 */
export function pickDockGame(doc, gameId) {
  const id = text(gameId)
  if (!id) return null
  const parsed = parseGameUpdates(doc)
  const item = parsed.games.find((game) => game.id === id)
  if (!item) return null
  return { ...item, name: item.name || id }
}

/**
 * 生成坞里可用的更新范围按钮。
 *
 * 基础资料更新在服务启动时自动执行，不再提供手动入口；`available` 只按接口给的
 * `modes` 显示「完整资源」，`current` 只给「批量下载资源」。批量下载入口由页面
 * 提供（没传 `onBatch` 时回退到原来的完整资源更新）。DOTABYSS、TSKX 与 Aoharu
 * 另有「导入资源包」入口，用来从维护者分发的完整包按需导入。目录快照已存在、
 * 素材还没下载时先给「按需下载」，再给「下载全部资源」；两者都走现有任务链路，
 * 不让用户只能整包下载。导入入口不要求本机已有代际，未安装时也保留。不可应用
 * 时按钮保留但置灰，原因由坞的状态行说明。
 * @param {unknown} game - `pickDockGame` 的结果。
 * @returns {Array<{id: string, label: string, description: string, enabled: boolean}>}
 * 按钮列表；空数组表示没有可执行的更新范围。
 */
export function dockModeActions(game) {
  if (!isObject(game)) return []
  const modes = Array.isArray(game.modes) ? game.modes.filter(isObject) : []
  const findMode = (id) => modes.find((mode) => mode.id === id) || null
  const importAction = IMPORT_GAMES.has(text(game.id))
    ? {
      id: "import",
      label: "导入资源包",
      description: "从维护者分发的 ZIP 或解压目录按角色与分类导入。",
      enabled: true,
    }
    : null
  if (game.installed !== true) {
    const batchAction = {
      id: "batch",
      label: "按需下载",
      description: "先挑剧情或角色，只下载本机缺少的素材；目录快照已能浏览章节与角色。",
      enabled: true,
    }
    const installAction = {
      id: "install",
      label: "下载全部资源",
      description: "从官方源一次下载完整资源，首次安装耗时较长；已有资源包时优先导入。",
      enabled: true,
    }
    const actions = [batchAction, installAction]
    if (importAction) actions.push(importAction)
    return actions
  }

  if (game.state === "current") {
    const actions = [{
      id: "batch",
      label: "批量下载资源",
      description: "按角色挑选要补的资源，只下载本机缺少的部分。",
      enabled: true,
    }]
    if (importAction) actions.push(importAction)
    return actions
  }
  if (game.state !== "available") return []

  const actions = []
  const full = findMode("full")
  if (full) {
    actions.push({
      id: "full",
      label: text(full.label) || "完整资源",
      description: text(full.description),
      enabled: game.applyable === true,
    })
  }
  if (importAction) actions.push(importAction)
  return actions
}

/**
 * 判断是否需要「更新下载清单」入口。
 *
 * 清单已陈旧，或接口允许刷新但还没有清单版本时显示。两种情况都表示本机
 * 库与下载清单不同步，单下资源会继续缺清单。
 * @param {unknown} game - `pickDockGame` 的结果。
 * @returns {boolean} 需要显示刷新入口时返回 true。
 */
export function manifestRefreshNeeded(game) {
  if (!isObject(game)) return false
  if (game.manifestStale === true) return true
  return game.canRefreshManifest === true && !text(game.manifestVersion)
}

/**
 * 后台检查还没写出结果时，接口只会给 `busy` 和空列表；此时应等待而不是
 * 报「没有找到这个游戏的更新信息」。
 * @param {unknown} doc - `/api/update/games` 的响应。
 * @param {unknown} game - `pickDockGame` 的结果。
 * @returns {boolean} 需要继续等待时返回 true。
 */
export function waitingForBackgroundCheck(doc, game) {
  return !isObject(game) && isObject(doc) && doc.busy === true
}

/**
 * 生成版本对比文案：已更新时显示「当前 → 最新」，相同或缺失时不硬凑箭头。
 * @param {unknown} game - `pickDockGame` 的结果。
 * @returns {string} 版本文案；没有版本号时为空串。
 */
export function versionSummary(game) {
  if (!isObject(game)) return ""
  const current = text(game.currentVersion)
  const latest = text(game.latestVersion)
  if (!current && !latest) return ""
  if (!current) return "最新 " + latest
  if (!latest || latest === current) return current
  return current + " → " + latest
}

/**
 * 只保留本游戏的任务。
 * @param {unknown} tasks - `/api/tasks` 的 `tasks` 数组。
 * @param {string} gameId - 游戏 id。
 * @returns {Array<object>} 本游戏任务；非法输入返回空数组。
 */
export function filterGameTasks(tasks, gameId) {
  const id = text(gameId)
  if (!id || !Array.isArray(tasks)) return []
  return tasks.filter((task) => isObject(task) && task.game === id)
}

/**
 * 计算任务进度百分比。
 *
 * 只用服务端给出的 `progress.percent`；没有百分比时按 `bytesDone/bytesTotal`
 * 折算。两者都没有就返回 null，不拿文件计数猜整条任务的进度。
 * @param {unknown} progress - 任务的 `progress` 字段。
 * @returns {number|null} 0–100 的整数，或 null。
 */
export function taskPercent(progress) {
  if (!isObject(progress)) return null
  const direct = typeof progress.percent === "number" && Number.isFinite(progress.percent)
    ? Math.round(progress.percent)
    : null
  if (direct !== null) return Math.max(0, Math.min(100, direct))

  const bytesTotal = nonNegativeInt(progress.bytesTotal)
  const bytesDone = nonNegativeInt(progress.bytesDone)
  if (bytesTotal !== null && bytesTotal > 0 && bytesDone !== null) {
    return Math.max(0, Math.min(100, Math.round((bytesDone / bytesTotal) * 100)))
  }
  return null
}

/**
 * 生成任务进度文案，只使用接口给的真实计数与字节。
 * @param {unknown} task - 任务快照。
 * @returns {string} 形如 `42% · 已下载 1 MB / 10 MB` 的文本。
 */
export function taskProgressText(task) {
  const progress = isObject(task) ? task.progress : null
  if (!isObject(progress)) return "等待进度"
  const percent = taskPercent(progress)
  const bytesTotal = nonNegativeInt(progress.bytesTotal)
  const bytesDone = nonNegativeInt(progress.bytesDone)
  const verb = isObject(task) && isObject(task.scope) && task.scope.action === "import"
    ? "已复制"
    : "已下载"
  const parts = []

  if (percent !== null) parts.push(percent + "%")
  if (bytesTotal !== null && bytesTotal > 0) {
    parts.push(verb + " " + formatBytes(bytesDone === null ? 0 : bytesDone) + " / " + formatBytes(bytesTotal))
  }
  return parts.length ? parts.join(" · ") : "等待进度"
}

/**
 * 生成任务标题：更新任务按范围写人话，其它任务沿用范围摘要。
 * @param {unknown} task - 任务快照。
 * @returns {string} 任务标题。
 */
export function dockTaskLabel(task) {
  const scope = isObject(task) && isObject(task.scope) ? task.scope : {}
  if (scope.action === "update") {
    if (scope.update_mode === "light") return "资源更新 · 基础资料"
    return scope.update_mode === "full" ? "资源更新 · 完整资源" : "资源更新"
  }
  if (scope.action === "refresh_index") return "更新下载清单"
  if (scope.action === "install") return "下载全部资源"
  if (scope.action === "import") return "导入资源包"
  return scopeSummary(scope) || "资源任务"
}

/**
 * 生成任务状态文案。
 * @param {unknown} state - 任务状态。
 * @returns {string} 中文状态；未知值原样返回。
 */
export function dockTaskStateText(state) {
  const key = text(state)
  return TASK_STATE_TEXT[key] || key || "未知"
}

/**
 * 判断失败任务旁是否该给重试按钮。
 *
 * 只允许重试本游戏失败的更新任务；清单刷新与导入任务不提供此入口。
 * @param {unknown} game - `pickDockGame` 的结果。
 * @param {unknown} task - 任务快照。
 * @returns {boolean} 只有本游戏失败更新任务时为 true。
 */
export function canRetryUpdate(game, task) {
  if (!isObject(game) || !text(game.id)) return false
  if (!isObject(task) || task.state !== "failed") return false
  if (!isObject(task.scope) || task.scope.action !== "update") return false
  return task.game === game.id
}

/**
 * 为任务重试构造新的任务 payload；顶层 game 始终使用当前游戏 id。
 * @param {unknown} gameId - 游戏 id。
 * @param {unknown} task - 任务快照。
 * @returns {object|null} 深拷贝的任务 payload；输入无效时返回 null。
 */
export function retryPayload(gameId, task) {
  const id = text(gameId)
  if (!id || !isObject(task) || !isObject(task.scope)) return null
  const { game: _oldGame, ...scope } = task.scope
  try {
    return { game: id, ...JSON.parse(JSON.stringify(scope)) }
  } catch {
    return null
  }
}

/**
 * 判断清单刷新任务是否已经结束。
 * @param {unknown} task - 任务快照。
 * @returns {"active"|"done"|"failed"|null} 结束状态；没有任务时返回 null。
 */
export function manifestTaskOutcome(task) {
  if (!isObject(task)) return null
  if (task.state === "done") return "done"
  if (task.state === "failed" || task.state === "cancelled") return "failed"
  if (task.state === "pending" || task.state === "running") return "active"
  return null
}

/**
 * 按状态给任务排序：进行中、等待中、失败、完成、取消；同组保持原顺序。
 * @param {Array<object>} tasks - 本游戏任务。
 * @returns {Array<object>} 排序后的新数组。
 */
export function sortDockTasks(tasks) {
  if (!Array.isArray(tasks)) return []
  return tasks
    .map((task, index) => ({ task, index }))
    .sort((left, right) => {
      const a = GROUP_ORDER[left.task.state] ?? 9
      const b = GROUP_ORDER[right.task.state] ?? 9
      return a - b || left.index - right.index
    })
    .map((entry) => entry.task)
}

/**
 * 读取 HTTP 错误正文。
 *
 * 后端错误是 `409 message` 纯文本，也可能来自带 `detail` 的 JSON；
 * 正文里的业务原因原样保留，只去掉状态码前缀。
 * @param {Response} response - 失败响应。
 * @returns {Promise<string>} 可显示的错误文本。
 */
async function responseMessage(response) {
  let body = ""
  try {
    body = await response.text()
  } catch {
    body = ""
  }
  const trimmed = body.trim()
  if (trimmed.startsWith("{")) {
    try {
      const doc = JSON.parse(trimmed)
      if (isObject(doc) && text(doc.detail)) return text(doc.detail)
    } catch {
      /* JSON 解析失败时退回纯文本 */
    }
  }
  const firstLine = trimmed.split("\n")[0].trim().replace(/^\d{3}\s+/u, "")
  return firstLine || "HTTP " + response.status
}

/**
 * 发一个同源 JSON 请求；错误正文转成可读异常。
 * @param {string} path - 同源路径。
 * @param {{method?: string, body?: string}} [options] - 请求选项。
 * @returns {Promise<unknown>} 解析后的响应；空正文返回 null。
 */
async function requestJSON(path, options = {}) {
  let response
  try {
    response = await fetch(path, {
      method: options.method || "GET",
      cache: "no-store",
      credentials: "same-origin",
      headers: options.body
        ? { "Content-Type": "application/json", Accept: "application/json" }
        : { Accept: "application/json" },
      body: options.body,
    })
  } catch {
    throw new Error("无法连接本机服务，请确认服务仍在运行。")
  }
  if (!response.ok) throw new Error(await responseMessage(response))
  const body = await response.text()
  if (!body) return null
  try {
    return JSON.parse(body)
  } catch {
    throw new Error("服务返回的内容不是有效 JSON。")
  }
}

/**
 * 把异常转成可显示的文本。
 * @param {unknown} error - 捕获到的异常。
 * @returns {string} 错误文本。
 */
function errorText(error) {
  return isObject(error) && text(error.message) ? text(error.message) : "操作失败，请稍后重试。"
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
 * 在容器里挂载本游戏的更新坞。
 *
 * 初次只读取缓存状态；「检查更新」才带 `?refresh=1`。页面加载后 15 秒内
 * 每 5 秒刷新一次任务角标；任务面板打开期间每 2 秒轮询、关闭即停。
 * @param {{game: string, container: Element|null, onTasks?: Function, onBatch?: Function,
 *   onImport?: Function, local?: boolean}} options -
 *   游戏 id、容器、可选的管理回调与已确认的本机会话标记。
 * @returns {{refresh: Function, refreshTasks: Function, setTasks: Function,
 *   getGame: Function, openTasks: Function, close: Function, destroy: Function}|null}
 *   坞控制器；非本机或缺少容器、游戏 id 时返回 null。`getGame` 返回当前游戏的
 *   pickDockGame 结果（副本）或 null。
 */
export function mountGameUpdateDock({ game, container, onTasks, onBatch, onImport, local } = {}) {
  const gameId = text(game)
  if (local !== true || !gameId || !container || typeof container.appendChild !== "function") return null
  if (typeof document === "undefined") return null

  const state = {
    game: null,
    error: "",
    loading: false,
    pendingCheck: false,
    busy: "",
    armedMode: "",
    tasks: [],
    tasksLoaded: false,
    tasksError: "",
    panelOpen: false,
    manifestTaskId: "",
    manifestWatchTicks: 0,
    installTaskId: "",
    installInfo: null,
    installInfoRequested: false,
    actionKey: "",
    destroyed: false,
  }
  let badgeTimer = null
  let badgeTicks = 0
  let panelTimer = null
  let manifestTimer = null
  let installTimer = null
  let checkRetryTimer = null
  let checkRetryTicks = 0
  let armedTimer = null
  let lastFocus = null
  let requests = 0
  let tasksInFlight = null

  const root = node("section", "gud")
  root.setAttribute("aria-label", "本游戏资源更新")
  root.dataset.state = "loading"

  const main = node("div", "gud-main")
  const lamp = node("span", "gud-lamp")
  lamp.setAttribute("aria-hidden", "true")
  const status = node("span", "gud-status", "正在读取更新状态…")
  status.setAttribute("role", "status")
  status.setAttribute("aria-live", "polite")
  const versions = node("span", "gud-versions")
  versions.hidden = true
  const size = node("span", "gud-size")
  size.hidden = true
  const reason = node("p", "gud-reason")
  reason.hidden = true
  main.append(lamp, status, versions, size, reason)

  const actions = node("div", "gud-actions")
  const note = node("p", "gud-note")
  note.hidden = true
  note.setAttribute("role", "status")
  note.setAttribute("aria-live", "polite")
  root.append(main, actions, note)

  const scrim = node("div", "gud-panel-scrim")
  scrim.hidden = true
  const panel = node("aside", "gud-panel")
  panel.hidden = true
  panel.setAttribute("role", "dialog")
  panel.setAttribute("aria-modal", "true")
  const titleId = "gud-panel-title-" + gameId.replace(/[^\w-]/gu, "")
  panel.setAttribute("aria-labelledby", titleId)

  const panelHead = node("header", "gud-panel-head")
  const panelHeadText = node("div", "gud-panel-head-text")
  const panelTitle = node("h2", "gud-panel-title", "资源更新任务")
  panelTitle.id = titleId
  const panelSub = node("p", "gud-panel-sub", "只列出这个游戏的任务；关闭页面不会中断")
  panelHeadText.append(panelTitle, panelSub)
  const closeButton = node("button", "gud-close", "关闭")
  closeButton.type = "button"
  closeButton.setAttribute("aria-label", "关闭资源更新任务")
  panelHead.append(panelHeadText, closeButton)

  const panelStatus = node("p", "gud-panel-status")
  panelStatus.hidden = true
  panelStatus.setAttribute("role", "status")
  panelStatus.setAttribute("aria-live", "polite")
  const panelBody = node("div", "gud-panel-body")
  panel.append(panelHead, panelStatus, panelBody)
  root.append(scrim, panel)

  container.textContent = ""
  container.appendChild(root)

  /**
   * 更新坞底部的操作提示。
   * @param {string} message - 提示文本；空串隐藏。
   * @param {string} [tone] - `error` 或 `ok`。
   * @returns {void}
   */
  function setNote(message, tone) {
    note.textContent = message || ""
    note.hidden = !message
    if (tone) note.dataset.tone = tone
    else delete note.dataset.tone
  }

  /**
   * 更新任务面板里的状态提示。
   * @param {string} message - 提示文本；空串隐藏。
   * @param {string} [tone] - `error` 或 `ok`。
   * @returns {void}
   */
  function setPanelStatus(message, tone) {
    panelStatus.textContent = message || ""
    panelStatus.hidden = !message
    if (tone) panelStatus.dataset.tone = tone
    else delete panelStatus.dataset.tone
  }

  /**
   * 刷新任务角标；只统计本游戏等待中与进行中的任务。
   * @returns {void}
   */
  function updateBadge() {
    const active = filterGameTasks(state.tasks, gameId).filter(isActiveTask).length
    const badge = root.querySelector(".gud-badge")
    if (!badge) return
    badge.textContent = active > 9 ? "9+" : String(active)
    badge.hidden = active === 0
    const button = root.querySelector(".gud-task-btn")
    if (button) {
      button.setAttribute("aria-label", active > 0 ? "下载任务，" + active + " 个进行中" : "下载任务")
    }
  }

  /**
   * 渲染动作区。
   * @returns {void}
   */
  function renderActions() {
    const active = document.activeElement
    const focusedKey = !active || active === document.body || actions.contains(active)
      ? state.actionKey
      : ""
    actions.textContent = ""
    const gameDoc = state.game
    const disabled = Boolean(state.busy)
    const installActive = filterGameTasks(state.tasks, gameId).some(
      (task) => isActiveTask(task)
        && isObject(task.scope)
        && task.scope.action === "install",
    )

    if (gameDoc) {
      const appInstalled = isObject(state.installInfo) && state.installInfo.installed === true
      for (const mode of dockModeActions(gameDoc)) {
        // 更新检查可能还是任务开始前的缓存；应用列表已显示有代际时，
        // 不再把“下载全部资源”摆在一个会被安装接口拒绝的位置。
        if (mode.id === "install" && appInstalled) continue
        const isBusy = state.busy === mode.id
        const isInstalling = mode.id === "install" && installActive
        const armed = state.armedMode === mode.id
        const button = node(
          "button",
          "gud-btn",
          isInstalling ? "安装进行中…" : (isBusy ? "正在开始…" : (armed ? "确认开始更新" : mode.label)),
        )
        button.type = "button"
        button.dataset.gudKey = "mode:" + mode.id
        if (armed) button.dataset.armed = "true"
        if (mode.id === "batch" || mode.id === "import") {
          button.setAttribute("aria-haspopup", "dialog")
        }
        button.dataset.variant = mode.id === "import"
          ? "quiet"
          : (mode.id === "batch" ? "primary" : "outline")
        const installBlocked = mode.id === "install"
          && isObject(state.installInfo)
          && state.installInfo.installable === false
        button.disabled = disabled || !mode.enabled || isInstalling || installBlocked
          || (mode.id === "import" && typeof onImport !== "function")
        if (installBlocked) {
          button.title = text(state.installInfo.installableReason) || "本机暂时不能直接下载"
        } else if (mode.description) {
          button.title = mode.description
        }
        button.addEventListener("click", () => {
          state.actionKey = button.dataset.gudKey
          if (mode.id === "install") {
            void installGame(mode)
            return
          }
          if (mode.id === "batch") {
            if (typeof onBatch === "function") onBatch()
            else void applyMode(mode)
            return
          }
          if (mode.id === "import") {
            if (typeof onImport === "function") onImport()
            return
          }
          if (gameDoc.destructive === true && !armed) {
            armMode(mode.id)
            return
          }
          void applyMode(mode)
        })
        actions.appendChild(button)
      }

      if (manifestRefreshNeeded(gameDoc)) {
        const watchingManifest = Boolean(state.manifestTaskId)
        const button = node(
          "button",
          "gud-btn",
          watchingManifest ? "清单更新中…" : (state.busy === "manifest" ? "正在提交…" : "更新下载清单"),
        )
        button.type = "button"
        button.dataset.gudKey = "manifest"
        button.dataset.variant = "quiet"
        button.disabled = disabled || watchingManifest
        button.title = "本机资源库与下载清单不同步，先刷新清单再下载资源"
        button.addEventListener("click", () => {
          state.actionKey = button.dataset.gudKey
          void refreshManifest()
        })
        actions.appendChild(button)
      }
    }

    const check = node("button", "gud-btn", state.loading ? "检查中…" : "检查更新")
    check.type = "button"
    check.dataset.gudKey = "check"
    check.dataset.variant = "quiet"
    check.disabled = state.loading || state.pendingCheck || disabled
    check.addEventListener("click", () => {
      state.actionKey = check.dataset.gudKey
      void checkForUpdates()
    })
    actions.appendChild(check)

    const taskButton = node("button", "gud-btn gud-task-btn", "任务")
    taskButton.type = "button"
    taskButton.dataset.gudKey = "tasks"
    taskButton.dataset.variant = "outline"
    taskButton.setAttribute("aria-haspopup", "dialog")
    taskButton.setAttribute("aria-label", "下载任务")
    const badge = node("span", "gud-badge")
    badge.hidden = true
    badge.setAttribute("aria-hidden", "true")
    taskButton.appendChild(badge)
    taskButton.addEventListener("click", () => {
      state.actionKey = taskButton.dataset.gudKey
      openTasks()
    })
    actions.appendChild(taskButton)

    // 重画会把按钮换掉，键盘焦点留在同一个动作上，不退回页面顶部。
    if (focusedKey) {
      const next = actions.querySelector('[data-gud-key="' + focusedKey + '"]')
      if (next && !next.disabled) next.focus({ preventScroll: true })
    }
  }

  /**
   * 渲染坞主体。
   * @returns {void}
   */
  function render() {
    const gameDoc = state.game
    root.dataset.state = (state.loading || state.pendingCheck) && !gameDoc
      ? "loading"
      : gameDoc ? gameDoc.state : state.error ? "error" : "unknown"

    if ((state.loading || state.pendingCheck) && !gameDoc) {
      status.textContent = state.pendingCheck ? "正在检查更新…" : "正在读取更新状态…"
    } else if (gameDoc) {
      status.textContent = gameStatusText(gameDoc)
    } else if (state.error) {
      status.textContent = "更新状态读取失败"
    } else {
      status.textContent = "无法确认更新状态"
    }

    const versionText = versionSummary(gameDoc)
    versions.textContent = versionText
    versions.hidden = !versionText

    const sizeText = gameDoc && gameDoc.state === "available"
      ? gameSizeText(gameDoc.sizeBytes)
      : ""
    size.textContent = sizeText
    size.hidden = !sizeText

    const reasonText = gameDoc
      ? (gameDoc.state === "not-installed" ? notInstalledHint(gameDoc) : (gameDoc.reason || ""))
      : (state.error || "")
    reason.textContent = reasonText
    reason.hidden = !reasonText
    reason.dataset.tone = gameDoc ? "" : "error"

    if (gameDoc && gameDoc.installed !== true) void loadInstallInfo()
    renderActions()
    updateBadge()
  }

  /**
   * 未下载资源时的说明：先讲清插件与资源的区别，再给体积与任务入口。
   *
   * 插件已经装好，只是本机还没有这个游戏的数据；直接把“未安装”丢给用户会
   * 和插件列表里的“已安装”打架，所以这里统一写“资源未下载”。
   * @param {object} gameDoc - `pickDockGame` 的结果。
   * @returns {string} 说明文本。
   */
  function notInstalledHint(gameDoc) {
    if (!isObject(gameDoc) || gameDoc.installed === true) return ""
    const info = state.installInfo
    if (isObject(info) && info.installed === true) {
      return "素材已有部分下载。继续用「按需下载」挑要看的章节或角色；" +
        "进度和取消都在「任务」里。"
    }
    if (isObject(info) && info.installable === false) {
      return "插件已安装，但本机暂时不能直接下载：" +
        (text(info.installableReason) || "服务端没有给出原因。")
    }
    const bytes = isObject(info) ? nonNegativeInt(info.estimateBytes) : null
    const size = bytes !== null && bytes > 0
      ? "完整资源约 " + formatBytes(bytes) + "，"
      : "完整资源体积未知，"
    return "插件已安装，剧情与角色目录已经可用，素材还没下载。先按需下载要看的章节或角色；" +
      size + "也可以用「下载全部资源」一次补齐。进度和取消都在「任务」里。"
  }

  /**
   * 读取应用列表里的安装预估与可安装状态；只在未下载资源时请求一次。
   * @returns {Promise<void>}
   */
  function loadInstallInfo() {
    if (state.installInfoRequested || state.destroyed) return Promise.resolve()
    state.installInfoRequested = true
    return requestJSON("/api/apps")
      .then((doc) => {
        if (state.destroyed) return
        const apps = isObject(doc) && Array.isArray(doc.apps) ? doc.apps : []
        state.installInfo = apps.find((item) => isObject(item) && item.id === gameId) || null
        render()
      })
      .catch(() => {
        // 估算读不到不影响安装；说明行会退回“体积未知”。
      })
  }

  /**
   * 读取更新状态；`refresh` 为真时绕过服务端缓存。
   * @param {boolean} refresh - 是否强制向官方源检查。
   * @returns {Promise<void>}
   */
  async function loadGames(refresh) {
    const token = ++requests
    state.loading = true
    if (!state.game && !state.pendingCheck) setNote("")
    render()
    try {
      const doc = await requestJSON("/api/update/games" + (refresh ? "?refresh=1" : ""))
      if (token !== requests || state.destroyed) return
      state.error = ""
      state.game = pickDockGame(doc, gameId)
      if (!state.game) {
        if (waitingForBackgroundCheck(doc, state.game)) {
          // 启动后的后台检查还没写出第一份结果；继续等，不要误报“没有信息”。
          state.pendingCheck = true
          setNote("后台正在检查官方版本，请稍候…")
          scheduleCheckRetry()
        } else {
          state.pendingCheck = false
          setNote("没有找到这个游戏的更新信息。", "error")
        }
      } else {
        const wasPending = state.pendingCheck
        state.pendingCheck = false
        checkRetryTicks = 0
        stopCheckRetry()
        if (refresh || wasPending) setNote("")
      }
    } catch (error) {
      if (token !== requests || state.destroyed) return
      state.pendingCheck = false
      stopCheckRetry()
      state.error = errorText(error)
      setNote((refresh ? "检查更新失败：" : "更新状态读取失败：") + state.error, "error")
    } finally {
      if (token === requests && !state.destroyed) {
        state.loading = false
        render()
      }
    }
  }

  /** 停止后台检查的等待轮询。 @returns {void} */
  function stopCheckRetry() {
    if (checkRetryTimer !== null) {
      window.clearTimeout(checkRetryTimer)
      checkRetryTimer = null
    }
  }

  /**
   * 后台检查未完成时每 2 秒回读一次；最多等 2 分钟，避免无限轮询。
   * @returns {void}
   */
  function scheduleCheckRetry() {
    if (state.destroyed || checkRetryTimer !== null) return
    if (checkRetryTicks >= 60) {
      setNote("检查仍在进行，可稍后刷新页面。", "error")
      return
    }
    checkRetryTicks += 1
    checkRetryTimer = window.setTimeout(() => {
      checkRetryTimer = null
      if (!state.destroyed && state.pendingCheck) void loadGames(false)
    }, 2000)
  }

  /**
   * 读取任务列表；失败时只在面板里提示，不打断页面。
   * @returns {Promise<void>}
   */
  function loadTasks() {
    if (tasksInFlight) return tasksInFlight
    tasksInFlight = requestJSON("/api/tasks")
      .then((doc) => {
        if (state.destroyed) return
        state.tasks = isObject(doc) && Array.isArray(doc.tasks) ? doc.tasks : []
        state.tasksLoaded = true
        state.tasksError = ""
        // 任务可能从主页或别的页面启动；这里重绘动作区，安装任务在跑时
        // 按钮要立刻切到「安装进行中…」，不能停留在「下载并安装」。
        render()
        adoptInstallTask()
        checkManifestTask()
        checkInstallTask()
        if (state.panelOpen) renderPanel()
      })
      .catch((error) => {
        if (state.destroyed) return
        state.tasksError = errorText(error)
        if (state.panelOpen) {
          setPanelStatus("任务读取失败：" + state.tasksError, "error")
          renderPanel()
        }
      })
      .finally(() => {
        tasksInFlight = null
      })
    return tasksInFlight
  }

  /**
   * 检查被跟踪的清单刷新任务是否结束。
   * @returns {void}
   */
  function checkManifestTask() {
    if (!state.manifestTaskId) return
    const task = state.tasks.find((item) => isObject(item) && item.id === state.manifestTaskId)
    if (!task) return
    const outcome = manifestTaskOutcome(task)
    if (!outcome || outcome === "active") return
    void finishManifestWatch(task)
  }

  /**
   * 清单任务结束后回读一次强制检查；只在结束时调用，不进入 2 秒轮询。
   * @param {object} task - 已结束的任务快照。
   * @returns {Promise<void>}
   */
  async function finishManifestWatch(task) {
    if (!state.manifestTaskId) return
    const taskId = state.manifestTaskId
    if (!isObject(task) || task.id !== taskId) return
    state.manifestTaskId = ""
    stopManifestWatch()

    const outcome = manifestTaskOutcome(task)
    const failure = outcome === "failed"
      ? (text(task.error) || "任务" + dockTaskStateText(task.state))
      : ""
    if (failure) setNote("下载清单更新未完成：" + failure, "error")
    render()

    await loadGames(true)
    if (failure && !state.destroyed) {
      const readError = state.error ? "；清单状态回读失败：" + state.error : ""
      // 回读成功只说明状态读到了；失败原因仍要留在坞上，按钮也保留。
      setNote("下载清单更新未完成：" + failure + readError, "error")
    }
  }

  /**
   * 开始跟踪清单刷新任务。
   * @param {string} taskId - 任务 id。
   * @returns {void}
   */
  function startManifestWatch(taskId) {
    const id = text(taskId)
    if (!id) return
    state.manifestTaskId = id
    state.manifestWatchTicks = 0
    stopManifestWatch()
    manifestTimer = window.setInterval(() => {
      if (state.destroyed || !state.manifestTaskId) {
        stopManifestWatch()
        return
      }
      state.manifestWatchTicks += 1
      if (state.manifestWatchTicks > MANIFEST_WATCH_LIMIT) {
        state.manifestTaskId = ""
        stopManifestWatch()
        setNote("清单任务长时间没有结果，请到任务面板确认后再试。", "error")
        render()
        return
      }
      if (document.hidden || state.panelOpen) return
      void loadTasks()
    }, MANIFEST_WATCH_MS)
    render()
  }

  /** 停止清单任务跟踪。 @returns {void} */
  function stopManifestWatch() {
    if (manifestTimer !== null) {
      window.clearInterval(manifestTimer)
      manifestTimer = null
    }
  }

  /**
   * 接管本游戏已经在跑的安装任务。
   *
   * 任务可能从主页「添加游戏」发起，也可能在发起后刷新过页面；只要任务列表
   * 里还有本游戏的进行中安装任务，就恢复轮询，结束后照常回读状态。
   * @returns {void}
   */
  function adoptInstallTask() {
    if (state.installTaskId) return
    const task = filterGameTasks(state.tasks, gameId).find(
      (item) => isActiveTask(item)
        && isObject(item.scope)
        && item.scope.action === "install",
    )
    if (task) startInstallWatch(task.id)
  }

  /**
   * 检查安装任务是否结束；结束后回读一次游戏状态。
   *
   * 安装任务由 `/api/apps/<id>/install` 创建，不归更新坞所有；这里只跟踪
   * 自己发起的那个任务。完成时资源库已经有这个游戏的代际，回读后坞会从
   * 「未安装」切到可下载状态，不需要用户手动刷新页面。
   * @returns {void}
   */
  function checkInstallTask() {
    if (!state.installTaskId) return
    const task = state.tasks.find((item) => isObject(item) && item.id === state.installTaskId)
    if (!task) return
    const outcome = manifestTaskOutcome(task)
    if (!outcome || outcome === "active") return
    const taskId = state.installTaskId
    state.installTaskId = ""
    stopInstallWatch()
    if (outcome === "done") {
      setNote("游戏资源已下载完成，正在刷新页面状态…", "ok")
      void loadGames(true)
      return
    }
    if (task.state === "cancelled") {
      setNote("资源下载已取消。", "warn")
      render()
      if (state.panelOpen) renderPanel()
      return
    }
    const failure = text(task.error) || "任务" + dockTaskStateText(task.state)
    setNote("资源下载未完成：" + failure, "error")
    render()
    if (taskId && state.panelOpen) renderPanel()
  }

  /**
   * 开始跟踪安装任务，每 5 秒回读一次任务列表。
   *
   * 任务面板关闭后普通角标轮询只持续 15 秒，无法覆盖几十分钟的下载；
   * 单独计时器在任务结束或页面销毁时停止。
   * @param {string} taskId - 安装任务 id。
   * @returns {void}
   */
  function startInstallWatch(taskId) {
    const id = text(taskId)
    if (!id) return
    state.installTaskId = id
    stopInstallWatch()
    installTimer = window.setInterval(() => {
      if (state.destroyed || !state.installTaskId) {
        stopInstallWatch()
        return
      }
      if (document.hidden) return
      void loadTasks()
    }, 5000)
  }

  /** 停止安装任务跟踪。 @returns {void} */
  function stopInstallWatch() {
    if (installTimer !== null) {
      window.clearInterval(installTimer)
      installTimer = null
    }
  }

  /**
   * 检查更新（`?refresh=1`）。
   * @returns {Promise<void>}
   */
  async function checkForUpdates() {
    if (state.loading || state.pendingCheck) return
    checkRetryTicks = 0
    await loadGames(true)
  }

  /**
   * 破坏性更新先武装按钮，再点一次才提交。
   * @param {string} modeId - 更新范围 id。
   * @returns {void}
   */
  function armMode(modeId) {
    state.armedMode = modeId
    setNote("这次更新会替换部分旧数据，再点一次确认。", "warn")
    render()
    if (armedTimer !== null) window.clearTimeout(armedTimer)
    armedTimer = window.setTimeout(() => {
      state.armedMode = ""
      armedTimer = null
      if (!state.destroyed) {
        setNote("")
        render()
      }
    }, 5000)
  }

  /**
   * 为未安装的游戏提交完整安装任务。
   *
   * 走首页「添加游戏」同一个接口；安装范围由服务端固定为全部内容，这里
   * 不传选择。失败正文由 `requestJSON` 转成可读原因，例如空间不足。
   * @param {{id: string, label: string}} mode - 坞里的安装按钮。
   * @returns {Promise<void>}
   */
  async function installGame(mode) {
    if (!mode || state.busy) return
    state.busy = "install"
    setNote("正在确认安装状态…")
    render()
    try {
      await loadTasks()
      const active = filterGameTasks(state.tasks, gameId).some(
        (task) => isActiveTask(task)
          && isObject(task.scope)
          && task.scope.action === "install",
      )
      if (active) {
        setNote("这个游戏已有安装任务在运行，进度见「任务」。", "warn")
        openTasks()
        return
      }
      setNote("正在提交安装任务…")
      render()
      const doc = await requestJSON(
        "/api/apps/" + encodeURIComponent(gameId) + "/install",
        { method: "POST", body: "{}" },
      )
      const taskId = isObject(doc) ? text(doc.id) : ""
      if (!taskId) {
        setNote("已提交安装，但服务没有返回任务编号；请到任务面板确认结果。", "error")
        await loadTasks()
        openTasks()
        return
      }
      setNote("已开始下载全部资源。进度见「任务」，完成后本页会自动刷新。", "ok")
      startInstallWatch(taskId)
      await loadTasks()
      openTasks()
    } catch (error) {
      setNote("资源下载未能开始：" + errorText(error), "error")
    } finally {
      state.busy = ""
      if (!state.destroyed) render()
    }
  }

  /**
   * 按范围提交更新任务。
   * @param {{id: string, label: string, enabled: boolean}} mode - 范围按钮。
   * @returns {Promise<void>}
   */
  async function applyMode(mode) {
    if (!mode || mode.enabled === false || state.busy || !state.game) return
    if (armedTimer !== null) {
      window.clearTimeout(armedTimer)
      armedTimer = null
    }
    state.armedMode = ""
    state.busy = mode.id
    setNote("正在提交更新…")
    render()
    try {
      await requestJSON(
        "/api/update/games/" + encodeURIComponent(gameId) + "/apply",
        { method: "POST", body: JSON.stringify({ confirm: gameId, mode: mode.id }) },
      )
      setNote("已开始更新：" + mode.label + "。进度见「任务」。", "ok")
      await loadTasks()
      // 起任务成功后直接展开任务面板,不只留一行提示。
      openTasks()
    } catch (error) {
      setNote(errorText(error), "error")
    } finally {
      state.busy = ""
      if (!state.destroyed) render()
    }
  }

  /**
   * 提交下载清单刷新任务。
   * @returns {Promise<void>}
   */
  async function refreshManifest() {
    if (state.busy || !state.game) return
    state.busy = "manifest"
    setNote("正在提交清单刷新…")
    render()
    try {
      const doc = await requestJSON(
        "/api/update/games/" + encodeURIComponent(gameId) + "/refresh-manifest",
        { method: "POST", body: JSON.stringify({ confirm: gameId }) },
      )
      const taskId = isObject(doc) ? text(doc.id) : ""
      if (!taskId) {
        setNote("已提交清单刷新，但服务没有返回任务编号；请到任务面板确认结果。", "error")
        await loadTasks()
        return
      }
      startManifestWatch(taskId)
      setNote("已开始更新下载清单。任务结束后自动回读清单状态。", "ok")
      await loadTasks()
    } catch (error) {
      setNote(errorText(error), "error")
    } finally {
      state.busy = ""
      if (!state.destroyed) render()
    }
  }

  /**
   * 渲染任务面板；只列本游戏任务。
   *
   * 轮询每 2 秒会重画一次，重画前后保留键盘焦点与滚动位置。
   * @returns {void}
   */
  function renderPanel() {
    const active = document.activeElement
    const restoreTask = panelBody.contains(active) ? (active.dataset.gudTask || "") : ""
    const restoreAction = restoreTask ? (active.dataset.gudAction || "") : ""
    const scrollTop = panelBody.scrollTop
    panelBody.textContent = ""
    const tasks = sortDockTasks(filterGameTasks(state.tasks, gameId))
    if (!tasks.length) {
      const empty = node("p", "gud-empty")
      empty.textContent = state.tasksLoaded
        ? "这个游戏还没有更新任务。"
        : (state.tasksError ? "任务读取失败：" + state.tasksError : "正在读取本游戏任务…")
      panelBody.appendChild(empty)
      panelBody.scrollTop = 0
      return
    }
    for (const task of tasks) {
      panelBody.appendChild(renderTaskRow(task))
    }
    if (restoreTask) {
      const next = Array.from(panelBody.querySelectorAll("[data-gud-task]")).find(
        (element) => element.dataset.gudTask === restoreTask
          && element.dataset.gudAction === restoreAction,
      )
      if (next && !next.disabled) next.focus({ preventScroll: true })
    }
    panelBody.scrollTop = scrollTop
  }

  /**
   * 渲染一条任务。
   * @param {object} task - 任务快照。
   * @returns {HTMLElement} 任务行。
   */
  function renderTaskRow(task) {
    const row = node("article", "gud-task")
    row.dataset.state = text(task.state) || "unknown"

    const head = node("div", "gud-task-head")
    head.append(
      node("span", "gud-task-label", dockTaskLabel(task)),
      node("span", "gud-task-state", dockTaskStateText(task.state)),
    )
    row.appendChild(head)

    const progress = isObject(task.progress) ? task.progress : null
    const percent = taskPercent(progress)
    if (progress || isActiveTask(task)) {
      const line = node("div", "gud-task-line")
      if (percent !== null) {
        const bar = document.createElement("progress")
        bar.className = "gud-progress"
        bar.max = 100
        bar.value = percent
        bar.setAttribute("aria-label", "任务进度 " + percent + "%")
        line.appendChild(bar)
      }
      line.appendChild(node("span", "gud-task-count", taskProgressText(task)))
      row.appendChild(line)
      const message = progress ? text(progress.message) : ""
      if (message) row.appendChild(node("p", "gud-task-message", message))
    }

    if (text(task.error)) row.appendChild(node("p", "gud-task-error", text(task.error)))

    const taskActions = node("div", "gud-task-actions")
    if (isActiveTask(task)) {
      const cancel = node("button", "gud-task-btn", "取消")
      cancel.type = "button"
      cancel.dataset.gudTask = text(task.id)
      cancel.dataset.gudAction = "cancel"
      cancel.addEventListener("click", () => { void cancelTask(task, cancel) })
      taskActions.appendChild(cancel)
    }
    if (canRetryUpdate(state.game, task)) {
      const retry = node("button", "gud-task-btn", "重试")
      retry.type = "button"
      retry.dataset.gudTask = text(task.id)
      retry.dataset.gudAction = "retry"
      retry.addEventListener("click", () => { void retryTask(task, retry) })
      taskActions.appendChild(retry)
    }
    if (taskActions.childElementCount) row.appendChild(taskActions)
    return row
  }

  /**
   * 取消一条进行中的任务。
   * @param {object} task - 任务快照。
   * @param {HTMLElement} button - 触发按钮。
   * @returns {Promise<void>}
   */
  async function cancelTask(task, button) {
    button.disabled = true
    setPanelStatus("正在取消任务…")
    try {
      const doc = await requestJSON(
        "/api/tasks/" + encodeURIComponent(String(task.id)) + "/cancel",
        { method: "POST" },
      )
      if (isObject(doc) && doc.cancelled === false) {
        setPanelStatus("任务已经结束，无法取消。", "error")
      } else {
        setPanelStatus("已请求取消任务。", "ok")
      }
      await loadTasks()
    } catch (error) {
      setPanelStatus(errorText(error), "error")
      button.disabled = false
    }
  }

  /**
   * 重新提交失败更新的原始范围，采集任务会复用已有下载缓存。
   * @param {object} task - 失败任务快照。
   * @param {HTMLButtonElement} button - 触发按钮。
   * @returns {Promise<void>}
   */
  async function retryTask(task, button) {
    const payload = retryPayload(gameId, task)
    if (!payload || button.disabled) return
    button.disabled = true
    setPanelStatus("正在重新提交更新任务…")
    try {
      await requestJSON("/api/tasks", { method: "POST", body: JSON.stringify(payload) })
      setPanelStatus("已重新提交更新任务。", "ok")
      await loadTasks()
    } catch (error) {
      setPanelStatus(errorText(error), "error")
      button.disabled = false
    }
  }

  /**
   * 打开任务面板并开始轮询。
   * @returns {void}
   */
  function openPanel() {
    if (state.panelOpen) return
    state.panelOpen = true
    lastFocus = document.activeElement
    scrim.hidden = false
    panel.hidden = false
    document.body.classList.add("gud-panel-open")
    setPanelStatus("")
    renderPanel()
    void loadTasks()
    startPanelPoll()
    document.addEventListener("keydown", onPanelKeydown)
    window.setTimeout(() => { if (state.panelOpen) closeButton.focus() }, 30)
  }

  /**
   * 关闭任务面板并停止轮询。
   * @param {boolean} [restoreFocus] - 是否把焦点还给打开前的元素。
   * @returns {void}
   */
  function closePanel(restoreFocus) {
    if (!state.panelOpen) return
    state.panelOpen = false
    const target = lastFocus
    lastFocus = null
    scrim.hidden = true
    panel.hidden = true
    document.body.classList.remove("gud-panel-open")
    stopPanelPoll()
    document.removeEventListener("keydown", onPanelKeydown)
    if (restoreFocus) {
      // 坞每次重画都会重建按钮，打开面板时的元素可能已经脱离文档。
      const fallback = target && target.isConnected && target !== document.body
        ? target
        : root.querySelector(".gud-task-btn")
      if (fallback && typeof fallback.focus === "function") fallback.focus({ preventScroll: true })
    }
  }

  /**
   * 任务面板的键盘处理：Esc 关闭，Tab 留在面板内。
   * @param {KeyboardEvent} event - 键盘事件。
   * @returns {void}
   */
  function onPanelKeydown(event) {
    if (event.key === "Escape") {
      event.preventDefault()
      closePanel(true)
      return
    }
    if (event.key !== "Tab") return
    const focusable = Array.from(
      panel.querySelectorAll("button:not([disabled]), [href], input, select, textarea, [tabindex]:not([tabindex='-1'])"),
    )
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

  /** 开始任务面板的 2 秒轮询。 @returns {void} */
  function startPanelPoll() {
    stopPanelPoll()
    panelTimer = window.setInterval(() => {
      if (!state.panelOpen || state.destroyed || document.hidden) return
      void loadTasks()
    }, PANEL_POLL_MS)
  }

  /** 停止任务面板轮询。 @returns {void} */
  function stopPanelPoll() {
    if (panelTimer !== null) {
      window.clearInterval(panelTimer)
      panelTimer = null
    }
  }

  /**
   * 打开任务：页面提供抽屉回调时交给页面，否则使用坞内面板。
   * @returns {void}
   */
  function openTasks() {
    if (typeof onTasks === "function") {
      onTasks(state.tasks.slice())
      return
    }
    openPanel()
  }

  /**
   * 页面加载后 15 秒内每 5 秒刷新一次本游戏任务角标，之后停止。
   * @returns {void}
   */
  function startBadgeWindow() {
    const tick = () => {
      if (state.destroyed) return
      badgeTimer = window.setTimeout(() => {
        badgeTimer = null
        if (state.destroyed) return
        badgeTicks += 1
        if (badgeTicks > BADGE_POLL_LIMIT) return
        if (!state.panelOpen && !document.hidden) void loadTasks()
        if (badgeTicks < BADGE_POLL_LIMIT) tick()
      }, BADGE_POLL_MS)
    }
    tick()
  }

  /** 停止角标轮询。 @returns {void} */
  function stopBadgeWindow() {
    if (badgeTimer !== null) {
      window.clearTimeout(badgeTimer)
      badgeTimer = null
    }
  }

  closeButton.addEventListener("click", () => closePanel(true))
  scrim.addEventListener("click", () => closePanel(true))

  render()
  void loadGames(false)
  void loadTasks()
  startBadgeWindow()

  return {
    refresh: () => loadGames(true),
    refreshTasks: () => loadTasks(),
    getGame: () => (state.game ? { ...state.game } : null),
    setTasks: (tasks) => {
      state.tasks = Array.isArray(tasks) ? tasks : []
      state.tasksLoaded = true
      updateBadge()
      checkManifestTask()
      if (state.panelOpen) renderPanel()
    },
    openTasks,
    close: () => closePanel(true),
    destroy: () => {
      state.destroyed = true
      stopBadgeWindow()
      stopPanelPoll()
      stopManifestWatch()
      stopInstallWatch()
      stopCheckRetry()
      if (armedTimer !== null) {
        window.clearTimeout(armedTimer)
        armedTimer = null
      }
      if (state.panelOpen) closePanel(false)
      if (root.parentNode) root.parentNode.removeChild(root)
    },
  }
}
